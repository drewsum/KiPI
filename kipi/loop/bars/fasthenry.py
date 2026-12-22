"""A bar mesh as a FastHenry input, and FastHenry's impedance matrix for it.

FastHenry (MIT's inductance extractor, the reference the bar engine follows) solves the
same mesh the bar engine does: every bar is a segment of its own size, with a
conductivity that gives it the bar's resistance (an edge bar fitted to the copper's true
width, a via's plated barrel), and the bar ends that meet at a node of the mesh are tied
together with ``.equiv``. Its impedance matrix between the same ports then checks the
partial inductances and the solve independently of how the copper was meshed.

On Windows FastHenry2 (FastFieldSolvers) runs only through COM Automation; elsewhere the
``fasthenry`` command-line program is used. Both write ``Zc.mat``, read by
:func:`read_zc`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

MM = 1e-3
PROGID = "FastHenry2.Document"


def write_inp(path, mesh, ports: Sequence[Tuple[int, int]], freq: float,
              title: str = "KiPI bar mesh") -> None:
    """Write ``mesh`` (a :class:`~kipi.loop.bars.mesh.BarMesh`) as FastHenry input at
    ``freq``: ``ports`` are (node, reference node) pairs of the mesh, in the order of the
    impedance matrix; one filament per bar (a sliced mesh's slices are bars already)."""
    bars = np.asarray(mesh.bars) / MM                      # mm: lower corner, size
    lines = [f"* {title}", ".units mm", ""]
    ends: Dict[int, List[str]] = {}                        # mesh node -> FastHenry nodes
    for k, ((x, y, z, dx, dy, dz), ax) in enumerate(zip(bars, mesh.axis)):
        c = np.array([x + dx / 2, y + dy / 2, z + dz / 2])
        size = np.array([dx, dy, dz])
        length = size[ax]
        a, b = c.copy(), c.copy()
        a[ax] -= length / 2
        b[ax] += length / 2
        if ax == 0:
            w, h, wdir = dy, dz, "wx=0 wy=1 wz=0"
        elif ax == 1:
            w, h, wdir = dx, dz, "wx=1 wy=0 wz=0"
        else:
            w, h, wdir = dx, dy, "wx=1 wy=0 wz=0"
        sigma = length / (float(mesh.r[k]) * w * h)        # 1/(ohm mm): keeps the bar's R
        na, nb = f"Na{k}", f"Nb{k}"
        lines.append(f"{na} x={a[0]:.7g} y={a[1]:.7g} z={a[2]:.7g}")
        lines.append(f"{nb} x={b[0]:.7g} y={b[1]:.7g} z={b[2]:.7g}")
        lines.append(f"E{k} {na} {nb} w={w:.7g} h={h:.7g} sigma={sigma:.7g} {wdir}")
        ends.setdefault(int(mesh.a[k]), []).append(na)
        ends.setdefault(int(mesh.b[k]), []).append(nb)
    lines.append("")
    for names in ends.values():
        for i in range(1, len(names), 8):                  # FastHenry's lines are short
            lines.append(".equiv " + " ".join([names[0], *names[i:i + 8]]))
    lines.append("")
    for j, (n, ref) in enumerate(ports):
        lines.append(f".external {ends[int(n)][0]} {ends[int(ref)][0]} p{j}")
    lines.append(f".freq fmin={freq:.7g} fmax={freq:.7g} ndec=1")
    lines.append(".end")
    Path(path).write_text("\n".join(lines) + "\n")


def read_zc(path) -> Dict[float, np.ndarray]:
    """The impedance matrices of a ``Zc.mat``, by frequency."""
    out: Dict[float, np.ndarray] = {}
    text = Path(path).read_text().splitlines()
    head = re.compile(r"Impedance matrix for frequency = (\S+) (\d+) x (\d+)")
    num = re.compile(r"([-+]?[\d.]+(?:[eE][-+]?\d+)?)\s*([-+]\s*[\d.]+(?:[eE][-+]?\d+)?)j")
    i = 0
    while i < len(text):
        m = head.search(text[i])
        i += 1
        if not m:
            continue
        f, rows, cols = float(m.group(1)), int(m.group(2)), int(m.group(3))
        vals: List[complex] = []
        while len(vals) < rows * cols and i < len(text):
            for re_, im in num.findall(text[i]):
                vals.append(complex(float(re_), float(im.replace(" ", ""))))
            i += 1
        out[f] = np.array(vals).reshape(rows, cols)
    return out


def available() -> bool:
    """True if FastHenry can be run here."""
    if sys.platform == "win32":
        try:
            import winreg
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, PROGID))
            return True
        except OSError:
            return False
    return shutil.which("fasthenry") is not None


def run(inp, options: str = "-s ludecomp", timeout: float = 3600.0) -> Dict[float, np.ndarray]:
    """FastHenry's impedance matrices for input file ``inp`` (written by
    :func:`write_inp`), run with ``options``; Zc.mat lands next to the input."""
    inp = Path(inp).resolve()
    zc = inp.parent / "Zc.mat"
    zc.unlink(missing_ok=True)
    if sys.platform == "win32":
        arg = f'"{inp}" {options}'.replace("'", "''")
        out = str(zc).replace("'", "''")
        # IsRunning reads false for a moment after Run returns: wait for Zc.mat too (it
        # is written at the end), and for the run to stop.
        script = ("$fh = New-Object -ComObject " + PROGID + "; "
                  f"$null = $fh.Run('{arg}'); $t = Get-Date; $seen = $false; $idle = 0; "
                  "while ($true) { $r = $fh.IsRunning; if ($r) { $seen = $true; $idle = 0 }; "
                  f"if (-not $r -and (Test-Path -LiteralPath '{out}') -and "
                  f"(Select-String -LiteralPath '{out}' -Pattern 'Impedance matrix' -Quiet)) "
                  "{ break }; "
                  "if ($seen -and -not $r) { $idle++; if ($idle -gt 25) { break } }; "
                  f"if (((Get-Date) - $t).TotalSeconds -gt {timeout:.0f}) {{ break }}; "
                  "Start-Sleep -Milliseconds 200 }; "
                  "Start-Sleep -Milliseconds 500; $fh.Quit()")
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
    else:
        cmd = ["fasthenry", str(inp), *options.split()]
    subprocess.run(cmd, cwd=inp.parent, timeout=timeout + 60, check=True,
                   capture_output=True, env=dict(os.environ))
    if not zc.exists():
        raise RuntimeError(f"FastHenry wrote no Zc.mat for {inp}")
    return read_zc(zc)


def port_nodes(mesh, ports, refs, net_of) -> List[Tuple[int, int]]:
    """The (node, reference node) of each port of :func:`kipi.loop.bars.solve.solve`."""
    return [(mesh.terminal_node[t], mesh.terminal_node[refs[net_of[t]]]) for t in ports]


def solve_mesh(mesh, terminals, net_of, freqs, folder, refs: Optional[dict] = None,
               options: str = "-s ludecomp"):
    """FastHenry's (refs, ports, {f: Z}) for ``mesh``, like the bar engine's solve."""
    refs = dict(refs or {})
    for t in terminals:
        refs.setdefault(net_of[t], t)
    ports = [t for t in terminals if refs[net_of[t]] != t]
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    Z: Dict[float, np.ndarray] = {}
    for f in freqs:                       # one run a frequency: one .freq line an input
        inp = folder / "mesh.inp"
        write_inp(inp, mesh, port_nodes(mesh, ports, refs, net_of), f)
        Z[f] = next(iter(run(inp, options).values()))
    return refs, ports, Z
