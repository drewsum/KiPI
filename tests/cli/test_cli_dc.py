"""`kipi dc solve` and `kipi dc report` (#270) on the planes validation board (a few
seconds): the files written, the JSON summary, and an exit code that follows the
setup's requirements."""

import json

from cli_boards import copy_board, run


def tolerance(pct):
    """Give each load a tolerance of +/- ``pct`` %."""
    def edit(setup):
        for load in setup.loads:
            load.tol_pct, load.tol_min, load.tol_max = True, -pct, pct
    return edit


def test_solve_writes_results_and_report_and_passes(tmp_path):
    board = copy_board("planes", tmp_path, tolerance(5))
    setup_file = tmp_path / "planes.kipi-setup.yml"
    before = setup_file.read_bytes()
    out = tmp_path / "out"
    r = run("dc", "solve", board, "--out", out, "--no-stamp", "--csv", "--json", "-q")
    assert r.exit_code == 0, r.stderr
    s = json.loads(r.stdout)
    assert s["mode"] == "dc" and s["passed"] is True and s["errors"] == []
    assert {l["name"] for l in s["loads"]} == {"U1", "U2"}
    assert all(l["passed"] is True and l["margin_v"] > 0 for l in s["loads"])
    assert s["vias"]["passed"] is True
    files = {p.name for p in out.iterdir()}
    assert {"planes.kipi-dc-results", "planes_kipi_report.html", "planes_loads.csv"} <= files
    assert all(str(out) in f for f in s["files"])
    assert setup_file.read_bytes() == before          # the setup file is never written


def test_a_failing_load_exits_1_and_the_report_judges_it_the_same(tmp_path):
    board = copy_board("planes", tmp_path, tolerance(0.01))    # far tighter than the drop
    r = run("dc", "solve", board, "--out", tmp_path, "--no-stamp", "--no-report", "--json")
    assert r.exit_code == 1, r.stderr
    s = json.loads(r.stdout)
    assert s["passed"] is False
    assert any(l["passed"] is False for l in s["loads"])

    results = tmp_path / "planes.kipi-dc-results"
    r = run("dc", "report", board, results, "--out", tmp_path / "rep", "--no-stamp", "--json")
    assert r.exit_code == 1, r.stderr
    rep = json.loads(r.stdout)
    assert rep["passed"] is False and rep["loads"] == s["loads"]
    assert (tmp_path / "rep" / "planes_kipi_report.html").is_file()


def test_a_vrm_over_its_current_limit_exits_1(tmp_path):
    def edit(setup):
        setup.vrms[0].current_limit_a = 0.1           # it delivers 2 A
    board = copy_board("planes", tmp_path, edit)
    r = run("dc", "solve", board, "--out", tmp_path, "--no-results", "--no-report", "--json")
    assert r.exit_code == 1, r.stderr
    s = json.loads(r.stdout)
    assert s["vrms"][0]["passed"] is False and s["passed"] is False


def test_failing_vias_are_listed():
    """The via rows' verdicts are NumPy booleans: FAILs are still listed."""
    from types import SimpleNamespace

    import numpy as np

    from kipi.cli import summary
    via = SimpleNamespace(owner_id="v1", kind="via", position=(1.0, 2.0), drill_mm=0.3,
                          current=np.float64(2.0), power=0.0)
    group = SimpleNamespace(name="+1V0", result=SimpleNamespace(
        fields=SimpleNamespace(vias=[via])))
    tree = SimpleNamespace(groups={"+1V0": group}, loads=[], vrms=[], thermal=None,
                           warnings=[], solve_s=0.0)
    setup = SimpleNamespace(via_current_limit_a=1.0, thermal=None)
    s = summary.dc(tree, SimpleNamespace(pads=[]), setup)
    assert s["vias"]["passed"] is False and s["passed"] is False
    assert [v["current_a"] for v in s["vias"]["failed"]] == [2.0]


def test_nothing_judged_exits_0(tmp_path):
    def edit(setup):
        setup.via_current_limit_a = None
        for load in setup.loads:
            load.tol_min = load.tol_max = None
    board = copy_board("planes", tmp_path, edit)
    r = run("dc", "solve", board, "--out", tmp_path, "--no-results", "--no-report", "--json")
    assert r.exit_code == 0, r.stderr
    assert json.loads(r.stdout)["passed"] is None


def test_text_summary(tmp_path):
    board = copy_board("planes", tmp_path, tolerance(5))
    r = run("dc", "solve", board, "--out", tmp_path, "--no-results", "--no-report")
    assert r.exit_code == 0, r.stderr
    assert "PASS  U1" in r.stdout and r.stdout.rstrip().endswith("Overall: PASS")
    assert "Solving" in r.stderr or "==" in r.stderr        # progress goes to stderr


def test_time_stamps_by_default(tmp_path):
    board = copy_board("planes", tmp_path)
    r = run("dc", "solve", board, "--no-report", "-q")       # default: the setup's folder
    assert r.exit_code == 0, r.stderr
    saved = list(tmp_path.glob("planes_*.kipi-dc-results"))
    assert len(saved) == 1


def test_a_setup_that_cannot_solve_exits_3(tmp_path):
    def edit(setup):
        setup.vrms.clear()
    board = copy_board("planes", tmp_path, edit)
    r = run("dc", "solve", board, "--out", tmp_path, "--json", "-q")
    assert r.exit_code == 3
    s = json.loads(r.stdout)
    assert s["errors"] and s["files"] == []


def test_a_broken_or_missing_setup_exits_2(tmp_path):
    board = copy_board("planes", tmp_path)
    setup_file = tmp_path / "planes.kipi-setup.yml"
    setup_file.write_text("vrms: [unclosed\n", encoding="utf-8")
    r = run("dc", "solve", board)
    assert r.exit_code == 2 and "Could not read the setup" in r.stderr
    setup_file.unlink()
    r = run("dc", "solve", board)
    assert r.exit_code == 2 and "No setup file" in r.stderr
    r = run("dc", "solve", board, "--setup", tmp_path / "elsewhere.yml")
    assert r.exit_code == 2


def test_report_of_a_missing_or_wrong_results_file_exits_2(tmp_path):
    board = copy_board("planes", tmp_path)
    r = run("dc", "report", board, tmp_path / "none.kipi-dc-results")
    assert r.exit_code == 2
    (tmp_path / "junk.kipi-dc-results").write_bytes(b"not a zip")
    r = run("dc", "report", board, tmp_path / "junk.kipi-dc-results")
    assert r.exit_code == 2 and "Could not read the results" in r.stderr


def test_pdf_report_without_a_window(tmp_path):
    board = copy_board("planes", tmp_path)
    r = run("dc", "solve", board, "--out", tmp_path, "--no-stamp", "--no-results",
            "--format", "pdf", "--json", "-q")
    assert r.exit_code == 0, r.stderr
    pdf = tmp_path / "planes_kipi_report.pdf"
    assert json.loads(r.stdout)["files"] == [str(pdf)]
    assert pdf.read_bytes()[:5] == b"%PDF-"
