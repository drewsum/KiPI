"""What an AC solve covers, and whether the setup allows it.

An AC solve covers one *rail*: the net group driven by one VRM (its output nets, plus
nets joined to them by series links), against one ground: the ground net picked, plus the
ground nets series links join to it (#171), such as an analog ground tied to GND by a net
tie or a ferrite. VRMs carry no impedance in the AC model; they say which nets are
supplies.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from kipi.core.model.board import BoardSnapshot
from kipi.core.model.parts import is_capacitor_ref
from kipi.dc.pi.model import PISetup, Vrm


@dataclass
class CapCandidate:
    ref: str
    value: str
    nets: List[str]                      # distinct nets of its pads, sorted
    footprint: str = ""                  # library footprint, "library:name"


def capacitor_candidates(snap: BoardSnapshot, nets) -> List[CapCandidate]:
    """Capacitors (references C<n>) whose pads are all on the given nets, on at least two
    different nets: the parts a capacitor model can be assigned to."""
    nets = set(nets)
    pads_by_ref: Dict[str, List[str]] = {}
    for p in snap.pads:
        if p.footprint and is_capacitor_ref(p.footprint):
            pads_by_ref.setdefault(p.footprint, []).append(p.net)
    values = {f.reference: f.value for f in snap.footprints}
    footprints = {f.reference: f.footprint for f in snap.footprints}
    out = []
    for ref, pad_nets in pads_by_ref.items():
        distinct = sorted(set(pad_nets))
        if len(distinct) >= 2 and all(n and n in nets for n in distinct):
            out.append(CapCandidate(ref, values.get(ref, ""), distinct,
                                    footprints.get(ref, "")))
    return sorted(out, key=lambda c: _ref_key(c.ref))


def _ref_key(ref: str):
    import re
    m = re.match(r"([A-Za-z_]*)(\d*)(.*)", ref)
    return (m.group(1), int(m.group(2)) if m.group(2) else -1, m.group(3))


def rail_nets(setup: PISetup, vrm: Vrm, gnd: str = "") -> frozenset:
    """The nets of the rail driven by ``vrm``: its output net plus the nets series links
    join to it. Links to the ground (:func:`ground_nets` of ``gnd``) are parts across the
    rail, not joins."""
    return _joined(setup, vrm.output.net, ground_nets(setup, vrm, gnd))


def ground_nets(setup: PISetup, vrm: Vrm, gnd: str) -> frozenset:
    """``gnd`` and the nets series links join to it (#171): an analog ground tied to GND by
    a net tie, a 0 Ω resistor or a ferrite returns the rail's current too. The rail's own
    nets and every VRM's output and input nets are supplies, never ground."""
    if not gnd:
        return frozenset()
    supplies = {v.output.net for v in setup.vrms} | {v.input.net for v in setup.vrms
                                                      if v.input}
    rail = _joined(setup, vrm.output.net, {gnd})
    return _joined(setup, gnd, (rail | supplies) - {gnd})


def _joined(setup: PISetup, net: str, stop) -> frozenset:
    """``net`` and the nets series links join to it, through no link that touches a net
    in ``stop``: a multi-pin part's (#193) nets joined at DC, pair by pair."""
    links = [(a, b) for k in setup.links for a, b in k.joins()
             if a not in stop and b not in stop]
    out, todo = {net}, [net]
    while todo:
        n = todo.pop()
        for a, b in links:
            other = b if a == n else a if b == n else None
            if other is not None and other not in out:
                out.add(other)
                todo.append(other)
    return frozenset(out)


def default_ground(vrm: Optional[Vrm]) -> str:
    return vrm.ground.net if vrm is not None and vrm.ground else ""


def pick_ground(snap: BoardSnapshot, setup: PISetup, vrm: Optional[Vrm]) -> str:
    """The ground an AC solve of ``vrm``'s rail uses when none is named, as the AC panel
    picks it: the setup's last one, else the VRM's ground net, else the first net the
    board's names mark as a ground (of the setup's nets, if it has any); "" if none."""
    want = setup.ac.ground or default_ground(vrm)
    if want:
        return want
    from kipi.core.model.nets import classify_nets
    kinds = classify_nets(snap)
    nets = list(setup.nets) if setup.nets else sorted(kinds)
    return next((n for n in nets if kinds.get(n) == "ground"), "")


def rail_caps(snap: BoardSnapshot, setup: PISetup, rail: frozenset,
              gnd) -> Tuple[List[tuple], List[str]]:
    """Capacitors in the solve: [(ref, model, rail net, pads rail side, pads ground side)],
    and the references of capacitors between the rail and ground that have no model.
    ``gnd`` is the ground net, or the ground's nets."""
    from kipi.ac.model import caps_dict
    grounds = {gnd} if isinstance(gnd, str) else set(gnd)
    models = caps_dict(setup.caps)
    pads_by_ref: Dict[str, list] = {}
    for p in snap.pads:
        if p.footprint and is_capacitor_ref(p.footprint):
            pads_by_ref.setdefault(p.footprint, []).append(p)
    used, missing = [], []
    for ref, pads in sorted(pads_by_ref.items(), key=lambda t: _ref_key(t[0])):
        a = [p for p in pads if p.net in rail]
        b = [p for p in pads if p.net in grounds]
        if not a or not b or len(a) + len(b) != len(pads):
            continue
        if ref in models:
            used.append((ref, models[ref], a[0].net, [p.id for p in a], [p.id for p in b]))
        else:
            missing.append(ref)
    return used, missing


def validate_ac(setup: PISetup, vrm_name: str, gnd: str) -> List[str]:
    """Problems that stop an AC solve of the rail driven by ``vrm_name`` (empty = OK)."""
    errors: List[str] = []
    vrm = next((v for v in setup.vrms if v.name == vrm_name), None)
    if vrm is None:
        return ["Pick the rail to simulate (add a VRM on it first)" if not setup.vrms
                else "Pick the rail to simulate"]
    if not (vrm.bandwidth_khz and vrm.bandwidth_khz > 0):
        # The solve is open loop: without the bandwidth the targets would be judged where
        # the converter's loop holds the rail (#183).
        errors.append(f"VRM {vrm.name}: enter its control loop bandwidth (VRMs tab); probe "
                      "targets apply above it")
    if not gnd:
        errors.append("Pick the ground net")
    s = setup.ac
    if not (s.f_start_hz > 0 and s.f_stop_hz > s.f_start_hz):
        errors.append("The stop frequency must be above the start frequency")
    if s.points_per_decade < 1:
        errors.append("Use at least one point per decade")
    if s.aging and not s.aging_hours > 0:
        errors.append("Enter the hours the capacitors have operated, or untick capacitor aging")

    names = [m.name for m in setup.caps]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        errors.append(f"Capacitor model names must be unique: {', '.join(dupes)}")
    seen: Dict[str, str] = {}
    for m in setup.caps:
        missing = [what for what, v in (("capacitance", m.capacitance_f), ("ESL", m.esl_h),
                                        ("ESR", m.esr_ohm)) if not v > 0]
        if missing and m.refs:
            errors.append(f"Capacitor model {m.name}: enter its {', '.join(missing)}")
        for ref in m.refs:
            if ref in seen:
                errors.append(f"{ref} is in two capacitor models ({seen[ref]}, {m.name})")
            seen[ref] = m.name

    names = [p.name for p in setup.probes]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        errors.append(f"Probe names must be unique: {', '.join(dupes)}")
    rail = rail_nets(setup, vrm, gnd)
    grounds = ground_nets(setup, vrm, gnd)
    on_rail = [p for p in setup.probes if p.rail and p.rail.net in rail]
    for p in setup.probes:
        if p.rail is None or p.ground is None:
            errors.append(f"Probe {p.name}: set both its supply pins and its ground pins")
    for p in on_rail:
        if p.ground and gnd and p.ground.net not in grounds:
            errors.append(f"Probe {p.name}: its ground pins are on {p.ground.net}, not on "
                          f"the ground being simulated ({gnd}). If {p.ground.net} is tied "
                          f"to {gnd} (a net tie, a 0 Ω resistor, a ferrite), add a series "
                          "link between them")
        if p.target_custom:
            fs = [f for f, _ in p.target_points]
            if not p.target_points:
                errors.append(f"Probe {p.name}: add at least one point to its custom target")
            elif not all(f > 0 and z > 0 for f, z in p.target_points):
                errors.append(f"Probe {p.name}: every custom target point needs a frequency "
                              "and an impedance above zero")
            elif len(set(fs)) != len(fs):
                errors.append(f"Probe {p.name}: two custom target points are at the same "
                              "frequency")
        elif p.target_ohm is not None and not p.target_ohm > 0:
            errors.append(f"Probe {p.name}: the target impedance must be positive")
    from kipi.ac.package import validate as validate_packages
    errors += validate_packages(setup)
    if not on_rail:
        errors.append(f"Add a probe on {' / '.join(sorted(rail))} (the device whose supply "
                      "impedance you want)")
    if gnd and gnd in rail:
        errors.append(f"{gnd} is part of the rail; pick a ground net")
    for k in setup.links:
        if k.esl_h is not None and k.esl_h < 0:
            errors.append(f"Series link {k.name}: ESL cannot be negative")
    return errors
