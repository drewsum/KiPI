"""Hot-loop impedance and current density with PyPEEC (an optional dependency): the board's
copper as a voxel N-port between the parts' pads, closed through the parts' lumped values.

:func:`available` says whether PyPEEC is installed; :mod:`.hot_loop` solves one phase's
loop; :mod:`.port` is the general extraction and circuit solve under it.
"""

import importlib.util


def available() -> bool:
    """PyPEEC can be imported (``pip install pypeec``)."""
    return importlib.util.find_spec("pypeec") is not None
