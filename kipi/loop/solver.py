"""The Loop impedance solve: the copper of the loop's nets around its parts and probes as a
PEEC N-port (:mod:`kipi.loop.peec`), closed through the loop parts and the capacitors with
a model, seen from each probe.

Any loop is set up this way. A converter's hot loop, for one, spans three nets (VIN, SW, GND) with the current
crossing between them through the switches: the high side as a loop part that is on
(Rds(on) + package L), the input capacitors from their models, and a probe across the low
side. The copper sets the rest, with the couplings between every pair of pads, so
capacitors sharing a path are not taken as independent parallel branches.
"""

from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
import shapely

from kipi.core.geometry.copper import poly_to_shapely
from kipi.core.progress import NULL, ProgressReporter
from kipi.dc.pi.model import PinRef
from kipi.loop import INSTALL_HINT, available
from kipi.loop import fields as lf
from kipi.loop import peec as pp
from kipi.loop.result import LoopResult

# The cells stay below the smallest gap between the loop's nets (by this factor), down to
# MIN_CELL_MM: a gap with no voxel centre in it would short the nets either side.
CELL_PER_GAP = 0.9
# Cells across the loop's narrowest trace: fewer break a diagonal one up, and one cell
# rounds its width (and so its resistance) to the grid.
CELLS_PER_TRACE = 2
# The adaptive bars' finest cells, along the loop's copper edges: the largest cell over
# this (three quadtree levels).
FINE_PER_MAX = 8
MIN_CELL_MM = 0.05


def _pad_copper(pad):
    """A pad's copper on all its layers, as one shapely geometry (mm)."""
    return shapely.union_all([poly_to_shapely(q) for ps in pad.shapes.values() for q in ps])


class LoopError(ValueError):
    """The loop cannot be solved as set up."""


def validate_loop(setup) -> List[str]:
    """What stops a solve, as lines for the panel (empty: it can run)."""
    s = setup.loop
    errors = []
    if s.engine == "pypeec" and not available():
        errors.append(f"PyPEEC is not installed: its voxel model needs it ({INSTALL_HINT}, "
                      "or tick it in KiPI's setup), or take the bar model")
    if not s.probes:
        errors.append("Add a probe: the pads the loop's impedance is looked into from")
    for p in s.probes:
        if p.plus is None or p.minus is None or not p.plus.ref or not p.minus.ref:
            errors.append(f"Probe {p.name}: pick its + and − pins")
        elif (p.plus.ref, p.plus.net, p.plus.pins) == (p.minus.ref, p.minus.net, p.minus.pins):
            errors.append(f"Probe {p.name}: its + and − pins are the same")
    for k in s.parts:
        if k.state != "open" and (not k.link.side_a.ref or not k.link.side_b.ref):
            errors.append(f"Loop part {k.name}: pick both sides' pins")
    names = [p.name for p in s.probes]
    if len(set(names)) != len(names):
        errors.append("Two probes have the same name")
    if s.f_stop_hz <= s.f_start_hz:
        errors.append("The sweep's stop frequency must be above its start")
    return errors


