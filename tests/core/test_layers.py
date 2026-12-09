"""KiPI's copper layer ids, which every board reader shares."""

import pytest

from kipi.core.model import layers


def test_ids_follow_the_stack():
    assert layers.copper_id(0, 4) == layers.F_CU
    assert layers.copper_id(1, 4) == layers.inner_cu(1)
    assert layers.copper_id(2, 4) == layers.inner_cu(2)
    assert layers.copper_id(3, 4) == layers.B_CU
    assert layers.copper_id(0, 1) == layers.F_CU
    with pytest.raises(ValueError):
        layers.copper_id(4, 4)


def test_names_round_trip():
    for lid in [layers.F_CU, layers.B_CU] + [layers.inner_cu(n) for n in range(1, 31)]:
        assert layers.id_from_name(layers.canonical_name(lid)) == lid
    assert layers.canonical_name(layers.inner_cu(7)) == "In7.Cu"
    assert layers.id_from_name("GND_PLANE") is None
    assert layers.id_from_name("In0.Cu") is None


def test_more_inner_layers_than_kicad():
    """#272: boards from other tools can have more than 32 copper layers. Their extra
    inner layers get ids clear of KiCad's, and keep their names and order."""
    ids = [layers.copper_id(i, 34) for i in range(34)]
    assert ids[0] == layers.F_CU and ids[-1] == layers.B_CU
    assert ids[30] == 33 and ids[31] == 1031 and ids[32] == 1032
    assert len(set(ids)) == 34
    assert all(layers.is_inner(lid) for lid in ids[1:-1])
    assert [layers.canonical_name(lid) for lid in ids[30:]] == [
        "In30.Cu", "In31.Cu", "In32.Cu", "B.Cu"]
    for lid in ids:
        assert layers.id_from_name(layers.canonical_name(lid)) == lid
    # Nothing between KiCad's ids and the extra layers' is taken as copper.
    assert not any(layers.is_inner(i) for i in range(layers.B_CU, 1031))
    # Readers that order copper by id (F.Cu first, B.Cu last) still get the stack order.
    assert sorted(ids, key=lambda i: (i == layers.B_CU, i)) == ids


def test_extra_inner_layers_have_colors():
    from kipi.core.viz.layer_colors import DEFAULT_COPPER, default_rgb, layer_key
    key = layer_key(layers.inner_cu(31), 31, 34)
    assert key == "in31" and key not in DEFAULT_COPPER      # KiCad's theme stops at in30
    assert default_rgb(key) == DEFAULT_COPPER["in24"]          # its repeat goes on
    assert default_rgb("in7") == DEFAULT_COPPER["in7"]


def test_inner_range():
    assert layers.is_inner(layers.inner_cu(1)) and layers.is_inner(layers.inner_cu(30))
    assert not layers.is_inner(layers.F_CU) and not layers.is_inner(layers.B_CU)
    with pytest.raises(ValueError):
        layers.inner_cu(0)


def test_ids_are_kicads_board_layers():
    """Snapshots and results already saved use KiCad's ids, so KiPI's must stay equal."""
    pytest.importorskip("kipy")
    from kipy.proto.board.board_types_pb2 import BoardLayer
    assert layers.F_CU == BoardLayer.BL_F_Cu
    assert layers.B_CU == BoardLayer.BL_B_Cu
    for n in range(1, 31):
        assert layers.inner_cu(n) == getattr(BoardLayer, f"BL_In{n}_Cu")
