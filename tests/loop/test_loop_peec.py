"""Loop impedance with PyPEEC (skipped without it): a shorted microstrip against the
quasi-TEM formula, the gap between nets the cells must stay under, a buck's commutation
loop solved from a probe across its low side, its current density for the 3D view, and
Coupled Noise taking its hot loop from it."""

import math
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pypeec")

from shapely.geometry import box  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples" / "validation"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "noise"))
import make_boards as mb  # noqa: E402
from kipi.dc.pi.model import DcLink, PinRef  # noqa: E402
from kipi.loop import peec as pp  # noqa: E402
from kipi.loop.model import LoopPart, LoopProbe  # noqa: E402
from kipi.loop.solver import solve_loop  # noqa: E402
from kipi.loop.viz import field_choices, field_overlay, loop_markers  # noqa: E402
from kipi.noise.solver import solve_noise  # noqa: E402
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
        out[length] = [r.z[0, 0].imag / (2 * math.pi * r.f) * 1e9
                       for r in pp.circuit(b, [], [port])]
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


def _buck_loop(snap):
    """The buck's commutation loop: U1's high side on (VIN pad to SW pad), C1 from its
    model, and a probe across the low side (SW pad to GND pad)."""
    setup = _setup(snap)
    hs = DcLink("U1 HS", PinRef("U1", "VIN", ["1"]), PinRef("U1", "SW", ["3"]), 0.01, 0.2e-9)
    setup.loop.parts.append(LoopPart(hs))
    setup.loop.probes.append(LoopProbe("LS", PinRef("U1", "SW", ["3"]),
                                       PinRef("U1", "GND", ["2"])))
    setup.loop.f_start_hz, setup.loop.f_stop_hz = 1e5, 1e8
    return setup


@pytest.fixture(scope="module")
def buck():
    snap = buck_board()
    setup = _buck_loop(snap)
    return snap, setup, solve_loop(snap, setup)


def test_buck_commutation_loop(buck):
    snap, setup, r = buck
    assert r.probes == ["LS"] and r.z.shape == (len(r.freqs), 1, 1)
    assert set(r.nets) == {"SW", "GND", "VIN"}
    assert r.layers == ["F.Cu", "In1.Cu"]
    # C1 is in the loop (C2 is on VOUT, which is not); it carries the probe's current.
    assert set(r.part_currents["LS"]) == {"U1 HS", "C1"}
    assert abs(r.part_currents["LS"]["C1"]) == pytest.approx(1.0, rel=0.05)
    # A ~4 x 4 mm loop over its plane: the board's nH plus the part's and C1's ESL; from
    # the DC current spreading out to the HF value, and above C1's ESR and the switch's
    # Rds(on).
    l_hf = r.l_h(0, 1e8)
    assert 0.6e-9 + 0.1e-9 < l_hf < 0.6e-9 + 4e-9
    assert r.l_h(0, 1e5) >= l_hf
    assert r.r_ohm(0, 1e8) > 0.01 + 0.003
    assert any("PEEC" in line for line in r.summary_lines())


def test_buck_current_density(buck):
    snap, setup, r = buck
    choices = field_choices(r)
    assert len(choices) == 2 * len(r.solved_freqs)                # two layers, each f
    ov = field_overlay(r, [choices[-1][0]])
    assert ov is not None and np.isfinite(ov.magnitude).any()
    assert ov.points.shape == (ov.nx * ov.ny, 3)
    marks = loop_markers(snap, setup, ["VIN", "SW", "GND"])
    assert {m.kind for m in marks} >= {"link", "probe", "cap"}


def test_noise_takes_the_hot_loop_from_loop_mode(buck):
    snap, setup, r = buck
    fast = solve_noise(snap, setup, "U1 buck").hot_loops[0]
    assert fast.loop_probe == "" and fast.loop_l_fast_h is None
    h = solve_noise(snap, setup, "U1 buck", loop=(r, setup)).hot_loops[0]
    assert h.loop_probe == "LS"
    assert h.loop_l_fast_h == pytest.approx(fast.loop_l_h)
    assert h.loop_l_h == pytest.approx(r.l_h(0, h.f_ring_hz), rel=0.05)
    assert h.r_loop_ohm == pytest.approx(r.r_ohm(0, h.f_ring_hz))


def test_whole_capacitor_models():
    """With the capacitance, the loop is capacitive below C1's resonance with the loop."""
    snap = buck_board()
    setup = _buck_loop(snap)
    setup.loop.cap_capacitance = True
    setup.loop.points_per_decade = 10
    r = solve_loop(snap, setup)
    z = r.zii(0)
    assert z[0].imag < 0 < z[-1].imag
    assert abs(z[0]) == pytest.approx(1 / (2 * math.pi * 1e5 * 10e-6), rel=0.05)


def test_two_probes_give_a_reciprocal_matrix():
    snap = buck_board()
    setup = _buck_loop(snap)
    setup.loop.probes.append(LoopProbe("C1", PinRef("C1", "VIN"), PinRef("C1", "GND")))
    setup.loop.points_per_decade = 4
    r = solve_loop(snap, setup)
    assert r.z.shape[1:] == (2, 2)
    assert np.allclose(r.z[:, 0, 1], r.z[:, 1, 0], rtol=1e-3, atol=1e-9)