def _natural(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def _terminal(snap, ref, what: str) -> Tuple[pp.Terminal, list]:
    pads = [p for p in snap.pads if p.footprint == ref.ref and p.net == ref.net
            and (not ref.pins or p.number in ref.pins)]
    if not pads:
        raise LoopError(f"{what}: {ref.label()} has no pads on {ref.net}")
    pins = tuple(sorted({p.number for p in pads}, key=_natural))
    return pp.Terminal(ref.ref, pins, ref.net), pads


def solve_freqs(f0: float, f1: float, per_decade: int) -> List[float]:
    """Log-spaced from ``f0`` to ``f1``, both included, ``per_decade`` a decade (at least
    the two ends)."""
    n = max(1, int(round(math.log10(f1 / f0) * max(per_decade, 1))))
    return [float(f) for f in np.logspace(math.log10(f0), math.log10(f1), n + 1)]


def _named_layers(snap, s) -> Optional[List[int]]:
    """The copper layers named in the setup, or None if it names none."""
    if not s.layers:
        return None
    by_name = {c.name: c.id for c in snap.stackup.copper}
    missing = [n for n in s.layers if n not in by_name]
    if missing:
        raise LoopError(f"The board has no copper layer {', '.join(missing)}")
    return [by_name[n] for n in s.layers]


def _layers(snap, s, pad_layers: set) -> List[int]:
    """The copper layers modelled: the ones named in the setup, else the outer layers the
    loop's pads are on and the next layer inward from each (where the return current of a
    loop on the surface runs)."""
    cu = sorted(snap.stackup.copper, key=lambda c: c.index)
    named = _named_layers(snap, s)
    if named is not None:
        return named
    order = [c.id for c in cu]
    outer = [l for l in (order[0], order[-1]) if l in pad_layers] or [order[0]]
    out = set()
    for l in outer:
        i = order.index(l)
        out.add(l)
        if len(order) > 1:
            out.add(order[i + 1] if i == 0 else order[i - 1])
    return [l for l in order if l in out]


def _jobs() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


@dataclass
class LoopPlan:
    """What a solve models, worked out before it: the probes, the parts closing the loop
    (capacitors included), their terminals and pads, the nets, layers and the box of
    copper modelled (mm), with notes on what was decided."""
    probes: list
    parts: list
    terminals: list
    loop_pads: list
    groups: list
    nets: List[str]
    layers: List[int]
    crop: Tuple[float, float, float, float]
    notes: List[str]
    # The edges moved by hand cut the copper joining the loop's pads apart.
    cut: bool = False


@dataclass
class LoopCap:
    """A capacitor with a model on two of the loop's nets, and whether the loop takes it
    in: ``why`` is empty if it does, else "far", "layer" or "no capacitance"."""
    ref: str
    model: object
    nets: List[str]
    pads: list
    distance_mm: float
    why: str = ""

    @property
    def in_loop(self) -> bool:
        return not self.why


def _loop_caps(snap, setup, near, nets, part_refs, named) -> List[LoopCap]:
    """The capacitors with a model on two of ``nets`` (a loop part's excepted), each with
    its edge-to-edge distance from ``near`` (the loop's pads) and whether it is in."""
    s = setup.loop
    out: List[LoopCap] = []
    for m in setup.caps:
        for ref in m.refs:
            if ref in part_refs:
                continue
            pads = [p for p in snap.pads if p.footprint == ref]
            cap_nets = list(dict.fromkeys(p.net for p in pads))
            if len(cap_nets) != 2 or not set(cap_nets) <= set(nets):
                continue
            d = min(float(shapely.distance(near, _pad_copper(p))) for p in pads)
            why = ""
            if d > s.cap_radius_mm + 1e-6:
                why = "far"
            elif named is not None and not any(l in named for p in pads for l in p.shapes):
                why = "layer"
            elif s.cap_capacitance and not (m.capacitance_f > 0 or m.uses_spice):
                why = "no capacitance"
            out.append(LoopCap(ref, m, cap_nets, pads, d, why))
    return out


def caps_in_loop(snap, setup) -> List[LoopCap]:
    """The capacitors with a model on two of the loop's nets as the solve would take them,
    for the setup panel to show before solving. A probe or part whose pins are not found
    is skipped here (the solve says why); none when the setup takes no capacitors."""
    s = setup.loop
    if not s.caps:
        return []
    loop_pads, nets = [], []
    ends = [(pr.plus, pr.minus) for pr in s.probes]
    ends += [(k.link.side_a, k.link.side_b) for k in s.parts if k.state != "open"]
    for a, b in ends:
        for ref in (a, b):
            if ref is None:
                continue
            try:
                _, pads = _terminal(snap, ref, "")
            except LoopError:
                continue
            loop_pads += pads
            if ref.net not in nets:
                nets.append(ref.net)
    part_refs = {r.ref for k in s.parts if k.state != "open"
                 for r in (k.link.side_a, k.link.side_b) if r is not None}
    if not loop_pads:
        return []
    try:
        named = _named_layers(snap, s)
    except LoopError:
        named = None
    near = shapely.union_all([_pad_copper(p) for p in loop_pads])
    return _loop_caps(snap, setup, near, nets, part_refs, named)


def _check_closed(setup_probes, probes, parts, left_out: List[str]) -> None:
    """Raise LoopError for a probe whose loop is open: no chain of loop parts and
    capacitors joins its + net to its − net. The copper of a net joins its pads (a split
    net is caught later); only parts cross between nets, so without such a chain the
    probe sees an open circuit, and its R and L would mean nothing. ``left_out``: the notes
    on capacitors the loop could not take in, which may be why."""
    root: Dict[str, str] = {}

    def find(n: str) -> str:
        root.setdefault(n, n)
        while root[n] != n:
            root[n] = root[root[n]]
            n = root[n]
        return n

    for p in parts:
        root[find(p.a.net)] = find(p.b.net)
    for pr, port in zip(setup_probes, probes):
        a, b = port.plus.net, port.minus.net
        if find(a) == find(b):
            continue
        joined = sorted({n for n in root if find(n) == find(a)} - {a})
        via = (f"; {a} reaches only {', '.join(joined)}" if joined
               else f"; no loop part or capacitor is on {a}")
        raise LoopError(f"Probe {pr.name}: the loop is open, nothing joins {a} to {b}{via}. "
                        f"Add the part that carries the current between them (Loop parts), "
                        "or a capacitor with a model (Capacitors tab), or raise \"within\" "
                        "to take in one further away"
                        + "".join(f". {n[0].upper()}{n[1:]}" for n in left_out))


def plan_loop(snap, setup) -> LoopPlan:
    """The parts, layers and copper box of the setup's loop (the solve's first step, also
    the 3D view's preview of the area solved). Raises LoopError when it cannot be set up."""
    errors = validate_loop(setup)
    if errors:
        raise LoopError("; ".join(errors))
    s = setup.loop
    notes: List[str] = []
    # The probes and the parts that close the loop, as terminals.
    owner: Dict[str, pp.Terminal] = {}                       # pad id -> terminal

    def term(ref, what):
        t, pads = _terminal(snap, ref, what)
        for p in pads:
            other = owner.setdefault(p.id, t)
            if other != t:
                raise LoopError(f"{what}: {t.label()} and {other.label()} share pad "
                                f"{p.label}; give both the same pins, or pins apart")
        return t, pads

    probes, loop_pads, groups = [], [], []
    for pr in s.probes:
        a, pa = term(pr.plus, f"Probe {pr.name}")
        b, pb = term(pr.minus, f"Probe {pr.name}")
        groups += [pa, pb]
        probes.append(pp.Port(a, b))
        loop_pads += pa + pb
    parts: List[pp.Lumped] = []
    part_refs = set()
    for k in s.parts:
        if k.state == "open":
            continue
        a, pa = term(k.link.side_a, f"Loop part {k.name}")
        b, pb = term(k.link.side_b, f"Loop part {k.name}")
        groups += [pa, pb]
        loop_pads += pa + pb
        part_refs |= {k.link.side_a.ref, k.link.side_b.ref}
        if k.state == "on" and k.link.is_multi:
            notes.append(f"{k.name}: a multi-pin SPICE model is taken as its R and L between "
                         "side A and side B")
            r, l_h = k.link.resistance, k.link.esl_h or 0.0
            parts.append(pp.Lumped(k.name, a, b, r, l_h))
        else:
            parts.append(pp.Lumped(k.name, a, b, zf=lambda f, k=k: k.impedance(2 * math.pi * f)))
    nets = list(dict.fromkeys(t.net for p in probes for t in (p.plus, p.minus)))
    nets += [n for p in parts for n in (p.a.net, p.b.net) if n not in nets]

    # The layers named in the setup (None: chosen from the pads below). A pad on none of
    # them has no copper in the solve, so it cannot carry current into the loop.
    named = _named_layers(snap, s)
    names = {c.id: c.name for c in snap.stackup.copper}

    def off_layers(pads) -> bool:
        return named is not None and not any(l in named for p in pads for l in p.shapes)

    def where(pads) -> str:
        return ", ".join(names.get(l, str(l)) for l in
                         dict.fromkeys(l for p in pads for l in p.shapes))

    for g, what in zip(groups, [f"Probe {pr.name}" for pr in s.probes for _ in (0, 1)]
                       + [f"Loop part {k.name}" for k in s.parts if k.state != "open"
                          for _ in (0, 1)]):
        if off_layers(g):
            raise LoopError(f"{what}: its pads are on {where(g)}, which the loop does not "
                            "model: tick it under Layers (PEEC tab), or tick none to model "
                            "the layers the pads are on")

    # The capacitors with a model on two of the loop's nets, near its pads (edge to edge).
    if s.caps:
        near = shapely.union_all([_pad_copper(p) for p in loop_pads])
        for c in _loop_caps(snap, setup, near, nets, part_refs, named):
            if c.why == "layer":
                notes.append(f"{c.ref} is on {where(c.pads)}, which the loop does not "
                             "model: left out (tick it under Layers, PEEC tab, to take it in)")
            elif c.why == "no capacitance":
                notes.append(f"{c.ref}: its model {c.model.name} has no capacitance; left out")
            if not c.in_loop:
                continue
            m = c.model
            a, pa = term(PinRef(c.ref, c.nets[0]), f"Capacitor {c.ref}")
            b, pb = term(PinRef(c.ref, c.nets[1]), f"Capacitor {c.ref}")
            groups += [pa, pb]
            loop_pads += pa + pb
            if s.cap_capacitance:
                parts.append(pp.Lumped(c.ref, a, b,
                                       zf=lambda f, m=m: m.impedance(2 * math.pi * f)))
            else:
                parts.append(pp.Lumped(c.ref, a, b, m.esr_ohm, m.esl_h))
        n_caps = len(parts) - len([k for k in s.parts if k.state != "open"])
        if n_caps:
            notes.append(f"{n_caps} capacitor(s) with a model in the loop, "
                         + ("whole (capacitance included), at their values as entered (no DC "
                            "bias, temperature or aging derating)" if s.cap_capacitance
                            else "as their ESR and ESL"))
        else:
            notes.append(f"No capacitor with a model on two of the loop's nets within "
                         f"{s.cap_radius_mm:g} mm of its pads")
    if not parts and all(p.plus.net != p.minus.net for p in probes):
        far = ("" if not s.caps else
               f": no capacitor with a model on its two nets within {s.cap_radius_mm:g} mm "
               "of its pads. Raise \"within\" (Capacitors tab) to take in capacitors further "
               "away, give them a model (Capacitors tab), or add a loop part")
        raise LoopError("Nothing closes the loop" + (far or ": add a loop part, or tick "
                        "\"Capacitors with a model, within\" (Capacitors tab)"))
    _check_closed(s.probes, probes, parts, [n for n in notes if "left out" in n])

    terminals = list(dict.fromkeys([*(t for p in probes for t in (p.plus, p.minus)),
                                    *(t for p in parts for t in (p.a, p.b))]))
    pad_layers = {l for p in loop_pads for l in p.shapes}
    layers = _layers(snap, s, pad_layers)

    # The copper modelled: round the loop's pads.
    bounds = np.array([poly_to_shapely(q).bounds for p in loop_pads
                       for ps in p.shapes.values() for q in ps])
    m_ = s.margin_mm
    crop = (bounds[:, 0].min() - m_, bounds[:, 1].min() - m_,
            bounds[:, 2].max() + m_, bounds[:, 3].max() + m_)
    grown = pp.loop_crop(snap, nets, layers, crop, groups)
    if grown != crop:
        notes.append(f"The copper joining the loop's pads runs beyond {m_:g} mm from them: "
                     f"the modelled area grows to {grown[2] - grown[0]:.1f} x "
                     f"{grown[3] - grown[1]:.1f} mm to take it in")
        crop = grown
    left, right, top, bottom = (list(s.extend_mm or []) + [0.0] * 4)[:4]
    cut = False
    if any((left, right, top, bottom)):
        moved = (crop[0] - left, crop[1] - top, crop[2] + right, crop[3] + bottom)
        if moved[2] - moved[0] <= 0 or moved[3] - moved[1] <= 0:
            raise LoopError("The area's edges, moved by hand, cross: move them inward less "
                            "(Move the edges, PEEC tab)")
        crop = moved
        notes.append(f"The area's edges moved by hand (left {left:+g}, right {right:+g}, "
                     f"top {top:+g}, bottom {bottom:+g} mm): {crop[2] - crop[0]:.1f} x "
                     f"{crop[3] - crop[1]:.1f} mm")
        if min(left, right, top, bottom) < 0 and pp._split(snap, nets, layers, crop, groups):
            cut = True
            notes.append("The area as moved cuts the copper joining the loop's pads apart, "
                         "so the loop is open: move the edges inward less")
    return LoopPlan(probes, parts, terminals, loop_pads, groups, nets, layers, crop, notes,
                    cut)


@dataclass
class CopperModel:
    """How the copper of a planned loop is modelled: the engine, its finest and largest
    cells (mm), the other nets in the area and the voxels' height."""
    bars: bool
    adaptive: bool
    cell: float
    h_max: float
    others: List[str]
    dz: float
    slices: int


def copper_model(snap, setup, plan: "LoopPlan") -> CopperModel:
    """The copper model of ``plan`` (from :func:`plan_loop`), adding notes on its cells to
    ``plan.notes``."""
    s = setup.loop
    nets, layers, crop, notes = plan.nets, plan.layers, plan.crop, plan.notes
    lay = {c.id: c for c in snap.stackup.copper}
    bars = s.engine != "pypeec"
    adaptive = s.engine == "bars"
    h_max = max(s.max_cell_mm, MIN_CELL_MM)
    cell = h_max / FINE_PER_MAX if adaptive else s.cell_mm
    # Return currents crowd within about one dielectric thickness of the trace above: the
    # adaptive bars' finest cells no bigger than the thinnest gap between modelled layers.
    zs = sorted((lay[l].z_bottom_mm, lay[l].z_top_mm) for l in layers)
    gaps = [b0 - t0 for (_b, t0), (b0, _t) in zip(zs, zs[1:])]
    if adaptive:
        if gaps and min(gaps) < cell:
            new = max(min(gaps), MIN_CELL_MM)
            notes.append(f"The modelled layers are {min(gaps):.3g} mm apart: finest cells of "
                         f"{new:.3g} mm instead of {cell:g} mm, to resolve the return current "
                         "under the loop")
            cell = new
    elif bars:
        if gaps and min(gaps) < cell:
            notes.append(f"The modelled layers are {min(gaps):.3g} mm apart, closer than the "
                         f"{cell:g} mm cells: the return current under the loop is not "
                         "resolved (the adaptive bars refine there)")
    if adaptive and s.accuracy in ("balanced", "fast"):
        notes.append(f"Accuracy {s.accuracy}: the cells grow "
                     + ("twice" if s.accuracy == "balanced" else "four times")
                     + " as fast away from the loop's copper, a faster and coarser model "
                     + ("(1 to 3 % off on plane pairs)" if s.accuracy == "balanced"
                        else "(up to 6 % off on plane pairs)"))
    width = pp.min_trace_width(snap, nets, layers, crop)
    if adaptive and width is not None and width / CELLS_PER_TRACE < cell:
        notes.append(f"The loop's narrowest trace is {width:.3g} mm wide: cells down to "
                     f"{max(width / CELLS_PER_TRACE, MIN_CELL_MM):.3g} mm along its narrow "
                     f"tracks, {cell:g} mm elsewhere")
    elif bars and width is not None and width < cell:
        notes.append(f"The loop's narrowest trace is {width:.3g} mm wide, narrower than the "
                     f"{cell:g} mm cells: its bars are narrowed to its width, but the current "
                     "across it is not resolved")
    elif not bars and width is not None and width / CELLS_PER_TRACE < cell:
        new = max(width / CELLS_PER_TRACE, MIN_CELL_MM)
        notes.append(f"The loop's narrowest trace is {width:.3g} mm wide: cells of "
                     f"{new:.3g} mm instead of {cell:g} mm, so the voxels do not break it up "
                     "(a diagonal trace one cell wide is joined only at the cells' corners) "
                     "and keep its width")
        cell = new
    others = pp.nets_in(snap, layers, crop, nets) if s.others else []
    if others:
        shown = ", ".join(others[:6]) + (f" and {len(others) - 6} more" if len(others) > 6
                                         else "")
        notes.append(f"Other nets' copper in the modelled area is in too, for the eddy "
                     f"currents the loop induces in it: {shown}")
    gap = None if bars else pp.min_clearance(snap, nets, layers, crop, others)
    if gap is not None and gap * CELL_PER_GAP < cell:
        new = max(gap * CELL_PER_GAP, MIN_CELL_MM)
        notes.append(f"The loop's nets come within {gap:.3g} mm of each other"
                     + (" or of other copper" if others else "")
                     + f": cells of {new:.3g} mm instead of {cell:g} mm, so the voxels do "
                       "not short them")
        cell = new
    t_cu = min(lay[l].thickness_mm for l in layers)
    dz = t_cu / 2 if cell <= 0.15 else t_cu
    return CopperModel(bars, adaptive, cell, h_max, others, dz, max(1, int(s.slices)))


def build_mesh(snap, setup, plan: Optional["LoopPlan"] = None):
    """The bar mesh a solve of ``setup``'s loop would build (for the size estimate and
    the benchmarks), with its plan and copper model: (mesh, plan, model)."""
    from kipi.loop.bars import mesh as bm
    plan = plan or plan_loop(snap, setup)
    model = copper_model(snap, setup, plan)
    if not model.bars:
        raise LoopError("Only the bar engines build a bar mesh")
    mesh = bm.build(snap, plan.nets, model.others, plan.layers, plan.crop, plan.terminals,
                    model.cell, model.h_max if model.adaptive else model.cell,
                    slices=model.slices, refine=model.adaptive, grade=_grade(setup))
    return mesh, plan, model


def _grade(setup) -> float:
    """The adaptive bars' grading for the setup's Accuracy choice."""
    from kipi.loop.bars import mesh as bm
    return bm.GRADES.get(setup.loop.accuracy, bm.GRADE)


@dataclass
class SizeEstimate:
    """The size of a bar model before it is solved: its bars and mesh currents, the
    memory it needs and the memory free (bytes), and a rough time (s)."""
    bars: int
    mesh_currents: int
    need: float
    free: Optional[float]
    on_disk: bool
    seconds: float

    @property
    def fits(self) -> bool:
        return self.free is None or self.need <= 0.9 * self.free

    def text(self) -> str:
        gb = 2.0 ** 30
        mem = f"{self.need / gb:.1f} GB" + (f" of {self.free / gb:.1f} GB free"
                                            if self.free is not None else "")
        t = self.seconds
        when = (f"about {t:.0f} s" if t < 90 else f"about {t / 60:.0f} min" if t < 5400
                else f"about {t / 3600:.1f} h")
        return (f"{self.bars:,} bars, {self.mesh_currents:,} mesh currents: {mem}, "
                f"{when}" + ("" if self.fits else " - too big to solve"))


def estimate_size(snap, setup) -> Optional[SizeEstimate]:
    """The size of the bar model a solve of ``setup``'s loop would build, without
    solving it; None for the voxel engine. Raises LoopError as the solve would."""
    if setup.loop.engine == "pypeec":
        return None
    from kipi.core.memory import free_memory
    from kipi.loop.bars import solve as bs
    mesh, _plan, _model = build_mesh(snap, setup)
    pm, _first, count = bs._positions(mesh)
    m = bs.mesh_count(pm)
    need, on_disk = bs.memory_need(pm, count, m, len(_plan.terminals))   # ports, at most
    n_freqs = len(solve_freqs(setup.loop.f_start_hz, setup.loop.f_stop_hz,
                              setup.loop.solves_per_decade))
    t = bs.solve_seconds(pm, m, n_freqs) * (3.0 if (count > 1).any() else 1.0)
    return SizeEstimate(int(len(mesh.r)), m, need, free_memory(), on_disk, t)


def solve_loop(snap, setup, progress: Optional[ProgressReporter] = None) -> LoopResult:
    """Solve the setup's loop: every probe's impedance and the current density."""
    progress = progress or NULL
    s = setup.loop
    t_start = time.perf_counter()
    progress.stage("Loop impedance: setting up")
    plan = plan_loop(snap, setup)
    if plan.cut:
        raise LoopError(plan.notes[-1])
    probes, parts, terminals, nets, layers, crop, notes = (
        plan.probes, plan.parts, plan.terminals, plan.nets, plan.layers, plan.crop,
        plan.notes)
    lay = {c.id: c for c in snap.stackup.copper}
    model = copper_model(snap, setup, plan)
    bars, adaptive, cell, h_max, others, dz = (model.bars, model.adaptive, model.cell,
                                               model.h_max, model.others, model.dz)
    solved = solve_freqs(s.f_start_hz, s.f_stop_hz, s.solves_per_decade)
    sweep = solve_freqs(s.f_start_hz, s.f_stop_hz, s.points_per_decade)
    for n in notes:
        progress.info(f"  {n}")
    progress.info(f"Loop impedance: nets {', '.join(nets)} on "
                  f"{', '.join(lay[l].name for l in layers)}, {len(terminals)} terminals, "
                  f"{len(parts)} parts, {len(probes)} probe(s); {cell:.3g} mm cells over "
                  f"{crop[2] - crop[0]:.1f} x {crop[3] - crop[1]:.1f} mm, copper solved at "
                  f"{len(solved)} frequencies")
    progress.check_cancel()
    progress.stage("Loop impedance: PEEC solve of the copper")
    progress.expect(10.0 + 2.0 * len(solved) * len(terminals))
    if bars:
        from kipi.loop.bars import solve as bs
        b = bs.extract(snap, nets, others, layers, crop, terminals, solved, cell,
                       h_max if adaptive else cell, slices=max(1, int(s.slices)),
                       refine=adaptive, log=progress.info, progress=progress,
                       grade=_grade(setup))
    else:
        b = pp.extract(snap, nets + others, layers, crop, terminals, solved, dxy=cell,
                       dz=dz, n_jobs=_jobs(), log=progress.info, floating=s.others)
    progress.check_cancel()
    if b.stats.get("dropped_pieces"):
        notes.append(f"{b.stats['dropped_pieces']} piece(s) of copper that no terminal reaches "
                     "were left out (they would carry eddy currents only)")
    progress.stage("Loop impedance: closing the loop through its parts")
    at_solved = pp.circuit(b, parts, probes, solved)
    at_sweep = pp.circuit(b, parts, probes, sweep)
    names = [p.name for p in s.probes]
    z = np.stack([r.z for r in at_sweep])                     # (F, P, P)
    top = at_solved[-1]
    currents = {n: {pn: complex(top.i_parts[e, j]) for e, pn in enumerate(top.part_names)}
                for j, n in enumerate(names)}
    for j, n in enumerate(names):
        if abs(z[-1, j, j]) > 0.1 / pp.G_MIN:
            notes.append(f"Probe {n} sees an open loop: no part or copper joins its + and − "
                         "pads")
    maps = lf.maps(b, at_solved, names,
                   {c.id: (c.z_bottom_mm, c.z_top_mm) for c in snap.stackup.copper})
    result = LoopResult(names, np.array(sweep), z, solved, currents, maps, notes,
                        [lay[l].name for l in layers], nets, cell, int(b.stats["voxels"]),
                        time.perf_counter() - t_start,
                        engine=s.engine if bars else "pypeec",
                        bars=int(b.stats.get("bars", 0)))
    for line in result.summary_lines():
        progress.info(line)
    return result


def probe_across(result: Optional[LoopResult], setup, plus_net: str,
                 minus_net: str) -> Optional[int]:
    """The index of a probe of ``result`` between ``plus_net`` and ``minus_net`` (either
    way round), as the setup it was solved with has them; None if there is none."""
    if result is None or setup is None:
        return None
    want = {plus_net, minus_net}
    for p in setup.loop.probes:
        if p.name in result.probes and p.plus and p.minus and {p.plus.net, p.minus.net} == want:
            return result.index(p.name)
    return None
