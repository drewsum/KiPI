"""KiPI's command line (#270): run the DC, AC and Coupled Noise solves of a board from its
setup file, write their results and reports, and check or describe a setup, with no
window. Simulation parameters come only from the setup file, which the command line
never writes.

    kipi dc solve BOARD          kipi dc report BOARD RESULTS
    kipi ac solve BOARD          kipi ac report BOARD RESULTS
    kipi noise solve BOARD       kipi noise report BOARD RESULTS
    kipi check BOARD             kipi describe BOARD          kipi inventory BOARD
    kipi [gui] [BOARD]           (the window, as before)

Exit codes: 0 solved and everything judged passes; 1 something fails the setup's
requirements (``check``: problems found); 2 a usage error or an input that cannot be
read; 3 a solve that cannot run; 130 interrupted. See docs/cli.html.
"""

from __future__ import annotations

import click

from kipi import __version__
from kipi.cli.ac import ac
from kipi.cli.board import check, describe, inventory
from kipi.cli.dc import dc
from kipi.cli.noise import noise


@click.group("kipi", context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "--version", prog_name="KiPI")
def cli():
    """KiPI power integrity analysis without the window.

    Each solve reads BOARD (.kicad_pcb, ODB++, .hyp, .epro2 or a KiPI snapshot) and its
    setup file (<board stem>.kipi-setup.yml beside it, or --setup), and writes a results
    file and a report. `kipi BOARD` with no command opens the window, as before.

    Exit codes: 0 everything judged passes, 1 something fails the setup's requirements,
    2 an input cannot be read, 3 a solve cannot run, 130 interrupted."""


@cli.command("gui", context_settings={"ignore_unknown_options": True,
                                      "allow_extra_args": True},
             add_help_option=False)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def gui(args):
    """Open KiPI's window (`kipi gui --help` for its options)."""
    from kipi.__main__ import run_gui
    raise SystemExit(run_gui(list(args)))


for _command in (dc, ac, noise, check, describe, inventory):
    cli.add_command(_command)
