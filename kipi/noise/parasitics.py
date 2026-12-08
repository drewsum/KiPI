"""A switcher phase's layout parasitics: its hot loop and its switch node (#69).

**Hot loop.** The commutating current of a buck flows from each input capacitor's
positive pad to the switching device's high-side pins, through the device to its
low-side (power ground) pins and back to the capacitor's ground pad; a boost's does the
same through its output capacitors. With the board model on, each capacitor's loop is
traced through the copper (#187, :mod:`kipi.noise.extract.copper`): DC conduction solves
on the rails' and ground's mesh give where its current flows, pours, traces, vias and
plane, and that distribution is the loop for the partial inductances
(:mod:`kipi.noise.extract.peec`) and for the inductive coupling, with the nearest solid
plane under most of the loop's pads as an image plane (#247). Without the board model the loop is drawn as
straight segments between the pads (on the device's layer, with a via drop where the
capacitor is on the other side), each as wide as the net's copper along it. The phase's
loop inductance is the device's package inductance plus the capacitors' branches (their
ESL plus their loop) in parallel.

**Switch node.** Its capacitance to ground is the device's (Coss, from the datasheet, or a
typical value) plus that of the switch-node copper to the planes on the neighbouring
layers: ε0·εr·A/h over their overlap, the copper grown by h/2 for its fringing field.

The two set the ringing on the switch node's edges: f_ring = 1 / (2π·√(L·C)) with
damping ζ = R/2 · √(C/L), R the conducting switch's on-resistance, the capacitors' ESR and
the copper's resistance at f_ring (skin effect included).

**Inductor** (#146). The power inductor's own stray field is a source too: its winding is
a magnetic dipole of moment N·I·A along its axis. KiPI stands it in as an equivalent
square loop at the part's body (:func:`inductor_loop`): N from the inductance and the
body's size (L ≈ μ0·N²·A/h for the open magnetic circuit of a drum core, h the body's
height), its area the winding's, carrying N times the inductor current. A winding whose
axis lies along the board stands within the body's height, so its loop is as tall as
that allows (#201). A shielded part
closes most of its flux in its shield: its equivalent loop is smaller (the leakage is
near the core) and carries a tenth of the turns, so its field is weaker and falls off
sooner. The winding's sense is not on the board, so the field's sign is taken positive.

The switch node's capacitance and the loop's resistance are estimates from the copper's
shapes; the loop's current is a DC solve of the copper, not a field solve at frequency.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from kipi.ac.model import caps_dict
from kipi.ac.solver.physics import EPS0_F_PER_MM, skin_depth_mm
from kipi.core.model.board import BoardSnapshot, Pad
from kipi.core.model.parts import parse_capacitance
from kipi.core.model.stackup import combined_epsilon_r
from kipi.core.progress import NULL, ProgressReporter
from kipi.dc.pi.model import PinRef, PISetup
from kipi.dc.solver.fem import SolveError
from kipi.noise.extract import peec
from kipi.noise.extract.copper import CopperPaths, Flow
from kipi.noise.model import DEFAULT_COSS_F, DEFAULT_QRR_C, DEFAULT_RDS_ON_OHM, AggressorPhase
from kipi.noise.waveforms import CapBranch

RHO_CU_OHM_MM = 1.724e-5                # annealed copper, 20 °C
VIA_MM = 0.3                            # a via drop's diameter
DEVICE_WIDTH_MM = 1.0                   # the current path through the device's pins
MIN_WIDTH_MM = 0.1
MAX_WIDTH_MM = 5.0
# A capacitor with no model: its value from the board, else this, with typical parasitics.
FALLBACK_C_F = 10e-6
FALLBACK_ESR_OHM = 0.005
FALLBACK_ESL_H = 0.5e-9
# The inductor's equivalent loop (#146): the body's height as a share of its shorter
# side, the winding's side as a share of it (unshielded; shielded, the leakage's), and
# the share of the turns a shield leaves outside.
IND_HEIGHT = 0.4
IND_WINDING = 0.6
IND_SHIELDED_WINDING = 0.35
IND_SHIELDED_SHARE = 0.1
MU0_H_PER_MM = 4e-10 * math.pi
# The image plane (#247): the nearest plane covering this share of the loop's pads'
# footprint, grown by the margin; a point the plane misses (a via's antipad) takes the
# plane covering this share of the rings round it, out to the probe's radius.
PLANE_SHARE = 0.5
PLANE_MARGIN_MM = 0.5
PLANE_PROBE_MM = 1.5
_PROBE = np.array([(r * math.cos(a), r * math.sin(a))
                   for r in (PLANE_PROBE_MM / 3, 2 * PLANE_PROBE_MM / 3, PLANE_PROBE_MM)
                   for a in np.arange(8) * math.pi / 4])


@dataclass
class HotLoopReport:
    """What the waveforms take from the layout, for one phase; printed with the results."""
    phase: int
    loop_l_h: float                 # package + capacitor branches in parallel
    package_l_h: float
    cap_loops_h: Dict[str, float]   # each hot-loop capacitor's board loop, without its ESL
    c_sw_f: float                   # Coss + copper
    coss_f: float
    coss_default: bool
    c_copper_f: float
    r_loop_ohm: float
    f_ring_hz: Optional[float]
    zeta: float
    image_plane: str = ""           # the layer whose plane takes the image currents
    notes: List[str] = field(default_factory=list)
    # The damping the loop's resistance alone gives; ``zeta`` is at least the settings'
    # least damping (Aggressor.min_ring_zeta).
    zeta_loop: float = 1.0
    qrr_c: float = DEFAULT_QRR_C    # swept out on the hard edge
    qrr_default: bool = True
    traced: bool = False            # the loops run through the copper (#187)
    # The loop solved with PyPEEC (kipi.noise.peec.hot_loop.PeecLoop), when asked for and it
    # ran: loop_l_h and r_loop_ohm are then its values at the ringing frequency, and
    # loop_l_fast_h the fast estimate's.
    peec: Optional[object] = None
    loop_l_fast_h: Optional[float] = None


@dataclass
class CapLoop:
    """One capacitor's current loop, per ampere out of its positive pad: the segments
    the current flows in, each with the amperes it carries (:mod:`.extract.peec`), the
    lines to draw it with, and what it cost."""
    elements: List[peec.Segment]
    weights: np.ndarray
    paths: List[np.ndarray]         # (N, 3) polylines, mm, in the current's direction
    r_ohm: float                    # the copper's DC resistance round it
    size_mm: float                  # across, for the plane's response to it
    traced: bool                    # through the copper, or straight between the pads
    complete: bool = True           # every traced line reached its end


@dataclass
class PhaseLayout:
    report: HotLoopReport
    input_caps: List[CapBranch]
    output_caps: List[CapBranch]
    # Each capacitor's current loop (it carries that capacitor's ripple current, from its
    # positive pad around the loop), and the plane under the device taking image
    # currents: the z of its facing surface and its layer id (None without one).
    loops: Dict[str, CapLoop] = field(default_factory=dict)
    image_z: Optional[float] = None
    image_layer: Optional[int] = None
    # The inductor's stray field as an equivalent loop (#146), carrying its current.
    inductor: Optional[CapLoop] = None
    inductor_ref: str = ""


class _Board:
    """Lookups on the snapshot, cached for one solve."""

    def __init__(self, snap: BoardSnapshot, default_er: float):
        self.snap = snap
        self.stack = snap.stackup
        self.default_er = default_er
        self.by_ref: Dict[str, List[Pad]] = {}
        for p in snap.pads:
            if p.footprint:
                self.by_ref.setdefault(p.footprint, []).append(p)
        self.side = {f.reference: f.side for f in snap.footprints}
        self.value = {f.reference: f.value for f in snap.footprints}
        self._copper: Dict[Tuple[str, int], object] = {}
        self._planes: Dict[Tuple[int, str], object] = {}
        self.order = [c.id for c in self.stack.copper]

    # -- geometry
    def copper(self, net: str, layer: int):
        key = (net, layer)
        if key not in self._copper:
            from kipi.core.geometry.copper import net_layer_copper
            self._copper[key] = net_layer_copper(self.snap, net, layer, cut_drills=False)
        return self._copper[key]

    def planes(self, layer: int, not_net: str = ""):
        """Zone copper on ``layer`` of every net but ``not_net``."""
        key = (layer, not_net)
        if key not in self._planes:
            import shapely
            from kipi.core.geometry.copper import poly_to_shapely
            polys = [poly_to_shapely(p) for z in self.snap.zones if z.net != not_net
                     for p in z.filled.get(layer, [])]
            polys = [p for p in polys if p is not None and not p.is_empty]
            self._planes[key] = shapely.union_all(polys) if polys else None
        return self._planes[key]

    def z(self, layer: int) -> float:
        lay = self.stack.layer(layer)
        return lay.z_mid_mm if lay else 0.0

    def thickness(self, layer: int) -> float:
        lay = self.stack.layer(layer)
        return lay.thickness_mm if lay else 0.035

    def outer(self, ref: str) -> int:
        """The outer copper layer a part sits on."""
        top = self.side.get(ref, "top") == "top"
        return self.order[0] if top else self.order[-1]

    def pads(self, ref: str, net: Optional[str] = None, pins=()) -> List[Pad]:
        return [p for p in self.by_ref.get(ref, [])
                if (net is None or p.net == net) and (not pins or p.number in pins)]

    def gap_er(self, upper: int, lower: int) -> Tuple[float, float]:
        """Dielectric thickness (mm) and εr between two copper layers, upper above."""
        a, b = self.stack.layer(upper), self.stack.layer(lower)
        gap = max(a.z_bottom_mm - b.z_top_mm, 1e-3)
        ia, ib = sorted((self.order.index(upper), self.order.index(lower)))
        between = set(self.order[ia:ib + 1])
        subs = [(d.thickness_mm, d.epsilon_r) for d in self.stack.dielectrics
                if d.above_layer in between and d.below_layer in between]
        return gap, combined_epsilon_r(subs) or self.default_er

    def width(self, net: str, layer: int, a, b) -> float:
        """The net's copper width along the straight line a→b on ``layer``: the area of its
        copper within a corridor around the line, over the line's length."""
        from shapely.geometry import LineString
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        cu = self.copper(net, layer) if net else None
        if length < 1e-6 or cu is None or cu.is_empty:
            return MIN_WIDTH_MM
        corridor = LineString([a[:2], b[:2]]).buffer(MAX_WIDTH_MM / 2, cap_style="flat")
        w = cu.intersection(corridor).area / length
        return float(min(max(w, MIN_WIDTH_MM), MAX_WIDTH_MM))

    def coverage(self, net: str, layer: int, a, b) -> float:
        """The share of the straight line a→b that runs over ``net``'s copper on
        ``layer``."""
        from shapely.geometry import LineString
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        cu = self.copper(net, layer) if net else None
        if length < 1e-6 or cu is None or cu.is_empty:
            return 0.0 if length >= 1e-6 else 1.0
        return float(LineString([a[:2], b[:2]]).intersection(cu).length / length)

    def plane_under(self, layer: int, where) -> Tuple[Optional[float], str, Optional[int]]:
        """The facing surface's z, name and id of the nearest solid plane inward of
        ``layer`` under ``where``: a point (x, y), or a region (a shapely geometry) the
        plane covers at least :data:`PLANE_SHARE` of. A point in a hole of every plane
        (a via's antipad) takes the plane covering that share of the rings round it, out
        to :data:`PLANE_PROBE_MM` (#247)."""
        from shapely.geometry import Point
        if where is None:
            return None, "", None
        if not hasattr(where, "area"):
            import shapely
            pt = Point(where[0], where[1])
            found = self._plane_under(layer, lambda g: g.contains(pt))
            if found[2] is not None:
                return found
            ring = _PROBE + np.asarray(where[:2], float)
            return self._plane_under(layer, lambda g: shapely.contains_xy(
                g, ring[:, 0], ring[:, 1]).mean() >= PLANE_SHARE)
        area = where.area
        if area <= 0:
            return None, "", None
        return self._plane_under(
            layer, lambda g: g.intersection(where).area >= PLANE_SHARE * area)

    def _plane_under(self, layer: int, covers) -> Tuple[Optional[float], str, Optional[int]]:
        i = self.order.index(layer)
        step = 1 if i < len(self.order) / 2 else -1
        j = i + step
        while 0 <= j < len(self.order):
            lid = self.order[j]
            g = self.planes(lid)
            if g is not None and covers(g):
                lay = self.stack.layer(lid)
                return (lay.z_top_mm if step > 0 else lay.z_bottom_mm), lay.name, lid
            j += step
        return None, "", None


