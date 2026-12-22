"""The bar engine (FastHenry-style PEEC): its inductance formulas, its adaptive mesh and
its solves, against closed forms and against each other."""

import math
import sys
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples" / "validation"))
import make_boards as mb  # noqa: E402
from kipi.loop import peec as pp  # noqa: E402
from kipi.loop.bars import inductance as ind  # noqa: E402
from kipi.loop.bars import mesh as bm  # noqa: E402
from kipi.loop.bars import solve as bs  # noqa: E402

MM = 1e-3


def _brute(a, b, n=8):
    """Mutual inductance of two parallel bars by Gauss points across both sections."""
    g, wts = np.polynomial.legendre.leggauss(n)
    u, wts = (g + 1) / 2, wts / 2
    total = 0.0
    for yi, wy in zip(u, wts):
        for zi, wz in zip(u, wts):
            fa = a.copy()
            fa[1] += yi * a[4]
            fa[2] += zi * a[5]
            fa[4] = fa[5] = 0
            for yj, wy2 in zip(u, wts):
                for zj, wz2 in zip(u, wts):
                    fb = b.copy()
                    fb[1] += yj * b[4]
                    fb[2] += zj * b[5]
                    fb[4] = fb[5] = 0
                    total += wy * wz * wy2 * wz2 * ind.filament(fa, fb)
    return total


@pytest.mark.parametrize("a, b", [
    ([0, -0.1, 0, 0.1, 0.1, 0.035], [0, 0, 0, 0.2, 0.2, 0.035]),          # side by side
    ([0.05, -0.1, 0, 0.1, 0.1, 0.035], [0, 0, 0, 0.2, 0.2, 0.035]),       # offset
    ([0, 0, 0.235, 0.1, 0.1, 0.035], [0, 0, 0, 0.2, 0.2, 0.035]),         # stacked
    ([0, 0.5, 0, 0.1, 0.1, 0.035], [0, 0, 0, 0.2, 0.2, 0.035]),           # apart
])
def test_bar_mutuals_match_quadrature(a, b):
    a, b = np.array(a) * MM, np.array(b) * MM
    ref = _brute(a, b)
    assert ind.exact(a, b) == pytest.approx(ref, rel=1e-4)
    assert float(np.ravel(ind.mutual(a, b))[0]) == pytest.approx(ref, rel=1e-3)


def test_long_bar_self_inductance_is_grovers():
    l_, w, t = 0.1, 2e-3, 35e-6
    bar = np.array([0, 0, 0, l_, w, t])
    grover = 2e-7 * l_ * (math.log(2 * l_ / (w + t)) + 0.5 + 0.2235 * (w + t) / l_)
    assert ind.exact(bar, bar) == pytest.approx(grover, rel=2e-3)


def test_matrix_is_symmetric_and_positive_definite():
    rng = np.random.default_rng(1)
    n = 400
    c = rng.uniform(0, 3e-3, (n, 3))
    c[:, 2] = rng.choice([0, 1e-4, 2e-4], n)
    bars = np.column_stack([c, rng.uniform(5e-5, 3e-4, n), rng.uniform(5e-5, 3e-4, n),
                            np.full(n, 35e-6)])
    for axis in (0, 1):
        L = ind.matrix(bars, axis)
        assert np.allclose(L, L.T)
        Lp = ind.matrix(bars, axis, shift=1e-5)
        assert Lp[3, 7] == pytest.approx(float(np.ravel(ind.mutual(
            ind.along_x(bars[3:4], axis), ind.along_x(bars[7:8] + [0, 0, 1e-5, 0, 0, 0],
                                                      axis)))[0]))
    # bars may overlap at random; the overlapping-free mesh case is what must be PD
    m = _strip_mesh(4.0, 0.25, 0.25)
    for axis in (0, 1):
        L = ind.matrix(m.bars[m.axis == axis], axis)
        assert np.linalg.eigvalsh(L)[0] > 0


