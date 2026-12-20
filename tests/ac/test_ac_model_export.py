import numpy as np
import pytest

from kipi.ac.report import write_fitted_poles, write_touchstone
from kipi.ac.solver.sweep import ACResult, ProbeCurve


def _result(rail="VRM1", probe="テストプローブ"):
    f = np.logspace(3, 8, 100)
    curve = ProbeCurve(probe, np.full(f.size, 10, complex))

    result = ACResult(
        rail=rail,
        rail_nets=["+3V3"],
        ground="GND",
        freqs=f,
        probes=[curve],
        field_freqs=f,
    )

    return result


def test_touchstone_unicode_probe(tmp_path):
    path = tmp_path / "test.s1p"
    result = _result()

    write_touchstone(path, result, result.probes[0].name)
    assert path.stat().st_size != 0

    text = path.read_text(encoding="ascii")
    lines = text.splitlines()
    assert len(lines) == result.freqs.size + 2
    assert r"\u30c6\u30b9\u30c8\u30d7\u30ed\u30fc\u30d6" in lines[0]


def test_hyperlynx_unicode_probe(tmp_path):
    path = tmp_path / "test.pls"
    result = _result()

    write_fitted_poles(path, result, result.probes[0].name)

    text = path.read_text(encoding="ascii")
    lines = text.splitlines()
    assert lines[1] == "Z 1"
    assert lines[2] == "R0: 50"
    assert r"\u30c6\u30b9\u30c8\u30d7\u30ed\u30fc\u30d6" in lines[0]


@pytest.mark.parametrize("writer", [write_touchstone, write_fitted_poles])
def test_export_unicode_rail(tmp_path, writer):
    result = _result(rail="電源", probe="U1")
    path = writer(tmp_path / "test", result, result.probes[0].name)

    lines = path.read_text(encoding="ascii").splitlines()
    assert r"rail \u96fb\u6e90, probe U1" in lines[0]