def _centroid(pads: List[Pad]) -> Optional[Tuple[float, float]]:
    if not pads:
        return None
    return (sum(p.position[0] for p in pads) / len(pads),
            sum(p.position[1] for p in pads) / len(pads))


def _footprint(pads: List[Pad]):
    """The pads' convex hull, grown by :data:`PLANE_MARGIN_MM`: the patch of board a
    loop between them spans."""
    from shapely.geometry import MultiPoint
    if not pads:
        return None
    return MultiPoint([p.position[:2] for p in pads]).convex_hull.buffer(PLANE_MARGIN_MM)


def _pin_point(board: _Board, pin: Optional[PinRef]):
    if pin is None:
        return None
    return _centroid(board.pads(pin.ref, pin.net, pin.pins))


def _pad_short_side(pads: List[Pad]) -> float:
    """The smallest pad's shorter side: a part body's current path width."""
    best = None
    for p in pads:
        for polys in p.shapes.values():
            for poly in polys:
                xs = [q[0] for q in poly.outline]
                ys = [q[1] for q in poly.outline]
                s = min(max(xs) - min(xs), max(ys) - min(ys))
                best = s if best is None else min(best, s)
    return float(best) if best else 0.5


def _loop_size(points) -> float:
    """A loop's size across, mm: the square root of the area its corners span, at
    least 1 mm."""
    pts = np.array([p[:2] for p in points if p is not None], float).reshape(-1, 2)
    if len(pts) < 2:
        return 1.0
    span = pts.max(axis=0) - pts.min(axis=0)
    return max(float(math.sqrt(span[0] * span[1])), 1.0)


