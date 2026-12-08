"""One phase's hot loop solved with PyPEEC: the board N-port between the switching
devices' and the hot-loop capacitors' pads, closed through their lumped values, seen from
a test port across the switch that turns on at the hard edge's end.

For a buck the loop is the input capacitors, the high-side switch and the low-side one;
the port goes across the low-side switch (switch node to ground) with the high side
conducting (Rds(on) + the package inductance) and each capacitor ESR + ESL: the same
circuit a field solver such as SIwave is set up with. The board's copper sets the rest,
with the couplings between every pair of pads, so capacitors sharing a path are not taken
as independent parallel branches.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import numpy as np

from kipi.core.geometry.copper import poly_to_shapely
from kipi.noise.peec import port as pp

# Frequencies solved: the low ones show the DC current spreading out into the planes, the
# high ones the loop's own inductance (the return current under the forward path), which
# the ringing takes. Above them the inductance is taken as flat.
PEEC_FREQS_HZ = (1e5, 1e6, 1e7, 1e8)
CROP_MARGIN_MM = 3.0            # copper modelled round the loop's pads
DEFAULT_CELL_MM = 0.25          # voxel side in the board plane; 0.1 for a fine solve
# The cells stay below the smallest gap between the nets (by this factor), down to
# MIN_CELL_MM: a gap with no voxel centre in it would short the nets either side.
CELL_PER_GAP = 0.9
MIN_CELL_MM = 0.05


@dataclass
class JMap:
    """|J| on one copper layer at one frequency, per ampere of the loop current: a grid of
    ``ny`` rows of ``nx`` cells of side ``d`` from (``x0``, ``y0``) mm, NaN off the copper
    (the strongest cell through the foil), and the in-plane direction there."""
    layer: int
    layer_name: str
    f_hz: float
    x0: float
    y0: float
    d: float
    nx: int
    ny: int
    z_mm: float                     # where it is drawn: over the top modelled copper, so a
                                    # buried layer's map is not hidden under the copper above
    magnitude: np.ndarray           # (ny * nx,) A/mm², float32
    vectors: np.ndarray             # (ny * nx, 2) the real part's direction, float32


@dataclass
class PeecLoop:
    """The hot loop as PyPEEC solved it: the port's impedance at ``freqs``, each hot-loop
    capacitor's share of the current at the highest one, and the current density maps."""
    port: str                                   # what the test port is across
    freqs: List[float]
    z: List[complex]
    cap_share: Dict[str, float]
    maps: List[JMap] = field(default_factory=list)
    cell_mm: float = DEFAULT_CELL_MM
    voxels: int = 0
    seconds: float = 0.0
    layers: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def l_h(self, f: Optional[float] = None) -> float:
        """The loop's inductance at ``f`` (log-interpolated; flat outside the solved
        range), or at the highest frequency solved."""
        ls = [z.imag / (2 * math.pi * fi) for fi, z in zip(self.freqs, self.z)]
        return _interp(self.freqs, ls, f)

    def r_ohm(self, f: Optional[float] = None) -> float:
        return _interp(self.freqs, [z.real for z in self.z], f)

    def lines(self) -> List[str]:
        out = [f"PEEC ({self.cell_mm:.2g} mm cells, {self.voxels} voxels, "
               f"{', '.join(self.layers)}, {self.seconds:.0f} s), port across {self.port}: "
               + "; ".join(f"{_f(f)} {z.imag / (2 * math.pi * f) * 1e9:.3g} nH "
                           f"{z.real * 1e3:.3g} mΩ" for f, z in zip(self.freqs, self.z))]
        if self.cap_share:
            out.append("PEEC capacitor currents at " + _f(self.freqs[-1]) + ": " +
                       ", ".join(f"{r} {s * 100:.0f} %" for r, s in self.cap_share.items()))
        return out


def _interp(freqs: Sequence[float], vals: Sequence[float], f: Optional[float]) -> float:
    if f is None:
        return float(vals[-1])
    return float(np.interp(math.log10(f), np.log10(freqs), vals))


def _f(f: float) -> str:
    for u, s in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if f >= u:
            return f"{f / u:g} {s}"
    return f"{f:g} Hz"


