"""Loop impedance mode without PyPEEC: the setup's loop: block (and older files without
one), and the circuit that closes the board's N-port through the loop's parts, against a
loop solved by hand."""

import math

import numpy as np
import pytest

from kipi.dc.pi.model import FORMAT_VERSION, DcLink, PinRef, PISetup
from kipi.loop import peec as pp
from kipi.loop.model import LoopPart, LoopProbe
from kipi.loop.solver import solve_freqs, validate_loop


def _setup():
    s = PISetup()
    s.loop.parts.append(LoopPart(DcLink("Q1", PinRef("Q1", "VIN", ["5"]),
                                        PinRef("Q1", "SW", ["1", "2", "3"]), 0.0026, 0.5e-9)))
    s.loop.parts.append(LoopPart(DcLink("R9", PinRef("R9", "SW"), PinRef("R9", "GND"), 1.0),
                                 "open"))
    s.loop.probes.append(LoopProbe("Q2", PinRef("Q2", "SW", ["5"]), PinRef("Q2", "GND")))
    s.loop.layers = ["F.Cu", "In1.Cu"]
    s.loop.cell_mm = 0.1
    s.loop.accuracy = "fast"
    return s


def test_loop_block_round_trips(tmp_path):
    s = _setup()
    path = s.save(tmp_path / "board.kipi-setup.yml")
    back = PISetup.load(path)
    assert back.loop == s.loop
    q1 = back.loop.parts[0]
    assert q1.name == "Q1" and q1.state == "on" and q1.link.esl_h == pytest.approx(0.5e-9)
    assert back.loop.parts[1].state == "open"
    assert back.loop.probes[0].plus == PinRef("Q2", "SW", ["5"])
    assert "bias_a" not in s.to_dict()["loop"]["parts"][0]["link"]
    # Its pins count as the setup's, for the nets and parts in scope.
    assert {"VIN", "SW", "GND"} <= s.pin_nets()
    assert {"Q1", "Q2"} <= s.part_refs()


def test_a_file_without_a_loop_block_loads_with_the_defaults():
    d = PISetup().to_dict()
    del d["loop"]
    d["format_version"] = 2
    s = PISetup.from_dict(d)
    assert s.loop.parts == [] and s.loop.probes == []
    assert s.loop.f_start_hz == 1e5 and s.loop.f_stop_hz == 1e8
    assert s.loop.accuracy == "accurate"
    # The block is new keys only: files keep their format version, so older KiPIs still
    # open them (and ignore it).
    assert FORMAT_VERSION == 2


def test_part_states():
    k = _setup().loop.parts[0]
    w = 2 * math.pi * 1e6
    assert k.impedance(w) == pytest.approx(0.0026 + 1j * w * 0.5e-9)
    k.state = "short"
    assert k.impedance(w) == 0
    k.state = "open"
    assert k.impedance(w) is None


def test_validation():
    s = PISetup()
    assert any("probe" in e.lower() for e in validate_loop(s))
    s = _setup()
    s.loop.f_stop_hz = s.loop.f_start_hz
    assert any("stop frequency" in e for e in validate_loop(s))


def test_solve_frequencies():
    assert solve_freqs(1e5, 1e8, 1) == pytest.approx([1e5, 1e6, 1e7, 1e8])
    assert len(solve_freqs(1e5, 1e8, 40)) == 121


def _two_net_board(za, zb, m, freqs):
    """A board N-port with two nets, A (terminals a1, a2) and B (b1, b2), a1 and b1 their
    references: port a2 sees ``za``, port b2 ``zb``, coupled by ``m`` (all Ω at each f)."""
    T = pp.Terminal
    a1, a2, b1, b2 = T("A", ("1",), "A"), T("A", ("2",), "A"), T("B", ("1",), "B"), T("B", ("2",), "B")
    Z = {f: np.array([[za(f), m(f)], [m(f), zb(f)]], complex) for f in freqs}
    b = pp.Board(list(freqs), [a1, a2, b1, b2], {a1: "A", a2: "A", b1: "B", b2: "B"},
                 {"A": a1, "B": b1}, [a2, b2], Z, {}, np.zeros((0, 3)), np.zeros(0),
                 {}, (0.1, 0.1, 0.035))
    return b, (a1, a2, b1, b2)