def _plane_faces(board: _Board, plane_id: Optional[int]) -> Optional[Tuple[float, float]]:
    """The plane's copper, z_bottom to z_top, or None without a plane."""
    lay = board.stack.layer(plane_id) if plane_id is not None else None
    return (lay.z_bottom_mm, lay.z_top_mm) if lay is not None else None


def _cap_branch(board: _Board, setup: PISetup, ref: str, volts: float,
                notes: List[str]) -> CapBranch:
    model = caps_dict(setup.caps).get(ref)
    if model and model.capacitance_f > 0:
        c = model.capacitance_at(volts if setup.ac.dc_bias else 0.0)
        return CapBranch(ref, c, model.esr_ohm, model.esl_h, model=model)
    c = parse_capacitance(board.value.get(ref, "")) or FALLBACK_C_F
    notes.append(f"{ref} has no capacitor model: taken as {c * 1e6:.3g} µF with "
                 f"{FALLBACK_ESR_OHM * 1e3:g} mΩ ESR and {FALLBACK_ESL_H * 1e9:g} nH ESL")
    return CapBranch(ref, c, FALLBACK_ESR_OHM, FALLBACK_ESL_H)


def _cap_loop(board: _Board, ref: str, plus_net: str, gnd_net: str, hops, dev_layer: int,
              plane_z: Optional[float] = None) -> Optional[CapLoop]:
    """The loop from capacitor ``ref``'s positive pad through ``hops`` to its ground pad
    and back across the capacitor, drawn straight, on ``dev_layer`` (with via drops at the
    capacitor when it is on the other side). Each hop is (point, net, width, label) for
    the segment arriving at the point: as wide as ``net``'s copper along it, or ``width``
    when no net is given. A ground hop with no ground copper under most of it on
    ``dev_layer`` returns through the plane at ``plane_z`` instead, with via drops at its
    ends: the return current flows in the plane under the loop."""
    plus = _centroid(board.pads(ref, plus_net))
    minus = _centroid(board.pads(ref, gnd_net))
    if plus is None or minus is None or any(h[0] is None for h in hops):
        return None
    cap_layer = board.outer(ref)
    zc, zd = board.z(cap_layer), board.z(dev_layer)
    t = board.thickness(dev_layer)
    body = _pad_short_side(board.pads(ref))
    segs: List[peec.Segment] = []
    r = 0.0

    def go(a, b, w, label, resist=True):
        nonlocal r
        if math.dist(a, b) > 1e-9:
            segs.append(peec.segment(a, b, w, t, label))
            if resist:
                r += RHO_CU_OHM_MM * math.dist(a, b) / (w * t)

    here = (*plus, zc)
    if cap_layer != dev_layer:
        go(here, (*plus, zd), VIA_MM, f"{ref}+ via")
        here = (*plus, zd)
    path = [*hops, (minus, gnd_net, None, f"{gnd_net} to {ref}-")]
    for pt, net, w, label in path:
        prev = here[:2]
        in_plane = (plane_z is not None and net == gnd_net
                    and board.coverage(net, dev_layer, prev, pt) < 0.5)
        if in_plane:
            go(here, (*prev, plane_z), VIA_MM, f"{label} via")
            go((*prev, plane_z), (*pt, plane_z), MAX_WIDTH_MM, f"{label} (plane)")
            go((*pt, plane_z), (*pt, zd), VIA_MM, f"{label} via")
        else:
            go(here, (*pt, zd), board.width(net, dev_layer, prev, pt) if net else w, label)
        here = (*pt, zd)
    if cap_layer != dev_layer:
        go(here, (*minus, zc), VIA_MM, f"{ref}- via")
        here = (*minus, zc)
    go(here, (*plus, zc), body, f"{ref} body", resist=False)
    if not segs:
        return None
    path = np.array([segs[0].a, *(s.b for s in segs)])
    return CapLoop(segs, np.ones(len(segs)), [path], r,
                   _loop_size([plus, minus, *(h[0] for h in hops)]), False)


