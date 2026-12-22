"""The copper of the loop region as bars, the way FastHenry takes a conductor.

Each modelled copper layer is covered by a quadtree of square cells, fine where current
crowds and coarse elsewhere: the target size grows with the distance from the edges of
the loop's own copper, projected through all layers. So a plane gets fine cells exactly
under (or over) the loop's traces and pads, where its return and eddy currents gather,
and only there. Neighbouring cells differ by at most a factor two in size.

A cell belongs to the net whose copper holds its centre. Two face-adjacent cells of the
same net and layer are joined by a bar along x or y, from centre to centre, as wide as
the smaller cell and as thick as the foil (or a slice of it: ``slices`` splits every bar
through the copper's thickness, so the current can also crowd towards one face). Vias
and plated pad holes are bars along z between the cells that hold them on each layer.
A terminal's pads are one node: every cell inside them is merged into it.

Coordinates in the mesh are metres (KiCad's y down kept), so the inductance formulas
take them as they are.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import shapely
from shapely.geometry import box

from kipi.core.geometry.copper import net_layer_copper, poly_to_shapely
from kipi.loop import peec as pp

MM = 1e-3
RHO_CU = pp.RHO_CU
H_MIN_MM = 0.02                 # the finest cell ever made
GRADE = 0.25                    # a cell may grow by this much per mm from the loop's edges
# (0.5 put a 2 mm microstrip's inductance 17 % under the uniform grid's; 0.25 within 0.1 %.
# Since the jogs at the 2:1 steps, 0.5 still puts a plane pair's loop 1 to 3.5 % high,
# the most over a 0.1 mm core, where 0.25 stays within 0.3 %.)
# The accuracy the setup asks for, as a grading: "accurate" is GRADE; the others trade
# accuracy for speed (Loop impedance's Accuracy setting, PEEC tab).
GRADES = {"accurate": GRADE, "balanced": 0.5, "fast": 1.0}
PLATING_MM = 0.025              # a plated hole's wall
MAX_CELLS = 400_000
# Cells across a track of the loop's: a narrower track than this many finest cells gets
# cells of its width over this count along it (fewer break a diagonal track up, as one
# joined only at the cells' corners), graded out to the finest cells around it.
CELLS_PER_TRACE = 2
# A narrow track's cells may be this much larger than its width over CELLS_PER_TRACE:
# the levels under h_fine halve, and the next one down would quadruple their number.
NARROW_SLACK = 1.3


class MeshError(RuntimeError):
    pass


SKIN = 0.1                      # each face's slice, a share of the foil's thickness


def slice_fractions(slices: int):
    """How ``slices`` splits a foil through its thickness: (share, offset from the bottom)
    per slice. One slice is the whole foil. From three on, the two faces get a thin skin
    of :data:`SKIN` each and the core the rest in equal parts: at high frequency the
    current of a plane and of a trace over it runs on their facing surfaces, and with
    the skins the loop sees the gap itself rather than the gap plus a foil's thickness
    (a 0.5 mm trace over a 0.1 mm core: 20 % high in one slice, within 2 % with 3)."""
    n = max(1, int(slices))
    if n == 1:
        shares = [1.0]
    elif n == 2:
        shares = [0.5, 0.5]
    else:
        shares = [SKIN] + [(1 - 2 * SKIN) / (n - 2)] * (n - 2) + [SKIN]
    offsets = np.concatenate([[0.0], np.cumsum(shares)[:-1]])
    return list(zip(shares, offsets))


@dataclass
class BarMesh:
    bars: np.ndarray            # (n, 6): lower corner and size, metres
    axis: np.ndarray            # (n,): 0 x, 1 y, 2 z, the current's direction
    r: np.ndarray               # (n,): resistance, ohms
    a: np.ndarray               # (n,): node the bar's current leaves (lower coordinate)
    b: np.ndarray               # (n,): node it enters
    n_nodes: int
    layer: np.ndarray           # (n,): layer id of an x/y bar, -1 for a z bar
    net: List[str]              # (n,): the bar's net
    terminal_node: Dict[pp.Terminal, int] = field(default_factory=dict)
    cells: int = 0
    h_fine_mm: float = 0.0
    h_max_mm: float = 0.0
    stats: dict = field(default_factory=dict)
    # The cells, for drawing: centre (mm), side (mm) and layer, and per bar the cells at
    # its two ends (-1: a jog's corner or a hole).
    cell_xy: np.ndarray = field(default_factory=lambda: np.zeros((0, 2)))
    cell_size: np.ndarray = field(default_factory=lambda: np.zeros(0))
    cell_layer: np.ndarray = field(default_factory=lambda: np.zeros(0, int))
    bar_cells: np.ndarray = field(default_factory=lambda: np.zeros((0, 2), int))
    # Per bar its position (the slices of one bar through the foil share it, and come one
    # after another) and its share of the foil's thickness.
    pos: np.ndarray = field(default_factory=lambda: np.zeros(0, int))
    frac: np.ndarray = field(default_factory=lambda: np.zeros(0))


class _Quadtree:
    """Square cells of one layer over ``crop`` (mm): level 0 has side ``s0``, each next
    level half that. Leaves are kept as (level, i, j)."""

    def __init__(self, crop, s0: float, levels: int):
        self.x0, self.y0 = crop[0], crop[1]
        self.s0, self.levels = s0, levels
        nx = max(1, math.ceil((crop[2] - crop[0]) / s0))
        ny = max(1, math.ceil((crop[3] - crop[1]) / s0))
        self.leaves: Dict[int, set] = {lv: set() for lv in range(levels + 1)}
        self.leaves[0] = {(i, j) for i in range(nx) for j in range(ny)}

    def size(self, lv: int) -> float:
        return self.s0 / (1 << lv)

    def centres(self, lv: int, keys) -> np.ndarray:
        s = self.size(lv)
        k = np.array(list(keys), float).reshape(-1, 2)
        return np.column_stack([self.x0 + (k[:, 0] + 0.5) * s, self.y0 + (k[:, 1] + 0.5) * s])

    def split(self, lv: int, keys) -> None:
        for i, j in keys:
            self.leaves[lv].discard((i, j))
            self.leaves[lv + 1].update({(2 * i, 2 * j), (2 * i + 1, 2 * j),
                                        (2 * i, 2 * j + 1), (2 * i + 1, 2 * j + 1)})

    def leaf_at(self, x: float, y: float) -> Optional[Tuple[int, int, int]]:
        for lv in range(self.levels, -1, -1):
            s = self.size(lv)
            key = (math.floor((x - self.x0) / s), math.floor((y - self.y0) / s))
            if key in self.leaves[lv]:
                return (lv, *key)
        return None

    def balance(self) -> None:
        """Split cells until no leaf has a face neighbour more than one level coarser."""
        changed = True
        while changed:
            changed = False
            for lv in range(self.levels, 1, -1):
                s = self.size(lv)
                todo = set()
                for i, j in self.leaves[lv]:
                    cx, cy = self.x0 + (i + 0.5) * s, self.y0 + (j + 0.5) * s
                    for dx, dy in ((s, 0), (-s, 0), (0, s), (0, -s)):
                        n = self.leaf_at(cx + dx, cy + dy)
                        if n is not None and n[0] < lv - 1:
                            todo.add(n)
                for nlv, i, j in todo:
                    if (i, j) in self.leaves[nlv]:
                        self.split(nlv, [(i, j)])
                        changed = True


def _loop_edges(snap, nets: Sequence[str], layers: Sequence[int], crop_poly):
    """The edges of the loop nets' copper in the crop (mm), by layer: where the size
    field is finest."""
    out = {}
    for l in layers:
        lines = []
        for net in nets:
            g = net_layer_copper(snap, net, l, cut_drills=False)
            if g is not None and not g.is_empty:
                g = g.intersection(crop_poly)
                if not g.is_empty:
                    lines.append(g.boundary)
        if lines:
            out[l] = shapely.union_all(lines)
            shapely.prepare(out[l])
    return out


def _narrow_tracks(snap, nets: Sequence[str], layers: Sequence[int], crop_poly,
                   h_fine: float) -> List[Tuple[int, object, float]]:
    """The loop's tracks too narrow for ``h_fine`` cells, by layer and width: [(layer,
    their copper, the cell they need)], so the cells are fine where the track is, on its
    own layer, not all over the board. (A plane above or below takes its current across
    the gap, which spreads it: the track's edges refine it as any edge of the loop's.)"""
    by_w: Dict[Tuple[int, float], list] = {}
    for t in snap.tracks:
        if t.net in nets and t.layer in layers and t.width_mm / CELLS_PER_TRACE < h_fine:
            by_w.setdefault((t.layer, round(t.width_mm, 4)), []).append(
                shapely.LineString([t.start, t.end]).buffer(t.width_mm / 2))
    out = []
    for (l, w), geoms in sorted(by_w.items()):
        g = shapely.union_all(geoms).intersection(crop_poly)
        if not g.is_empty:
            shapely.prepare(g)
            out.append((l, g, max(H_MIN_MM, w / CELLS_PER_TRACE)))
    return out


# A bar cut back to a pad's outline keeps this share of its width as its length at least.
MIN_LENGTH_SHARE = 0.05


def _to_outline(p, q, axis: int, pad, w: float):
    """``p`` (inside ``pad``) moved along ``axis`` towards ``q`` to where the segment
    leaves the pad; ``p`` itself if it is not inside, and no closer to ``q`` than
    :data:`MIN_LENGTH_SHARE` of ``w``."""
    if not pad.contains(shapely.Point(p)):
        return p
    out = shapely.LineString([p, q]).difference(pad)
    parts = [g for g in getattr(out, "geoms", [out]) if not g.is_empty]
    part = next((g for g in parts if g.distance(shapely.Point(q)) < 1e-9), None)
    if part is None:                                  # q in the pad too
        edge = q[axis]
    else:
        cs = [c[axis] for c in part.coords]
        edge = min(cs) if p[axis] < q[axis] else max(cs)
    room = abs(q[axis] - p[axis])
    step = min(abs(edge - p[axis]), max(0.0, room - MIN_LENGTH_SHARE * w))
    moved = list(p)
    moved[axis] = p[axis] + math.copysign(step, q[axis] - p[axis])
    return tuple(moved)


def _owners(geoms, centres: np.ndarray, size: float) -> np.ndarray:
    """The net (index into ``geoms``) of each square cell of side ``size`` round
    ``centres`` (mm): the one whose copper covers most of it; -1 where none covers a
    hundredth of it."""
    n = len(centres)
    boxes = shapely.box(centres[:, 0] - size / 2, centres[:, 1] - size / 2,
                        centres[:, 0] + size / 2, centres[:, 1] + size / 2)
    best = np.zeros(n)
    owner = np.full(n, -1)
    for k, g in enumerate(geoms):
        shapely.prepare(g)
        full = shapely.contains(g, boxes)
        part = ~full & shapely.intersects(g, boxes)
        cover = full.astype(float)
        if part.any():
            cover[part] = shapely.area(shapely.intersection(g, boxes[part])) / (size * size)
        better = cover > best
        owner[better], best[better] = k, cover[better]
    owner[best < 0.01] = -1
    return owner


def _fit_to_copper(rows: np.ndarray, axis: np.ndarray, layer: np.ndarray, net: List[str],
                   r: np.ndarray, copper) -> np.ndarray:
    """Narrow the x/y bars that are not wholly in their net's copper to the copper in
    them: across the bar, its extent becomes the copper's (centred on the copper's
    centroid, as wide as its area over the bar's length) and its resistance follows. In
    place; returns which bars keep any copper (the rest join nothing)."""
    alive = np.ones(len(rows), bool)
    rect_mm = rows / MM
    for l, per in copper.items():
        for name, g in per.items():
            sel = np.nonzero((layer == l) & (axis != 2)
                             & np.array([n == name for n in net], bool))[0]
            if not len(sel):
                continue
            x0, y0 = rect_mm[sel, 0], rect_mm[sel, 1]
            boxes = shapely.box(x0, y0, x0 + rect_mm[sel, 3], y0 + rect_mm[sel, 4])
            shapely.prepare(g)
            edge = ~shapely.contains(g, boxes)
            if not edge.any():
                continue
            k = sel[edge]
            inter = shapely.intersection(g, boxes[edge])
            area = shapely.area(inter)
            ax_ = axis[k]
            length = np.where(ax_ == 0, rect_mm[k, 3], rect_mm[k, 4])
            width = np.where(ax_ == 0, rect_mm[k, 4], rect_mm[k, 3])
            frac = area / np.maximum(length * width, 1e-30)
            dead = frac < 0.02
            alive[k[dead]] = False
            ok = ~dead
            k, ax_, width, frac = k[ok], ax_[ok], width[ok], frac[ok]
            cxy = shapely.get_coordinates(shapely.centroid(inter[ok]))
            new_w = width * frac
            is_x = ax_ == 0
            # across x bars is y (index 1, 4); across y bars is x (index 0, 3)
            rows[k[is_x], 1] = (cxy[is_x, 1] - new_w[is_x] / 2) * MM
            rows[k[is_x], 4] = new_w[is_x] * MM
            rows[k[~is_x], 0] = (cxy[~is_x, 0] - new_w[~is_x] / 2) * MM
            rows[k[~is_x], 3] = new_w[~is_x] * MM
            r[k] = r[k] / frac
    return alive


def build(snap, nets: Sequence[str], others: Sequence[str], layers: Sequence[int], crop,
          terminals: Sequence[pp.Terminal], h_fine_mm: float, h_max_mm: float,
          slices: int = 1, refine: bool = True, log=None,
          grade: float = GRADE) -> BarMesh:
    """Bars for the copper of ``nets`` (the loop's) and ``others`` on ``layers`` within
    ``crop`` (mm), finest (``h_fine_mm``) along the loop's copper edges and up to
    ``h_max_mm`` away from them; ``refine`` False: no finer cells along narrow tracks
    either (with ``h_fine_mm`` = ``h_max_mm``, a uniform grid). ``grade``: how fast the
    cells grow away from the loop's copper (mm a mm; see :data:`GRADES`)."""
    lay = {c.id: c for c in snap.stackup.copper}
    crop_poly = box(*crop)
    all_nets = list(dict.fromkeys([*nets, *others]))
    h_fine = max(H_MIN_MM, min(h_fine_mm, h_max_mm))
    narrow = _narrow_tracks(snap, nets, layers, crop_poly, h_fine) if refine else []
    h_min = min([h_fine] + [h for _, _, h in narrow])
    # The cells are h_fine times a power of two, no larger than h_max, so the loop's
    # edges get cells of h_fine (not the next power of two under it from the narrowest
    # track's); the narrow tracks' cells are the levels under h_fine, the first within
    # NARROW_SLACK of theirs.
    up = max(0, math.floor(math.log2(h_max_mm / h_fine) + 1e-9))
    down = max(0, math.ceil(math.log2(h_fine / (NARROW_SLACK * h_min)) - 1e-9))
    levels = up + down
    s0 = h_fine * (1 << up)
    edges = _loop_edges(snap, nets, layers, crop_poly)
    z_mid = {l: lay[l].z_mid_mm for l in layers}

    copper: Dict[int, Dict[str, object]] = {}
    for l in layers:
        per = {}
        for net in all_nets:
            g = net_layer_copper(snap, net, l, cut_drills=False)
            if g is not None and not g.is_empty:
                g = g.intersection(crop_poly)
                if not g.is_empty and g.area > 0:
                    per[net] = g
        copper[l] = per

    trees: Dict[int, _Quadtree] = {}
    for l in layers:
        if not copper[l]:
            continue
        allcu = shapely.union_all(list(copper[l].values()))
        shapely.prepare(allcu)
        qt = _Quadtree(crop, s0, levels)
        for lv in range(levels + 1):
            keys = list(qt.leaves[lv])
            if not keys:
                continue
            s = qt.size(lv)
            c = qt.centres(lv, keys)
            boxes = shapely.box(c[:, 0] - s / 2, c[:, 1] - s / 2, c[:, 0] + s / 2, c[:, 1] + s / 2)
            hit = shapely.intersects(allcu, boxes)
            drop = [k for k, h in zip(keys, hit) if not h]
            qt.leaves[lv].difference_update(drop)
            if lv == levels:
                break
            keep = [k for k, h in zip(keys, hit) if h]
            if not keep:
                continue
            kc = c[hit]
            pk = shapely.points(kc)
            # the distance to the nearest edge of the loop's copper, through the layers
            # between: a plane's current under an edge on another layer spreads over
            # about their distance apart, which a thin core keeps short
            d = np.full(len(kc), np.inf)
            for le, g in edges.items():
                dz = abs(z_mid[le] - z_mid[l])
                d = np.minimum(d, np.hypot(shapely.distance(g, pk), dz))
            target = h_fine + grade * np.maximum(0.0, d - s * 0.71)
            for ln, g, h in narrow:
                if ln == l:
                    dn = shapely.distance(g, pk)
                    target = np.minimum(target, h + grade * np.maximum(0.0, dn - s * 0.71))
            qt.split(lv, [k for k, t in zip(keep, target) if s > t * 1.0001])
        qt.balance()
        # cells the balancing made that hold no copper
        for lv in range(levels + 1):
            keys = list(qt.leaves[lv])
            if keys:
                s = qt.size(lv)
                c = qt.centres(lv, keys)
                boxes = shapely.box(c[:, 0] - s / 2, c[:, 1] - s / 2, c[:, 0] + s / 2,
                                    c[:, 1] + s / 2)
                hit = shapely.intersects(allcu, boxes)
                qt.leaves[lv].difference_update([k for k, h in zip(keys, hit) if not h])
        trees[l] = qt
    n_cells = sum(len(v) for qt in trees.values() for v in qt.leaves.values())
    if n_cells > MAX_CELLS:
        raise MeshError(f"The loop region would take {n_cells} cells: make the region "
                        "smaller (margin) or the cells coarser")

    # Leaves -> nodes, by net (the copper holding the centre).
    node_of: Dict[Tuple[int, int, int, int], int] = {}     # (layer, lv, i, j) -> node
    node_net: List[str] = []
    centre: List[Tuple[float, float]] = []
    node_layer: List[int] = []
    node_size: List[float] = []
    for l, qt in trees.items():
        for lv in range(levels + 1):
            keys = list(qt.leaves[lv])
            if not keys:
                continue
            c = qt.centres(lv, keys)
            owner = _owners(list(copper[l].values()), c, qt.size(lv))
            names = list(copper[l])
            for key, o, (x, y) in zip(keys, owner, c):
                if o < 0:
                    continue
                node_of[(l, lv, *key)] = len(node_net)
                node_net.append(names[o])
                centre.append((x, y))
                node_layer.append(l)
                node_size.append(qt.size(lv))
    n_cell_nodes = len(node_net)

    # Merge the cells inside each terminal's pads into one node.
    parent = list(range(len(node_net)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    term_any: Dict[pp.Terminal, int] = {}
    term_pads: Dict[pp.Terminal, Dict[int, list]] = {}
    for t in terminals:
        pads = pp._pads(snap, t)
        members = []
        for p in pads:
            for l, ps in p.shapes.items():
                if l not in trees:
                    continue
                g = shapely.union_all([poly_to_shapely(q) for q in ps])
                term_pads.setdefault(t, {}).setdefault(l, []).append(g)
                qt = trees[l]
                for lv in range(levels + 1):
                    for i, j in qt.leaves[lv]:
                        nid = node_of.get((l, lv, i, j))
                        if nid is None or node_net[nid] != p.net:
                            continue
                        x, y = centre[nid]
                        if g.contains(shapely.Point(x, y)):
                            members.append(nid)
                if not any(node_layer[m] == l for m in members):
                    leaf = qt.leaf_at(*p.position)
                    nid = node_of.get((l, *leaf)) if leaf else None
                    if nid is not None and node_net[nid] == p.net:
                        members.append(nid)
        if not members:
            raise MeshError(f"{t.label()}: no copper cell on its pads in the modelled area")
        for m in members[1:]:
            parent[find(m)] = find(members[0])
        term_any[t] = members[0]
    # Each terminal's pads by layer, by the node they are merged into: the bars out of
    # them start at the pads' outline (see seg).
    pad_of: Dict[int, Dict[int, object]] = {}
    for t, by_layer in term_pads.items():
        for l, gs in by_layer.items():
            g = shapely.union_all(gs)
            shapely.prepare(g)
            pad_of.setdefault(find(term_any[t]), {})[l] = g

    # Bars between face neighbours of one net and layer.
    rows, ax, rr, na, nb, bl, bn = [], [], [], [], [], [], []
    bpos, bfrac = [], []

    fractions = slice_fractions(slices)

    def add(corner, size, axis, a, b, layer, net, length, width, thick):
        p = bpos[-1] + 1 if bpos else 0
        for frac, z_off in (fractions if axis != 2 else ((1.0, 0.0),)):
            bpos.append(p)
            bfrac.append(frac)
            c = list(corner)
            sz = list(size)
            if axis != 2:
                sz[2] = thick * frac
                c[2] = corner[2] + thick * z_off
            rows.append([*c, *sz])
            ax.append(axis)
            rr.append(RHO_CU * length / (width * sz[2]))
            na.append(a)
            nb.append(b)
            bl.append(layer)
            bn.append(net)

    def seg(p, q, axis, n_p, n_q, layer, w, zb, t):
        """A bar of width ``w`` (mm) from point ``p`` (node ``n_p``) to ``q`` (``n_q``)
        along ``axis``, current from the lower coordinate to the higher. An end in a
        terminal's pad moves to the pad's outline: the pad is one node, at one potential
        all over, and the bar from a cell centre inside it would put its edge half a cell
        in (the coarser the cells, the smaller the pad and the larger the inductance)."""
        g = pad_of.get(find(n_p), {}).get(layer)
        if g is not None:
            p = _to_outline(p, q, axis, g, w)
        g = pad_of.get(find(n_q), {}).get(layer)
        if g is not None:
            q = _to_outline(q, p, axis, g, w)
        lo, hi = sorted((p[axis], q[axis]))
        length = hi - lo
        if axis == 0:
            corner, size = (lo * MM, (p[1] - w / 2) * MM, zb), (length * MM, w * MM, t)
        else:
            corner, size = ((p[0] - w / 2) * MM, lo * MM, zb), (w * MM, length * MM, t)
        a, b = (n_p, n_q) if p[axis] < q[axis] else (n_q, n_p)
        add(corner, size, axis, a, b, layer, node_net[n_p], length * MM, w * MM, t)

    for l, qt in trees.items():
        zb, t = lay[l].z_bottom_mm * MM, lay[l].thickness_mm * MM
        for lv in range(levels + 1):
            s = qt.size(lv)
            for i, j in qt.leaves[lv]:
                me = node_of.get((l, lv, i, j))
                if me is None:
                    continue
                cx, cy = qt.x0 + (i + 0.5) * s, qt.y0 + (j + 0.5) * s
                for axis, (dx, dy) in ((0, (1, 0)), (0, (-1, 0)), (1, (0, 1)), (1, (0, -1))):
                    nb_leaf = qt.leaf_at(cx + dx * (s / 2 + 1e-9), cy + dy * (s / 2 + 1e-9))
                    if nb_leaf is None:
                        continue
                    nlv = nb_leaf[0]
                    if nlv > lv:                      # finer neighbour: it makes the bar
                        continue
                    if nlv == lv and (dx < 0 or dy < 0):
                        continue                      # equal: made once, from the left/below
                    other = node_of.get((l, *nb_leaf))
                    if other is None or node_net[other] != node_net[me]:
                        continue
                    if find(me) == find(other):
                        continue                      # both in one terminal's pads
                    ns = qt.size(nlv)
                    ox = qt.x0 + (nb_leaf[1] + 0.5) * ns
                    oy = qt.y0 + (nb_leaf[2] + 0.5) * ns
                    w = min(s, ns)
                    if nlv == lv:
                        seg((cx, cy), (ox, oy), axis, me, other, l, w, zb, t)
                        continue
                    # A fine cell into a coarse one: along the axis onto the coarse
                    # centre's line, then a short jog across to the centre, so every loop
                    # through the coarse node closes in space. (Without the jog, the loop
                    # fine -> fine -> coarse -> fine runs half a cell along the axis and
                    # never back, and its partial inductances let current circulate there
                    # for nothing: a 2 mm microstrip came out 20 % low.)
                    corner_pt = (ox, cy) if axis == 0 else (cx, oy)
                    k = len(node_net)
                    node_net.append(node_net[me])
                    centre.append(corner_pt)
                    node_layer.append(l)
                    parent.append(k)
                    seg((cx, cy), corner_pt, axis, me, k, l, w, zb, t)
                    seg(corner_pt, (ox, oy), 1 - axis, k, other, l, w, zb, t)

    # Bars that run along the copper's edge take its true width and position across them.
    rows_a = np.array(rows, float).reshape(-1, 6)
    rr_a = np.array(rr, float)
    alive = _fit_to_copper(rows_a, np.array(ax, int), np.array(bl, int), bn, rr_a, copper)
    rows, rr = list(rows_a), list(rr_a)

    # Plated holes: bars along z between the layers they join.
    holes = [(v.net, v.position, v.drill_mm, list(v.layers)) for v in snap.vias
             if v.net in all_nets]
    for p in snap.pads:
        drill = [d for d in np.atleast_1d(p.drill_mm or 0) if d > 0]
        if p.net in all_nets and drill:
            holes.append((p.net, p.position, min(drill), list(p.shapes)))
    order = sorted(layers, key=lambda l: lay[l].index)
    n_holes = 0
    for net, pos, drill, hl in holes:
        if not crop_poly.contains(shapely.Point(pos)):
            continue
        spans = [l for l in order if l in hl and l in trees]
        nodes = []
        for l in spans:
            leaf = trees[l].leaf_at(*pos)
            nid = node_of.get((l, *leaf)) if leaf else None
            if nid is not None and node_net[nid] == net:
                nodes.append((l, nid))
        for (l1, n1), (l2, n2) in zip(nodes, nodes[1:]):
            z1, z2 = lay[l1].z_mid_mm * MM, lay[l2].z_mid_mm * MM
            zl, zh = min(z1, z2), max(z1, z2)
            d = max(drill, 0.2) * MM
            side = d * math.sqrt(math.pi) / 2              # a square of the hole's area
            lo, hi = (n1, n2) if z1 < z2 else (n2, n1)
            wall = math.pi * d * PLATING_MM * MM
            rows.append([pos[0] * MM - side / 2, pos[1] * MM - side / 2, zl, side, side, zh - zl])
            bpos.append(bpos[-1] + 1 if bpos else 0)
            bfrac.append(1.0)
            ax.append(2)
            rr.append(RHO_CU * (zh - zl) / wall)
            na.append(lo)
            nb.append(hi)
            bl.append(-1)
            bn.append(net)
            n_holes += 1

    # Renumber nodes after the terminal merges.
    roots = np.array([find(i) for i in range(len(node_net))])
    uniq, inv = np.unique(roots, return_inverse=True)
    a = inv[np.array(na, int)] if na else np.zeros(0, int)
    b = inv[np.array(nb, int)] if nb else np.zeros(0, int)
    keep = a != b                                         # bars inside a terminal's pads
    keep &= np.concatenate([alive, np.ones(len(keep) - len(alive), bool)])
    ends = np.column_stack([np.array(na, int), np.array(nb, int)]).reshape(-1, 2)
    ends = np.where(ends < n_cell_nodes, ends, -1)
    ends[np.array(ax, int) == 2] = -1
    mesh = BarMesh(np.array(rows, float).reshape(-1, 6)[keep], np.array(ax, int)[keep],
                   np.array(rr, float)[keep], a[keep], b[keep], len(uniq),
                   np.array(bl, int)[keep], [n for n, k in zip(bn, keep) if k],
                   {t: int(inv[find(n)]) for t, n in term_any.items()}, n_cells, h_fine,
                   h_max_mm, {"holes": n_holes, "levels": levels},
                   np.array(centre[:n_cell_nodes], float).reshape(-1, 2),
                   np.array(node_size, float), np.array(node_layer[:n_cell_nodes], int),
                   ends[keep], np.unique(np.array(bpos, int)[keep], return_inverse=True)[1],
                   np.array(bfrac, float)[keep])
    if log:
        log(f"Bar mesh: {n_cells} cells ({h_fine:.3g} to {s0:.3g} mm) on {len(trees)} "
            f"layer(s), {len(mesh.r)} bars, {n_holes} plated holes, {mesh.n_nodes} nodes")
    return mesh
