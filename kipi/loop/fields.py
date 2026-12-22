"""The loop's current density on the copper, from a PEEC solve, as maps for the 3D view:
per probe, copper layer and frequency, |J| on a grid in the board plane, per ampere into
the probe."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence

import numpy as np

from kipi.loop import peec as pp


@dataclass
class JMap:
    """|J| on one copper layer at one frequency, with ``probe`` driven by 1 A: a grid of
    ``ny`` rows of ``nx`` cells of side ``d`` from (``x0``, ``y0``) mm, NaN off the copper
    (the strongest cell through the foil), and the in-plane direction there."""
    probe: str
    layer: int
    layer_name: str
    f_hz: float
    x0: float
    y0: float
    d: float
    nx: int
    ny: int
    z_mm: float                     # where it is drawn: just outside the layer's copper, on
                                    # the face towards its side of the board (B.Cu below it)
    magnitude: np.ndarray           # (ny * nx,) A/mm², float32
    vectors: np.ndarray             # (ny * nx, 2) the real part's direction, float32

    @property
    def key(self) -> str:
        return f"{self.probe}|{self.layer}|{self.f_hz:g}"


#: How far outside its copper face a layer's map is drawn, mm.
DRAW_GAP_MM = 0.02


def draw_heights(faces: Dict[int, tuple]) -> Dict[int, float]:
    """Where each layer's map is drawn, from every copper layer's (bottom, top) z in mm:
    a layer in the board's upper half just over its top face, one in the lower half just
    under its bottom face, so each map shows on the side of the board its copper faces."""
    middle = (min(lo for lo, _ in faces.values()) + max(hi for _, hi in faces.values())) / 2
    return {l: (hi + DRAW_GAP_MM if (lo + hi) / 2 >= middle else lo - DRAW_GAP_MM)
            for l, (lo, hi) in faces.items()}


def maps(b: pp.Board, results: Sequence[pp.Result], probes: Sequence[str],
         faces: Dict[int, tuple]) -> List[JMap]:
    """Per probe, modelled layer and solved frequency, |J| on a grid: each cell the
    strongest voxel through the foil. ``faces``: every copper layer's (bottom, top) z,
    mm (see :func:`draw_heights`)."""
    d = b.d[0]
    x0, y0 = b.pts[:, 0].min(), b.pts[:, 1].min()
    # Each point covers k x k grid cells (k from its cell's side: 1 for voxels).
    k = (np.ones(len(b.pts), int) if b.size is None
         else np.maximum(1, np.round(b.size / d)).astype(int))
    src, ix, iy = [], [], []
    for kk in np.unique(k):
        sel = np.nonzero(k == kk)[0]
        off = (np.arange(kk) - (kk - 1) / 2) * d
        ox, oy = np.meshgrid(off, off)
        src.append(np.repeat(sel, kk * kk))
        ix.append((b.pts[sel, 0][:, None] + ox.ravel()[None]).ravel())
        iy.append((b.pts[sel, 1][:, None] + oy.ravel()[None]).ravel())
    src = np.concatenate(src)
    x0 = min(x0, np.concatenate(ix).min())
    y0 = min(y0, np.concatenate(iy).min())
    ix = np.round((np.concatenate(ix) - x0) / d).astype(int)
    iy = np.round((np.concatenate(iy) - y0) / d).astype(int)
    nx, ny = int(ix.max()) + 1, int(iy.max()) + 1
    layer_of = b.vox_layer[src]
    z_draw = draw_heights(faces)
    out = []
    for r in results:
        for j, probe in enumerate(probes):
            Jv = pp.current_density(b, r, j)
            mag = np.sqrt((np.abs(Jv) ** 2).sum(axis=1))
            for l, name in b.layer_name.items():
                sel = np.where(layer_of == l)[0]
                if not len(sel):
                    continue
                cell = iy[sel] * nx + ix[sel]
                m_sel = mag[src[sel]]
                order = np.argsort(m_sel)                    # strongest last: it wins the cell
                g = np.full(nx * ny, np.nan, np.float32)
                v = np.zeros((nx * ny, 2), np.float32)
                g[cell[order]] = m_sel[order]
                v[cell[order]] = Jv[src[sel]][order][:, :2].real
                out.append(JMap(probe, l, name, r.f, float(x0), float(y0), float(d), nx, ny,
                                float(z_draw[l]), g, v))
    return out