def _traced_loop(board: _Board, ref: str, plus_net: str, gnd_net: str,
                 legs: Sequence[tuple], links: Sequence[tuple], label: str
                 ) -> Tuple[Optional[CapLoop], str]:
    """Capacitor ``ref``'s loop through the copper (#187): ``legs`` are the conduction
    solves round it in order, (the copper, fixed pads, pads, from_fixed, groups, what) as
    :meth:`CopperPaths.flow` takes them, and ``links`` the parts the current crosses
    between them, (from xy, to xy, z, width, thickness, what): the device, the inductor.
    Returns the loop, or None and why not."""
    plus = _centroid(board.pads(ref, plus_net))
    minus = _centroid(board.pads(ref, gnd_net))
    if plus is None or minus is None:
        return None, f"{ref} has no pad on {plus_net} or {gnd_net}"
    corners = [plus, minus] + [xy for a, b, *_ in links for xy in (a, b)]
    centre = tuple(np.mean(np.array(corners, float), axis=0))
    size = _loop_size(corners)
    elements: List[peec.Segment] = []
    weights: List[np.ndarray] = []
    paths: List[np.ndarray] = []
    r = 0.0
    complete = True
    for copper, fixed, pads, from_fixed, groups, what in legs:
        if copper is None:
            return None, f"{ref}: the copper of {what} cannot be meshed"
        try:
            flow: Optional[Flow] = copper.flow(fixed, pads, from_fixed, groups)
        except SolveError as e:
            return None, f"{ref}: {what} cannot be solved ({e})"
        if flow is None:
            return None, f"{ref}: no copper joins {what}"
        segs, w = copper.elements(flow, centre, size, f"{label} {what}")
        elements += segs
        weights.append(w)
        lines, ok = copper.streamlines(flow)
        paths += lines
        complete &= ok
        r += flow.r_ohm
    cap_layer = board.outer(ref)
    body = (minus, plus, board.z(cap_layer), _pad_short_side(board.pads(ref)),
            board.thickness(cap_layer), f"{ref} body")
    for a, b, z, w, t, what in [*links, body]:
        if math.dist(a, b) > 1e-9:
            elements.append(peec.segment((*a, z), (*b, z), w, t, f"{label} {what}"))
            weights.append(np.ones(1))
            paths.append(np.array([(*a, z), (*b, z)], float))
    return CapLoop(elements, np.concatenate(weights) if weights else np.zeros(0), paths, r,
                   size, True, complete), ""


