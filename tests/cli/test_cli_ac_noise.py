"""`kipi ac` and `kipi noise` (#270) on the validation boards, with coarse sweeps and no
board model so each solve takes seconds."""

import json

import pytest

from cli_boards import copy_board, run


def coarse_ac(target_ohm=None):
    def edit(setup):
        ac = setup.ac
        ac.f_start_hz, ac.f_stop_hz = 1e5, 1e8
        ac.points_per_decade, ac.field_points_per_decade = 5, 2
        ac.max_edge_mm, ac.min_edge_mm, ac.grading = 2.0, 0.15, 0.6
        for p in setup.probes:
            p.target_custom = False
            p.target_ohm, p.target_hz = target_ohm, 1e8
    return edit


@pytest.mark.parametrize("target, code, passed", [(1e3, 0, True), (1e-6, 1, False)])
def test_ac_solve_judges_the_probe_targets(tmp_path, target, code, passed):
    board = copy_board("ac_decap", tmp_path, coarse_ac(target))
    out = tmp_path / "out"
    r = run("ac", "solve", board, "--no-dc", "--out", out, "--no-stamp", "--csv",
            "--touchstone", "--json", "-q")
    assert r.exit_code == code, r.stderr
    s = json.loads(r.stdout)
    assert s["mode"] == "ac" and s["passed"] is passed
    [rail] = s["rails"]
    assert rail["rail"] == "VRM1" and rail["probes"][0]["passed"] is passed
    names = {p.name for p in out.iterdir()}
    assert {"ac_decap.kipi-ac-results", "ac_decap_VRM1_ac_report.html",
            "ac_decap_VRM1_ac.csv", "ac_decap_VRM1_U1.s1p"} <= names

    r2 = run("ac", "report", board, out / "ac_decap.kipi-ac-results", "--out", tmp_path / "rep",
             "--no-stamp", "--json")
    assert r2.exit_code == code, r2.stderr
    assert json.loads(r2.stdout)["rails"] == s["rails"]
    assert (tmp_path / "rep" / "ac_decap_VRM1_ac_report.html").is_file()


def test_ac_unknown_rail_exits_2_and_a_rail_that_cannot_solve_exits_3(tmp_path):
    def edit(setup):
        coarse_ac()(setup)
        setup.vrms[0].bandwidth_khz = 0              # an AC solve needs it
    board = copy_board("ac_decap", tmp_path, edit)
    r = run("ac", "solve", board, "--rail", "NOPE", "--no-dc")
    assert r.exit_code == 2 and "No VRM named NOPE" in r.stderr
    r = run("ac", "solve", board, "--rail", "VRM1", "--no-dc", "--out", tmp_path, "--json",
            "-q")
    assert r.exit_code == 3
    s = json.loads(r.stdout)
    assert s["errors"][0]["name"] == "VRM1" and "bandwidth" in s["errors"][0]["error"]


def no_board_model(setup):
    setup.noise.board_model = False      # the board model is ~40 s of the solve
    setup.noise.scan = False


def test_noise_solve_and_report(tmp_path):
    board = copy_board("coupled_noise", tmp_path, no_board_model)
    out = tmp_path / "out"
    r = run("noise", "solve", board, "--no-dc", "--out", out, "--no-stamp", "--json", "-q")
    s = json.loads(r.stdout)
    assert s["mode"] == "noise" and s["errors"] == []
    [agg] = s["aggressors"]
    assert agg["aggressor"] == "U1" and len(agg["victims"]) == 3
    assert r.exit_code == (0 if s["passed"] else 1)
    assert (out / "coupled_noise_U1_noise_report.html").is_file()

    r2 = run("noise", "report", board, out / "coupled_noise.kipi-noise-results",
             "-o", tmp_path / "mine.html", "--json")
    assert r2.exit_code == r.exit_code, r2.stderr
    assert (tmp_path / "mine.html").is_file()
    assert json.loads(r2.stdout)["aggressors"] == s["aggressors"]


def test_noise_victim_over_its_margin_exits_1(tmp_path):
    def edit(setup):
        no_board_model(setup)
        for v in setup.victims:
            v.noise_margin_v = 1e-9
    board = copy_board("coupled_noise", tmp_path, edit)
    r = run("noise", "solve", board, "--no-dc", "--out", tmp_path, "--no-results",
            "--no-report", "--json", "-q")
    assert r.exit_code == 1, r.stderr
    s = json.loads(r.stdout)
    assert s["passed"] is False
    assert all(v["passed"] is False for v in s["aggressors"][0]["victims"])


def test_noise_without_aggressors_exits_3(tmp_path):
    board = copy_board("planes", tmp_path)
    r = run("noise", "solve", board, "--no-dc")
    assert r.exit_code == 3 and "no aggressor" in r.stderr.lower()


def test_ac_and_noise_use_a_saved_dc_solution(tmp_path):
    board = copy_board("coupled_noise", tmp_path, no_board_model)
    r = run("dc", "solve", board, "--out", tmp_path, "--no-stamp", "--no-report", "-q")
    assert r.exit_code in (0, 1), r.stderr
    dc = tmp_path / "coupled_noise.kipi-dc-results"
    r = run("noise", "solve", board, "--dc-results", dc, "--out", tmp_path, "--no-results",
            "--no-report", "--json", "-q")
    assert r.exit_code in (0, 1), r.stderr
    assert json.loads(r.stdout)["errors"] == []
    r = run("noise", "solve", board, "--dc-results", tmp_path / "none", "--no-report")
    assert r.exit_code == 2
