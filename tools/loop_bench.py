"""Benchmark the Loop mode's bar engine: size, memory, time and accuracy of the copper
solve, case by case, optionally against FastHenry on the same mesh.

    python tools/loop_bench.py                          # the synthetic cases
    python tools/loop_bench.py --board B.kicad_pcb --setup B.kipi-setup.yml --max-cell 2 1
    python tools/loop_bench.py --fasthenry              # FastHenry too (slow)

Each row: the case, the largest cell, bars and mesh currents, KiPI's memory estimate, the
memory the machine had in use at the peak above where it started (all processes, the
pages of the mesh matrix's file included), this process's private memory at its peak, the
mesh and solve times, and the diagonal L and R of the copper's ports at the lowest and
highest frequency. Rows are appended as JSON lines to ``--out`` too.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests" / "helpers"), str(ROOT / "tests" / "loop")]


def private_bytes():
    """This process's private memory (bytes): what it has committed, not counting the
    pages of files it maps, which the system takes back when memory runs short. Windows
    only; None elsewhere."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (f, ctypes.c_size_t) for f in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
                "PrivateUsage")]
    c = Counters()
    c.cb = ctypes.sizeof(c)
    k = ctypes.windll.kernel32
    k.GetCurrentProcess.restype = wintypes.HANDLE
    info = ctypes.windll.psapi.GetProcessMemoryInfo
    info.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    ok = info(k.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return int(c.PrivateUsage) if ok else None


class PeakMemory:
    """The machine's memory in use, sampled while the block runs: its peak above the
    level at the start (other programs' changes included, so run on a quiet machine);
    and this process's private memory at its peak above the start."""

    def __enter__(self):
        from kipi.core.memory import free_memory
        self._free = free_memory
        self.start = free_memory() or 0
        self.low = self.start
        self.p0 = private_bytes() or 0
        self.p_high = self.p0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        return self

    def _run(self):
        while not self._stop.is_set():
            f = self._free()
            if f is not None:
                self.low = min(self.low, f)
            p = private_bytes()
            if p is not None:
                self.p_high = max(self.p_high, p)
            time.sleep(0.05)

    def __exit__(self, *exc):
        self._stop.set()
        self._t.join()

    @property
    def peak(self) -> float:
        return float(self.start - self.low)

    @property
    def private(self) -> float:
        return float(self.p_high - self.p0)


def synthetic_cases():
    """(name, snap, setup) of the cases built in code."""
    from noise_boards import buck_board
    from test_loop_peec import _buck_loop
    snap = buck_board()
    yield "buck", snap, _buck_loop(snap)


def file_case(board: str, setup: str):
    from kipi.dc.pi.model import PISetup
    from kipi.sources.registry import open_board
    snap = open_board(board).load()
    snap.project_dir = str(Path(board).parent)
    return Path(board).stem, snap, PISetup.load(setup)


def run_case(name, snap, setup, max_cell, freqs, fasthenry: bool, folder: Path):
    import numpy as np

    from kipi.loop import peec as pp
    from kipi.loop.bars import solve as bs
    from kipi.loop.solver import build_mesh
    setup.loop.max_cell_mm = max_cell
    t0 = time.perf_counter()
    mesh, plan, model = build_mesh(snap, setup)
    t_mesh = time.perf_counter() - t0
    net_of = {t: next(iter({p.net for p in pp._pads(snap, t)})) for t in plan.terminals}
    pm, _first, count = bs._positions(mesh)
    _refs, _ports, M, _ip = bs._loops(pm, plan.terminals, net_of, None)
    m = M.shape[1]
    est = _estimate(pm, count, m)
    with PeakMemory() as pk:
        t0 = time.perf_counter()
        refs, ports, z, _i = bs.solve(mesh, plan.terminals, net_of, freqs,
                                      log=lambda s: print(f"    {s.strip()}", flush=True))
        t_solve = time.perf_counter() - t0
    row = {"case": name, "max_cell_mm": max_cell, "slices": model.slices,
           "bars": int(len(mesh.r)), "mesh_currents": int(m), "ports": len(ports),
           "estimate_gb": est / 2**30, "peak_gb": pk.peak / 2**30,
           "private_gb": pk.private / 2**30,
           "t_mesh_s": t_mesh, "t_solve_s": t_solve}
    for f in (freqs[0], freqs[-1]):
        w = 2 * np.pi * f
        row[f"L_nH@{f:g}"] = [float(v) for v in np.diag(z[f]).imag / w * 1e9]
        row[f"R_mOhm@{f:g}"] = [float(v) for v in np.diag(z[f]).real * 1e3]
    if fasthenry:
        from kipi.loop.bars import fasthenry as fh
        t0 = time.perf_counter()
        _r, _p, zf = fh.solve_mesh(mesh, plan.terminals, net_of, freqs,
                                   folder / f"{name}-{max_cell:g}", refs,
                                   options="-s iterative -m multi")
        row["t_fasthenry_s"] = time.perf_counter() - t0
        row["fasthenry_max_rel_diff"] = max(
            float(np.abs(z[f] - zf[f]).max() / np.abs(zf[f]).max()) for f in freqs)
    return row


def _estimate(pm, count, m) -> float:
    from kipi.loop.bars import solve as bs
    return bs.memory_need(pm, count, m)[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--board", help="a board file (with --setup): its loop is a case")
    ap.add_argument("--setup", help="the board's .kipi-setup.yml")
    ap.add_argument("--max-cell", type=float, nargs="+",
                    help="largest cells to try (mm); the setup's own when left out")
    ap.add_argument("--slices", type=int, help="slices through each foil (the setup's "
                    "own when left out)")
    ap.add_argument("--freqs", type=float, nargs="+", default=[1e5, 1e8])
    ap.add_argument("--fasthenry", action="store_true", help="FastHenry on the same mesh")
    ap.add_argument("--no-synthetic", action="store_true")
    ap.add_argument("--out", default=str(Path.cwd() / "loop_bench.jsonl"))
    a = ap.parse_args()
    cases = [] if a.no_synthetic else list(synthetic_cases())
    if a.board:
        cases.append(file_case(a.board, a.setup))
    folder = Path(a.out).resolve().parent / "loop_bench_fasthenry"
    head = (f"{'case':<14}{'cell':>5}{'bars':>8}{'mesh':>7}{'est GB':>8}{'peak GB':>8}"
            f"{'priv GB':>8}{'mesh s':>7}{'solve s':>8}  L nH (f lo, f hi)")
    print(head)
    for name, snap, setup in cases:
        if a.slices:
            setup.loop.slices = a.slices
        for c in a.max_cell or [setup.loop.max_cell_mm]:
            row = run_case(name, snap, setup, c, sorted(a.freqs), a.fasthenry, folder)
            lo, hi = sorted(a.freqs)[0], sorted(a.freqs)[-1]
            ls = [f"{x:.4g}" for x in row[f"L_nH@{lo:g}"] + row[f"L_nH@{hi:g}"]]
            fhs = (f"  FH {row['t_fasthenry_s']:.0f} s, diff {row['fasthenry_max_rel_diff']:.1e}"
                   if "t_fasthenry_s" in row else "")
            print(f"{name:<14}{c:>5g}{row['bars']:>8}{row['mesh_currents']:>7}"
                  f"{row['estimate_gb']:>8.2f}{row['peak_gb']:>8.2f}{row['private_gb']:>8.2f}"
                  f"{row['t_mesh_s']:>7.1f}"
                  f"{row['t_solve_s']:>8.1f}  {', '.join(ls)}{fhs}", flush=True)
            with open(a.out, "a") as f:
                f.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()
