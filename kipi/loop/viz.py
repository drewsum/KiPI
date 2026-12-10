"""Loop impedance mode in the 3D view: the loop's current density on the copper (as a
field slice, the same overlay Coupled Noise draws its fields with) and the PI Models
markers of its parts, probes and capacitors."""

from __future__ import annotations

from typing import Iterable, List, Optional, Sequence

import numpy as np

from kipi.dc.viz.markers import PartMarker, link_part, markers_from
from kipi.loop.result import LoopResult, fmt_hz
from kipi.noise.viz import FIELD_DECADES, FieldOverlay, LoopOverlay, LoopPath

REGION_COLOR = "#4fc3f7"


def loop_markers(snap, setup, nets: Iterable[str]) -> List[PartMarker]:
    """Loop mode's markers: its parts (not open), probes and the modelled capacitors, on
    the pads of ``nets`` only."""
    if snap is None or setup is None:
        return []
    parts = [link_part(k.link) for k in setup.loop.parts if k.state != "open"]
    parts += [("probe", p.name, f"Probe {p.name}", [p.plus], [p.minus])
              for p in setup.loop.probes if p.plus and p.minus]
    return markers_from(snap, setup, nets, parts, caps=setup.loop.caps)


def field_choices(result: Optional[LoopResult], probe: Optional[str] = None) -> List[tuple]:
    """The current density maps of ``result`` (of one probe, or all): (key, label), top
    layer first, lowest frequency first."""
    if result is None:
        return []
    many = len(result.probes) > 1 and probe is None
    out = [m for m in result.maps if probe is None or m.probe == probe]
    return [(m.key, (f"{m.probe}: " if many else "") + f"{m.layer_name} at {fmt_hz(m.f_hz)}")
            for m in out]


def field_overlay(result: Optional[LoopResult], keys: Sequence[str]) -> Optional[FieldOverlay]:
    """The current density of the ticked maps, each layer's drawn at its copper (B.Cu's
    under the board); the maps of one layer (several frequencies) as each cell's
    strongest of them. None: none ticked."""
    if result is None:
        return None
    by_key = {m.key: m for m in result.maps}
    chosen = [by_key[k] for k in keys if k in by_key]
    if not chosen:
        return None
    m0 = chosen[0]
    same = [m for m in chosen if (m.nx, m.ny, m.x0, m.y0) == (m0.nx, m0.ny, m0.x0, m0.y0)]
    heights = sorted({m.z_mm for m in same}, reverse=True)          # top layer first
    ix, iy = np.meshgrid(np.arange(m0.nx), np.arange(m0.ny))
    xy = np.column_stack([m0.x0 + ix.ravel() * m0.d, m0.y0 + iy.ravel() * m0.d])
    pts, mag, vec = [], [], []
    for k, z in enumerate(heights):
        group = [m for m in same if m.z_mm == z]
        g = np.fmax.reduce([m.magnitude.astype(float) for m in group])
        v = np.zeros((len(g), 3))
        best = np.argmax(np.stack([np.nan_to_num(m.magnitude, nan=-1.0) for m in group]),
                         axis=0)
        for i, m in enumerate(group):
            sel = best == i
            v[sel, :2] = m.vectors[sel]
        if k:
            # two empty rows, at the last height and at this one, so that no face of
            # the grid joins one layer's map to the next
            for zz in (heights[k - 1], z):
                pts.append(np.column_stack([xy[:m0.nx], np.full(m0.nx, zz)]))
                mag.append(np.full(m0.nx, np.nan))
                vec.append(np.zeros((m0.nx, 3)))
        pts.append(np.column_stack([xy, np.full(len(xy), z)]))
        mag.append(g)
        vec.append(v)
    pts, mag, vec = np.concatenate(pts), np.concatenate(mag), np.concatenate(vec)
    ny = len(mag) // m0.nx
    top = float(np.nanmax(mag)) if np.isfinite(mag).any() else 1.0
    i = int(np.nanargmax(mag)) if np.isfinite(mag).any() else 0
    names = ", ".join(f"{m.probe} {m.layer_name} at {fmt_hz(m.f_hz)}" for m in same)
    note = (f"Loop current density per ampere into the probe, {names}: each cell's strongest "
            f"through the foil, up to {top:.3g} A/mm² at ({pts[i, 0]:.1f}, {pts[i, 1]:.1f}) "
            "mm. Each layer is drawn at its copper, on the side of the board it faces: the "
            "bottom layers' under the board. At low frequency the current spreads out over "
            "the copper (resistance); at high frequency the return current runs under the "
            "forward path (inductance).")
    return FieldOverlay("Loop current density per A (A/mm²)", "A/mm²", pts, m0.nx, ny,
                        mag, vec, (top / 10 ** FIELD_DECADES, top), None, note=note)


def region_overlay(snap, setup) -> Optional[LoopOverlay]:
    """The copper the solve models, before solving: its box drawn on each modelled
    layer, named with its size and the parts closing the loop; None when the loop cannot
    be set up yet (no probe, nothing closing it, ...)."""
    if snap is None or setup is None:
        return None
    from kipi.loop.solver import LoopError, plan_loop
    try:
        plan = plan_loop(snap, setup)
    except (LoopError, ValueError, KeyError):
        return None
    x0, y0, x1, y1 = plan.crop
    lay = {c.id: c for c in snap.stackup.copper}
    corners = np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
    segs = []
    for l in plan.layers:
        z = lay[l].z_top_mm if l in lay else 0.0
        pts = np.column_stack([corners, np.full(4, z)])
        segs += [(pts[i], pts[(i + 1) % 4]) for i in range(4)]
    if not segs:
        return None
    segs = np.asarray(segs, float)
    top = max((lay[l].z_top_mm for l in plan.layers if l in lay), default=0.0)
    names = ", ".join(lay[l].name for l in plan.layers if l in lay)
    label = (f"Area solved: {x1 - x0:.1f} x {y1 - y0:.1f} mm on {names}"
             f" ({len(plan.parts)} part(s) closing the loop)"
             + (": its edges cut the loop open" if plan.cut else ""))
    path = LoopPath("region", label, segs, np.zeros((0, 3)), np.zeros((0, 3)),
                    REGION_COLOR, np.array([x0, y0, top]))
    return LoopOverlay([path], note=label)
