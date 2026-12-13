"""``kipi dc``: the DC power tree solve, with the electro-thermal co-simulation where the
setup turns it on (#270)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Optional

import click

from kipi.cli import options, session, summary
from kipi.cli.session import CliError, command


@click.group("dc")
def dc():
    """DC drop: the power tree's voltages, currents, vias and copper temperature."""


def solve_tree(sess: session.Session, thermal: Optional[bool], prog):
    """The DC solve of the session's setup (a copy of it, kept as the result's
    ``solved_setup``), electro-thermal if ``thermal`` (None: as the setup says). Raises
    the solvers' errors (:func:`kipi.cli.session.solve_errors`)."""
    frozen = copy.deepcopy(sess.setup)
    if thermal is not None:
        frozen.thermal.enabled = thermal
    if frozen.thermal.enabled:
        from kipi.dc.thermal.cosim import solve_electrothermal
        tree = solve_electrothermal(sess.snap, frozen, frozen.thermal, prog)
    else:
        from kipi.dc.pi.tree import solve_tree as solve
        tree = solve(sess.snap, frozen, prog)
    tree.solved_setup = frozen
    return tree


def base_summary(mode: str, sess: session.Session) -> dict:
    from kipi import __version__
    return {"kipi": __version__, "mode": mode, "board": str(sess.board_path),
            "setup": str(sess.setup_path) if sess.setup_path else None,
            "passed": None, "files": [], "errors": []}


@dc.command("solve")
@options.BOARD
@options.setup_option
@click.option("--thermal/--no-thermal", default=None,
              help="Run the electro-thermal co-simulation, or not. Default: as the setup's "
                   "thermal settings say.")
@options.output_options(csv=True)
@command
def solve(board, setup_file, thermal, out_dir, results, report, fmt, stamp, csv_out,
          as_json, quiet, verbose):
    """Solve BOARD's power tree with its setup file.

    Exits 0 when everything judged passes, 1 when anything fails the setup's
    requirements, 2 when an input cannot be read, 3 when the solve cannot run."""
    session.setup_logging(options.level(quiet, verbose))
    prog = session.progress()
    sess = session.open_session(board, setup_file, out_dir, prog)
    out = base_summary("dc", sess)
    try:
        tree = solve_tree(sess, thermal, prog)
    except session.solve_errors() as e:
        out["errors"].append({"name": "DC", "error": str(e)})
        session.emit(out, as_json, summary.common_lines)
        return session.SOLVE_ERROR
    setup = tree.solved_setup
    out["thermal_solved"] = tree.thermal is not None
    out.update(summary.dc(tree, sess.snap, setup))
    out["files"] = [str(p) for p in write_outputs(sess, tree, setup, results, report, fmt,
                                                  stamp, csv_out, prog)]
    session.emit(out, as_json, lambda s: summary.dc_lines(s) + summary.common_lines(s))
    return session.exit_code(out["passed"])


def write_outputs(sess, tree, setup, results, report, fmt, stamp, csv_out, prog):
    from kipi.dc.pi import report as dc_report
    folder = session.prepare_out(sess.out_dir)
    files = []
    if results:
        path = folder / session.results_name(sess.stem, dc_report.results_suffix(tree),
                                             sess.when, stamp)
        with prog.timed("Saving results"):
            files.append(dc_report.save_results(path, tree, sess.snap, setup))
    if report:
        files.append(_write_report(sess.snap, tree, None, setup, folder, sess.stem, sess.when,
                                   fmt, stamp, None, prog))
    if csv_out:
        stem = sess.stem if not stamp else f"{sess.stem}_{_stamp(sess.when)}"
        with prog.timed("Writing CSV files"):
            files += dc_report.export_csv(tree, sess.snap, folder, stem,
                                          setup.via_current_limit_a, setup.thermal)
    return files


def _stamp(when) -> str:
    from kipi.core.naming import timestamp
    return timestamp(when)


def _write_report(snap, tree, scenes, setup, folder: Path, stem: str, when, fmt, stamp,
                  output: Optional[str], prog) -> Path:
    from kipi.dc.report.html import report_name, write_report
    if scenes is None:
        from kipi.dc.viz.results import build_scenes
        with prog.timed("Building result views"):
            scenes = build_scenes(tree, snap, prog)
    if output:
        path = Path(output)
        session.report_format(path.suffix.lstrip("."), "html")
    else:
        fmt = session.report_format(fmt, setup.report_format if setup else "html")
        path = folder / session.unstamped(report_name(stem, when, fmt), when, stamp)
    return session.write_report(lambda p, pr: write_report(p, tree, scenes, snap, setup, pr),
                                path, prog)


@dc.command("report")
@options.BOARD
@click.argument("results_file", metavar="RESULTS", type=click.Path(dir_okay=False))
@options.report_options
@command
def report_cmd(board, results_file, out_dir, output, fmt, stamp, as_json, quiet, verbose):
    """Write the report of a saved DC results file of BOARD, and judge it.

    The exit code is as for `kipi dc solve`, from the setup saved with the results."""
    from kipi.dc.pi import report as dc_report
    session.setup_logging(options.level(quiet, verbose))
    prog = session.progress()
    data = load_results(results_file, prog, dc_report.load_results)
    snap = session.load_board(board, prog)
    if data.get("board") and data["board"] != snap.board_name:
        prog.warn(f"These results are of {data['board']}, not {snap.board_name}")
    setup = data.get("setup")
    if setup is not None:
        session.apply_stackup(snap, copy.deepcopy(setup))
    tree = data["tree"]
    sess = session.Session(board, snap, setup, None,
                           Path(out_dir) if out_dir else Path(results_file).resolve().parent)
    out = base_summary("dc", sess)
    out["results"] = str(results_file)
    out["thermal_solved"] = tree.thermal is not None
    out.update(summary.dc(tree, snap, setup))
    folder = session.prepare_out(sess.out_dir)
    try:
        out["files"] = [str(_write_report(snap, tree, data.get("scenes"), setup, folder,
                                          sess.stem, sess.when, fmt, stamp, output, prog))]
    except OSError as e:
        raise CliError(f"Could not write the report: {e}") from e
    session.emit(out, as_json, lambda s: summary.dc_lines(s) + summary.common_lines(s))
    return session.exit_code(out["passed"])


def load_results(path: str, prog, load):
    """A results file read with ``load(path, prog)``, or a :class:`CliError`."""
    from kipi.core import results_io
    if not Path(path).is_file():
        raise CliError(f"No such results file: {path}")
    try:
        return load(path, prog) if prog is not None else load(path)
    except results_io.LegacyResults as e:
        raise CliError(f"{e}: open it in KiPI's window and save it again") from e
    except Exception as e:  # noqa: BLE001 - not a results file of this kind
        raise CliError(f"Could not read the results {path}: {e}") from e
