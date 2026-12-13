"""``kipi ac``: the PDN impedance sweep of one or more rails (#270)."""

from __future__ import annotations

import copy
from pathlib import Path

import click

from kipi.cli import options, session, summary
from kipi.cli.dc import base_summary, load_results, solve_tree
from kipi.cli.session import CliError, command


@click.group("ac")
def ac():
    """AC: PDN impedance at the probes against their targets."""


def dc_solution(sess: session.Session, no_dc: bool, dc_results, prog):
    """The DC solution AC and Coupled Noise build on, as the window hands over its last DC
    solve: one saved (``--dc-results``), none (``--no-dc``), or a DC solve now. A DC solve
    that cannot run is a warning: they then go on without one, as before a DC solve."""
    if no_dc:
        return None
    if dc_results:
        from kipi.dc.pi.report import load_results as load_dc
        return load_results(dc_results, prog, load_dc)["tree"]
    try:
        with prog.timed("DC solve (for capacitor bias and temperatures)"):
            return solve_tree(sess, None, prog)
    except session.solve_errors() as e:
        prog.warn(f"No DC solution to build on (the DC solve failed: {e})")
        return None


def rails_to_solve(sess: session.Session, rails, all_rails: bool):
    """The VRMs to solve: ``--rail`` ones; else every VRM whose rail has a probe
    (``--all``, or the setup naming none); else the one the setup last solved."""
    from kipi.ac.checks import pick_ground, rail_nets
    setup = sess.setup
    names = [v.name for v in setup.vrms]
    if rails:
        unknown = [r for r in rails if r not in names]
        if unknown:
            raise CliError(f"No VRM named {', '.join(unknown)}; the setup has: "
                           f"{', '.join(names) or 'none'}")
        return list(rails)
    if not all_rails and setup.ac.rail in names:
        return [setup.ac.rail]
    probed = []
    for v in setup.vrms:
        rail = rail_nets(setup, v, pick_ground(sess.snap, setup, v))
        if any(p.rail and p.rail.net in rail for p in setup.probes):
            probed.append(v.name)
    if not probed:
        raise CliError("No rail to solve: the setup has no AC probe on any VRM's rail",
                       session.SOLVE_ERROR)
    return probed


@ac.command("solve")
@options.BOARD
@options.setup_option
@click.option("--rail", "rails", multiple=True, metavar="VRM",
              help="Solve the rail this VRM drives (repeatable). Default: the setup's last "
                   "rail, else every rail with a probe.")
@click.option("--all", "all_rails", is_flag=True, help="Solve every rail with a probe.")
@click.option("--ground", help="The ground net. Default: the setup's, else the VRM's.")
@options.dc_input_options
@options.output_options(csv=True)
@click.option("--touchstone", is_flag=True,
              help="Also write each probe's impedance as a Touchstone (.s1p) file.")
@command
def solve(board, setup_file, rails, all_rails, ground, dc_results, no_dc, out_dir, results,
          report, fmt, stamp, csv_out, as_json, quiet, verbose, touchstone):
    """Sweep the PDN impedance of BOARD's rails with its setup file.

    Exits 0 when every probe with a target passes, 1 when any fails, 2 when an input
    cannot be read, 3 when a rail's solve cannot run (the other rails are still solved)."""
    from kipi.ac.checks import pick_ground
    from kipi.ac.solver.sweep import solve_ac
    session.setup_logging(options.level(quiet, verbose))
    prog = session.progress()
    sess = session.open_session(board, setup_file, out_dir, prog)
    out = base_summary("ac", sess)
    names = rails_to_solve(sess, rails, all_rails)
    dc_result = dc_solution(sess, no_dc, dc_results, prog)
    solved = {}
    for name in names:
        vrm = next(v for v in sess.setup.vrms if v.name == name)
        gnd = ground or pick_ground(sess.snap, sess.setup, vrm)
        frozen = copy.deepcopy(sess.setup)
        try:
            with prog.timed(f"AC solve of {name}"):
                result = solve_ac(sess.snap, frozen, name, gnd, prog, dc_result)
        except session.solve_errors() as e:
            prog.error(f"AC solve of {name}: {e}")
            out["errors"].append({"name": name, "error": str(e)})
            continue
        result.solved_setup = frozen
        solved[name] = result
    out["rails"] = [summary.ac(r) for r in solved.values()]
    out["passed"] = summary.overall(r["passed"] for r in out["rails"])
    if solved:
        out["files"] = [str(p) for p in write_outputs(sess, solved, results, report, fmt,
                                                      stamp, csv_out, touchstone, prog)]
    session.emit(out, as_json, lambda s: summary.ac_lines(s) + summary.common_lines(s))
    return session.exit_code(out["passed"], bool(out["errors"]))


