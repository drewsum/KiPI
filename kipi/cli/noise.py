"""``kipi noise``: Coupled Noise from switching regulators onto victim nets (#270)."""

from __future__ import annotations

import copy
from pathlib import Path

import click

from kipi.cli import options, session, summary
from kipi.cli.ac import dc_solution
from kipi.cli.dc import base_summary, load_results
from kipi.cli.session import CliError, command


@click.group("noise")
def noise():
    """Coupled Noise: switching regulators' noise on victim nets against their margins."""


def aggressors_to_solve(setup, aggressors, all_aggressors: bool):
    """``--aggressor`` ones; else every aggressor (``--all``, or the setup naming none);
    else the one the setup last solved."""
    names = [a.name for a in setup.aggressors]
    if aggressors:
        unknown = [a for a in aggressors if a not in names]
        if unknown:
            raise CliError(f"No aggressor named {', '.join(unknown)}; the setup has: "
                           f"{', '.join(names) or 'none'}")
        return list(aggressors)
    if not names:
        raise CliError("No aggressor to solve: the setup has none", session.SOLVE_ERROR)
    if not all_aggressors and setup.noise.aggressor in names:
        return [setup.noise.aggressor]
    return names


@noise.command("solve")
@options.BOARD
@options.setup_option
@click.option("--aggressor", "aggressors", multiple=True, metavar="NAME",
              help="Solve this aggressor (repeatable). Default: the setup's last one, else "
                   "every aggressor.")
@click.option("--all", "all_aggressors", is_flag=True, help="Solve every aggressor.")
@options.dc_input_options
@options.output_options(csv=False)
@command
def solve(board, setup_file, aggressors, all_aggressors, dc_results, no_dc, out_dir, results,
          report, fmt, stamp, as_json, quiet, verbose):
    """Solve the Coupled Noise of BOARD's aggressors with its setup file.

    Exits 0 when every victim is within its noise margin, 1 when any is not, 2 when an
    input cannot be read, 3 when an aggressor's solve cannot run (the others are still
    solved)."""
    from kipi.noise.solver import solve_noise
    session.setup_logging(options.level(quiet, verbose))
    prog = session.progress()
    sess = session.open_session(board, setup_file, out_dir, prog)
    out = base_summary("noise", sess)
    names = aggressors_to_solve(sess.setup, aggressors, all_aggressors)
    dc_result = dc_solution(sess, no_dc, dc_results, prog)
    solved = {}
    for name in names:
        frozen = copy.deepcopy(sess.setup)
        try:
            with prog.timed(f"Coupled Noise solve of {name}"):
                result = solve_noise(sess.snap, frozen, name, prog, dc_result)
        except session.solve_errors() as e:
            prog.error(f"Coupled Noise solve of {name}: {e}")
            out["errors"].append({"name": name, "error": str(e)})
            continue
        result.solved_setup = frozen
        solved[name] = result
    out["aggressors"] = [summary.noise(r) for r in solved.values()]
    out["passed"] = summary.overall(a["passed"] for a in out["aggressors"])
    if solved:
        out["files"] = [str(p) for p in write_outputs(sess, solved, results, report, fmt,
                                                      stamp, prog)]
    session.emit(out, as_json, lambda s: summary.noise_lines(s) + summary.common_lines(s))
    return session.exit_code(out["passed"], bool(out["errors"]))


def write_outputs(sess, solved, results, report, fmt, stamp, prog):
    from kipi.noise import report as noise_report
    folder = session.prepare_out(sess.out_dir)
    files = []
    if report:      # first, so the results file knows where each report is
        for result in solved.values():
            files.append(_write_report(sess.snap, result, result.solved_setup, folder,
                                       sess.stem, sess.when, fmt, stamp, None, prog))
    if results:
        path = folder / session.results_name(sess.stem, noise_report.RESULTS_SUFFIX,
                                             sess.when, stamp)
        with prog.timed("Saving results"):
            files.insert(0, noise_report.save_results(path, solved, sess.snap.board_name,
                                                      sess.setup))
    return files


def _write_report(snap, result, setup, folder: Path, stem, when, fmt, stamp, output, prog):
    from kipi.noise.html_report import report_name, write_noise_report
    if output:
        path = Path(output)
        session.report_format(path.suffix.lstrip("."), "html")
    else:
        fmt = session.report_format(fmt, setup.noise.report_format if setup else "html")
        path = folder / session.unstamped(report_name(stem, result.aggressor, when, fmt),
                                          when, stamp)
    path = session.write_report(
        lambda p, pr: write_noise_report(p, result, snap, setup, pr), path, prog)
    result.report_path = str(path)
    return path


@noise.command("report")
@options.BOARD
@click.argument("results_file", metavar="RESULTS", type=click.Path(dir_okay=False))
@click.option("--aggressor", "aggressors", multiple=True, metavar="NAME",
              help="Only this aggressor's report (repeatable). Default: every aggressor in "
                   "the file.")
@options.report_options
@command
def report_cmd(board, results_file, aggressors, out_dir, output, fmt, stamp, as_json, quiet,
               verbose):
    """Write the reports of a saved Coupled Noise results file of BOARD, and judge them.

    The exit code is as for `kipi noise solve`."""
    from kipi.noise.report import load_results as load_noise
    session.setup_logging(options.level(quiet, verbose))
    prog = session.progress()
    data = load_results(results_file, None, load_noise)
    snap = session.load_board(board, prog)
    if data.get("board") and data["board"] != snap.board_name:
        prog.warn(f"These results are of {data['board']}, not {snap.board_name}")
    saved_setup = data.get("setup")
    if saved_setup is not None:
        session.apply_stackup(snap, copy.deepcopy(saved_setup))
    missing = [a for a in aggressors if a not in data["results"]]
    if missing:
        raise CliError(f"No aggressor {', '.join(missing)} in {results_file}; it has: "
                       f"{', '.join(data['results'])}")
    chosen = {k: v for k, v in data["results"].items() if not aggressors or k in aggressors}
    if output and len(chosen) != 1:
        raise CliError("-o/--output names one report: pick one aggressor with --aggressor")
    sess = session.Session(board, snap, saved_setup, None,
                           Path(out_dir) if out_dir else Path(results_file).resolve().parent)
    out = base_summary("noise", sess)
    out["results"] = str(results_file)
    out["aggressors"] = [summary.noise(r) for r in chosen.values()]
    out["passed"] = summary.overall(a["passed"] for a in out["aggressors"])
    folder = session.prepare_out(sess.out_dir)
    for result in chosen.values():
        setup = getattr(result, "solved_setup", None) or saved_setup
        try:
            out["files"].append(str(_write_report(snap, result, setup, folder, sess.stem,
                                                   sess.when, fmt, stamp, output, prog)))
        except OSError as e:
            raise CliError(f"Could not write the report: {e}") from e
    session.emit(out, as_json, lambda s: summary.noise_lines(s) + summary.common_lines(s))
    return session.exit_code(out["passed"])
