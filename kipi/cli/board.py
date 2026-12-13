"""Read-only commands (#270): ``check`` a setup against its board, ``describe`` what can be
solved, and the board's ``inventory`` for writing a setup (AGENTS.md)."""

from __future__ import annotations

from collections import defaultdict

import click

from kipi.cli import options, session
from kipi.cli.session import CliError, command


@click.command("check")
@options.BOARD
@options.setup_option
@options.json_option
@options.verbosity
@command
def check(board, setup_file, as_json, quiet, verbose):
    """Check BOARD's setup file without solving: every reference, net and pad it names
    against the board, and what would stop the DC, AC or Coupled Noise solve.

    Exits 0 when nothing is found, 1 with the problems listed, 2 when an input cannot be
    read."""
    from kipi.cli.setup_check import setup_errors
    session.setup_logging(options.level(quiet, verbose))
    prog = session.progress()
    sess = session.open_session(board, setup_file, None, prog)
    errors = setup_errors(sess.setup, sess.snap)
    out = {"board": str(board), "setup": str(sess.setup_path), "errors": errors,
           "passed": not errors}
    session.emit(out, as_json, lambda s: [*(f"Error: {e}" for e in s["errors"]),
                                          "OK" if s["passed"] else
                                          f"{len(s['errors'])} problem(s)"])
    return session.OK if not errors else session.FAILED


@click.command("describe")
@options.BOARD
@options.setup_option
@options.json_option
@options.verbosity
@command
def describe(board, setup_file, as_json, quiet, verbose):
    """What BOARD's setup holds and what the commands can solve: its VRMs (AC rails),
    loads, series links, probes, aggressors and victims."""
    session.setup_logging(options.level(quiet, verbose))
    prog = session.progress()
    snap = session.load_board(board, prog)
    try:
        setup_path = session.find_setup_file(snap, board, setup_file)
    except CliError:
        if setup_file:
            raise
        setup_path = None
    setup = session.load_setup(setup_path) if setup_path else None
    out = describe_dict(snap, setup)
    out.update(board=str(board), setup=str(setup_path) if setup_path else None)
    session.emit(out, as_json, describe_lines)
    return session.OK


def describe_dict(snap, setup) -> dict:
    out = {"board_name": snap.board_name,
           "copper_layers": [c.name for c in snap.stackup.copper],
           "nets": len(snap.nets), "footprints": len(snap.footprints)}
    if setup is None:
        return out

    def net(r):
        return r.net if r else None

    out["vrms"] = [{"name": v.name, "kind": v.kind, "voltage": v.voltage,
                    "output_net": net(v.output), "input_net": net(v.input),
                    "ground_net": net(v.ground), "current_limit_a": v.current_limit_a,
                    "bandwidth_khz": v.bandwidth_khz} for v in setup.vrms]
    out["loads"] = [{"name": l.name, "net": net(l.supply), "ground_net": net(l.ground),
                     "current_a": sum(g.current for g in l.groups) if l.groups else l.current}
                    for l in setup.loads]
    out["links"] = [{"name": k.name, "nets": [r.net for r in k.sides if r],
                     "resistance": k.resistance} for k in setup.links]
    out["probes"] = [{"name": p.name, "net": net(p.rail), "ground_net": net(p.ground),
                      "target_ohm": p.target_ohm, "custom_target": p.target_custom}
                     for p in setup.probes]
    out["aggressors"] = [{"name": a.name, "vrm": a.vrm, "fsw_hz": a.fsw_hz}
                         for a in setup.aggressors]
    out["victims"] = [{"net": v.net, "preset": v.preset} for v in setup.victims]
    out["thermal"] = bool(setup.thermal.enabled)
    out["ac"] = {"rail": setup.ac.rail, "ground": setup.ac.ground,
                 "f_start_hz": setup.ac.f_start_hz, "f_stop_hz": setup.ac.f_stop_hz}
    out["noise"] = {"aggressor": setup.noise.aggressor}
    return out


def describe_lines(s: dict):
    out = [f"Board: {s['board']} ({s['board_name']}): {len(s['copper_layers'])} copper "
           f"layers ({', '.join(s['copper_layers'])}), {s['nets']} nets, {s['footprints']} "
           "footprints"]
    if s.get("setup") is None:
        out.append("No setup file (write <board stem>.kipi-setup.yml, see AGENTS.md)")
        return out
    out.append(f"Setup: {s['setup']}")
    sections = [
        ("VRMs (kipi ac solve --rail NAME)", "vrms",
         lambda v: f"{v['name']} [{v['kind']}] {v['voltage']:g} V on {v['output_net']}"),
        ("Loads", "loads", lambda l: f"{l['name']}: {l['current_a']:g} A from {l['net']}"),
        ("Series links", "links", lambda k: f"{k['name']}: {' / '.join(k['nets'])}"),
        ("AC probes", "probes", lambda p: f"{p['name']} on {p['net']}"),
        ("Aggressors (kipi noise solve --aggressor NAME)", "aggressors",
         lambda a: f"{a['name']} (VRM {a['vrm']}, {a['fsw_hz']:g} Hz)"),
        ("Victims", "victims", lambda v: f"{v['net']} [{v['preset']}]"),
    ]
    for title, key, fmt in sections:
        if s.get(key):
            out.append(f"{title}:")
            out += [f"  {fmt(x)}" for x in s[key]]
    out.append(f"Thermal co-simulation: {'on' if s['thermal'] else 'off'}")
    return out


@click.command("inventory")
@options.BOARD
@options.json_option
@options.verbosity
@command
def inventory(board, as_json, quiet, verbose):
    """List BOARD's footprints with their values and nets, then each net's pads by part:
    the references, nets and pad numbers a setup file names."""
    session.setup_logging(options.level(quiet, verbose))
    snap = session.load_board(board, session.progress())
    pads = {p.id: p for p in snap.pads}
    by_net = defaultdict(lambda: defaultdict(list))
    for p in snap.pads:
        if p.net and p.footprint:
            by_net[p.net][p.footprint].append(p.number)
    footprints = []
    for fp in sorted(snap.footprints, key=lambda f: f.reference):
        nets = sorted({pads[i].net for i in fp.pad_ids if i in pads and pads[i].net})
        footprints.append({"ref": fp.reference, "value": fp.value,
                           "footprint": fp.footprint, "nets": nets})
    out = {"board": str(board), "copper_layers": [c.name for c in snap.stackup.copper],
           "footprints": footprints,
           "nets": {n: dict(sorted(by_net[n].items())) for n in sorted(by_net)}}
    session.emit(out, as_json, inventory_lines)
    return session.OK


def inventory_lines(s: dict):
    out = [f"Copper layers: {', '.join(s['copper_layers'])}", "", "Footprints:"]
    out += [f"  {f['ref']:8} {f['value']:20} {f['footprint']:45} {', '.join(f['nets'])}"
            for f in s["footprints"]]
    out += ["", "Nets (pads by part):"]
    for n, parts in s["nets"].items():
        out.append(f"  {n}: " + "; ".join(f"{ref} {','.join(pins)}"
                                          for ref, pins in parts.items()))
    return out
