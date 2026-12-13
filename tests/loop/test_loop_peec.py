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
from kipi.loop.solver import (LoopError, caps_in_loop, plan_loop,  # noqa: E402
                               solve_loop)
from kipi.loop.viz import (field_choices, field_overlay, loop_markers,  # noqa: E402
                           region_overlay)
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
    # Both layers at one frequency: each at its own height, the rows of the two maps
    # apart (two empty rows between them).
    f = r.solved_freqs[-1]
    both = [m.key for m in r.maps if m.f_hz == f]
    ov2 = field_overlay(r, both)
    zs = sorted({m.z_mm for m in r.maps if m.f_hz == f})
    assert len(zs) == 2 and sorted(set(ov2.points[:, 2])) == zs
    assert ov2.ny == 2 * ov.ny + 2


def test_bottom_layers_are_drawn_under_the_board():
    from kipi.loop.fields import DRAW_GAP_MM, draw_heights
    faces = {0: (1.565, 1.6), 1: (1.465, 1.5), 2: (0.1, 0.135), 31: (0.0, 0.035)}
    z = draw_heights(faces)
    assert z[0] == pytest.approx(1.6 + DRAW_GAP_MM)          # F.Cu: over its top
    assert z[1] == pytest.approx(1.5 + DRAW_GAP_MM)          # In1.Cu: upper half
    assert z[2] == pytest.approx(0.1 - DRAW_GAP_MM)          # In2.Cu: lower half
    assert z[31] == pytest.approx(-DRAW_GAP_MM)              # B.Cu: under the board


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


def _hairpin_board():
    """A two-pin through-hole header J2 whose pins are joined by a 0.2 mm hairpin track on
    In1.Cu: 20 mm down from each pin, 2.5 mm across, with 45° corners."""
    from kipi.core.model.board import Footprint, Net, Pad, Poly, Track
    from synthetic import F, IN1, make_board, rect, square
    snap = make_board()
    snap.nets = [Net(0, ""), Net(1, "LOOP")]
    pads = [Pad(f"J2.{n}", "LOOP", "J2", n, (x, 5.0), "pth", (1.0, 1.0),
                shapes={F: [Poly(square(x, 5.0, 1.7))], IN1: [Poly(square(x, 5.0, 1.7))]})
            for n, x in (("1", 5.0), ("2", 7.5))]
    snap.pads = pads
    snap.footprints = [Footprint("fJ2", "J2", "CONN", (5.0, 5.0), "top", ["J2.1", "J2.2"])]
    snap.tracks = [Track("LOOP", IN1, 0.2, a, b) for a, b in (
        ((5.0, 5.0), (5.0, 24.5)), ((5.0, 24.5), (5.5, 25.0)), ((5.5, 25.0), (7.0, 25.0)),
        ((7.0, 25.0), (7.5, 24.5)), ((7.5, 24.5), (7.5, 5.0)))]
    snap.vias, snap.zones = [], []
    snap.outline = [Poly(rect(0, 0, 15, 30))]
    snap.invalidate_index()
    return snap


def test_a_hairpin_beyond_the_margin_is_taken_in_whole():
    # The track runs 20 mm from the pads, far beyond the margin: the modelled area grows to
    # take it in, the cells along the 0.2 mm track shrink to two across it (only there:
    # elsewhere they stay at the layers' 0.2 mm spacing), and the through-hole pads'
    # barrels join F.Cu to In1.Cu. A cut-open or broken-up loop fails in PyPEEC.
    from kipi.dc.pi.model import PISetup
    snap = _hairpin_board()
    setup = PISetup()
    setup.loop.probes = [LoopProbe("hairpin", PinRef("J2", "LOOP", ["1"]),
                                   PinRef("J2", "LOOP", ["2"]))]
    setup.loop.layers, setup.loop.margin_mm = ["F.Cu", "In1.Cu"], 2.0
    setup.loop.f_start_hz, setup.loop.f_stop_hz = 1e5, 1e6
    r = solve_loop(snap, setup)
    notes = " ".join(r.notes)
    assert "grows to" in notes and "narrowest trace is 0.2 mm" in notes
    assert r.cell_mm == pytest.approx(0.2)
    # 43 mm of 0.2 mm x 17.5 µm copper; a 20 x 2.5 mm loop of it: about 33 nH by formula
    r_dc = 1.72e-8 * 43e-3 / (0.2e-3 * 17.5e-6)
    assert r.r_ohm(0, 1e5) == pytest.approx(r_dc, rel=0.15)
    assert 25e-9 < r.l_h(0, 1e5) < 40e-9


def test_a_net_cut_in_two_by_the_modelled_area_says_so():
    from synthetic import IN1
    snap = _hairpin_board()
    t1, t2 = pp.Terminal("J2", ("1",), "LOOP"), pp.Terminal("J2", ("2",), "LOOP")
    with pytest.raises(pp.SplitCopper, match="does not join"):
        pp.extract(snap, ["LOOP"], [IN1], (3.0, 3.0, 10.0, 10.0), [t1, t2], [1e5], dxy=0.1)


