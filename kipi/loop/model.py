"""The Loop impedance part of the user's setup: the parts that close a loop between nets,
the probes it is looked into from, and the settings of its PEEC solve.

It lives in the setup file's ``loop:`` block (:class:`kipi.dc.pi.model.PISetup`), next to
the capacitor models it shares with AC and Coupled Noise. A *loop part* is a two-sided
part that joins two nets in the loop: a switch that conducts or a resistor (its
resistance and package inductance), a short, or a part left open. Its sides and values are a series link's
(:class:`~kipi.dc.pi.model.DcLink`, edited with the same editor), kept apart from the
setup's series links because a loop part is not one in DC: a switch's two sides are not
joined at DC. A *probe* is a high-frequency port: a ``+`` pad set and a ``-`` pad set, on
any nets, where the loop is opened to look into it.

Nothing here imports the DC model at import time, so the setup can import this module.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, List, Optional

if TYPE_CHECKING:                       # the setup model imports us
    from kipi.dc.pi.model import DcLink, PinRef

# A loop part's state: on (its resistance and inductance, or its SPICE model), a short
# (0 Ω), or open (left out of the loop).
PART_STATES = (("on", "On (R + L)"), ("short", "Short"), ("open", "Open"))


@dataclass
class LoopPart:
    """A part closing the loop between two nets: ``link`` holds its name, sides and values
    (R, ESL, an optional SPICE model), ``state`` how the solve takes it."""
    link: "DcLink"
    state: str = "on"

    @property
    def name(self) -> str:
        return self.link.name

    @name.setter
    def name(self, value: str):
        self.link.name = value

    def impedance(self, omega):
        """The part's impedance at angular frequency ``omega``; None when it is open."""
        if self.state == "open":
            return None
        if self.state == "short":
            return 0.0 * omega + 0j
        return self.link.impedance(omega)


@dataclass
class LoopProbe:
    """A port the loop's impedance is looked into from: between the ``plus`` pads and the
    ``minus`` pads, which may be on any nets."""
    name: str
    plus: "PinRef"
    minus: "PinRef"


@dataclass
class LoopSetup:
    parts: List[LoopPart] = field(default_factory=list)
    probes: List[LoopProbe] = field(default_factory=list)
    # The sweep: the copper is solved (PEEC) at solves_per_decade frequencies a decade, the
    # parts at points_per_decade with the copper's R and L interpolated in between.
    f_start_hz: float = 1e5
    f_stop_hz: float = 1e8
    points_per_decade: int = 40
    solves_per_decade: int = 1
    # The PEEC model: the copper within margin_mm of the parts' and probes' pads, on
    # ``layers`` (names; empty: the pads' layers and the next one inward). The fixed-grid
    # bars and the voxels have cells of cell_mm in the board plane (the voxels made smaller
    # than the narrowest gap between the loop's nets); the adaptive bars have cells of at
    # most max_cell_mm, finer along the loop's copper (see the engine).
    cell_mm: float = 0.25
    max_cell_mm: float = 2.0
    margin_mm: float = 3.0
    # Each edge of that box (grown to keep the loop's copper joined) moved by hand: left,
    # right, top and bottom as in the PCB editor, in mm; negative moves it inward.
    extend_mm: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    layers: List[str] = field(default_factory=list)
    # The copper of every other net in that region too (a ground pour round the loop, a
    # neighbouring trace): the eddy currents the loop induces in it lower its inductance
    # and raise its resistance as the frequency goes up. False: the loop's nets only.
    others: bool = True
    # The copper model: "bars" (FastHenry's: an adaptive quadtree of each layer's copper
    # as bars, no cells between the layers, so a thin core costs nothing), "bars_fixed"
    # (the same bars on a uniform grid of cell_mm, the classical model, for comparison)
    # or "pypeec" (PyPEEC's voxels, optional: a uniform grid through the board's thickness
    # too). The adaptive bars are max_cell_mm away from the loop's copper and an eighth
    # of it along its edges (and under and over them on the other layers), finer still
    # along narrow tracks and over a thin core. With bars, ``slices`` splits every bar
    # through the copper's thickness so the current can crowd to one face: the skin effect (and
    # proximity) through the thickness, shown as "Skin effect" in the panel. 1 is off
    # (uniform through the thickness; crowding across the width and eddy currents in
    # other copper stay), 3 gives each face a thin skin, where a trace's and the plane
    # under it's currents run at high frequency.
    engine: str = "bars"
    slices: int = 1
    # The adaptive bars' accuracy against speed: "accurate" (the cells grow slowly away
    # from the loop's copper), "balanced" or "fast" (twice and four times as fast a
    # growth: coarser, about 1.5 and 2 times as fast, 1 to 3 % and up to 6 % off on
    # plane pairs).
    accuracy: str = "accurate"
    # The capacitors with a model on two of the loop's nets, whose pads come within
    # cap_radius_mm of the parts' and probes' pads (edge to edge), are in the loop.
    caps: bool = True
    cap_radius_mm: float = 10.0
    # The capacitors as their ESR and ESL only (False: the loop's inductance at every
    # frequency, as a loop's is usually given), or their whole model, capacitance
    # included (True: the impedance with the decoupling's resonances).
    cap_capacitance: bool = False

    def pin_refs(self) -> List["PinRef"]:
        return ([r for p in self.parts for r in p.link.sides]
                + [r for p in self.probes for r in (p.plus, p.minus)])


def loop_from_dict(d: Optional[dict], pin: Callable, link: Callable) -> LoopSetup:
    """The ``loop:`` block of a setup file (none in files from before Loop mode); ``pin``
    and ``link`` read a pin reference and a series link as the setup does."""
    d = d or {}
    known = {f.name for f in dataclasses.fields(LoopSetup)} - {"parts", "probes"}
    s = LoopSetup(**{k: v for k, v in d.items() if k in known})
    s.layers = [str(x) for x in s.layers or []]
    s.extend_mm = ([float(x) for x in (s.extend_mm or [])] + [0.0] * 4)[:4]
    s.parts = [LoopPart(link(p["link"], pin), str(p.get("state", "on")))
               for p in d.get("parts", [])]
    s.probes = [LoopProbe(p["name"], pin(p["plus"]), pin(p["minus"]))
                for p in d.get("probes", [])]
    return s


def loop_to_dict(s: LoopSetup) -> dict:
    d = dataclasses.asdict(s)
    for p in d["parts"]:
        p["link"].pop("bias_a", None)       # set by a solve, never saved (as a link's)
        p["link"].pop("temp_c", None)
    return d
