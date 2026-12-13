"""Click options shared by the commands (#270). They choose inputs, outputs and which
solve runs; none sets a simulation parameter, which come only from the setup file."""

from __future__ import annotations

import click

BOARD = click.argument("board", type=click.Path(dir_okay=True))


def setup_option(fn):
    return click.option("--setup", "setup_file", type=click.Path(dir_okay=False),
                        help="The setup file. Default: <board stem>.kipi-setup.yml beside "
                             "the board, as the window loads it.")(fn)


def verbosity(fn):
    fn = click.option("-q", "--quiet", is_flag=True,
                      help="Only warnings and errors on stderr.")(fn)
    fn = click.option("-v", "--verbose", is_flag=True,
                      help="Debug messages on stderr too.")(fn)
    return fn


def json_option(fn):
    return click.option("--json", "as_json", is_flag=True,
                        help="Print the summary as JSON on stdout.")(fn)


def format_option(fn):
    return click.option("--format", "fmt", type=click.Choice(["html", "pdf"],
                                                             case_sensitive=False),
                        help="Report format. Default: the setup's. PDF needs no window; "
                             "where it cannot be made, the report is HTML.")(fn)


def output_options(csv: bool = False):
    """The output options of a solve command."""
    def deco(fn):
        opts = [
            click.option("--out", "out_dir", type=click.Path(file_okay=False),
                         help="Folder for the files written. Default: the setup file's "
                              "folder, where the window puts reports."),
            click.option("--results/--no-results", default=True, show_default=True,
                         help="Save a results file the window can open."),
            click.option("--report/--no-report", default=True, show_default=True,
                         help="Write the report."),
            format_option,
            click.option("--stamp/--no-stamp", default=True, show_default=True,
                         help="Time stamps in file names, as the window writes them; "
                              "--no-stamp gives fixed names (scripts, CI)."),
        ]
        if csv:
            opts.append(click.option("--csv", "csv_out", is_flag=True,
                                     help="Also write the result tables as CSV files."))
        opts += [json_option, verbosity]
        for o in reversed(opts):
            fn = o(fn)
        return fn
    return deco


def dc_input_options(fn):
    """How AC and Coupled Noise get the DC solution they build on (capacitor DC bias,
    diode currents, copper temperature)."""
    fn = click.option("--dc-results", type=click.Path(dir_okay=False),
                      help="Use the DC solution in this results file instead of solving DC "
                           "first.")(fn)
    fn = click.option("--no-dc", is_flag=True,
                      help="Use no DC solution (as the window before a DC solve).")(fn)
    return fn


def report_options(fn):
    """The options of a report command."""
    opts = [
        click.option("--out", "out_dir", type=click.Path(file_okay=False),
                     help="Folder for the report. Default: the results file's folder."),
        click.option("-o", "--output", "output", type=click.Path(dir_okay=False),
                     help="The report's file (one rail or aggressor only); the extension "
                          "sets the format."),
        format_option,
        click.option("--stamp/--no-stamp", default=True, show_default=True,
                     help="A time stamp in the report's name, as the window writes it."),
        json_option, verbosity,
    ]
    for o in reversed(opts):
        fn = o(fn)
    return fn


def level(quiet: bool, verbose: bool) -> int:
    return -1 if quiet else (1 if verbose else 0)