def test_a_plane_over_the_loop_carries_eddy_currents():
    # A ground plane on F.Cu, 0.2 mm over a hairpin on In1.Cu, with no terminal on it: its
    # eddy currents lower the loop's inductance as the frequency goes up, and raise its
    # resistance. Without other nets' copper, the plane is not there.
    from kipi.core.model.board import Net, Poly, Zone
    from kipi.dc.pi.model import PISetup
    from synthetic import F, rect
    snap = _hairpin_board()
    snap.nets.append(Net(2, "GND"))
    snap.zones = [Zone("zg", "GND", "", 0, filled={F: [Poly(rect(2, 8, 10.5, 27))]})]
    snap.invalidate_index()
    setup = PISetup()
    setup.loop.probes = [LoopProbe("hairpin", PinRef("J2", "LOOP", ["1"]),
                                   PinRef("J2", "LOOP", ["2"]))]
    setup.loop.layers, setup.loop.margin_mm = ["F.Cu", "In1.Cu"], 1.0
    setup.loop.f_start_hz, setup.loop.f_stop_hz = 1e4, 1e7
    with_plane = solve_loop(snap, setup)
    setup.loop.others = False
    without = solve_loop(snap, setup)
    assert "GND" in " ".join(with_plane.notes)
    lo, hi = 1e4, 1e7
    assert without.l_h(0, hi) == pytest.approx(without.l_h(0, lo), rel=0.05)
    assert with_plane.l_h(0, lo) == pytest.approx(without.l_h(0, lo), rel=0.1)
    assert with_plane.l_h(0, hi) < 0.75 * without.l_h(0, hi)
    assert with_plane.r_ohm(0, hi) > without.r_ohm(0, hi)


def test_nothing_closing_the_loop_is_an_error():
    """A probe across two nets with no part or capacitor between them would be an open
    loop (a 1e12 Ω result): the solve says why instead."""
    snap = buck_board()
    setup = _buck_loop(snap)
    setup.loop.parts.clear()
    setup.loop.caps = False
    with pytest.raises(LoopError, match="Nothing closes the loop"):
        solve_loop(snap, setup)
    setup.loop.caps = True
    setup.loop.cap_radius_mm = 0.01
    with pytest.raises(LoopError, match="Capacitors tab"):
        solve_loop(snap, setup)


def test_an_open_loop_is_an_error():
    """Parts in the setup that do not join the probe's two nets leave its loop open (a
    1e8 Ω result and a meaningless L): the plan says which net the probe cannot reach."""
    snap = buck_board()
    setup = _buck_loop(snap)
    plan_loop(snap, setup)                                  # closed: HS, C1, probe
    # Without C1 nothing joins GND back to SW: the high side only reaches VIN.
    setup.loop.caps = False
    with pytest.raises(LoopError, match="Probe LS: the loop is open, nothing joins SW to "
                                        "GND; SW reaches only VIN"):
        plan_loop(snap, setup)
    # Across the inductor (SW to VOUT) with only the high side: GND is not one of the
    # loop's nets, so neither C1 nor C2 is taken in, and nothing reaches VOUT.
    setup.loop.caps = True
    setup.loop.probes[0] = LoopProbe("L", PinRef("U1", "SW", ["3"]),
                                     PinRef("L1", "VOUT", ["2"]))
    assert not [c for c in caps_in_loop(snap, setup) if c.in_loop]
    with pytest.raises(LoopError, match="nothing joins SW to VOUT; SW reaches only VIN"):
        plan_loop(snap, setup)


def test_the_capacitors_in_the_loop_are_previewed():
    """The setup panel's list of the capacitors in the loop is the solve's own: as the
    distance shrinks they drop out, each with how far it is; a layer not modelled is said."""
    snap = buck_board()
    setup = _buck_loop(snap)
    planned = sorted(k.name for k in plan_loop(snap, setup).parts
                     if k.name not in {p.name for p in setup.loop.parts})
    shown = caps_in_loop(snap, setup)
    assert planned and sorted(c.ref for c in shown if c.in_loop) == planned
    setup.loop.cap_radius_mm = 0.01
    far = caps_in_loop(snap, setup)
    assert {c.ref for c in far} == set(planned)
    assert all(c.why == "far" and c.distance_mm > 0.01 for c in far)
    setup.loop.caps = False
    assert caps_in_loop(snap, setup) == []


def test_the_fixed_grid_agrees_with_the_adaptive_bars(buck):
    snap, _setup_, r = buck
    setup = _buck_loop(snap)
    setup.loop.engine = "bars_fixed"
    setup.loop.cell_mm = 0.25
    setup.loop.points_per_decade = 4
    f = solve_loop(snap, setup)
    assert any("fixed grid" in line for line in f.summary_lines())
    assert f.l_h(0, 1e8) == pytest.approx(r.l_h(0, 1e8), rel=0.05)


