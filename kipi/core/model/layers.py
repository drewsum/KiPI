"""KiPI's copper layer ids.

Every board reader numbers copper layers the same way, so setups, snapshots and results
mean the same layer whatever file or tool the board came from. The values are KiCad's
``BoardLayer`` enum (F.Cu = 3, In1.Cu .. In30.Cu = 4 .. 33, B.Cu = 34), which every
snapshot and results file written so far already uses.

KiCad stops at 32 copper layers; ODB++, HyperLynx and EasyEDA Pro boards can have more
(#272). Their inner layers past In30.Cu take ids from ``EXTRA_INNER_BASE`` on (In31.Cu =
1031), clear of every KiCad ``BoardLayer`` value, so the ids above keep their meaning. The
copper's stack order comes from the stackup, never from comparing ids.
"""

from __future__ import annotations

import re
from typing import Optional

F_CU = 3
B_CU = 34
KICAD_MAX_INNER = 30          # In1.Cu .. In30.Cu have KiCad's ids
EXTRA_INNER_BASE = 1000       # In<n>.Cu past In30.Cu is EXTRA_INNER_BASE + n


def inner_cu(n: int) -> int:
    """The id of In<n>.Cu, ``n`` from 1: KiCad's for In1..In30, else past KiCad's ids."""
    if n < 1:
        raise ValueError(f"inner copper layer In{n}.Cu is out of range (from In1.Cu)")
    return F_CU + n if n <= KICAD_MAX_INNER else EXTRA_INNER_BASE + n


def inner_number(layer_id: int) -> Optional[int]:
    """``n`` of an inner layer's id In<n>.Cu, or None for any other id."""
    if F_CU < layer_id < B_CU:
        return layer_id - F_CU
    if layer_id > EXTRA_INNER_BASE + KICAD_MAX_INNER:
        return layer_id - EXTRA_INNER_BASE
    return None


def is_inner(layer_id: int) -> bool:
    return inner_number(layer_id) is not None


def copper_id(index: int, n_layers: int) -> int:
    """The id of the copper layer at ``index`` (0 = top) in a stack of ``n_layers``, for
    readers whose files only give the stack order."""
    if not 0 <= index < n_layers:
        raise ValueError(f"layer index {index} is outside a {n_layers}-layer stack")
    if index == 0:
        return F_CU
    if index == n_layers - 1:
        return B_CU
    return inner_cu(index)


def canonical_name(layer_id: int) -> str:
    """KiCad's name for the layer ("F.Cu", "In2.Cu", "B.Cu")."""
    if layer_id == F_CU:
        return "F.Cu"
    if layer_id == B_CU:
        return "B.Cu"
    n = inner_number(layer_id)
    if n is not None:
        return f"In{n}.Cu"
    return str(layer_id)


_INNER_NAME = re.compile(r"In(\d+)\.Cu$")


def id_from_name(name: str) -> Optional[int]:
    """The id of a canonical copper layer name, or None for any other name."""
    if name == "F.Cu":
        return F_CU
    if name == "B.Cu":
        return B_CU
    m = _INNER_NAME.match(name)
    if m and int(m.group(1)) >= 1:
        return inner_cu(int(m.group(1)))
    return None