def _plate(rotated: bool):
    L, W = 10.0, 2.0

    def bx(x0, y0, x1, y1):
        return box(y0, x0, y1, x1) if rotated else box(x0, y0, x1, y1)
    b = mb.Board("plate", mb.stackup())
    b.zone("GND", mb.F, bx(0, 0, L, W))
    b.pad("P", "1", "GND", bx(0, 0, 0.5, W), layers=(mb.F,))
    b.pad("P", "2", "GND", bx(L - 0.5, 0, L, W), layers=(mb.F,))
    crop = (-0.5, -0.5, (W if rotated else L) + 0.5, (L if rotated else W) + 0.5)
    return b.snapshot(), crop


@pytest.mark.parametrize("rotated", [False, True])
def test_a_plate_is_one_bar(rotated):
    """A plate between pads across its ends: the bar formula's partial inductance and
    the foil's resistance between the pads' inner edges, either way round the board."""
    snap, crop = _plate(rotated)
    port = pp.Port(pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",)))
    b = bs.extract(snap, ["GND"], [], [mb.F], crop, [port.plus, port.minus], [1e3], 0.25,
                   0.25, refs={"GND": port.minus})
    z = pp.circuit(b, [], [port])[0].z[0, 0]
    t = snap.stackup.copper[0].thickness_mm * MM
    run = 9.0 * MM                       # between the pads' inner edges
    bar = np.array([0, 0, 0, run, 2 * MM, t])
    assert z.imag / (2 * math.pi * 1e3) == pytest.approx(ind.exact(bar, bar), rel=0.02)
    assert z.real == pytest.approx(pp.RHO_CU * run / (2 * MM * t), rel=0.03)


def _strip(length, w=2.0, h=0.2, pw=2.5):
    b = mb.Board("strip", mb.stackup(diel=(h, 1.0, 0.2)))
    b.zone("GND", mb.F, box(0, -w / 2, length, w / 2))
    b.zone("GND", mb.IN1, box(-0.5, -pw, length + 0.5, pw))
    b.pad("P", "1", "GND", box(0, -w / 2, 0.4, w / 2), layers=(mb.F,))
    b.pad("P", "2", "GND", box(0, -w / 2, 0.4, w / 2), layers=(mb.IN1,))
    b.via("GND", length - 0.2, 0.0, 0.3, 0.6, layers=(mb.F, mb.IN1))
    return b.snapshot(), [mb.F, mb.IN1], (-0.6, -pw - 0.1, length + 0.6, pw + 0.1)


def _strip_mesh(length, h_fine, h_max, slices=1):
    snap, layers, crop = _strip(length)
    t = [pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",))]
    return bm.build(snap, ["GND"], [], layers, crop, t, h_fine, h_max, slices=slices)


def _per_mm(h_fine, h_max, slices=1, lengths=(4.0, 8.0), f=1e8):
    out = {}
    for length in lengths:
        snap, layers, crop = _strip(length)
        port = pp.Port(pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",)))
        b = bs.extract(snap, ["GND"], [], layers, crop, [port.plus, port.minus], [f],
                       h_fine, h_max, refs={"GND": port.minus}, slices=slices)
        out[length] = pp.circuit(b, [], [port])[0].z[0, 0]
    per = (out[lengths[1]] - out[lengths[0]]) / (lengths[1] - lengths[0])
    return per.imag / (2 * math.pi * f) * 1e9, per.real * 1e3


def test_a_graded_mesh_agrees_with_a_uniform_one():
    """Fine cells along the strip's edges and coarse ones elsewhere give the uniform
    grid's microstrip: the jogs at the 2:1 steps keep every loop closed (without them
    the graded mesh came out 20 % low)."""
    l_uni, r_uni = _per_mm(0.2, 0.2)
    l_grd, r_grd = _per_mm(0.2, 0.8)
    assert l_grd == pytest.approx(l_uni, rel=0.01)
    assert r_grd == pytest.approx(r_uni, rel=0.03)


def test_slices_crowd_the_current_to_the_facing_faces():
    """Through the thickness the loop's current moves to the faces of the strip and the
    plane that face each other: less inductance, more resistance at 100 MHz; and the
    far couplings' expansion in the slices' heights agrees with coupling every pair
    slice by slice."""
    l1, r1 = _per_mm(0.25, 0.25)
    l3, r3 = _per_mm(0.25, 0.25, slices=3)
    assert l3 < l1 * 0.995 and r3 > r1 * 1.5
    saved = bs.SLICE_NEAR_MM
    try:
        bs.SLICE_NEAR_MM = 50.0
        l3x, r3x = _per_mm(0.25, 0.25, slices=3)
    finally:
        bs.SLICE_NEAR_MM = saved
    assert l3 == pytest.approx(l3x, rel=2e-3)
    assert r3 == pytest.approx(r3x, rel=0.02)


def test_a_track_on_half_a_cell_keeps_its_width():
    """Bars along the copper's edge take its true width: a 0.3 mm track on 0.2 mm cells
    has its foil's resistance, wherever the grid falls."""
    for y0 in (0.0, 0.05, 0.1):
        b = mb.Board("track", mb.stackup())
        b.zone("N", mb.F, box(0, y0, 10, y0 + 0.3))
        b.pad("P", "1", "N", box(0, y0, 0.5, y0 + 0.3), layers=(mb.F,))
        b.pad("P", "2", "N", box(9.5, y0, 10, y0 + 0.3), layers=(mb.F,))
        port = pp.Port(pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",)))
        out = bs.extract(b.snapshot(), ["N"], [], [mb.F], (-0.5, -0.5, 10.5, 1.0),
                         [port.plus, port.minus], [1e3], 0.2, 0.2, refs={"N": port.minus})
        z = pp.circuit(out, [], [port])[0].z[0, 0]
        r_dc = pp.RHO_CU * 9.2e-3 / (0.3e-3 * 35e-6)
        assert z.real == pytest.approx(r_dc, rel=0.08), y0



def test_the_current_density_map_covers_all_the_copper():
    """A narrow track makes the finest cells finer than the rest's (0.075 against
    0.15 mm): the map's grid follows the finest cell, so no row or column of it between
    the plate's cells is left empty over the copper."""
    from kipi.loop import fields as lf
    b = mb.Board("plate", mb.stackup())
    plate = box(0, 0, 6, 3)
    b.zone("GND", mb.F, plate)
    b.track("GND", mb.F, 0.2, (6.0, 1.5), (9.0, 1.5))
    b.pad("P", "1", "GND", box(0, 1, 0.5, 2), layers=(mb.F,))
    b.pad("P", "2", "GND", box(8.5, 1.4, 9.0, 1.6), layers=(mb.F,))
    port = pp.Port(pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",)))
    snap = b.snapshot()
    out = bs.extract(snap, ["GND"], [], [mb.F], (-0.5, -0.5, 9.5, 3.5),
                     [port.plus, port.minus], [1e6], 0.15, 0.2, refs={"GND": port.minus})
    assert set(np.round(out.size, 6)) == {0.075, 0.15}
    res = pp.circuit(out, [], [port])
    m = lf.maps(out, res, ["P"], {c.id: (c.z_bottom_mm, c.z_top_mm)
                                  for c in snap.stackup.copper})[0]
    ix, iy = np.meshgrid(np.arange(m.nx), np.arange(m.ny))
    x, y = m.x0 + ix.ravel() * m.d, m.y0 + iy.ravel() * m.d
    inside = (x > 0.5) & (x < 5.5) & (y > 0.5) & (y < 2.5)        # well inside the plate
    assert inside.sum() > 100
    assert np.isfinite(m.magnitude[inside]).all()

def test_the_mesh_matrix_in_a_file_gives_the_same_impedances(monkeypatch, tmp_path):
    """With room on the disk the mesh matrix is a file (the memory check counts only the
    factors then); without, it is in memory. The impedances are the same, and the file
    is gone afterwards."""
    import sys
    from pathlib import Path
    sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "helpers")]
    from noise_boards import buck_board
    from test_loop_peec import _buck_loop

    from kipi.loop import peec as pp
    from kipi.loop.bars import solve as bs
    from kipi.loop.solver import build_mesh, estimate_size
    snap = buck_board()
    setup = _buck_loop(snap)
    mesh, plan, _model = build_mesh(snap, setup)
    net_of = {t: next(iter({p.net for p in pp._pads(snap, t)})) for t in plan.terminals}
    made = []
    real = bs._Scratch.__init__

    def spy(self):
        real(self)
        made.append(self.folder)
    monkeypatch.setattr(bs._Scratch, "__init__", spy)
    monkeypatch.setattr(bs, "_scratch_dir", lambda: str(tmp_path))
    z = {}
    for room in (1e15, 0.0):
        monkeypatch.setattr(bs, "_disk_free", lambda room=room: room)
        z[room] = bs.solve(mesh, plan.terminals, net_of, [1e5, 1e8])[2]
    assert len(made) == 1 and not made[0].exists()
    for f in (1e5, 1e8):
        assert np.allclose(z[1e15][f], z[0.0][f], rtol=1e-9, atol=0)
    est = estimate_size(snap, setup)
    pm, _first, _count = bs._positions(mesh)
    assert est.bars == len(mesh.r) and est.mesh_currents == bs.mesh_count(pm)
    assert est.need > 0 and "bars" in est.text()
    setup.loop.engine = "pypeec"
    assert estimate_size(snap, setup) is None




def test_a_failed_solve_deletes_its_file_too(monkeypatch, tmp_path):
    """A solve that fails with the mesh matrix in a file (no room left on the disk, a
    stop) deletes that file all the same, though the failed calls still view it."""
    sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "helpers")]
    from noise_boards import buck_board
    from test_loop_peec import _buck_loop

    from kipi.loop.solver import build_mesh
    snap = buck_board()
    mesh, plan, _model = build_mesh(snap, _buck_loop(snap))
    net_of = {t: next(iter({p.net for p in pp._pads(snap, t)})) for t in plan.terminals}
    monkeypatch.setattr(bs, "_scratch_dir", lambda: str(tmp_path))
    monkeypatch.setattr(bs, "_disk_free", lambda: 1e15)

    def fails(mesh, M, Ip, MtLM, LIp, freqs, log, progress):
        rows = MtLM[: len(MtLM) // 2]       # a view of the file, as the factor takes
        raise OSError(28, "No space left on device", rows.shape)
    monkeypatch.setattr(bs, "_direct", fails)
    with pytest.raises(OSError):
        bs.solve(mesh, plan.terminals, net_of, [1e5])
    assert not list(tmp_path.glob("kipi-bars-*"))

def test_a_new_solve_deletes_the_scratch_earlier_ones_left(monkeypatch, tmp_path):
    """A process that died in a solve leaves its mesh matrix's file behind: the next
    solve deletes the old folders, not one a solve running now may still be writing."""
    import os
    import time
    monkeypatch.setattr(bs, "_scratch_dir", lambda: str(tmp_path))
    old, young = tmp_path / "kipi-bars-old", tmp_path / "kipi-bars-young"
    for d in (old, young):
        d.mkdir()
        (d / "m0.bin").write_bytes(b"0" * 16)
    past = time.time() - 2 * bs.STALE_SCRATCH_S
    os.utime(old, (past, past))
    other = tmp_path / "kipi-20261210.log"
    other.write_text("kept")
    bs._sweep_scratch(tmp_path)
    assert not old.exists() and young.exists() and other.exists()

def test_the_pads_outline_not_the_cells_sets_where_the_current_starts():
    """A pad is one node at one potential: the bars out of it start at its outline, not
    at the cell centres inside it, so coarse and fine cells give the same plate."""
    L, W, pw = 10.0, 2.0, 0.65                    # pad edges off the cells' grid
    b = mb.Board("plate", mb.stackup())
    b.zone("GND", mb.F, box(0, 0, L, W))
    b.pad("P", "1", "GND", box(0, 0, pw, W), layers=(mb.F,))
    b.pad("P", "2", "GND", box(L - pw, 0, L, W), layers=(mb.F,))
    snap = b.snapshot()
    port = pp.Port(pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",)))
    z = []
    for h in (0.5, 0.125):
        r = bs.extract(snap, ["GND"], [], [mb.F], (-0.5, -0.5, L + 0.5, W + 0.5),
                       [port.plus, port.minus], [1e3], h, h, refs={"GND": port.minus})
        z.append(pp.circuit(r, [], [port])[0].z[0, 0])
    assert z[0].imag == pytest.approx(z[1].imag, rel=0.01)
    assert z[0].real == pytest.approx(z[1].real, rel=0.01)


def test_the_preconditioned_solve_matches_the_lu_and_falls_back_to_it(monkeypatch):
    """GMRES on the Cholesky factor of R + ωL gives the LU's impedances from far below
    to far above the frequency where ωL meets R; where it fails, the LU takes over."""
    import sys
    from pathlib import Path
    sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "helpers")]
    from noise_boards import buck_board
    from test_loop_peec import _buck_loop

    from kipi.loop import peec as pp
    from kipi.loop.solver import build_mesh
    snap = buck_board()
    mesh, plan, _model = build_mesh(snap, _buck_loop(snap))
    net_of = {t: next(iter({p.net for p in pp._pads(snap, t)})) for t in plan.terminals}
    freqs = [1e3, 1e5, 1e6, 1e8, 1e9]
    logged = []
    z = bs.solve(mesh, plan.terminals, net_of, freqs, log=logged.append)[2]
    assert any("by GMRES" in line and "LU" not in line for line in logged)

    def fail(*_a, **_k):
        raise np.linalg.LinAlgError("not positive definite")
    monkeypatch.setattr(bs, "_Cholesky", fail)
    logged.clear()
    z_lu = bs.solve(mesh, plan.terminals, net_of, freqs, log=logged.append)[2]
    assert any("by LU" in line for line in logged)
    for f in freqs:
        assert np.abs(z[f] - z_lu[f]).max() <= 1e-8 * np.abs(z_lu[f]).max()


def test_a_narrow_track_refines_its_own_layer_only():
    """A track too narrow for the finest cells gets finer ones along it on its own
    layer; the plane under it takes the track's edges as any of the loop's, not its
    cells: the return current spreads over the gap between them."""
    b = mb.Board("narrow", mb.stackup(diel=(0.3, 1.0, 0.2)))
    b.zone("GND", mb.IN1, box(-1, -3, 11, 3))
    b.track("GND", mb.F, 0.2, (0.0, 0.0), (10.0, 0.0))
    b.pad("P", "1", "GND", box(0, -0.1, 0.3, 0.1), layers=(mb.F,))
    b.pad("P", "2", "GND", box(0, -0.1, 0.3, 0.1), layers=(mb.IN1,))
    b.via("GND", 9.9, 0.0, 0.1, 0.2, layers=(mb.F, mb.IN1))
    t = [pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",))]
    mesh = bm.build(b.snapshot(), ["GND"], [], [mb.F, mb.IN1], (-1.2, -3.2, 11.2, 3.2), t,
                    0.25, 2.0)
    top = mesh.cell_layer == mb.F
    assert mesh.cell_size[top].min() < 0.13            # 0.2 mm over two cells, near enough
    assert mesh.cell_size[~top].min() == pytest.approx(0.25)
    assert mesh.cell_size.max() <= 2.0


def test_the_cells_grow_with_the_distance_through_the_layers():
    """The plane's cells under the loop's copper on another layer are graded by their
    distance in space from its edges: a thicker gap makes coarser cells, a thin core as
    fine ones as the copper above."""
    counts = {}
    for h in (0.1, 2.0):
        b = mb.Board("gap", mb.stackup(diel=(h, 1.0, 0.2)))
        b.zone("GND", mb.F, box(0, -1, 10, 1))
        b.zone("GND", mb.IN1, box(-1, -6, 11, 6))
        b.pad("P", "1", "GND", box(0, -1, 0.4, 1), layers=(mb.F,))
        b.pad("P", "2", "GND", box(0, -1, 0.4, 1), layers=(mb.IN1,))
        b.via("GND", 9.8, 0.0, 0.3, 0.6, layers=(mb.F, mb.IN1))
        t = [pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",))]
        mesh = bm.build(b.snapshot(), ["GND"], [], [mb.F, mb.IN1], (-1.2, -6.2, 11.2, 6.2),
                        t, 0.25, 2.0)
        plane = mesh.cell_layer == mb.IN1
        counts[h] = int((mesh.cell_size[plane] < 0.3).sum())
    assert counts[2.0] < 0.7 * counts[0.1]


def test_the_mesh_matrix_in_single_precision_keeps_the_impedances(monkeypatch):
    """The mesh matrix summed in double and kept in single for the solves (half the
    memory; its products summed in double) gives the double matrix's impedances."""
    sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "helpers")]
    from noise_boards import buck_board
    from test_loop_peec import _buck_loop

    from kipi.loop.solver import build_mesh
    snap = buck_board()
    mesh, plan, _model = build_mesh(snap, _buck_loop(snap))
    net_of = {t: next(iter({p.net for p in pp._pads(snap, t)})) for t in plan.terminals}
    z = {}
    for single in (False, True):
        monkeypatch.setattr(bs, "SINGLE_MESH_MATRIX", single)
        z[single] = bs.solve(mesh, plan.terminals, net_of, [1e5, 1e8])[2]
    for f in (1e5, 1e8):
        assert np.allclose(z[True][f], z[False][f], rtol=1e-5, atol=0)


def test_the_memory_need_counts_the_mesh_matrix_in_a_file():
    """GMRES reads the whole mesh matrix at every step: in a file, it still has to fit
    in memory with the factor, or every step reads the disk."""
    mesh = bm.BarMesh(np.zeros((1, 6)), np.zeros(1, int), np.ones(1), np.zeros(1, int),
                      np.ones(1, int), 2, np.zeros(1, int), ["N"])
    m = 10_000
    need, _ = bs.memory_need(mesh, np.ones(1, int), m)
    assert need > 8.0 * m * m


def test_a_faster_accuracy_makes_a_coarser_mesh_near_the_accurate_one():
    """Accuracy "fast" grows the cells four times as fast away from the loop's copper:
    fewer mesh currents, and the loop's inductance within a few per cent."""
    sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "helpers")]
    from noise_boards import buck_board
    from test_loop_peec import _buck_loop

    from kipi.loop.solver import build_mesh
    snap = buck_board()
    setup = _buck_loop(snap)
    out = {}
    for acc in ("accurate", "fast"):
        setup.loop.accuracy = acc
        mesh, plan, _model = build_mesh(snap, setup)
        net_of = {t: next(iter({p.net for p in pp._pads(snap, t)})) for t in plan.terminals}
        z = bs.solve(mesh, plan.terminals, net_of, [1e7])[2][1e7]
        pm, _first, _count = bs._positions(mesh)
        out[acc] = (bs.mesh_count(pm), np.diag(z).imag)
    assert out["fast"][0] < 0.9 * out["accurate"][0]
    assert np.allclose(out["fast"][1], out["accurate"][1], rtol=0.06)
