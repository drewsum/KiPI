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
    z_mm: float                     # where it is drawn: over the top modelled copper, so a
                                    # buried layer's map is not hidden under the copper above
    magnitude: np.ndarray           # (ny * nx,) A/mm², float32
    vectors: np.ndarray             # (ny * nx, 2) the real part's direction, float32

    @property
    def key(self) -> str:
        return f"{self.probe}|{self.layer}|{self.f_hz:g}"


def maps(b: pp.Board, results: Sequence[pp.Result], probes: Sequence[str],
         z_top: Dict[int, float]) -> List[JMap]:
    """Per probe, modelled layer and solved frequency, |J| on a grid: each cell the
    strongest voxel through the foil. ``z_top``: each layer's top, mm."""
    d = b.d[0]
    x0, y0 = b.pts[:, 0].min(), b.pts[:, 1].min()
    nx = int(round((b.pts[:, 0].max() - x0) / d)) + 1
    ny = int(round((b.pts[:, 1].max() - y0) / d)) + 1
    ix = np.round((b.pts[:, 0] - x0) / d).astype(int)
    iy = np.round((b.pts[:, 1] - y0) / d).astype(int)
    z_draw = max(z_top[l] for l in b.layer_name) + 0.02
    out = []
    for r in results:
        for j, probe in enumerate(probes):
            Jv = pp.current_density(b, r, j)
            mag = np.sqrt((np.abs(Jv) ** 2).sum(axis=1))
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
                out.append(JMap(probe, l, name, r.f, float(x0), float(y0), float(d), nx, ny,
                                float(z_draw), g, v))
    return out
