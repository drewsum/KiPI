"""The Loop impedance solve: the copper of the loop's nets around its parts and probes as a
PEEC N-port (:mod:`kipi.loop.peec`), closed through the loop parts and the capacitors with
a model, seen from each probe.

A switcher's commutation loop, for one, spans three nets (VIN, SW, GND) with the current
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
from typing import Dict, List, Optional, Tuple

import numpy as np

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
# The bar model's coarsest cells, away from the loop's copper.
H_MAX_MM = 2.0
MIN_CELL_MM = 0.05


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


def _layers(snap, s, pad_layers: set) -> List[int]:
    """The copper layers modelled: the ones named in the setup, else the outer layers the
    loop's pads are on and the next layer inward from each (where the return current of a
    loop on the surface runs)."""
    cu = sorted(snap.stackup.copper, key=lambda c: c.index)
    by_name = {c.name: c.id for c in cu}
    if s.layers:
        missing = [n for n in s.layers if n not in by_name]
        if missing:
            raise LoopError(f"The board has no copper layer {', '.join(missing)}")
        return [by_name[n] for n in s.layers]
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


def solve_loop(snap, setup, progress: Optional[ProgressReporter] = None) -> LoopResult:
    """Solve the setup's loop: every probe's impedance and the current density."""
    progress = progress or NULL
    errors = validate_loop(setup)
    if errors:
        raise LoopError("; ".join(errors))
    s = setup.loop
    t_start = time.perf_counter()
    notes: List[str] = []
    progress.stage("Loop impedance: setting up")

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

    # The capacitors with a model on two of the loop's nets, near its pads.
    pts = np.array([p.position for p in loop_pads], float)
    if s.caps:
        for m in setup.caps:
            for ref in m.refs:
                if ref in part_refs:
                    continue
                pads = [p for p in snap.pads if p.footprint == ref]
                cap_nets = list(dict.fromkeys(p.net for p in pads))
                if len(cap_nets) != 2 or not set(cap_nets) <= set(nets):
                    continue
                d = min(float(np.min(np.hypot(*(pts - np.array(p.position, float)).T)))
                        for p in pads)
                if d > s.cap_radius_mm:
                    continue
                if s.cap_capacitance and not (m.capacitance_f > 0 or m.uses_spice):
                    notes.append(f"{ref}: its model {m.name} has no capacitance; left out")
                    continue
                a, pa = term(PinRef(ref, cap_nets[0]), f"Capacitor {ref}")
                b, pb = term(PinRef(ref, cap_nets[1]), f"Capacitor {ref}")
                groups += [pa, pb]
                loop_pads += pa + pb
                if s.cap_capacitance:
                    parts.append(pp.Lumped(ref, a, b,
                                           zf=lambda f, m=m: m.impedance(2 * math.pi * f)))
                else:
                    parts.append(pp.Lumped(ref, a, b, m.esr_ohm, m.esl_h))
        n_caps = len(parts) - len([k for k in s.parts if k.state != "open"])
        if n_caps:
            notes.append(f"{n_caps} capacitor(s) with a model in the loop, "
                         + ("whole (capacitance included), at their values as entered (no DC "
                            "bias, temperature or aging derating)" if s.cap_capacitance
                            else "as their ESR and ESL"))
        else:
            notes.append(f"No capacitor with a model on two of the loop's nets within "
                         f"{s.cap_radius_mm:g} mm of its pads")

    terminals = list(dict.fromkeys([*(t for p in probes for t in (p.plus, p.minus)),
                                    *(t for p in parts for t in (p.a, p.b))]))
    pad_layers = {l for p in loop_pads for l in p.shapes}
    layers = _layers(snap, s, pad_layers)
    lay = {c.id: c for c in snap.stackup.copper}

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
    cell = s.cell_mm
    bars = s.engine != "pypeec"
    if bars:
        # Return currents crowd within about one dielectric thickness of the trace above:
        # the finest cells no bigger than the thinnest gap between modelled layers.
        zs = sorted((lay[l].z_bottom_mm, lay[l].z_top_mm) for l in layers)
        gaps = [b0 - t0 for (_b, t0), (b0, _t) in zip(zs, zs[1:])]
        if gaps and min(gaps) < cell:
            new = max(min(gaps), MIN_CELL_MM)
            notes.append(f"The modelled layers are {min(gaps):.3g} mm apart: finest cells of "
                         f"{new:.3g} mm instead of {cell:g} mm, to resolve the return current "
                         "under the loop")
            cell = new
    width = pp.min_trace_width(snap, nets, layers, crop)
    if bars and width is not None and width / CELLS_PER_TRACE < cell:
        notes.append(f"The loop's narrowest trace is {width:.3g} mm wide: cells down to "
                     f"{max(width / CELLS_PER_TRACE, MIN_CELL_MM):.3g} mm along its narrow "
                     f"tracks, {cell:g} mm elsewhere")
    elif width is not None and width / CELLS_PER_TRACE < cell:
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
        h_max = min(H_MAX_MM, max(0.5, 16 * cell))
        b = bs.extract(snap, nets, others, layers, crop, terminals, solved, cell, h_max,
                       slices=max(1, int(s.slices)), log=progress.info, progress=progress)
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
                        engine=b.stats.get("engine", "pypeec"),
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
