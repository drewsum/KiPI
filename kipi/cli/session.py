"""What every command shares (#270): exit codes, logging, reading the board, setup and
results files, and where output files go.

Nothing here writes the setup file: the command line reads it and leaves it as it is.
"""

from __future__ import annotations

import copy
import functools
import json
import logging
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

import click

from kipi.core.progress import Canceled, ProgressReporter

# Exit codes, a documented contract (docs/cli.html).
OK = 0              # solved, and nothing judged fails
FAILED = 1          # solved, and something fails the setup's requirements (check: errors)
BAD_INPUT = 2       # a usage error, or a board, setup or results file that cannot be read
SOLVE_ERROR = 3     # the solve could not run (setup, mesh or solver error)
INTERRUPTED = 130   # Ctrl-C

log = logging.getLogger("kipi")


class CliError(Exception):
    """Stops a command with ``code`` and a message on stderr."""

    def __init__(self, message: str, code: int = BAD_INPUT):
        super().__init__(message)
        self.code = code


def solve_errors():
    """The exceptions a solve raises for a problem with the setup or the board, as opposed
    to a bug: they exit with :data:`SOLVE_ERROR`."""
    from kipi.ac.solver import ACError
    from kipi.core.mesh.mesher import MeshError
    from kipi.dc.solver import SolveError
    from kipi.noise.checks import NoiseError
    return (SolveError, MeshError, ACError, NoiseError)


def command(fn: Callable) -> Callable:
    """Run a command's body: turn :class:`CliError`, Ctrl-C and a cancel into their exit
    codes, and the body's return value into the exit code."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        ctx = click.get_current_context()
        try:
            code = fn(*args, **kwargs)
        except CliError as e:
            click.echo(f"Error: {e}", err=True)
            code = e.code
        except (KeyboardInterrupt, Canceled):
            click.echo("Interrupted", err=True)
            code = INTERRUPTED
        ctx.exit(code or OK)
    return run


# ---------------------------------------------------------------------------
# Logging and progress
# ---------------------------------------------------------------------------

def setup_logging(verbosity: int):
    """Progress and messages on stderr (stdout is kept for the summary), and the whole
    session in KiPI's usual log file. ``verbosity``: -1 quiet (warnings and errors), 0
    progress, 1 debug."""
    from kipi.gui.app import setup_logging as session_log      # stdlib only, no Qt
    session_log(logging.DEBUG if verbosity > 0 else logging.INFO, console=False)
    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, "kipi_cli", False)]:
        root.removeHandler(old)         # a command run before in this process (tests)
    handler = logging.StreamHandler(sys.stderr)
    handler.kipi_cli = True
    handler.setLevel({-1: logging.WARNING, 0: logging.INFO}.get(verbosity, logging.DEBUG))
    handler.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > handler.level:
        root.setLevel(handler.level)
    # Libraries' chatter stays in the log file.
    for name in ("matplotlib", "PIL", "pyvista", "vtk"):
        logging.getLogger(name).setLevel(logging.WARNING)


def progress() -> ProgressReporter:
    return ProgressReporter()


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

def load_board(path: str, prog: ProgressReporter):
    """The board snapshot of the file ``path`` (any format KiPI reads)."""
    from kipi.sources import registry
    p = Path(path)
    if not p.exists():
        raise CliError(f"No such board file: {path}")
    try:
        source = registry.open_board(p)
    except ValueError as e:
        raise CliError(str(e)) from e
    try:
        snap = source.load(prog)
    except (KeyboardInterrupt, Canceled):
        raise
    except Exception as e:  # noqa: BLE001 - any reader failure: the file cannot be read
        raise CliError(f"Could not read the board {path}: {e}") from e
    if not snap.file:
        snap.file = str(p)
    return snap


def board_folder(snap, board_path: str) -> Path:
    """The board's project folder, as the window takes it."""
    return Path(snap.project_dir or Path(board_path).resolve().parent)


def find_setup_file(snap, board_path: str, setup_opt: Optional[str]) -> Path:
    """The setup file: ``--setup``, else the one beside the board with its stem (what the
    window loads)."""
    from kipi.dc.pi.model import SETUP_SUFFIX, find_setup
    if setup_opt:
        p = Path(setup_opt)
        if not p.is_file():
            raise CliError(f"No such setup file: {setup_opt}")
        return p
    folder = board_folder(snap, board_path)
    found = find_setup(snap.board_name, str(folder))
    if found is None:       # a snapshot or ODB++ file named after the board, beside it
        found = find_setup(_stem(board_path), str(Path(board_path).resolve().parent))
    if found is None:
        raise CliError(f"No setup file for this board: expected "
                       f"{folder / (Path(snap.board_name).stem + SETUP_SUFFIX)}, or give "
                       "one with --setup")
    return found


