"""Board N-port extraction with PyPEEC (an optional dependency) and the small circuit solve
that closes a loop through lumped parts: the impedance at the loop's probes and the HF
current density.

1. **Board N-port.** The copper of the chosen nets on the chosen layers, cropped to a box,
   becomes a voxel layer stack (PyPEEC's shape mesher; vias as copper columns). Every
   terminal (a part's pads on one net) is a source; per net one is the reference (0 V), the
   others are driven with 1 A in turn, which gives the impedance matrix between the pads,
   the couplings between every pair of them included.
2. **Circuit.** Parts are lumped impedances between terminals and each probe a 1 A source
   in turn; a small MNA solve with the board's Z(f) gives the probes' impedance matrix
   and the terminal currents, whose superposition of PyPEEC fields is the loop's current
   density.

PyPEEC is quasi-magnetostatic (no capacitance between conductors), FFT-accelerated voxel
PEEC (T. Guillod, https://pypeec.otvam.ch). Units: mm in, SI into PyPEEC.
"""

from __future__ import annotations

import math
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import shapely
from shapely.affinity import scale
from shapely.geometry import box, mapping

from kipi.core.geometry.copper import net_layer_copper, poly_to_shapely

RHO_CU = 1.72e-8                  # Ω·m


@dataclass(frozen=True)
class Terminal:
    """Pads of part ``ref`` with numbers ``pins`` (all of them if empty) on ``net`` (any
    net if empty): one node of the circuit."""
    ref: str
    pins: Tuple[str, ...] = ()
    net: str = ""

    @property
    def name(self) -> str:
        net = "".join(c if c.isalnum() else "_" for c in self.net)
        return f"T_{self.ref}_{'_'.join(self.pins) or 'all'}_{net}"

    def label(self) -> str:
        return f"{self.ref}[{','.join(self.pins)}]" if self.pins else f"{self.ref} {self.net}"


@dataclass
class Lumped:
    """A part between terminals ``a`` and ``b``: R + jωL (+ 1/jωC), or ``zf``, its
    impedance as a function of frequency (Hz), when given."""
    name: str
    a: Terminal
    b: Terminal
    r: float = 0.0                # Ω
    l: float = 0.0                # H
    c: Optional[float] = None     # F (None: no series capacitor)
    zf: Optional[Callable[[float], complex]] = None

    def z(self, f: float) -> complex:
        if self.zf is not None:
            return complex(self.zf(f))
        w = 2 * math.pi * f
        return self.r + 1j * w * self.l + (1 / (1j * w * self.c) if self.c and f > 0 else 0)


@dataclass
class Port:
    plus: Terminal
    minus: Terminal


@dataclass
class Board:
    """What PyPEEC computed: per frequency the N-port Z and each excitation's fields."""
    freqs: List[float]
    terminals: List[Terminal]             # all terminals
    net_of: Dict[Terminal, str]
    refs: Dict[str, Terminal]             # net -> its reference terminal
    ports: List[Terminal]                 # the current-driven terminals (N-port order)
    Z: Dict[float, np.ndarray]            # f -> (N, N)
    J: Dict[float, np.ndarray]            # f -> (N, n_vox, 3) current density per 1 A
    pts: np.ndarray                       # (n_vox, 3) voxel centres, mm
    vox_layer: np.ndarray                 # (n_vox,) layer id per voxel (-1: via/gap)
    layer_name: Dict[int, str]
    d: Tuple[float, float, float]         # voxel size, mm
    pad_polys: Dict[int, list] = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    size: Optional[np.ndarray] = None     # (n_vox,) each point's square cell side, mm
                                          # (None: all d[0]); the bar engine's cells vary


def _pads(snap, t: Terminal):
    pads = [p for p in snap.pads if p.footprint == t.ref and (not t.pins or p.number in t.pins)
            and (not t.net or p.net == t.net)]
    if not pads:
        raise ValueError(f"No pads of {t.label()} on the board")
    return pads


