"""`kipi` runs the command line for a command and opens the window otherwise, as before
the command line (#270); the exit codes follow the verdicts."""

import pytest

import kipi.__main__ as entry
from cli_boards import run


def test_the_command_list_is_the_cli_s():
    from kipi.cli import cli
    assert set(entry.COMMANDS) == set(cli.commands)


@pytest.mark.parametrize("argv", [[], ["board.kicad_pcb"], ["--snapshot", "b.kipi.json.gz"],
                                  ["--dump", "out.json.gz"], ["gui"], ["gui", "board.hyp"]])
def test_the_window_as_before(monkeypatch, argv):
    seen = {}

    def window(a):
        seen["argv"] = a
        return 0
    monkeypatch.setattr(entry, "run_gui", window)
    monkeypatch.setattr(entry, "run_cli", lambda a: pytest.fail("ran the command line"))
    assert entry.main(argv) == 0
    assert seen["argv"] == (argv[1:] if argv[:1] == ["gui"] else argv)


@pytest.mark.parametrize("argv", [["dc", "solve", "b"], ["ac"], ["noise", "report"],
                                  ["check", "b"], ["describe", "b"], ["inventory", "b"],
                                  ["--help"], ["-h"], ["--version"]])
def test_commands_run_the_command_line(monkeypatch, argv):
    monkeypatch.setattr(entry, "run_gui", lambda a: pytest.fail("opened the window"))
    monkeypatch.setattr(entry, "run_cli", lambda a: 7)
    assert entry.main(argv) == 7


def test_version_and_help(capsys):
    from kipi import __version__
    assert entry.main(["--version"]) == 0
    assert __version__ in capsys.readouterr().out
    assert entry.main(["dc", "solve", "--help"]) == 0
    assert "--no-stamp" in capsys.readouterr().out


def test_usage_errors_exit_2(capsys):
    assert entry.main(["dc", "solve"]) == 2                       # no BOARD
    assert entry.main(["ac", "solve", "b", "--bogus"]) == 2
    assert entry.main(["noise", "frobnicate"]) == 2


def test_missing_inputs_exit_2(tmp_path):
    r = run("dc", "solve", tmp_path / "nope.kicad_pcb")
    assert r.exit_code == 2 and "No such board file" in r.stderr
    (tmp_path / "board.txt").write_text("not a board")
    r = run("dc", "solve", tmp_path / "board.txt")
    assert r.exit_code == 2


def test_exit_code_follows_the_verdict():
    from kipi.cli.session import FAILED, OK, SOLVE_ERROR, exit_code
    from kipi.cli.summary import overall
    assert overall([None, None]) is None and exit_code(None) == OK
    assert overall([True, None]) is True and exit_code(True) == OK
    assert overall([True, False, None]) is False and exit_code(False) == FAILED
    assert exit_code(False, solve_failed=True) == SOLVE_ERROR    # outranks a FAIL
    assert exit_code(True, solve_failed=True) == SOLVE_ERROR


def test_json_has_no_nan():
    import json

    import numpy as np

    from kipi.cli.session import jsonable
    out = jsonable({"a": float("nan"), "b": np.float64(1.5), "c": [np.bool_(True), np.inf],
                    "d": (1, 2)})
    assert json.loads(json.dumps(out, allow_nan=False)) == {"a": None, "b": 1.5,
                                                           "c": [True, None], "d": [1, 2]}