def _jobs() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def solve_hot_loop(snap, hs, ls, switch_net: str, caps, hot_net: str, gnd: str,
                   layers: Sequence[int], rds_on_ohm: float, package_l_h: float,
                   cell_mm: float = DEFAULT_CELL_MM, freqs: Sequence[float] = PEEC_FREQS_HZ,
                   log=None) -> PeecLoop:
    """The hot loop of one phase. ``hs`` and ``ls`` are the switch's high-side pins (on the
    hot rail) and low-side ones (on ground), :class:`~kipi.dc.pi.model.PinRef`; ``caps``
    the hot-loop capacitors' :class:`~kipi.noise.waveforms.CapBranch` (ESR, ESL);
    ``layers`` the copper layer ids modelled, from the devices' side to the image plane.
    The switch's pads on ``switch_net`` close the loop through it: one terminal when both
    switches are one part, two when they are separate parts."""
    T = pp.Terminal
    hs_hot = T(hs.ref, tuple(hs.pins), hs.net)
    ls_gnd = T(ls.ref, tuple(ls.pins), ls.net or gnd)
    hs_sw = T(hs.ref, (), switch_net)
    ls_sw = T(ls.ref, (), switch_net)
    cap_t = [(c, T(c.ref, (), hot_net), T(c.ref, (), gnd)) for c in caps]
    terms = list(dict.fromkeys([hs_hot, hs_sw, ls_sw, ls_gnd,
                                *(t for _, a, b in cap_t for t in (a, b))]))
    refs = {hot_net: hs_hot, switch_net: ls_sw, gnd: ls_gnd}

    # The copper round the pads.
    bounds = np.array([poly_to_shapely(q).bounds for t in terms for p in pp._pads(snap, t)
                       for ps in p.shapes.values() for q in ps])
    crop = (bounds[:, 0].min() - CROP_MARGIN_MM, bounds[:, 1].min() - CROP_MARGIN_MM,
            bounds[:, 2].max() + CROP_MARGIN_MM, bounds[:, 3].max() + CROP_MARGIN_MM)
    lay = {c.id: c for c in snap.stackup.copper}
    notes = []
    gap = pp.min_clearance(snap, [hot_net, switch_net, gnd], layers, crop)
    if gap is not None and gap * CELL_PER_GAP < cell_mm:
        new = max(gap * CELL_PER_GAP, MIN_CELL_MM)
        notes.append(f"PEEC: the loop's nets come within {gap:.3g} mm of each other: cells of "
                     f"{new:.3g} mm instead of {cell_mm:g} mm, so the voxels do not short them")
        cell_mm = new
    t_cu = min(lay[l].thickness_mm for l in layers)
    dz = t_cu / 2 if cell_mm <= 0.15 else t_cu
    if log and notes:
        for n in notes:
            log(n)

    t0 = time.perf_counter()
    b = pp.extract(snap, [hot_net, switch_net, gnd], layers, crop, terms, freqs, dxy=cell_mm,
                   dz=dz, refs=refs, n_jobs=_jobs(), log=log)
    parts = [pp.Lumped(c.ref, a, k, c.esr_ohm, c.esl_h) for c, a, k in cap_t]
    parts.append(pp.Lumped("switch", hs_hot, hs_sw, rds_on_ohm, package_l_h))
    port = pp.Port(ls_sw, ls_gnd)
    res = pp.circuit(b, parts, port)
    seconds = time.perf_counter() - t0

    last = res[-1]
    total = sum(abs(last.i_parts[c.ref]) for c, _, _ in cap_t) or 1.0
    share = {c.ref: abs(last.i_parts[c.ref]) / total for c, _, _ in cap_t}
    loop = PeecLoop(f"{ls.ref} ({switch_net} to {ls.net or gnd})", list(freqs),
                    [r.z for r in res], share, [], cell_mm, int(b.stats["voxels"]), seconds,
                    [lay[l].name for l in layers], notes)
    if b.stats.get("dropped_pieces"):
        loop.notes.append(f"PEEC: {b.stats['dropped_pieces']} piece(s) of copper no terminal "
                          "reaches were left out (they carry eddy currents only)")
    for r in (res[0], res[-1]):
        loop.maps += _maps(b, r, lay)
    return loop


def _maps(b: pp.Board, r: pp.Result, lay) -> List[JMap]:
    """Per modelled layer, |J| on a grid: the strongest voxel through the foil."""
    Jv = np.tensordot(r.i_ports, b.J[r.f], axes=(0, 0))            # (n_vox, 3)
    mag = np.sqrt((np.abs(Jv) ** 2).sum(axis=1))
    d = b.d[0]
    x0, y0 = b.pts[:, 0].min(), b.pts[:, 1].min()
    nx = int(round((b.pts[:, 0].max() - x0) / d)) + 1
    ny = int(round((b.pts[:, 1].max() - y0) / d)) + 1
    ix = np.round((b.pts[:, 0] - x0) / d).astype(int)
    iy = np.round((b.pts[:, 1] - y0) / d).astype(int)
    out = []
    z_draw = max(lay[l].z_top_mm for l in b.layer_name) + 0.02
    for l, name in b.layer_name.items():
        sel = np.where(b.vox_layer == l)[0]
        if not len(sel):
            continue
        cell = iy[sel] * nx + ix[sel]
        order = np.argsort(mag[sel])                 # strongest last: it wins the cell
        g = np.full(nx * ny, np.nan, np.float32)
        v = np.zeros((nx * ny, 2), np.float32)
        g[cell[order]] = mag[sel][order]
        v[cell[order]] = Jv[sel][order][:, :2].real
        out.append(JMap(l, name, r.f, float(x0), float(y0), float(d), nx, ny,
                        float(z_draw), g, v))
    return out