def test_the_area_solved_is_previewed(buck):
    snap, setup, r = buck
    ov = region_overlay(snap, setup)
    assert ov is not None and "Area solved" in ov.note
    (path,) = ov.loops
    assert path.segments.shape == (4 * len(r.layers), 2, 3)
    setup2 = _buck_loop(snap)
    setup2.loop.probes.clear()
    assert region_overlay(snap, setup2) is None


def test_pads_on_a_layer_left_out():
    """A capacitor on a layer the loop does not model is left out with a note (it has no
    copper in the solve), and a probe there is an error before the solve."""
    snap = buck_board()
    for p in snap.pads:
        if p.footprint == "C1":
            p.shapes = {34: p.shapes[3]}                       # C1 on B.Cu
    setup = _buck_loop(snap)
    setup.loop.layers = ["F.Cu", "In1.Cu"]
    # C1 alone closed the loop: left out, the loop is open, and the error says why.
    with pytest.raises(LoopError, match="the loop is open.*C1 is on B.Cu, which the loop "
                                        "does not model: left out"):
        plan_loop(snap, setup)
    hs2 = DcLink("U1 LS", PinRef("U1", "SW", ["3"]), PinRef("U1", "GND", ["2"]), 0.01)
    setup.loop.parts.append(LoopPart(hs2))                # closed again without C1
    plan = plan_loop(snap, setup)
    assert "C1" not in [k.name for k in plan.parts]
    assert any(n.startswith("C1 is on B.Cu") for n in plan.notes)
    setup.loop.parts.pop()
    setup.loop.layers = []                    # the layers the pads are on: C1 is in
    assert "C1" in [k.name for k in plan_loop(snap, setup).parts]
    setup.loop.layers = ["In1.Cu"]
    with pytest.raises(LoopError, match="Probe LS: its pads are on F.Cu"):
        plan_loop(snap, setup)


def test_the_area_grows_only_as_far_as_the_loop_needs():
    """A plane on the loop's net that the hairpin runs into (100 mm of it) joins the pads
    too: the modelled area grows to where the plane joins the hairpin, not over all of it."""
    from kipi.core.model.board import Poly, Zone
    from kipi.dc.pi.model import PISetup
    from synthetic import IN1, rect
    snap = _hairpin_board()
    snap.zones = [Zone("zp", "LOOP", "", 0, filled={IN1: [Poly(rect(-20, 24.8, 40, 120))]})]
    snap.invalidate_index()
    setup = PISetup()
    setup.loop.probes = [LoopProbe("hairpin", PinRef("J2", "LOOP", ["1"]),
                                   PinRef("J2", "LOOP", ["2"]))]
    setup.loop.layers, setup.loop.margin_mm = ["F.Cu", "In1.Cu"], 2.0
    crop = plan_loop(snap, setup).crop
    assert 24.5 < crop[3] < 28.0                  # the old, whole-plane growth: 121 mm
    assert crop[2] - crop[0] < 45.0


def test_the_area_edges_move_by_hand():
    """Each edge of the area moves by hand after the automatic growth, out or in; an edge
    cutting the hairpin leaves the loop open, which the plan says and the solve refuses.
    The edges are saved with the setup."""
    from kipi.dc.pi.model import PISetup
    from kipi.loop.model import loop_from_dict, loop_to_dict
    snap = _hairpin_board()
    setup = PISetup()
    setup.loop.probes = [LoopProbe("hairpin", PinRef("J2", "LOOP", ["1"]),
                                   PinRef("J2", "LOOP", ["2"]))]
    setup.loop.layers, setup.loop.margin_mm = ["F.Cu", "In1.Cu"], 2.0
    auto = plan_loop(snap, setup).crop
    setup.loop.extend_mm = [1.0, 2.0, -0.5, 0.0]           # left, right, top, bottom
    plan = plan_loop(snap, setup)
    assert plan.crop == pytest.approx((auto[0] - 1, auto[1] + 0.5, auto[2] + 2, auto[3]))
    assert not plan.cut and any("moved by hand" in n for n in plan.notes)
    setup.loop.extend_mm = [0.0, 0.0, 0.0, -10.0]          # the hairpin's end cut off
    assert plan_loop(snap, setup).cut
    with pytest.raises(LoopError, match="loop is open"):
        solve_loop(snap, setup)
    setup.loop.extend_mm = [-50.0, 0.0, 0.0, 0.0]
    with pytest.raises(LoopError, match="cross"):
        plan_loop(snap, setup)
    back = loop_from_dict(loop_to_dict(setup.loop), lambda d: d, lambda d, _p: d)
    assert back.extend_mm == [-50.0, 0.0, 0.0, 0.0]
    assert loop_from_dict({}, None, None).extend_mm == [0.0, 0.0, 0.0, 0.0]
