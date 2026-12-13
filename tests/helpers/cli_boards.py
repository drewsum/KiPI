"""The command line's tests (#270): example boards copied to a temporary folder, and
running ``kipi`` in-process."""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def copy_board(name, tmp_path, edit=None, folder="validation"):
    """Copy example board ``name`` (snapshot and setup) into ``tmp_path``, the setup
    changed by ``edit(setup)`` if given; the snapshot's path."""
    from kipi.dc.pi.model import PISetup
    src = ROOT / "examples" / folder / name if folder else ROOT / "examples" / name
    snap = tmp_path / f"{name}.kipi.json.gz"
    shutil.copy(src / f"{name}.kipi.json.gz", snap)
    setup_file = tmp_path / f"{name}.kipi-setup.yml"
    if edit is None:
        shutil.copy(src / f"{name}.kipi-setup.yml", setup_file)
    else:
        setup = PISetup.load(src / f"{name}.kipi-setup.yml")
        edit(setup)
        setup.save(setup_file)
    return snap


def run(*args):
    """Run ``kipi args`` in-process; the Click result (exit_code, stdout, stderr)."""
    from click.testing import CliRunner

    from kipi.cli import cli
    try:
        runner = CliRunner(mix_stderr=False)        # Click 8.1: stderr kept apart
    except TypeError:
        runner = CliRunner()                        # Click 8.2: always apart
    return runner.invoke(cli, [str(a) for a in args], catch_exceptions=False)