def _pad_extent(pads: List[Pad]) -> Tuple[float, float, float, float]:
    """The box round the pads' copper: x0, y0, x1, y1."""
    xs, ys = [], []
    for p in pads:
        for polys in p.shapes.values():
            for poly in polys:
                xs += [q[0] for q in poly.outline]
                ys += [q[1] for q in poly.outline]
        if not p.shapes:
            xs.append(p.position[0])
            ys.append(p.position[1])
    return min(xs), min(ys), max(xs), max(ys)


def inductor_loop(board: _Board, phase: AggressorPhase) -> Tuple[Optional[CapLoop], str]:
    """The inductor's stray field as an equivalent loop (#146): a square loop of the
    winding's size at the body's centre, normal to the winding's axis, carrying
    ``weights`` amperes per ampere of inductor current (the turns, less what a shield
    keeps in). Returns the loop and a note on how it was made, or None and why not."""
    ref = phase.inductor
    pads = board.pads(ref) if ref else []
    if len(pads) < 2 or phase.inductance_h <= 0:
        return None, ""
    x0, y0, x1, y1 = _pad_extent(pads)
    sx, sy = max(x1 - x0, 0.5), max(y1 - y0, 0.5)
    # The body spans the pads; across two narrow pads it is nearer square than they are.
    short = max(min(sx, sy), 0.6 * max(sx, sy))
    h = min(max(IND_HEIGHT * short, 0.8), 8.0)
    shielded = phase.inductor_shielded
    winding = IND_SHIELDED_WINDING if shielded else IND_WINDING
    a = winding * short
    # Lying along the board, the winding stands within the body's height (#201): its
    # loop is a across and that share of h tall, its turns from that area.
    axis = phase.inductor_axis
    tall = a if axis == "vertical" else min(a, winding * h)
    turns = math.sqrt(phase.inductance_h * h / (MU0_H_PER_MM * a * tall))
    share = IND_SHIELDED_SHARE if shielded else 1.0
    layer = board.outer(ref)
    up = 1.0 if board.side.get(ref, "top") == "top" else -1.0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    zc = board.z(layer) + up * (board.thickness(layer) / 2 + h / 2)
    if axis == "vertical":
        u, v = np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0])
        how = "vertical"
    else:
        long_x = sx >= sy
        along_x = long_x if axis == "along" else not long_x
        # The loop's plane is normal to the axis: the other horizontal direction and up.
        u = np.array([0.0, 1.0, 0.0]) if along_x else np.array([1.0, 0.0, 0.0])
        v = np.array([0.0, 0.0, 1.0])
        how = f"{'along' if axis == 'along' else 'across'} the part " \
              f"({'x' if along_x else 'y'})"
    c = np.array([cx, cy, zc])
    corners = [c - u * a / 2 - v * tall / 2, c + u * a / 2 - v * tall / 2,
               c + u * a / 2 + v * tall / 2, c - u * a / 2 + v * tall / 2]
    wire = min(a, tall) / 4
    segs = peec.polyline(corners, [wire] * 4, wire, [f"{ref} winding"] * 4)
    path = np.array([*corners, corners[0]], float)
    loop = CapLoop(segs, np.full(len(segs), turns * share), [path], 0.0,
                   math.sqrt(a * tall), False)
    kept = " (a tenth of its turns: the shield keeps the rest in)" if shielded else ""
    size = f"{a:.2g}" if tall == a else f"{a:.2g} x {tall:.2g}"
    note = (f"{ref}: {'shielded' if shielded else 'unshielded'}, winding axis {how}: its "
            f"stray field is that of {turns * share:.3g} turns round {size} mm at "
            f"{h / 2:.2g} mm above the board{kept}")
    return loop, note


def switch_node_copper_f(board: _Board, net: str) -> float:
    """Capacitance of the switch node's copper to the planes on the neighbouring layers."""
    total = 0.0
    if not net:
        return 0.0
    for i, lid in enumerate(board.order):
        cu = board.copper(net, lid)
        if cu is None or cu.is_empty:
            continue
        for j in (i - 1, i + 1):
            if not 0 <= j < len(board.order):
                continue
            other = board.order[j]
            planes = board.planes(other, not_net=net)
            if planes is None:
                continue
            upper, lower = (other, lid) if j < i else (lid, other)
            h, er = board.gap_er(upper, lower)
            overlap = cu.buffer(h / 2).intersection(planes).area
            total += EPS0_F_PER_MM * er * overlap / h
    return total


