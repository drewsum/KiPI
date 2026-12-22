"""The bar engine against FastHenry on the same meshes.

The mesh is written as FastHenry input (each bar a segment with the bar's resistance,
the bar ends at a node tied with .equiv), so FastHenry's impedance matrix checks the
partial inductances and the mesh-current solve, independently of the meshing. The
comparisons run where FastHenry is installed (FastHenry2 from FastFieldSolvers on
Windows, ``fasthenry`` elsewhere); the reader and writer are tested everywhere.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from kipi.loop import peec as pp  # noqa: E402
from kipi.loop.bars import fasthenry as fh  # noqa: E402
from kipi.loop.bars import mesh as bm  # noqa: E402
from kipi.loop.bars import solve as bs  # noqa: E402

needs_fasthenry = pytest.mark.skipif(not fh.available(), reason="FastHenry not installed")

ZC = """Row 1:  na56  to  nb117, port name: p0
Row 2:  nb125  to  nb468, port name: p1
Impedance matrix for frequency = 1e+08 2 x 2
    0.00278397    +0.653675j   0.00103   -0.0122j
    0.00103   -0.0122j    0.0015999    +0.537156j
"""


def test_zc_mat_is_read(tmp_path):
    p = tmp_path / "Zc.mat"
    p.write_text(ZC)
    (f, z), = fh.read_zc(p).items()
    assert f == 1e8 and z.shape == (2, 2)
    assert z[0, 0] == pytest.approx(0.00278397 + 0.653675j)
    assert z[0, 1] == pytest.approx(0.00103 - 0.0122j)
    assert z[1, 1] == pytest.approx(0.0015999 + 0.537156j)


def test_a_mesh_is_written_as_segments_tied_at_its_nodes(tmp_path):
    from types import SimpleNamespace
    mesh = SimpleNamespace(
        bars=np.array([[0, 0, 0, 10, 1, 0.035], [9.5, 0.6, 0, 1, 10, 0.035]]) * 1e-3,
        axis=np.array([0, 1]), r=np.array([1e-3, 2e-3]), a=np.array([0, 1]),
        b=np.array([1, 2]))
    fh.write_inp(tmp_path / "m.inp", mesh, [(0, 2)], 1e6)
    text = (tmp_path / "m.inp").read_text()
    seg = [line for line in text.splitlines() if line.startswith("E")]
    assert len(seg) == 2 and "wx=0 wy=1 wz=0" in seg[0] and "wx=1 wy=0 wz=0" in seg[1]
    # sigma keeps each bar's resistance: 10 mm / (1e-3 ohm * 1 mm * 0.035 mm)
    assert "sigma=285714.3" in seg[0]
    assert ".equiv Nb0 Na1" in text            # node 1: bar 0's end and bar 1's start
    assert ".external Na0 Nb1 p0" in text and ".freq fmin=1000000" in text


def _compare(snap, nets, others, layers, crop, terminals, freqs, h_fine, h_max, tmp_path,
             slices=1, refine=True):
    # meshes of a few thousand bars: FastHenry's direct solve takes seconds on them
    net_of = {t: next(iter({p.net for p in pp._pads(snap, t)})) for t in terminals}
    mesh = bm.build(snap, nets, others, layers, crop, terminals, h_fine, h_max,
                    slices=slices, refine=refine)
    refs, ports, z, _i = bs.solve(mesh, terminals, net_of, freqs)
    _r, _p, zf = fh.solve_mesh(mesh, terminals, net_of, freqs, tmp_path, refs)
    for f in freqs:
        err = np.abs(z[f] - zf[f]).max() / np.abs(zf[f]).max()
        assert err < 1e-3, f"{f:g} Hz: {err:.2e} off FastHenry"
    return z, zf


@needs_fasthenry
def test_a_hairpin_matches_fasthenry(tmp_path):
    from test_loop_peec import _hairpin_board
    snap = _hairpin_board()
    t = [pp.Terminal("J2", ("1",), "LOOP"), pp.Terminal("J2", ("2",), "LOOP")]
    _compare(snap, ["LOOP"], [], [3, 4], (2.0, 3.0, 10.5, 27.0), t, [1e5, 1e8], 0.1, 0.8,
             tmp_path)


@needs_fasthenry
def test_eddy_currents_in_a_plane_match_fasthenry(tmp_path):
    # the hairpin under a ground plane with no terminal: only mesh currents run in it
    from kipi.core.model.board import Net, Poly, Zone
    from synthetic import F, rect
    from test_loop_peec import _hairpin_board
    snap = _hairpin_board()
    snap.nets.append(Net(2, "GND"))
    snap.zones = [Zone("zg", "GND", "", 0, filled={F: [Poly(rect(2, 8, 10.5, 27))]})]
    snap.invalidate_index()
    t = [pp.Terminal("J2", ("1",), "LOOP"), pp.Terminal("J2", ("2",), "LOOP")]
    z, zf = _compare(snap, ["LOOP"], ["GND"], [3, 4], (2.0, 3.0, 10.5, 27.0), t,
                     [1e5, 1e8], 0.4, 1.0, tmp_path, refine=False)
    w = 2 * np.pi * 1e8
    assert z[1e8][0, 0].imag / w < z[1e5][0, 0].imag / (2 * np.pi * 1e5)   # L falls


@needs_fasthenry
def test_a_strip_over_a_thin_core_matches_fasthenry(tmp_path):
    # 0.1 mm between the strip and its plane: the field cancellation across a thin core
    from test_loop_peec import _strip
    snap, layers, crop = _strip(10.0, w=2.0, h=0.1)
    t = [pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",))]
    _compare(snap, ["GND"], [], layers, crop, t, [1e5, 1e8], 0.3, 1.0, tmp_path)


@needs_fasthenry
def test_sliced_bars_match_fasthenry(tmp_path):
    # skin effect: three slices through each foil, each a FastHenry segment of its own
    from test_loop_peec import _strip
    snap, layers, crop = _strip(4.0, w=1.0, h=0.2)
    t = [pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",))]
    _compare(snap, ["GND"], [], layers, crop, t, [1e8], 0.3, 1.0, tmp_path, slices=3)
