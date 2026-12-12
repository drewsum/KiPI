"""Loop impedance mode: the impedance of any current loop, on one net or across several
(a converter's hot loop VIN -> high side -> SW -> low side -> GND -> capacitors, a gate
loop, a decoupling capacitor's mounting, a snubber loop), seen from probes between any
pads, with the board's copper solved by PEEC and closed through the loop's parts.

:mod:`.model` is the setup's ``loop:`` block, :mod:`.peec` the board N-port and circuit
solve, :mod:`.solver` the mode's solve, :mod:`.result` what it gives, :mod:`.fields` and
:mod:`.viz` the current density for the 3D view.
"""

import importlib.util

INSTALL_HINT = "pip install pypeec"


def available() -> bool:
    """PyPEEC can be imported (``pip install pypeec``)."""
    return importlib.util.find_spec("pypeec") is not None