def write_outputs(sess, solved, results, report, fmt, stamp, csv_out, touchstone, prog):
    from kipi.ac import report as ac_report
    folder = session.prepare_out(sess.out_dir)
    files = []
    if results:
        path = folder / session.results_name(sess.stem, ac_report.RESULTS_SUFFIX, sess.when,
                                             stamp)
        with prog.timed("Saving results"):
            files.append(ac_report.save_results(path, solved, sess.snap.board_name,
                                                sess.setup))
    for name, result in solved.items():
        if report:
            files.append(_write_report(sess.snap, result, result.solved_setup, folder,
                                       sess.stem, sess.when, fmt, stamp, None, prog))
        base = f"{sess.stem}_{_safe(name)}" + ("" if not stamp else f"_{_ts(sess.when)}")
        if csv_out:
            files.append(ac_report.write_csv(folder / f"{base}_ac.csv", result))
        if touchstone:
            for c in result.probes:
                files.append(ac_report.write_touchstone(
                    folder / f"{base}_{_safe(c.name)}.s1p", result, c.name))
    return files


def _safe(name: str) -> str:
    import re
    return re.sub(r"[^\w.+\-]+", "_", name).strip("_") or "rail"


def _ts(when) -> str:
    from kipi.core.naming import timestamp
    return timestamp(when)


def _write_report(snap, result, setup, folder: Path, stem, when, fmt, stamp, output, prog):
    from kipi.ac.html_report import report_name, write_ac_report
    if output:
        path = Path(output)
        session.report_format(path.suffix.lstrip("."), "html")
    else:
        fmt = session.report_format(fmt, setup.ac.report_format if setup else "html")
        path = folder / session.unstamped(report_name(stem, result.rail, when, fmt), when,
                                          stamp)
    return session.write_report(lambda p, pr: write_ac_report(p, result, snap, setup, pr),
                                path, prog)


@ac.command("report")
@options.BOARD
@click.argument("results_file", metavar="RESULTS", type=click.Path(dir_okay=False))
@click.option("--rail", "rails", multiple=True, metavar="VRM",
              help="Only this rail's report (repeatable). Default: every rail in the file.")
@options.report_options
@command
def report_cmd(board, results_file, rails, out_dir, output, fmt, stamp, as_json, quiet,
               verbose):
    """Write the reports of a saved AC results file of BOARD, and judge them.

    The exit code is as for `kipi ac solve`."""
    from kipi.ac.report import load_results as load_ac
    session.setup_logging(options.level(quiet, verbose))
    prog = session.progress()
    data = load_results(results_file, None, load_ac)
    snap = session.load_board(board, prog)
    if data.get("board") and data["board"] != snap.board_name:
        prog.warn(f"These results are of {data['board']}, not {snap.board_name}")
    saved_setup = data.get("setup")
    if saved_setup is not None:
        session.apply_stackup(snap, copy.deepcopy(saved_setup))
    chosen = {k: v for k, v in data["results"].items() if not rails or k in rails}
    missing = [r for r in rails if r not in data["results"]]
    if missing:
        raise CliError(f"No rail {', '.join(missing)} in {results_file}; it has: "
                       f"{', '.join(data['results'])}")
    if output and len(chosen) != 1:
        raise CliError("-o/--output names one report: pick one rail with --rail")
    sess = session.Session(board, snap, saved_setup, None,
                           Path(out_dir) if out_dir else Path(results_file).resolve().parent)
    out = base_summary("ac", sess)
    out["results"] = str(results_file)
    out["rails"] = [summary.ac(r) for r in chosen.values()]
    out["passed"] = summary.overall(r["passed"] for r in out["rails"])
    folder = session.prepare_out(sess.out_dir)
    for result in chosen.values():
        setup = getattr(result, "solved_setup", None) or saved_setup
        try:
            out["files"].append(str(_write_report(snap, result, setup, folder, sess.stem,
                                                   sess.when, fmt, stamp, output, prog)))
        except OSError as e:
            raise CliError(f"Could not write the report: {e}") from e
    session.emit(out, as_json, lambda s: summary.ac_lines(s) + summary.common_lines(s))
    return session.exit_code(out["passed"])