def _to_m(g):
    return scale(g, 1e-3, 1e-3, origin=(0, 0))


def _shapes(geom, layers: List[str]) -> list:
    """PyPEEC geojson shapes of a shapely geometry (mm) on ``layers``."""
    out = []
    geoms = getattr(geom, "geoms", [geom])
    for g in geoms:
        if g.is_empty or g.area <= 0:
            continue
        out.append({"shape_layer": layers, "shape_operation": "add", "shape_type": "geojson",
                    "shape_data": {"buffer": 0.0, "data": mapping(_to_m(g))}})
    return out


def _quiet_pypeec():
    """PyPEEC logs every step at DEBUG through scilogger, which takes its levels from the
    ini file named by $SCILOGGER when it is first imported: name one that keeps warnings
    only (unless the user named their own). Its worker processes inherit it."""
    import os
    import sys
    import tempfile
    if "SCILOGGER" in os.environ or "scilogger" in sys.modules:
        return
    path = os.path.join(tempfile.gettempdir(), "kipi_scilogger.ini")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[GLOBAL]\nLEVEL_DEFAULT = WARNING\n")
    except OSError:
        return
    os.environ["SCILOGGER"] = path


def _pieces(snap, nets: Sequence[str], layers: Sequence[int], clip=None):
    """The copper of ``nets`` on ``layers`` as (net, layer, polygon) pieces, clipped to
    ``clip`` if given, and a union-find ``find`` over them that joins the pieces a via or
    a pad on several layers (a through-hole pad's barrel) connects."""
    pieces = []
    for net in nets:
        for l in layers:
            g = net_layer_copper(snap, net, l, cut_drills=False)
            if g is None or g.is_empty:
                continue
            if clip is not None:
                g = g.intersection(clip)
            pieces += [(net, l, q) for q in getattr(g, "geoms", [g]) if q.area > 0]
    parent = list(range(len(pieces)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(hit):
        for i in hit[1:]:
            parent[find(i)] = find(hit[0])
    for v in snap.vias:
        pt = shapely.Point(v.position)
        join([i for i, (net, l, q) in enumerate(pieces)
              if net == v.net and l in v.layers and q.intersects(pt)])
    for p in snap.pads:
        drilled = np.max(np.atleast_1d(p.drill_mm or 0)) > 0
        if p.net in nets and drilled and len([l for l in p.shapes if l in layers]) > 1:
            pt = shapely.Point(p.position)
            join([i for i, (net, l, q) in enumerate(pieces)
                  if net == p.net and l in p.shapes and q.intersects(pt)])
    return pieces, find


GROW_MARGIN_MM = 1.0


def _split(snap, nets, layers, crop, groups, cache=None) -> list:
    """The pieces (uncropped) of each net whose terminals ``crop`` cuts apart: for every
    net whose pads (``groups``: one list of pads per terminal) are joined by its copper on
    ``layers`` but not within ``crop``, all its pieces those pads touch."""
    def joined(clip):
        pieces, find = _pieces(snap, nets, layers, clip)
        node: Dict[int, int] = {}                    # union of pieces through terminals
        parent = {}

        def root(x):
            while parent.get(x, x) != x:
                x = parent[x]
            return x
        per_net: Dict[str, list] = {}
        for k, pads in enumerate(groups):
            hit = {find(i) for i, (net, l, q) in enumerate(pieces) for p in pads
                   if net == p.net and l in p.shapes
                   and q.intersects(shapely.union_all([poly_to_shapely(x)
                                                       for x in p.shapes[l]]))}
            hit = sorted(hit)
            for h in hit[1:]:
                parent[root(h)] = root(hit[0])
            node[k] = hit[0] if hit else None
            if pads:
                per_net.setdefault(pads[0].net, []).append(k)
        return pieces, find, {net: {root(node[k]) for k in ks if node[k] is not None}
                              for net, ks in per_net.items()}, root
    cache = {} if cache is None else cache          # the uncropped copper, kept between calls
    if "whole" not in cache:
        cache["whole"] = joined(None)
    out = []
    _p, _f, cut, _r = joined(box(*crop))
    pieces, find, whole, root = cache["whole"]
    for net, roots in cut.items():
        if len(roots) > 1 and len(whole.get(net, ())) == 1:
            r = next(iter(whole[net]))
            out += [q for i, (n, _l, q) in enumerate(pieces) if n == net and root(find(i)) == r]
    return out


def loop_crop(snap, nets: Sequence[str], layers: Sequence[int], crop, groups=()):
    """``crop`` grown where it cuts the copper that joins the loop's terminals (``groups``:
    the pads of each terminal): a loop closed by a trace that runs further from its pads
    than the margin would otherwise be cut open.

    The box grows evenly, by the least (to GROW_MARGIN_MM) that keeps the terminals joined,
    and never past the copper that joins them: a plane joined to the pads by vias a few mm
    away grows the box by those few mm, not to the whole plane."""
    cache: dict = {}
    pieces = _split(snap, nets, layers, crop, groups, cache)
    if not pieces:
        return crop
    m = GROW_MARGIN_MM
    x0, y0, x1, y1 = shapely.union_all(pieces).bounds
    full = (min(crop[0], x0 - m), min(crop[1], y0 - m),
            max(crop[2], x1 + m), max(crop[3], y1 + m))
    def grown(d):
        return (max(full[0], crop[0] - d), max(full[1], crop[1] - d),
                min(full[2], crop[2] + d), min(full[3], crop[3] + d))

    def split(d):
        c = grown(d)
        return c != full and bool(_split(snap, nets, layers, c, groups, cache))

    # Double until the terminals are joined (or the box is the old, whole-copper one),
    # then halve the step back down to GROW_MARGIN_MM.
    lo, hi = 0.0, m
    while split(hi) and grown(hi) != full:
        lo, hi = hi, hi * 2
    while hi - lo > m:
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if split(mid) else (lo, mid)
    return tuple(float(v) for v in grown(hi))


def min_trace_width(snap, nets: Sequence[str], layers: Sequence[int], crop) -> Optional[float]:
    """The narrowest track (mm) of ``nets`` on ``layers`` within ``crop``. The voxels must
    be narrower: a track no row of voxel centres runs along breaks up into pieces."""
    area = box(*crop)
    w = [t.width_mm for t in snap.tracks if t.net in nets and t.layer in layers
         and area.intersects(shapely.LineString([t.start, t.end]))]
    return min(w) if w else None


def nets_in(snap, layers: Sequence[int], crop, leave_out: Sequence[str] = ()) -> List[str]:
    """The nets with copper on ``layers`` within ``crop``, but ``leave_out``."""
    area = box(*crop)
    names = ({p.net for p in snap.pads} | {t.net for t in snap.tracks}
             | {v.net for v in snap.vias} | {z.net for z in snap.zones})
    found = []
    for net in sorted(n for n in names if n and n not in leave_out):
        for l in layers:
            g = net_layer_copper(snap, net, l, cut_drills=False)
            if g is not None and not g.is_empty and g.intersects(area):
                found.append(net)
                break
    return found


def min_clearance(snap, nets: Sequence[str], layers: Sequence[int], crop,
                  others: Sequence[str] = ()) -> Optional[float]:
    """The smallest gap (mm) between copper of different ``nets``, or between ``nets`` and
    ``others``, on any of ``layers`` within ``crop``, via columns included. The voxels must
    be smaller than it: a gap no voxel centre falls in leaves the copper either side
    touching, which shorts the loop or joins other copper to it. (Gaps between two of
    ``others`` do not count: joining them changes little.)"""
    crop_poly = box(*crop)
    best = None
    for l in layers:
        per = {}
        for net in [*nets, *others]:
            g = net_layer_copper(snap, net, l, cut_drills=False)
            cols = [shapely.Point(v.position).buffer(max(v.drill_mm, 0.25) / 2, quad_segs=4)
                    for v in snap.vias if v.net == net and l in v.layers]
            parts = [x for x in [g, *cols] if x is not None and not x.is_empty]
            if parts:
                u = shapely.union_all(parts).intersection(crop_poly)
                if not u.is_empty:
                    per[net] = u
        names = list(per)
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                if names[i] not in nets and names[j] not in nets:
                    continue
                d = per[names[i]].distance(per[names[j]])
                best = d if best is None else min(best, d)
    return best


class SplitCopper(RuntimeError):
    """The modelled area cuts a net's copper between two of its terminals."""


def _quiet_workers() -> None:
    """Let PyPEEC's joblib workers start in the environment KiCad makes for the plugin.

    On Windows, loky starts its workers with the venv's base interpreter. KiCad makes the
    venv on pythonw.exe, so the workers have no stderr, and loky's faulthandler.enable()
    kills each of them at once. An empty PYTHONFAULTHANDLER makes loky leave the
    faulthandler alone; Python treats it as unset. Run as KiPI.exe (see
    launcher.named_exe), the base interpreter Python reports is a KiPI.exe beside KiCad's
    Python, which does not exist: KiCad's pythonw.exe there stands in for it.
    """
    if os.name != "nt" or sys.executable == getattr(sys, "_base_executable", sys.executable):
        return
    base = sys._base_executable
    if not os.path.isfile(base):
        stand_in = os.path.join(os.path.dirname(base), "pythonw.exe")
        if os.path.isfile(stand_in):
            sys._base_executable = base = stand_in
    if os.path.basename(base).lower() == "pythonw.exe":
        os.environ.setdefault("PYTHONFAULTHANDLER", "")


def extract(snap, nets: Sequence[str], layers: Sequence[int], crop, terminals: Sequence[Terminal],
            freqs: Sequence[float], dxy: float = 0.1, dz: Optional[float] = None,
            refs: Optional[Dict[str, Terminal]] = None, tolerance: Optional[dict] = None,
            verbose: bool = False, n_jobs: int = 0, log=None,
            floating: bool = False) -> Board:
    """The board N-port between ``terminals``; ``log`` (a callable) gets progress lines.
    With ``floating``, copper no terminal reaches stays in (eddy currents flow in it)."""
    if not verbose:
        _quiet_pypeec()
    import pypeec
    st = snap.stackup
    lay = {c.id: c for c in st.copper}
    layers = sorted(layers, key=lambda l: lay[l].index)          # top first
    dz = dz or min(lay[l].thickness_mm for l in layers)
    crop_poly = box(*crop)

    # Layer stack, bottom to top: copper layers and the gaps between them, in dz steps.
    stack, zinfo = [], {}
    bottom_up = list(reversed(layers))
    for k, l in enumerate(bottom_up):
        n = max(1, round(lay[l].thickness_mm / dz))
        stack.append({"n_layer": n, "tag_layer": f"L{l}"})
        zinfo[f"L{l}"] = n
        if k + 1 < len(bottom_up):
            up = bottom_up[k + 1]
            gap = lay[up].z_bottom_mm - lay[l].z_top_mm
            ng = max(1, round(gap / dz))
            stack.append({"n_layer": ng, "tag_layer": f"G{l}"})
            zinfo[f"G{l}"] = ng
    gap_tag = {l: f"G{l}" for l in bottom_up[:-1]}               # gap above layer l

    # Terminals: the pads' copper on the modelled layers.
    term_geom: Dict[Terminal, Dict[int, object]] = {}
    net_of: Dict[Terminal, str] = {}
    for t in terminals:
        pads = _pads(snap, t)
        nets_t = {p.net for p in pads}
        if len(nets_t) != 1:
            raise ValueError(f"{t.label()}: pads on several nets {sorted(nets_t)}")
        net_of[t] = nets_t.pop()
        per = {}
        for p in pads:
            for l, ps in p.shapes.items():
                if l in lay and l in layers:
                    g = shapely.union_all([poly_to_shapely(q) for q in ps]).intersection(crop_poly)
                    per[l] = g if l not in per else per[l].union(g)
        if not per:
            raise ValueError(f"{t.label()}: no pad copper on the modelled layers")
        term_geom[t] = per

    # Copper pieces per net and layer, joined by vias and plated holes. Without
    # ``floating``, only those a terminal reaches; with it, all of them: the rest carry
    # eddy currents only, and each is tied to the reference at one spot (PyPEEC needs a
    # source on every conductor).
    pieces, find = _pieces(snap, nets, layers, crop_poly)
    touched: Dict[Terminal, set] = {}
    for t, per in term_geom.items():
        touched[t] = {find(i) for i, (net, l, q) in enumerate(pieces)
                      if net == net_of[t] and l in per and q.intersects(per[l])}
    live = set().union(*touched.values()) if touched else set()
    # A terminal joins the pieces it touches (its pad is one node).
    comp = {}
    for roots in touched.values():
        roots = sorted(roots)
        for r in roots:
            comp.setdefault(r, r)
        for r in roots[1:]:
            a, b = comp[roots[0]], comp[r]
            for k, v in comp.items():
                if v == b:
                    comp[k] = a
    for net in nets:
        ts = [t for t in terminals if net_of[t] == net]
        groups = {comp[min(touched[t])] for t in ts if touched[t]}
        if len(groups) > 1:
            raise SplitCopper(
                f"In the modelled area, the copper of {net} does not join "
                f"{', '.join(t.label() for t in ts)}: the copper that connects them is outside "
                "it, or on a layer that is not modelled. Raise the margin, or add the layer.")
    dropped = [] if floating else [i for i in range(len(pieces)) if find(i) not in live]
    # One idle source on the largest piece of each conductor no terminal reaches.
    idle: Dict[str, Tuple[int, object]] = {}
    if floating:
        best: Dict[int, int] = {}
        for i, (_net, _l, q) in enumerate(pieces):
            r = find(i)
            if r not in live and (r not in best or q.area > pieces[best[r]][2].area):
                best[r] = i
        for k, i in enumerate(best.values()):
            _net, l, q = pieces[i]
            spot = q.representative_point().buffer(1.5 * dxy, cap_style="square")
            spot = spot.intersection(q)
            if not spot.is_empty and spot.area > 0:
                idle[f"P{k}"] = (l, spot)
    pieces = [p for i, p in enumerate(pieces) if floating or find(i) in live]

    shapes: Dict[str, list] = {}
    for net in nets:
        dom = f"N_{net}"
        shapes[dom] = []
        for pnet, l, q in pieces:
            if pnet == net:
                shapes[dom] += _shapes(q, [f"L{l}"])
        # vias and through-hole pads: copper columns (their plated holes) through the gaps
        # they cross between modelled layers
        holes = [(v.position, v.drill_mm, v.layers) for v in snap.vias if v.net == net]
        for p in snap.pads:
            drill = [d for d in np.atleast_1d(p.drill_mm or 0) if d > 0]
            if p.net == net and drill:
                holes.append((p.position, min(drill), list(p.shapes)))
        for pos, drill_mm, hole_layers in holes:
            if not crop_poly.contains(shapely.Point(pos)):
                continue
            if not any(pn == net and q.intersects(shapely.Point(pos)) for pn, _, q in pieces):
                continue                                   # hole on a dropped piece
            spans = sorted([l for l in hole_layers if l in layers], key=lambda l: lay[l].index)
            if len(spans) < 2:
                continue
            # the spanned copper layers and every gap between the top and bottom one
            # (gap_tag[l] is the gap above layer l)
            top_i, bot_i = lay[spans[0]].index, lay[spans[-1]].index
            tags = [f"L{l}" for l in layers if top_i <= lay[l].index <= bot_i] + \
                   [gap_tag[l] for l in bottom_up[:-1] if top_i < lay[l].index <= bot_i]
            col = shapely.Point(pos).buffer(max(drill_mm, 0.25) / 2, quad_segs=4)
            shapes[dom] += _shapes(col, sorted(set(tags)))
        if not shapes[dom]:
            del shapes[dom]
    for t, per in term_geom.items():
        shapes[t.name] = [s for l, g in per.items() for s in _shapes(g, [f"L{l}"])]
    for name, (l, g) in idle.items():
        shapes[name] = _shapes(g, [f"L{l}"])

    xmin, ymin, xmax, ymax = crop
    geometry = {
        "mesh_type": "shape",
        "data_voxelize": {
            "param": {"dx": dxy * 1e-3, "dy": dxy * 1e-3, "dz": dz * 1e-3, "cz": 0.0,
                      "simplify": 1e-7, "construct": None,
                      "xy_min": [xmin * 1e-3, ymin * 1e-3], "xy_max": [xmax * 1e-3, ymax * 1e-3]},
            "layer_stack": stack,
            "geometry_shape": shapes,
        },
        "data_point": {"check_cloud": False, "filter_cloud": False, "pts_cloud": []},
        "data_resampling": {"use_reduce": False, "use_resample": False,
                            "resampling_factor": [1, 1, 1]},
        "data_conflict": {"resolve_rules": True, "resolve_random": False,
                          "conflict_rules": [
                              {"domain_resolve": [d for d in shapes if d.startswith("N_")],
                               "domain_keep": [t.name for t in terminals] + list(idle)}]},
        "data_integrity": {"check_integrity": False, "domain_connected": {},
                           "domain_adjacent": {}},
    }
    t0 = time.perf_counter()
    vox = pypeec.run_mesher_data(geometry)
    t_mesh = time.perf_counter() - t0
    if log:
        log(f"PEEC mesh: {len(pieces)} copper pieces ({len(dropped)} without a terminal left "
            f"out, {len(idle)} conductors for eddy currents only), {len(terminals)} "
            f"terminals, in {t_mesh:.1f} s")

    # Reference terminal per net (given, or the first terminal on it), the rest are ports.
    refs = dict(refs or {})
    for t in terminals:
        refs.setdefault(net_of[t], t)
    ports = [t for t in terminals if refs[net_of[t]] != t]

    problem = {
        "material_def": {"copper": {"domain_list": list(shapes), "material_type": "electric",
                                    "orientation_type": "isotropic", "var_type": "lumped"}},
        "source_def": {t.name: {"domain_list": [t.name],
                                "source_type": "voltage" if t in refs.values() else "current",
                                "var_type": "lumped"} for t in terminals}
                      | {name: {"domain_list": [name], "source_type": "voltage",
                                "var_type": "lumped"} for name in idle},
        "sweep_solver": {},
    }
    for f in freqs:
        for k, exc in enumerate(ports):
            sv = {}
            for t in terminals:
                if t in refs.values():
                    sv[t.name] = {"V_re": 0.0, "V_im": 0.0, "Z_re": 1e-9, "Z_im": 0.0}
                else:
                    sv[t.name] = {"I_re": 1.0 if t == exc else 0.0, "I_im": 0.0,
                                  "Y_re": 1e-9, "Y_im": 0.0}
            # A conductor no terminal reaches is tied to the reference at one spot: with a
            # single connection no net current flows through it, so this only fixes its
            # potential (which nothing here depends on) and leaves the eddy currents as they
            # are.
            for name in idle:
                sv[name] = {"V_re": 0.0, "V_im": 0.0, "Z_re": 1e-9, "Z_im": 0.0}
            problem["sweep_solver"][f"f{f:g}_p{k}"] = {
                "init": None,
                "param": {"freq": float(f), "material_val": {"copper": {"rho_re": RHO_CU,
                                                                         "rho_im": 0.0}},
                          "source_val": sv}}

    import yaml
    tol = tolerance or yaml.safe_load(_default_tol())
    if n_jobs:
        tol["parallel_sweep"] = {"n_jobs": n_jobs, "n_threads": None}
        _quiet_workers()
    t0 = time.perf_counter()
    sol = pypeec.run_solver_data(vox, problem, tol)
    t_solve = time.perf_counter() - t0
    if not sol.get("status", False):
        raise RuntimeError(
            "The PyPEEC solve failed (it found its matrix badly conditioned): most often the "
            "voxels break the copper between two terminals apart. Try smaller cells, or check "
            "that the loop is closed on the modelled layers.")

    init = sol["data_init"]
    pts = np.asarray(init["pts_net_c"]) * 1e3
    vox_layer = _assign_layers(pts[:, 2], stack, dz)
    Z, J = {}, {}
    N = len(ports)
    for f in freqs:
        Zf = np.zeros((N, N), complex)
        Jf = np.zeros((N, len(pts), 3), complex)
        for k in range(N):
            s = sol["data_sweep"][f"f{f:g}_p{k}"]
            if not s["solution_ok"]:
                raise RuntimeError(f"The PyPEEC solve at {f:g} Hz (terminal {k}) did not "
                                   "converge")
            for i, t in enumerate(ports):
                Zf[i, k] = complex(s["source_values"][t.name]["V"])
            Jf[k] = np.asarray(s["field_values"]["J_c"]["var"]) * 1e-6   # A/m² -> A/mm²
        Z[f], J[f] = Zf, Jf

    pad_polys = {l: [] for l in layers}
    for p in snap.pads:
        for l, ps in p.shapes.items():
            if l in pad_polys:
                for q in ps:
                    g = poly_to_shapely(q)
                    if g is not None and g.intersects(crop_poly):
                        pad_polys[l].append((p.footprint, g))
    st_ = init["problem_status"]
    return Board(list(freqs), list(terminals), net_of, refs, ports, Z, J, pts, vox_layer,
                 {l: lay[l].name for l in layers}, (dxy, dxy, dz), pad_polys,
                 {"idle": len(idle), "voxels": st_["n_voxel_used"], "faces": st_["n_face_used"],
                  "grid": list(init["n"]), "t_mesh": t_mesh, "t_solve": t_solve,
                  "dropped_pieces": len(dropped),
                  "solves": len(freqs) * N, "stack": stack})


def _default_tol() -> str:
    """PyPEEC's example tolerance file (shipped inside its examples archive)."""
    import io
    import tarfile
    from importlib.resources import files
    with (files("pypeec.data") / "examples.tar.xz").open("rb") as fid:
        with tarfile.open(fileobj=io.BytesIO(fid.read()), mode="r:xz") as tar:
            m = next(m for m in tar.getmembers() if m.name.endswith("config/tolerance.yaml"))
            return tar.extractfile(m).read().decode()


def _assign_layers(z_mm: np.ndarray, stack: list, dz: float) -> np.ndarray:
    """Layer id of each voxel from its z: the stack's bands bottom-up from the lowest z."""
    z0 = z_mm.min() - dz / 2
    out = np.full(len(z_mm), -1)
    lo = z0
    for s in stack:
        hi = lo + s["n_layer"] * dz
        if s["tag_layer"].startswith("L"):
            out[(z_mm > lo - 1e-9) & (z_mm < hi + 1e-9)] = int(s["tag_layer"][1:])
        lo = hi
    return out


# ----------------------------------------------------------------------------- circuit

# Every node is tied to the first probe's minus node through this conductance (S), so a
# net no part joins to the rest does not leave the circuit singular: a probe on it reads
# an impedance of the order of its inverse, which says it is open.
G_MIN = 1e-9


@dataclass
class Result:
    """The circuit at one frequency ``f``: ``z`` the probes' impedance matrix (P, P), and
    per probe driven with 1 A (the last axis) the current into each board port (N, P) and
    each part (E, P)."""
    f: float
    z: np.ndarray
    i_ports: np.ndarray
    i_parts: np.ndarray
    part_names: List[str]


def board_z(b: Board, f: float) -> np.ndarray:
    """The board's N-port Z at ``f``: solved there, or R and L interpolated in log f between
    the frequencies solved (flat outside them)."""
    if f in b.Z:
        return b.Z[f]
    fs = np.array(sorted(b.Z))
    if len(fs) == 1:
        z0 = b.Z[fs[0]]
        return z0.real + 1j * z0.imag * f / fs[0]
    lf = np.log10(fs)
    x = min(max(math.log10(f), lf[0]), lf[-1])
    k = int(np.clip(np.searchsorted(lf, x) - 1, 0, len(fs) - 2))
    t = (x - lf[k]) / (lf[k + 1] - lf[k])
    za, zb = b.Z[fs[k]], b.Z[fs[k + 1]]
    r = (1 - t) * za.real + t * zb.real
    lh = (1 - t) * za.imag / (2 * math.pi * fs[k]) + t * zb.imag / (2 * math.pi * fs[k + 1])
    return r + 2j * math.pi * f * lh


def circuit(b: Board, parts: Sequence[Lumped], probes: Sequence[Port],
            freqs: Optional[Sequence[float]] = None) -> List[Result]:
    """The probes' impedance matrix with the board's copper closed through ``parts``, at
    ``freqs`` (the board's own when None). A probe not driven is open."""
    freqs = list(b.freqs if freqs is None else freqs)
    nodes = list(dict.fromkeys([*b.terminals, *(t for p in parts for t in (p.a, p.b)),
                                *(t for p in probes for t in (p.plus, p.minus))]))
    idx = {t: i for i, t in enumerate(nodes)}
    gnd = idx[probes[0].minus]
    keep = [i for i in range(len(nodes)) if i != gnd]
    col = {n: k for k, n in enumerate(keep)}
    N, E, K, P = len(b.ports), len(parts), len(keep), len(probes)
    n = K + N + E

    def stamp(A, row_or_col, a, c, v, rows=True):
        for node, s in ((a, 1), (c, -1)):
            if node in col:
                if rows:
                    A[col[node], row_or_col] += s * v
                else:
                    A[row_or_col, col[node]] += s * v

    # The frequency-independent part of the matrix: KCL and the branch voltages.
    A0 = np.zeros((n, n), complex)
    for k, t in enumerate(b.ports):
        a, r = idx[t], idx[b.refs[b.net_of[t]]]
        stamp(A0, K + k, a, r, 1.0)                     # KCL: the port current
        stamp(A0, K + k, a, r, 1.0, rows=False)         # φ_k − φ_ref − Σ Z i = 0
    for e, p in enumerate(parts):
        a, c = idx[p.a], idx[p.b]
        stamp(A0, K + N + e, a, c, 1.0)
        stamp(A0, K + N + e, a, c, 1.0, rows=False)     # φ_a − φ_b − Z_e i_e = 0
    for i in keep:
        A0[col[i], col[i]] += G_MIN
    rhs = np.zeros((n, P), complex)
    for j, pr in enumerate(probes):
        for node, s in ((idx[pr.plus], 1.0), (idx[pr.minus], -1.0)):
            if node in col:
                rhs[col[node], j] += s
    out = []
    for f in freqs:
        A = A0.copy()
        A[K:K + N, K:K + N] -= board_z(b, f)
        for e, p in enumerate(parts):
            A[K + N + e, K + N + e] -= p.z(f)
        x = np.linalg.solve(A, rhs)
        phi = np.vstack([x[:K], np.zeros((1, P), complex)])     # the ground node last
        at = {t: (col[i] if i in col else K) for t, i in idx.items()}
        z = np.array([phi[at[pr.plus]] - phi[at[pr.minus]] for pr in probes])
        out.append(Result(f, z, x[K:K + N], x[K + N:], [p.name for p in parts]))
    return out


def current_density(b: Board, r: Result, probe: int = 0) -> np.ndarray:
    """The complex current density per voxel (n_vox, 3), A/mm², with ``probe`` driven by
    1 A, at one of the board's own frequencies."""
    return np.tensordot(r.i_ports[:, probe], b.J[r.f], axes=(0, 0))
