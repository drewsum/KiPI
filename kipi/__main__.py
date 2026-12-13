"""Command-line entry point.

    python -m kipi                      # standalone: open board files from the window
    python -m kipi board.kipi.json.gz   # standalone, opening this board file
    python -m kipi --dump out.json.gz   # extract from the running KiCad and save, no GUI
    python -m kipi dc solve board.kicad_pcb   # the command line: solves without the window
    python -m kipi --help               # its commands (kipi.cli, #270)

Started from a terminal, KiPI runs standalone and needs no KiCad. To run the plugin
workflow from a terminal instead (connect to the running KiCad PCB editor), set
``KIPI_HOST=plugin``; ``--snapshot`` then opens a saved snapshot beside it.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path


# The command line's commands (kipi.cli): a first argument naming one runs it; anything
# else opens the window as before. tests/cli/test_dispatch.py keeps this list in step.
COMMANDS = ("gui", "dc", "ac", "noise", "check", "describe", "inventory")
CLI_FLAGS = ("-h", "--help", "--version")


def is_cli(argv) -> bool:
    """Whether ``argv`` (without the program) is for the command line, not the window."""
    return bool(argv) and (argv[0] in COMMANDS or argv[0] in CLI_FLAGS)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if is_cli(argv) and argv[0] != "gui":
        return run_cli(argv)
    if argv[:1] == ["gui"]:
        argv = argv[1:]
    return run_gui(argv)


def run_cli(argv) -> int:
    """Run a command of :mod:`kipi.cli`; its exit code."""
    missing = missing_packages()
    if missing:
        _say_missing(missing)
        return 2
    from kipi.cli import cli
    try:
        cli.main(args=list(argv), prog_name="kipi", standalone_mode=True)
    except SystemExit as e:
        code = e.code
        return code if isinstance(code, int) else (0 if code is None else 1)
    return 0


def run_gui(argv) -> int:
    """KiPI's window, or ``--dump``: the arguments as before the command line."""
    ap = argparse.ArgumentParser(prog="kipi", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board", nargs="?", help="board file to open")
    ap.add_argument("--snapshot", help="open a saved board snapshot (same as BOARD)")
    ap.add_argument("--dump", metavar="PATH", help="extract from KiCad, save snapshot, exit")
    ap.add_argument("--refill", action="store_true", help="refill zones before extracting")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)
    path = args.board or args.snapshot
    missing = missing_packages()
    if missing:
        _say_missing(missing)
        return 2

    from kipi.gui.app import setup_logging
    setup_logging(logging.DEBUG if args.debug else logging.INFO)

    if args.dump:
        from kipi.sources.kicad_ipc.extract import connect, extract_board
        from kipi.core.model.snapshot_io import save
        from kipi.core.progress import ProgressReporter
        prog = ProgressReporter()
        kicad, board = connect(progress=prog)
        snap = extract_board(board, refill_zones=args.refill, progress=prog)
        snap.kicad_version = str(kicad.get_version())
        save(snap, args.dump)
        print(f"Saved {args.dump}")
        return 0

    from kipi.host import Host, detect, set_current
    host = detect()
    set_current(host)
    source = None
    if host is Host.STANDALONE and path:
        source = _open(path)
        if source is None:
            return 2

    from kipi.gui import single_instance
    instance = single_instance.claim()
    if instance is None:
        print("KiPI is already running", file=sys.stderr)
        return 0
    try:
        if host is Host.STANDALONE:
            from kipi.gui.app import run
            from kipi.sources.kicad_ipc.source import KiCadPartModels
            return run(source=source, tool=KiCadPartModels(), instance=instance)
        if path:
            from kipi.gui.app import run
            from kipi.core.model.snapshot_io import load
            from kipi.sources.kicad_ipc.source import InstalledKiCad, KiCadLiveSource
            # Load from KiCad still works: it connects on first use.
            source = KiCadLiveSource()
            return run(source=source, tool=InstalledKiCad(source),
                       snapshot=load(path), instance=instance)
        return _run_live(instance)
    finally:
        instance.release()


# The modules of requirements-standalone.txt, by the name they are imported under.
_MODULES = ("qtpy", "PySide6", "pyvista", "pyvistaqt", "numpy", "shapely", "scipy",
            "triangle", "pyamg", "plotly", "matplotlib", "yaml", "click")


def _say_missing(missing):
    print(f"This Python ({sys.executable}) does not have KiPI's packages "
          f"({', '.join(missing)} are missing).\n\nStart KiPI with kipi_launcher.py "
          "instead: it installs them into an environment of its own the first time.\n"
          f"    python \"{Path(__file__).resolve().parents[1] / 'kipi_launcher.py'}\"",
          file=sys.stderr)


def missing_packages():
    """KiPI's packages this Python cannot import, without importing any of them."""
    import importlib.util
    return [m for m in _MODULES if importlib.util.find_spec(m) is None]


def _open(path):
    """The source for the board file ``path``, or None (said on stderr) if KiPI cannot
    read it."""
    from kipi.sources import registry
    if not Path(path).exists():
        print(f"No such file: {path}", file=sys.stderr)
        return None
    try:
        return registry.open_board(path)
    except ValueError as e:
        print(e, file=sys.stderr)
        return None


def _run_live(instance) -> int:
    from kipi.gui.app import run
    from kipi.sources.kicad_ipc.extract import ExtractionError, connect
    from kipi.sources.kicad_ipc.source import InstalledKiCad, KiCadLiveSource
    from kipi.core.progress import ProgressReporter
    try:
        kicad, board = connect(progress=ProgressReporter())
    except ExtractionError as e:
        print(e, file=sys.stderr)
        return 1
    source = KiCadLiveSource(kicad, board)
    return run(source=source, tool=InstalledKiCad(source), instance=instance)


if __name__ == "__main__":
    # Windows, started windowed (the launcher): on to KiPI.exe, so Task Manager shows KiPI
    # rather than Python (#124).
    # The command line stays in this process: its output is this terminal's.
    code = None
    if not is_cli(sys.argv[1:]):
        from kipi.launcher.named_exe import relaunch
        code = relaunch(["-m", "kipi", *sys.argv[1:]])
    sys.exit(main() if code is None else code)
