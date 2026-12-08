"""The hot loop solved with PyPEEC (kipi.noise.peec): a shorted microstrip against the
quasi-TEM formula, the gap between nets the cells must stay under, and a buck's Noise solve
with the PEEC loop solver, its current density in the fields menu and saved with the
results."""

import math
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pypeec")

from shapely.geometry import box  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples" / "validation"))
import make_boards as mb  # noqa: E402
from kipi.noise.peec import port as pp  # noqa: E402
from kipi.noise.report import load_results, save_results  # noqa: E402
from kipi.noise.solver import solve_noise  # noqa: E402
from kipi.noise.viz import field_choices, field_overlay  # noqa: E402
from noise_boards import buck_board  # noqa: E402
from test_noise_solve import _setup  # noqa: E402


def _hammerstad_nh_per_mm(w, h, t):
    """Quasi-TEM microstrip in air (Hammerstad, Wheeler's thickness correction): Z0 / c."""
    dw = t / math.pi * (1 + math.log(4 * math.e / math.sqrt(
        (t / h) ** 2 + (1 / math.pi / (w / t + 1.1)) ** 2)))
    u = (w + dw) / h
    z0 = 120 * math.pi / (u + 1.393 + 0.667 * math.log(u + 1.444))
    return z0 / 299792458.0 * 1e6


def _strip(length, w=2.0, h=0.2):
    """A strip on F.Cu over the In1.Cu plane, shorted to it by vias at the far end; the
    port between the strip's near end and the plane under it."""
    b = mb.Board("strip", mb.stackup(diel=(h, 1.0, 0.2)))
    b.zone("GND", mb.F, box(0, -w / 2, length, w / 2))
    b.zone("GND", mb.IN1, box(-1, -4, length + 1, 4))
    b.pad("P", "1", "GND", box(0, -w / 2, 0.4, w / 2), layers=(mb.F,))
    b.pad("P", "2", "GND", box(0, -w / 2, 0.4, w / 2), layers=(mb.IN1,))
    for y in (-0.6, 0.0, 0.6):
        b.via("GND", length - 0.2, y, 0.3, 0.6, layers=(mb.F, mb.IN1))
    return b.snapshot(), [mb.F, mb.IN1], (-1.2, -4.2, length + 1.2, 4.2)


def test_shorted_microstrip_matches_hammerstad():
    """L' from two lengths (the ends cancel) within 10 % of the formula at 0.25 mm cells;
    at low frequency the plane current spreads out and L' is higher."""
    out = {}
    for length in (10.0, 20.0):
        snap, layers, crop = _strip(length)
        port = pp.Port(pp.Terminal("P", ("1",)), pp.Terminal("P", ("2",)))
        b = pp.extract(snap, ["GND"], layers, crop, [port.plus, port.minus], [1e3, 1e8],
                       dxy=0.25, refs={"GND": port.minus})
        out[length] = [r.z.imag / (2 * math.pi * r.f) * 1e9 for r in pp.circuit(b, [], port)]
    per_lf, per_hf = [(out[20.0][i] - out[10.0][i]) / 10.0 for i in (0, 1)]
    assert per_hf == pytest.approx(_hammerstad_nh_per_mm(2.0, 0.2, 0.035), rel=0.10)
    assert per_lf > per_hf * 1.3


def test_min_clearance():
    """The smallest gap between two nets' copper on a layer."""
    b = mb.Board("gap", mb.stackup())
    b.zone("A", mb.F, box(0, 0, 2, 2))
    b.zone("B", mb.F, box(2.15, 0, 4, 2))
    snap = b.snapshot()
    assert pp.min_clearance(snap, ["A", "B"], [mb.F], (-1, -1, 5, 3)) == pytest.approx(0.15)


def test_noise_solve_with_peec_loop(tmp_path):
    snap = buck_board()
    setup = _setup(snap)
    setup.noise.loop_solver = "peec"
    setup.noise.peec_cell_mm = 0.25
    r = solve_noise(snap, setup, "U1 buck")
    h = r.hot_loops[0]
    assert h.peec is not None, h.notes
    assert h.loop_l_h > 0 and h.loop_l_fast_h is not None
    assert h.loop_l_h == pytest.approx(h.peec.l_h(h.f_ring_hz), rel=0.05)
    assert any("PEEC" in line for line in r.summary_lines())
    # From the DC current spreading out to the loop's HF value.
    ls = [z.imag / (2 * math.pi * f) for f, z in zip(h.peec.freqs, h.peec.z)]
    assert ls[0] >= ls[-1] > 0
    # Its current density is a field to show.
    choices = field_choices(r, "J")
    assert choices
    ov = field_overlay(r, "J", [choices[-1][0]])
    assert ov is not None and np.isfinite(ov.magnitude).any()
    assert ov.points.shape == (ov.nx * ov.ny, 3)
    # Saved and reopened with the results.
    path = save_results(tmp_path / "noise.kipi-results", {"U1 buck": r}, "buck", setup)
    back = load_results(path)["results"]["U1 buck"].hot_loops[0]
    assert back.peec is not None and back.peec.l_h() == pytest.approx(h.peec.l_h())


def test_fast_loop_solver_is_the_default():
    snap = buck_board()
    setup = _setup(snap)
    assert setup.noise.loop_solver == "fast"
    h = solve_noise(snap, setup, "U1 buck").hot_loops[0]
    assert h.peec is None and h.loop_l_fast_h is None
