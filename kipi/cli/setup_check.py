"""Check a setup against its board without solving (``kipi check``, #270).

* :func:`board_errors`  every reference, net and pad the setup names that the board lacks
* :func:`setup_errors`  those, plus each solve's own checks (DC, AC per probed rail,
  Coupled Noise per aggressor): what would stop a solve
"""

from __future__ import annotations

from typing import List

from kipi.core.model.board import BoardSnapshot


def board_errors(setup, snap: BoardSnapshot) -> List[str]:
    """What the setup names that ``snap`` does not have: nets, references, and each pin
    reference's pads on its net (AGENTS.md §15.2)."""
    errors: List[str] = []
    nets = {n.name for n in snap.nets}
    refs = {f.reference for f in snap.footprints}
    pads = {}
    for p in snap.pads:
        pads.setdefault((p.footprint, p.net), set()).add(p.number)
    errors += [f"net {n!r} is not on the board" for n in sorted(setup.pin_nets())
               if n not in nets]
    errors += [f"reference {r!r} is not on the board" for r in sorted(setup.part_refs())
               if r not in refs]

    def check(r, where):
        if r is None:
            return
        on_net = pads.get((r.ref, r.net), set())
        if not on_net:
            errors.append(f"{where}: {r.ref} has no pads on {r.net}")
            return
        errors.extend(f"{where}: {r.ref} pad {p} is not on {r.net}"
                      for p in r.pins if p not in on_net)

    for v in setup.vrms:
        for r in v.pin_refs():
            check(r, f"VRM {v.name}")
    for ld in setup.loads:
        check(ld.supply, f"Load {ld.name}")
        check(ld.ground, f"Load {ld.name}")
    for k in setup.links:
        for r in k.sides:
            check(r, f"Series link {k.name}")
    for p in setup.probes:
        if not p.on_die:
            check(p.rail, f"Probe {p.name}")
            check(p.ground, f"Probe {p.name}")
    for a in setup.aggressors:
        for i, ph in enumerate(a.phases, 1):
            check(ph.high_side, f"Aggressor {a.name}, phase {i}")
            check(ph.low_side, f"Aggressor {a.name}, phase {i}")
    for v in setup.victims:
        check(v.driver, f"Victim {v.net}")
        check(v.receiver, f"Victim {v.net}")
    if setup.nets is not None:
        errors += [f"net {n!r} is used but not in nets"
                   for n in sorted(setup.pin_nets() - set(setup.nets))]
    return errors


def setup_errors(setup, snap: BoardSnapshot) -> List[str]:
    """:func:`board_errors`, then the DC solve's checks, the AC checks of every rail a
    probe is on, and the Coupled Noise checks of every aggressor. Empty: nothing found."""
    from kipi.ac.checks import pick_ground, rail_nets, validate_ac
    from kipi.dc.pi.model import validate
    from kipi.noise.checks import validate_noise
    errors = board_errors(setup, snap)
    errors += [f"DC: {e}" for e in validate(setup)]
    for vrm in setup.vrms:
        gnd = pick_ground(snap, setup, vrm)
        rail = rail_nets(setup, vrm, gnd)
        if any(p.rail and p.rail.net in rail for p in setup.probes):
            errors += [f"AC {vrm.name}: {e}" for e in validate_ac(setup, vrm.name, gnd)]
    for agg in setup.aggressors:
        errors += [f"Noise {agg.name}: {e}" for e in validate_noise(setup, snap, agg)]
    # Problems found by more than one check (packages, shared probes) once each.
    return list(dict.fromkeys(errors))
