"""The summary each command prints (#270): what was solved and every PASS/FAIL verdict,
from the verdicts the solvers and reports already give (nothing is judged anew here).

Each verdict is True (PASS), False (FAIL) or None (not judged: no requirement set).
:func:`overall` combines them; the exit code follows it (:func:`kipi.cli.session.exit_code`).
"""

from __future__ import annotations

from typing import Iterable, List, Optional


def overall(verdicts: Iterable[Optional[bool]]) -> Optional[bool]:
    """False if any verdict fails, else True if any passes, else None (nothing judged)."""
    judged = [bool(v) for v in verdicts if v is not None]
    if not judged:
        return None
    return all(judged)


def verdict_text(passed: Optional[bool]) -> str:
    return "-" if passed is None else ("PASS" if passed else "FAIL")


# ---------------------------------------------------------------------------
# DC
# ---------------------------------------------------------------------------

def dc(tree, snap, setup) -> dict:
    """A DC (or electro-thermal) solve: loads against their tolerance, VRMs against their
    current limit and input range, vias against the via current limit, copper against
    the thermal limits."""
    from kipi.dc.pi.report import layer_temps, thermal_passed, via_rows
    from kipi.dc.pi.vunits import margin
    loads = [{"name": l.name, "group": l.group, "current_a": l.current,
              "nominal_v": l.nominal, "v_worst_v": l.v_worst, "v_low_v": l.v_low,
              "v_high_v": l.v_high, "limit_low_v": l.limit_low, "limit_high_v": l.limit_high,
              "tolerance": l.tolerance, "drop_v": l.drop_worst, "drop_pct": l.drop_worst_pct,
              "margin_v": margin(l), "status": l.status, "passed": l.passed}
             for l in tree.loads]
    vrms = []
    for v in tree.vrms:
        # A VRM out of its input range (or dropout) cannot hold its rail: a FAIL, as the
        # loads it feeds are.
        passed = False if v.regulation else v.passed
        vrms.append({"name": v.name, "kind": v.kind, "v_set_v": v.v_set, "v_out_v": v.v_out,
                     "i_out_a": v.i_out, "v_in_v": v.v_in, "i_in_a": v.i_in,
                     "p_loss_w": v.p_loss, "current_limit_a": v.current_limit_a,
                     "regulation": v.regulation, "passed": passed})
    limit = setup.via_current_limit_a if setup is not None else None
    rows = via_rows(tree, snap, limit)
    vias = {"limit_a": limit, "count": len(rows),
            "max_a": rows[0].current if rows else None,
            "failed": [{"group": r.group, "label": r.label, "kind": r.kind, "x_mm": r.x,
                        "y_mm": r.y, "drill_mm": r.drill_mm, "current_a": r.current}
                       for r in rows if r.passed is not None and not r.passed],
            "passed": overall(r.passed for r in rows)}
    thermal = None
    if tree.thermal is not None:
        temps = layer_temps(tree, snap, setup.thermal if setup is not None else None)
        thermal = {"layers": [{"layer": r.layer, "t_max_c": r.t_max, "rise_c": r.rise,
                               "x_mm": r.x, "y_mm": r.y, "group": r.group,
                               "passed": r.passed} for r in temps],
                   "passed": thermal_passed(temps)}
    passed = overall([*(l["passed"] for l in loads), *(v["passed"] for v in vrms),
                      vias["passed"], thermal["passed"] if thermal else None])
    return {"passed": passed, "loads": loads, "vrms": vrms, "vias": vias, "thermal": thermal,
            "warnings": list(tree.warnings), "solve_s": tree.solve_s}