def _stem(path: str) -> str:
    """'Board.kipi.json.gz' -> 'Board', 'Board.kicad_pcb' -> 'Board'."""
    name = Path(path).name
    for suffix in (".kipi.json.gz", ".kipi.json", ".json.gz", ".tar.gz"):
        if name.lower().endswith(suffix):
            return name[:-len(suffix)]
    return Path(name).stem


def load_setup(path: Path):
    from kipi.dc.pi.model import PISetup
    try:
        return PISetup.load(path)
    except Exception as e:  # noqa: BLE001 - YAML, JSON or a field's value
        raise CliError(f"Could not read the setup {path}: {e}") from e


def apply_stackup(snap, setup):
    """Use the stackup edited in KiPI and kept in ``setup``, as the window does. ``setup``
    may be changed (an edit that no longer fits is dropped): pass a copy."""
    from kipi.core.model.stackup import apply_setup_stackup
    edited, notes = apply_setup_stackup(snap.stackup, setup)
    if edited is not None:
        snap.stackup = edited
    for level, text in notes:
        log.log(level, text)


@dataclass
class Session:
    """A board and its setup, ready to solve."""
    board_path: str
    snap: object
    setup: object                 # never saved
    setup_path: Optional[Path]
    out_dir: Path
    when: datetime = field(default_factory=datetime.now)

    @property
    def stem(self) -> str:
        return Path(self.snap.board_name).stem or _stem(self.board_path) or "kipi"


def open_session(board: str, setup_opt: Optional[str], out: Optional[str],
                 prog: ProgressReporter, need_setup: bool = True) -> Session:
    """Read the board and its setup, apply the setup's stackup, and settle the output
    folder: ``--out``, else the setup's folder, as the window puts reports."""
    snap = load_board(board, prog)
    setup_path = None
    if need_setup or setup_opt:
        setup_path = find_setup_file(snap, board, setup_opt)
        setup = load_setup(setup_path)
        log.info(f"Setup: {setup_path}")
    else:
        from kipi.dc.pi.model import PISetup
        setup = PISetup()
    setup = copy.deepcopy(setup)
    apply_stackup(snap, setup)
    out_dir = Path(out) if out else (setup_path.parent if setup_path
                                     else board_folder(snap, board))
    return Session(board, snap, setup, setup_path, out_dir)


def prepare_out(out_dir: Path) -> Path:
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise CliError(f"Cannot write to {out_dir}: {e}") from e
    return out_dir


# ---------------------------------------------------------------------------
# File names
# ---------------------------------------------------------------------------

def results_name(stem: str, suffix: str, when: datetime, stamp: bool) -> str:
    """'<board>_<time stamp><suffix>' as the window saves results, or without the stamp."""
    from kipi.core.naming import stamped
    return f"{stamped(stem, when) if stamp else stem}{suffix}"


def unstamped(name: str, when: datetime, stamp: bool) -> str:
    """A report name made with ``when`` (``report_name(..., when=when)``), without its
    time stamp unless ``stamp``: fixed names for scripts and CI to find (--no-stamp)."""
    if stamp:
        return name
    from kipi.core.naming import timestamp
    return name.replace(f"_{timestamp(when)}", "", 1)


def report_format(fmt: Optional[str], default: str) -> str:
    """``--format``, else the setup's report format; PDF starts Qt without a window."""
    fmt = (fmt or default or "html").lower()
    if fmt == "pdf":
        from kipi.core.pdf import ensure_app
        ensure_app()
    return fmt


def write_report(write, path: Path, prog: ProgressReporter) -> Path:
    """``write(path, prog)`` a report, as HTML where a PDF cannot be made."""
    from kipi.core.pdf import write_report_file
    return Path(write_report_file(lambda p: write(p, prog), path, prog))


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def emit(summary: dict, as_json: bool, text: Callable[[dict], List[str]]):
    """The summary on stdout: JSON, or ``text(summary)``'s lines."""
    if as_json:
        click.echo(json.dumps(jsonable(summary), indent=2, allow_nan=False))
    else:
        for line in text(summary):
            click.echo(line)


def jsonable(x):
    """``x`` with only JSON's types: NumPy numbers as Python ones, paths as text, and NaN
    or infinite numbers as null."""
    import math

    import numpy as np
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, np.ndarray)):
        return [jsonable(v) for v in x]
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, (np.floating, np.integer)):
        x = x.item()
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if x is None or isinstance(x, (bool, int, str)):
        return x
    return str(x)


def exit_code(passed: Optional[bool], solve_failed: bool = False) -> int:
    """The exit code of a solve or report: a solve that could not run outranks a FAIL."""
    if solve_failed:
        return SOLVE_ERROR
    return FAILED if passed is False else OK