def _peec_layers(board: _Board, dev_layer: int, plane_id: Optional[int]) -> List[int]:
    """The copper layers the PEEC solve models: from the devices' side to the image plane
    (the next layer inward without one)."""
    order = list(board.order)
    i = order.index(dev_layer)
    if plane_id in order:
        j = order.index(plane_id)
    else:
        j = min(i + 1, len(order) - 1) if i == 0 else max(i - 1, 0)
    lo, hi = min(i, j), max(i, j)
    return order[lo:hi + 1]


def _peec_loop(snap, board: _Board, phase: AggressorPhase, hot_caps, hot_net: str, gnd: str,
               dev_layer: int, plane_id: Optional[int], rds: float, cell_mm: float,
               index: int, notes: List[str], progress: ProgressReporter):
    """The hot loop solved with PyPEEC, or None (not installed, or it failed: noted)."""
    from kipi.noise import peec
    if not peec.available():
        notes.append("The PEEC loop solver needs PyPEEC (pip install pypeec): the fast "
                     "estimate is used")
        return None
    from kipi.noise.peec.hot_loop import solve_hot_loop
    if not phase.switch_net:
        notes.append("The PEEC loop solver needs the phase's switch node: the fast estimate "
                     "is used")
        return None
    layers = _peec_layers(board, dev_layer, plane_id)
    progress.check_cancel()
    progress.info(f"  Phase {index}: solving the hot loop with PEEC "
                  f"({cell_mm:g} mm cells, {', '.join(board.stack.layer(l).name for l in layers)})")
    try:
        loop = solve_hot_loop(snap, phase.high_side, phase.low_side, phase.switch_net,
                              hot_caps, hot_net, gnd, layers, rds, phase.package_l_h, cell_mm,
                              log=lambda m: progress.info(f"  Phase {index}: {m}"))
    except Exception as exc:                                  # noqa: BLE001
        notes.append(f"The PEEC loop solve failed ({exc}): the fast estimate is used")
        return None
    for line in loop.lines():
        progress.info(f"  Phase {index}: {line}")
    notes.extend(loop.notes)
    return loop


