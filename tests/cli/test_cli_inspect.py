"""`kipi check`, `kipi describe` and `kipi inventory` (#270)."""

import json

from cli_boards import copy_board, run


def test_check_ok(tmp_path):
    board = copy_board("planes", tmp_path)
    r = run("check", board, "--json")
    assert r.exit_code == 0, r.stderr
    assert json.loads(r.stdout) == {"board": str(board),
                                    "setup": str(tmp_path / "planes.kipi-setup.yml"),
                                    "errors": [], "passed": True}


def test_check_names_a_pad_the_board_lacks(tmp_path):
    def edit(setup):
        setup.loads[0].supply.pins = ["999"]
        setup.loads[0].supply.net = setup.loads[0].supply.net
    board = copy_board("planes", tmp_path, edit)
    r = run("check", board)
    assert r.exit_code == 1
    assert "pad 999 is not on" in r.stdout


def test_check_names_a_missing_net_and_reference(tmp_path):
    def edit(setup):
        setup.loads[0].supply.ref = "U999"
        setup.vrms[0].output.net = "NO_SUCH_NET"
    board = copy_board("planes", tmp_path, edit)
    r = run("check", board, "--json")
    assert r.exit_code == 1
    errors = "\n".join(json.loads(r.stdout)["errors"])
    assert "'U999' is not on the board" in errors
    assert "'NO_SUCH_NET' is not on the board" in errors


def test_describe(tmp_path):
    board = copy_board("coupled_noise", tmp_path)
    r = run("describe", board, "--json")
    assert r.exit_code == 0, r.stderr
    d = json.loads(r.stdout)
    assert [v["name"] for v in d["vrms"]] == ["J1", "U1"]
    assert [a["name"] for a in d["aggressors"]] == ["U1"]
    assert {v["net"] for v in d["victims"]} == {"SIG_SW", "SIG_LOOP", "SIG_BURIED"}
    assert len(d["copper_layers"]) == 4
    r = run("describe", board)
    assert "Aggressors (kipi noise solve --aggressor NAME):" in r.stdout


def test_describe_without_a_setup(tmp_path):
    board = copy_board("planes", tmp_path)
    (tmp_path / "planes.kipi-setup.yml").unlink()
    r = run("describe", board, "--json")
    assert r.exit_code == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["setup"] is None and "vrms" not in d


def test_inventory(tmp_path):
    board = copy_board("planes", tmp_path)
    r = run("inventory", board, "--json")
    assert r.exit_code == 0, r.stderr
    inv = json.loads(r.stdout)
    refs = {f["ref"] for f in inv["footprints"]}
    assert {"J1", "J2", "U1", "U2"} <= refs
    for parts in inv["nets"].values():
        assert all(isinstance(p, str) for pins in parts.values() for p in pins)
    r = run("inventory", board)
    assert r.stdout.startswith("Copper layers:")