def test_circuit_matches_a_loop_solved_by_hand():
    """1 A into a1 runs through net A to a2, the part to b2, net B back to b1: the loop
    sees both nets, the part, and the coupling between the nets twice over, against the
    current (it runs the other way in B). A second probe across the part sees the part
    alone (the first probe is open), and the matrix is reciprocal."""
    f = 1e6
    w = 2 * math.pi * f
    za, zb, zm, zx = 0.002 + 1j * w * 3e-9, 0.003 + 1j * w * 2e-9, 1j * w * 1e-9, 0.01 + 1j * w * 1e-9
    b, (a1, a2, b1, b2) = _two_net_board(lambda _f: za, lambda _f: zb, lambda _f: zm, [f])
    part = pp.Lumped("X", a2, b2, zf=lambda _f: zx)
    (r,) = pp.circuit(b, [part], [pp.Port(a1, b1), pp.Port(a2, b2)])
    assert r.z[0, 0] == pytest.approx(za + zb + zx - 2 * zm, rel=1e-6)
    assert r.z[1, 1] == pytest.approx(zx, rel=1e-6)
    assert r.z[0, 1] == pytest.approx(zx, rel=1e-6)
    assert r.z[1, 0] == pytest.approx(r.z[0, 1], rel=1e-6)
    # The probe's 1 A goes through the part.
    assert abs(r.i_parts[0, 0]) == pytest.approx(1.0, rel=1e-6)


def test_an_open_loop_reads_open():
    f = 1e6
    b, (a1, a2, b1, b2) = _two_net_board(lambda _f: 1e-3, lambda _f: 1e-3, lambda _f: 0, [f])
    (r,) = pp.circuit(b, [], [pp.Port(a1, b1)])
    assert abs(r.z[0, 0]) > 0.1 / pp.G_MIN


def test_board_z_between_solves():
    """R and L are interpolated in log f between the frequencies solved."""
    fs = [1e5, 1e7]
    b, _ = _two_net_board(lambda f: (0.001 if f < 1e6 else 0.003) + 2j * math.pi * f *
                          (4e-9 if f < 1e6 else 2e-9), lambda f: 1.0, lambda f: 0.0, fs)
    z = pp.board_z(b, 1e6)[0, 0]
    assert z.real == pytest.approx(0.002)
    assert z.imag / (2 * math.pi * 1e6) == pytest.approx(3e-9)
    assert pp.board_z(b, 1e9)[0, 0].imag / (2 * math.pi * 1e9) == pytest.approx(2e-9)


def test_workers_start_in_kicads_pythonw_venv(monkeypatch, tmp_path):
    # KiCad's plugin venv sits on pythonw.exe, and KiPI.exe reports a base KiPI.exe that
    # does not exist: the workers get KiCad's pythonw.exe and leave the faulthandler alone.
    (tmp_path / "pythonw.exe").write_bytes(b"")
    monkeypatch.setattr(pp.os, "name", "nt")
    monkeypatch.setattr(pp.sys, "executable", str(tmp_path / "venv" / "KiPI.exe"))
    monkeypatch.setattr(pp.sys, "_base_executable", str(tmp_path / "KiPI.exe"), raising=False)
    monkeypatch.delenv("PYTHONFAULTHANDLER", raising=False)
    pp._quiet_workers()
    assert pp.sys._base_executable == str(tmp_path / "pythonw.exe")
    assert pp.os.environ["PYTHONFAULTHANDLER"] == ""


def test_workers_left_alone_outside_a_venv(monkeypatch):
    monkeypatch.setattr(pp.sys, "_base_executable", pp.sys.executable, raising=False)
    monkeypatch.delenv("PYTHONFAULTHANDLER", raising=False)
    pp._quiet_workers()
    assert "PYTHONFAULTHANDLER" not in pp.os.environ
