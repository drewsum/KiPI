"""What a Loop impedance solve gives: the probes' impedance matrix over the sweep, the loop
inductance and resistance at each probe, the parts' share of the current, and the current
density maps."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from kipi.loop.fields import JMap


def fmt_hz(f: float) -> str:
    for u, s in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if f >= u * 0.999:
            return f"{f / u:g} {s}"
    return f"{f:g} Hz"


@dataclass
class LoopResult:
    probes: List[str]
    freqs: np.ndarray                   # (F,) Hz, the sweep
    z: np.ndarray                       # (F, P, P) the probes' impedance matrix, Ω
    solved_freqs: List[float]           # where the copper was solved (PEEC)
    # Per probe driven with 1 A at the highest frequency solved: each part's current, A.
    part_currents: Dict[str, Dict[str, complex]] = field(default_factory=dict)
    maps: List[JMap] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    layers: List[str] = field(default_factory=list)
    nets: List[str] = field(default_factory=list)
    cell_mm: float = 0.0
    voxels: int = 0
    seconds: float = 0.0
    solved_setup: Optional[object] = None
    engine: str = "pypeec"              # "bars", "bars_fixed" or "pypeec"
    bars: int = 0

    def index(self, probe: str) -> int:
        return self.probes.index(probe)

    def zii(self, i: int) -> np.ndarray:
        return self.z[:, i, i]

    def l_h(self, i: int, f: Optional[float] = None) -> float:
        """Probe ``i``'s inductance at ``f`` (interpolated; at the sweep's ends outside
        it), or at the top of the sweep."""
        ls = self.zii(i).imag / (2 * np.pi * self.freqs)
        return _interp(self.freqs, ls, f)

    def r_ohm(self, i: int, f: Optional[float] = None) -> float:
        return _interp(self.freqs, self.zii(i).real, f)

    def summary_lines(self) -> List[str]:
        layers = ", ".join(self.layers)
        if self.engine == "bars":
            model = (f"PEEC (bars, adaptive): {layers}, cells from {self.cell_mm:.2g} mm, "
                     f"{self.voxels} cells, {self.bars} bars")
        elif self.engine == "bars_fixed":
            model = (f"PEEC (bars, fixed grid): {layers}, {self.cell_mm:.2g} mm cells, "
                     f"{self.voxels} cells, {self.bars} bars")
        else:
            model = (f"PEEC (voxels): {layers}, {self.cell_mm:.2g} mm cells, "
                     f"{self.voxels} voxels")
        out = [f"{model[0].upper()}{model[1:]}, copper solved at "
               f"{', '.join(fmt_hz(f) for f in self.solved_freqs)} in {self.seconds:.0f} s"]
        for i, p in enumerate(self.probes):
            out.append(f"{p}: " + "; ".join(
                f"{fmt_hz(f)} {self.l_h(i, f) * 1e9:.3g} nH, {self.r_ohm(i, f) * 1e3:.3g} mΩ"
                for f in self.solved_freqs))
            cur = self.part_currents.get(p)
            if cur:
                out.append(f"{p}: the parts' share of 1 A at {fmt_hz(self.solved_freqs[-1])}: "
                           + ", ".join(f"{k} {abs(v):.2f}" for k, v in
                                       sorted(cur.items(), key=lambda kv: -abs(kv[1]))))
        return out


def _interp(freqs, vals, f: Optional[float]) -> float:
    if f is None:
        return float(vals[-1])
    return float(np.interp(math.log10(f), np.log10(freqs), vals))
