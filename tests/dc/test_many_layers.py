"""#272: a board with more copper layers than KiCad allows solves like any other."""

import pytest

from kipi.core.model.board import CopperLayer, DielectricLayer, Stackup
from kipi.core.model.layers import B_CU, F_CU, copper_id, inner_cu
from kipi.dc.pi.tree import solve_tree
from phase_boards import board, two_phase
from tree_boards import T, by_name

N = 34
D = 0.1                                      # each dielectric, mm


def _deep(snap):
    """``snap`` with its copper moved from F.Cu and B.Cu to In31.Cu and In32.Cu of a
    34-layer stackup, 1.5 mm apart as before."""
    move = {F_CU: inner_cu(31), B_CU: inner_cu(32)}
    ids = [copper_id(i, N) for i in range(N)]
    gap = {(inner_cu(31), inner_cu(32)): 1.5}
    copper, diel, z = [], [], 0.0
    for i in reversed(range(N)):             # bottom up
        copper.append(CopperLayer(ids[i], f"L{i + 1}", i, T, z))
        z += T
        if i:
            t = gap.get((ids[i - 1], ids[i]), D)
            diel.append(DielectricLayer(t, "FR4", 4.5, ids[i - 1], ids[i]))
            z += t
    snap.stackup = Stackup(copper[::-1], diel[::-1], z)
    for p in snap.pads:
        p.shapes = {move[k]: v for k, v in p.shapes.items()}
    for zn in snap.zones:
        zn.filled = {move[k]: v for k, v in zn.filled.items()}
    return snap


def test_a_34_layer_board_solves_like_its_two_layers():
    flat = solve_tree(board(), two_phase())
    deep = solve_tree(_deep(board()), two_phase())
    for name in ("J1", "U1"):
        a, b = by_name(flat.vrms, name), by_name(deep.vrms, name)
        assert b.i_out == pytest.approx(a.i_out, rel=1e-6)
    assert deep.loads and all(x.drop > 1e-4 for x in deep.loads)
    assert [x.drop for x in deep.loads] == pytest.approx([x.drop for x in flat.loads],
                                                        rel=1e-6)
    assert deep.warnings == flat.warnings