def phase_layout(snap: BoardSnapshot, setup: PISetup, phase: AggressorPhase, index: int,
                 topology: str, vin: float, vout: float, vin_net: str, vout_net: str,
                 gnd_net: str, min_zeta: float = 0.0,
                 copper: Optional[CopperPaths] = None,
                 progress: ProgressReporter = NULL) -> PhaseLayout:
    """The hot-loop report and the capacitor branches (with their loops) of one phase.
    With ``copper`` (the board model's mesh of the rails and ground) the loops are traced
    through it, each reported to ``progress``; without, they are drawn straight between
    the pads."""
    board = _Board(snap, setup.ac.default_er)
    notes: List[str] = []
    hs, ls = phase.high_side, phase.low_side
    a_pt, b_pt = _pin_point(board, hs), _pin_point(board, ls)
    dev_ref = (hs or ls).ref if (hs or ls) else ""
    dev_layer = board.outer(dev_ref) if dev_ref else board.order[0]
    gnd = ls.net if ls else gnd_net
    if a_pt is None or b_pt is None:
        notes.append("The switching device's high-side or low-side pins are not set or "
                     "not on the board: the hot loop is its package inductance only")
    # Inductor pads: the one on the switch node and the one on the rail it feeds.
    ind_pads = board.pads(phase.inductor) if phase.inductor else []
    l_sw = _centroid([p for p in ind_pads if p.net == phase.switch_net])
    rail_net = vout_net if topology == "buck" else vin_net
    l_rail = _centroid([p for p in ind_pads if p.net == rail_net])

    # The image plane: the nearest one under most of the hot loop's pads (#247), else
    # under the device, between its high-side and low-side pins.
    z_plane, plane_name, plane_id = (None, "", None)
    if a_pt is not None and b_pt is not None:
        hot = ((vin_net, phase.input_caps) if topology == "buck"
               else (vout_net, phase.output_caps))
        loop_pads = [*board.pads(hs.ref, hs.net, hs.pins), *board.pads(ls.ref, ls.net, ls.pins),
                     *(p for r in hot[1] for p in board.pads(r) if p.net in (hot[0], gnd))]
        z_plane, plane_name, plane_id = board.plane_under(dev_layer, _footprint(loop_pads))
        if plane_id is None:
            mid = ((a_pt[0] + b_pt[0]) / 2, (a_pt[1] + b_pt[1]) / 2)
            z_plane, plane_name, plane_id = board.plane_under(dev_layer, mid)
        if plane_id is None:
            notes.append(f"No solid plane under the hot loop on the layers inward of "
                         f"{board.stack.layer(dev_layer).name}: it is a loop in free air, "
                         "without the image currents a plane would carry, so its "
                         "inductance is the highest the layout allows")
    plane = _plane_faces(board, plane_id)
    cap_loops: Dict[str, CapLoop] = {}
    hot_in = topology == "buck"
    zd = board.z(dev_layer)
    ind_w = _pad_short_side(ind_pads) if ind_pads else DEVICE_WIDTH_MM
    ind_layer = board.outer(phase.inductor) if phase.inductor else dev_layer

    # The pads each traced leg runs between (#187), and every capacitor's pads a device
    # pin set will be asked about, so each set is factorized once.
    def ids(pads: List[Pad]) -> List[str]:
        return [p.id for p in pads]
    hs_ids = ids(board.pads(hs.ref, hs.net, hs.pins)) if hs else []
    ls_ids = ids(board.pads(ls.ref, ls.net, ls.pins)) if ls else []
    l_rail_ids = ids([p for p in ind_pads if p.net == rail_net])
    l_sw_ids = ids([p for p in ind_pads if p.net == phase.switch_net])
    sw_dev = board.pads(dev_ref, phase.switch_net) if dev_ref and phase.switch_net else []
    sw_dev_pt = _centroid(sw_dev)
    hot_refs, other_refs = ((phase.input_caps, phase.output_caps) if hot_in
                            else (phase.output_caps, phase.input_caps))
    hot_net, other_net = (vin_net, vout_net) if hot_in else (vout_net, vin_net)
    hot_groups = [ids(board.pads(r, hot_net)) for r in hot_refs]
    other_groups = [ids(board.pads(r, other_net)) for r in other_refs]
    minus_groups = [ids(board.pads(r, gnd)) for r in [*hot_refs, *other_refs]]

    def traced(ref: str, hot: bool, plus_net: str) -> Tuple[Optional[CapLoop], str]:
        if copper is None or a_pt is None or b_pt is None:
            return None, ""
        plus_ids, minus_ids = ids(board.pads(ref, plus_net)), ids(board.pads(ref, gnd))
        t_dev = board.thickness(dev_layer)
        if hot:
            legs = [(copper, hs_ids, plus_ids, False, hot_groups, f"{ref}+ to {dev_ref}"),
                    (copper, ls_ids, minus_ids, True, minus_groups, f"{dev_ref} to {ref}-")]
            links = [(a_pt, b_pt, zd, DEVICE_WIDTH_MM, t_dev, f"through {dev_ref}")]
        else:
            if not phase.switch_net:
                return None, f"{ref}: the phase has no switch node"
            if not (l_rail_ids and l_sw_ids and sw_dev_pt is not None):
                return None, (f"{ref}: {phase.inductor or 'the inductor'}'s pads or "
                              f"{dev_ref}'s switch-node pads are not on the board")
            sw_ids = ids(sw_dev)
            sw_copper = copper.for_net(phase.switch_net, [*sw_ids, *l_sw_ids])
            legs = [(copper, l_rail_ids, plus_ids, False, other_groups,
                     f"{ref}+ to {phase.inductor}"),
                    (sw_copper, sw_ids, l_sw_ids, False, [l_sw_ids],
                     f"{phase.inductor} to {dev_ref}"),
                    (copper, ls_ids, minus_ids, True, minus_groups, f"{dev_ref} to {ref}-")]
            links = [(l_rail, l_sw, board.z(ind_layer), ind_w, board.thickness(ind_layer),
                      f"through {phase.inductor}"),
                     (sw_dev_pt, b_pt, zd, DEVICE_WIDTH_MM, t_dev, f"through {dev_ref}")]
        return _traced_loop(board, ref, plus_net, gnd, legs, links, ref)

    def branches(refs: List[str], hot: bool, volts: float, plus_net: str):
        out, loops = [], {}
        for ref in refs:
            progress.check_cancel()
            br = _cap_branch(board, setup, ref, volts, notes)
            t0 = time.perf_counter()
            loop, why = traced(ref, hot, plus_net)
            if loop is not None and loop.traced:
                progress.info(f"  Phase {index}: {ref}'s loop traced through the copper, "
                              f"{len(loop.elements)} pieces, in "
                              f"{time.perf_counter() - t0:.2f} s")
            if loop is None:
                if why:
                    notes.append(f"{why}: its loop is drawn straight between the pads")
                if hot:
                    hops = [(a_pt, plus_net, None, f"{ref}+ to {dev_ref}"),
                            (b_pt, None, DEVICE_WIDTH_MM, f"through {dev_ref}")]
                else:
                    hops = [(l_rail, plus_net, None, f"{ref}+ to {phase.inductor}"),
                            (l_sw, None, ind_w, f"through {phase.inductor}"),
                            (b_pt, phase.switch_net, None, f"switch node to {dev_ref}")]
                loop = _cap_loop(board, ref, plus_net, gnd, hops, dev_layer, z_plane)
            if loop is not None:
                cap_loops[ref] = loop
                br.path_l_h = max(peec.distribution_inductance(loop.elements, loop.weights,
                                                               plane), 0.0)
                br.path_r_ohm = loop.r_ohm
                if loop.traced and not loop.complete:
                    notes.append(f"{ref}: a line of its loop did not reach its end through "
                                 "the copper; the drawn path is cut short there")
            loops[ref] = br.path_l_h
            out.append(br)
        return out, loops

    in_caps, in_loops = branches(phase.input_caps, hot_in, vin, vin_net)
    out_caps, out_loops = branches(phase.output_caps, not hot_in, vout, vout_net)
    hot_caps, hot_loops = (in_caps, in_loops) if hot_in else (out_caps, out_loops)
    traced_all = bool(hot_caps) and all(cap_loops[c.ref].traced for c in hot_caps
                                        if c.ref in cap_loops)
    if copper is None and hot_caps and not setup.noise.board_model:
        notes.append("The hot loops are drawn straight between the pads; turn the board "
                     "model on to trace them through the copper")

    pkg = phase.package_l_h
    if hot_caps:
        y = sum(1.0 / max(c.path_l_h + c.esl_h, 1e-15) for c in hot_caps)
        loop_l = pkg + 1.0 / y
        esr = 1.0 / sum(1.0 / max(c.esr_ohm, 1e-6) for c in hot_caps)
    else:
        loop_l, esr = pkg, 0.0
        side = "input" if hot_in else "output"
        notes.append(f"No {side} capacitors are set: the hot loop is its package "
                     "inductance only")
    coss_default = phase.coss_f is None
    coss = DEFAULT_COSS_F if coss_default else float(phase.coss_f)
    if coss_default:
        notes.append(f"No Coss entered: {coss * 1e12:g} pF assumed; the ringing is "
                     "approximate")
    qrr_default = phase.qrr_c is None
    qrr = DEFAULT_QRR_C if qrr_default else float(phase.qrr_c)
    if qrr_default:
        notes.append(f"No Qrr entered: {qrr * 1e9:g} nC assumed for the hard edge's "
                     "reverse recovery (0 for a Schottky or GaN low side)")
    c_cu = switch_node_copper_f(board, phase.switch_net)
    c_sw = coss + c_cu
    rds = phase.rds_on_hs_ohm if phase.rds_on_hs_ohm is not None else DEFAULT_RDS_ON_OHM
    peec_loop, loop_l_fast = None, None
    if setup.noise.loop_solver == "peec" and hot_caps and hs is not None and ls is not None:
        peec_loop = _peec_loop(snap, board, phase, hot_caps, hot_net, gnd, dev_layer, plane_id,
                               rds, setup.noise.peec_cell_mm, index, notes, progress)
        if peec_loop is not None:
            loop_l_fast = loop_l
            l_hf = peec_loop.l_h()
            f_guess = 1.0 / (2 * math.pi * math.sqrt(l_hf * c_sw)) if l_hf > 0 and c_sw > 0                 else None
            loop_l = peec_loop.l_h(f_guess)
    f_ring = None
    zeta = zeta_loop = 1.0
    r_loop = rds + esr
    if loop_l > 0 and c_sw > 0:
        f_ring = 1.0 / (2 * math.pi * math.sqrt(loop_l * c_sw))
        # Copper at f_ring: current in a skin depth on each face of the foil.
        delta = float(skin_depth_mm(RHO_CU_OHM_MM, 2 * math.pi * f_ring))
        cu_r = 0.0
        if hot_caps:
            per_cap = [c.path_r_ohm for c in hot_caps]
            dc_r = 1.0 / sum(1.0 / max(r, 1e-9) for r in per_cap)
            t = board.thickness(dev_layer)
            cu_r = dc_r * max(t / min(t, 2 * delta), 1.0)
        r_loop = rds + esr + cu_r
        if peec_loop is not None:
            # Rds(on), the ESRs and the copper at f_ring, as the solve found them (the
            # copper's skin effect only as far as the cells through the foil resolve it).
            r_loop = max(peec_loop.r_ohm(f_ring), rds)
        zeta_loop = 0.5 * r_loop * math.sqrt(c_sw / loop_l)
        zeta = max(zeta_loop, min_zeta)
    elif loop_l <= 0:
        notes.append("No hot-loop inductance: the switch node's edges do not ring")
    ind_loop, ind_note = inductor_loop(board, phase)
    if ind_note:
        notes.append(ind_note)
    report = HotLoopReport(index, loop_l, pkg, hot_loops, c_sw, coss, coss_default, c_cu,
                           r_loop, f_ring, zeta, plane_name, notes, zeta_loop, qrr,
                           qrr_default, traced_all, peec_loop, loop_l_fast)
    if ind_loop is not None and plane_id is None:
        # No plane under the device: the one under the inductor takes its images.
        z_plane, _, plane_id = board.plane_under(ind_layer, _footprint(ind_pads))
        if plane_id is None:
            centre = np.mean(ind_loop.paths[0][:-1], axis=0)
            z_plane, _, plane_id = board.plane_under(ind_layer, (centre[0], centre[1]))
    return PhaseLayout(report, in_caps, out_caps, cap_loops, z_plane, plane_id, ind_loop,
                       phase.inductor if ind_loop is not None else "")