def dc_lines(s: dict) -> List[str]:
    out = []
    if s.get("loads"):
        out.append("Loads:")
        for l in s["loads"]:
            m = l["margin_v"]
            out.append(f"  {verdict_text(l['passed']):4}  {l['name']}: worst pin "
                       f"{_v(l['v_worst_v'])} of {_v(l['nominal_v'])}"
                       + (f", margin {m * 1e3:.3f} mV" if m is not None else "")
                       + (f" ({l['status']})" if l["status"] else ""))
    if s.get("vrms"):
        out.append("VRMs:")
        for v in s["vrms"]:
            lim = v["current_limit_a"]
            out.append(f"  {verdict_text(v['passed']):4}  {v['name']}: {v['i_out_a']:.4g} A out"
                       + (f" (limit {lim:g} A)" if lim is not None else "")
                       + (f"; {v['regulation']}" if v["regulation"] else ""))
    vias = s.get("vias")
    if vias and vias["count"]:
        lim = vias["limit_a"]
        out.append(f"Vias: {verdict_text(vias['passed']):4}  {vias['count']} vias, highest "
                   f"{vias['max_a']:.4g} A" + (f" (limit {lim:g} A, {len(vias['failed'])} over)"
                                               if lim is not None else ""))
    th = s.get("thermal")
    if th:
        out.append(f"Copper temperature: {verdict_text(th['passed'])}")
        for r in th["layers"]:
            out.append(f"  {verdict_text(r['passed']):4}  {r['layer']}: {r['t_max_c']:.1f} C "
                       f"(+{r['rise_c']:.1f} C)")
    return out


def _v(x) -> str:
    return "-" if x is None else f"{x:.5g} V"


# ---------------------------------------------------------------------------
# AC
# ---------------------------------------------------------------------------

def ac(result) -> dict:
    """One rail's AC solve: each probe's impedance against its target, where it comes
    closest to (or furthest over) it."""
    import numpy as np
    freqs = np.asarray(result.freqs)
    probes = []
    for c in result.probes:
        z, f = c.worst(freqs)
        t = c.target_at(freqs)
        target = None
        if t is not None:
            i = int(np.argmin(np.abs(freqs - f)))
            target = float(t[i]) if np.isfinite(t[i]) else None
        probes.append({"name": c.name, "worst_ohm": z, "at_hz": f, "target_ohm": target,
                       "passed": c.passed(freqs)})
    return {"rail": result.rail, "rail_nets": list(result.rail_nets), "ground": result.ground,
            "passed": overall(p["passed"] for p in probes), "probes": probes,
            "missing_caps": list(result.missing_caps), "warnings": list(result.warnings)}


def ac_lines(s: dict) -> List[str]:
    out = []
    for r in s.get("rails", []):
        out.append(f"Rail {r['rail']} against {r['ground']}: {verdict_text(r['passed'])}")
        for p in r["probes"]:
            tgt = (f" (target {_ohm(p['target_ohm'])})" if p["target_ohm"] is not None else "")
            out.append(f"  {verdict_text(p['passed']):4}  {p['name']}: {_ohm(p['worst_ohm'])} "
                       f"at {_hz(p['at_hz'])}{tgt}")
    return out


def _ohm(z) -> str:
    if z is None:
        return "-"
    return f"{z * 1e3:.4g} mOhm" if abs(z) < 1 else f"{z:.4g} Ohm"


def _hz(f) -> str:
    for scale, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if f >= scale:
            return f"{f / scale:.4g} {unit}"
    return f"{f:.4g} Hz"


# ---------------------------------------------------------------------------
# Coupled Noise
# ---------------------------------------------------------------------------

def noise(result) -> dict:
    """One aggressor's solve: each victim's peak noise against its margin."""
    victims = [{"name": v.name, "net": v.net, "peak_v": v.peak_v, "margin_v": v.margin_v,
                "ratio": v.ratio, "dominant": v.dominant, "scanned": bool(v.scanned),
                "passed": v.passed} for v in result.victims]
    return {"aggressor": result.aggressor, "vrm": result.vrm,
            "passed": overall(v["passed"] for v in victims), "victims": victims,
            "warnings": list(result.warnings)}


def noise_lines(s: dict) -> List[str]:
    out = []
    for a in s.get("aggressors", []):
        out.append(f"Aggressor {a['aggressor']}: {verdict_text(a['passed'])}")
        for v in a["victims"]:
            out.append(f"  {verdict_text(v['passed']):4}  {v['name']}: {v['peak_v'] * 1e3:.4g} mV "
                       f"peak, {v['margin_v'] * 1e3:.4g} mV margin")
    return out


# ---------------------------------------------------------------------------
# Common
# ---------------------------------------------------------------------------

def common_lines(s: dict) -> List[str]:
    """What every summary ends with: errors, files, the verdict."""
    out = [f"Error: {e['name']}: {e['error']}" for e in s.get("errors", [])]
    out += [f"Wrote {f}" for f in s.get("files", [])]
    out.append(f"Overall: {verdict_text(s.get('passed'))}"
               + (" (a solve failed)" if s.get("errors") else ""))
    return out
