"""The bar mesh solved for the impedance between terminals, as FastHenry does it.

Every bar is a branch with Z = R + jωL, L the dense matrix of partial inductances between
parallel bars (bars along different axes do not couple). The unknowns are mesh currents:
a spanning tree of each conductor is chosen, and every bar outside it closes one
fundamental loop (a column of the mesh matrix M). A port's 1 A runs from its terminal to
its net's reference terminal along the tree (I_p); the loops then carry what Kirchhoff's
voltage law asks of them::

    (Mᵀ Z M) x = −Mᵀ Z I_p,    I = I_p + M x,    Z_port = I_pᵀ Z I

Copper no terminal reaches has no port path, only loops: its eddy currents come out of
the same solve. The result is a :class:`kipi.loop.peec.Board`, as the PyPEEC engine gives,
so the rest of Loop mode (closing the loop through its parts, the fields) takes it as is.
"""

from __future__ import annotations

import dataclasses
import shutil
import tempfile
import time
from pathlib import Path
from typing import Dict, Optional, Sequence

import numpy as np
import scipy.linalg as sla
import scipy.sparse as sp
from scipy.sparse.csgraph import breadth_first_order, connected_components

from kipi.loop import peec as pp
from kipi.loop.bars import inductance as ind
from kipi.loop.bars.mesh import BarMesh


def _tree(mesh: BarMesh):
    """A spanning forest (BFS from each component's first node): per node its parent
    and the bar to it (-1 at roots), its depth, and its component."""
    n = mesh.n_nodes
    nb = len(mesh.r)
    g = sp.coo_matrix((np.arange(1, nb + 1), (mesh.a, mesh.b)), shape=(n, n)).tocsr()
    g = g + g.T
    ncomp, comp = connected_components(g, directed=False)
    parent = np.full(n, -1)
    pbar = np.full(n, -1)
    depth = np.zeros(n, int)
    seen = np.zeros(n, bool)
    gl = g.tolil()
    for c in range(ncomp):
        root = int(np.nonzero(comp == c)[0][0])
        order, pred = breadth_first_order(g, root, directed=False, return_predecessors=True)
        for v in order[1:]:
            u = pred[v]
            parent[v] = u
            pbar[v] = int(gl[u, v]) - 1 if gl[u, v] else -1
            depth[v] = depth[u] + 1
        seen[order] = True
    # bars between the same two nodes (thickness slices) share one sparse entry: pick
    # the tree bar per node by an exact search instead
    edge_of: Dict[tuple, int] = {}
    for k, (u, v) in enumerate(zip(mesh.a, mesh.b)):
        edge_of.setdefault((int(u), int(v)), k)
        edge_of.setdefault((int(v), int(u)), k)
    for v in range(n):
        if parent[v] >= 0:
            pbar[v] = edge_of[(int(parent[v]), v)]
    return parent, pbar, depth, comp


def _path(u: int, v: int, parent, pbar, depth, mesh: BarMesh) -> Dict[int, float]:
    """The tree path from node ``u`` to node ``v``: bar -> +1 where it is walked in its
    own direction (from its node a to b), -1 against it."""
    out: Dict[int, float] = {}
    up, down = [], []
    while depth[u] > depth[v]:
        up.append(u)
        u = parent[u]
    while depth[v] > depth[u]:
        down.append(v)
        v = parent[v]
    while u != v:
        up.append(u)
        down.append(v)
        u, v = parent[u], parent[v]
    for w in up:                      # walked from w to its parent
        k = pbar[w]
        out[k] = out.get(k, 0.0) + (1.0 if mesh.a[k] == w else -1.0)
    for w in down:                    # walked from the parent to w
        k = pbar[w]
        out[k] = out.get(k, 0.0) + (1.0 if mesh.b[k] == w else -1.0)
    return out


#: The mesh matrix is factored in single precision (twice as fast as double, half the
#: memory) and the solution refined in double; should the refinement not converge, it is
#: factored again in double when that takes no more than this share of the free memory.
DOUBLE_SHARE = 0.5
#: The memory the threads that form Mᵀ L M may take for their row blocks, together.
MESH_TEMP_BYTES = 512 * 2**20
# Rows of inductances folded into the mesh matrix at a time, the columns of the mesh
# matrix updated at a time, and the threads that fold: their temporaries stay well
# below the factor's memory.
FOLD_ROWS = 64
FOLD_COLS = 4096
FOLD_THREADS = 8
#: Refinement steps at most, and the residual they stop at.
REFINE_STEPS = 20
REFINE_TOL = 1e-10
#: GMRES steps before a restart, and restarts at most, of the Cholesky-preconditioned
#: solve (it needs a few dozen steps in all).
GMRES_STEPS = 40
GMRES_RESTARTS = 4
#: Sliced bars: the slices of two bars closer than this many finest cells (or
#: SLICE_NEAR_MM) couple slice by slice; farther apart, as whole bars.
SLICE_NEAR_CELLS = 5.0
SLICE_NEAR_MM = 0.25
GMRES_RTOL = 1e-9


def _positions(mesh: BarMesh):
    """The mesh with every bar's slices joined into one bar through the whole foil: the
    position mesh, and per position its first bar and its number of slices."""
    first = np.r_[0, np.nonzero(np.diff(mesh.pos))[0] + 1]
    count = np.diff(np.r_[first, len(mesh.pos)])
    bars = mesh.bars[first].copy()
    sliced = count > 1
    if sliced.any():
        zmin = np.minimum.reduceat(mesh.bars[:, 2], first)
        thick = np.add.reduceat(mesh.bars[:, 5], first)
        bars[sliced, 2], bars[sliced, 5] = zmin[sliced], thick[sliced]
    r = 1.0 / np.add.reduceat(1.0 / mesh.r, first)
    pm = dataclasses.replace(mesh, bars=bars, axis=mesh.axis[first], r=r, a=mesh.a[first],
                             b=mesh.b[first], layer=mesh.layer[first],
                             net=[mesh.net[k] for k in first], bar_cells=mesh.bar_cells[first],
                             pos=np.arange(len(first)), frac=np.ones(len(first)))
    return pm, first, count


def _loops(mesh: BarMesh, terminals, net_of, refs):
    """The mesh-current basis: (refs, ports, M (bars x loops), I_p (bars x ports))."""
    refs = dict(refs or {})
    for t in terminals:
        refs.setdefault(net_of[t], t)
    ports = [t for t in terminals if refs[net_of[t]] != t]
    parent, pbar, depth, comp = _tree(mesh)
    for t in ports:
        if comp[mesh.terminal_node[t]] != comp[mesh.terminal_node[refs[net_of[t]]]]:
            raise pp.SplitCopper(f"In the modelled area, the copper of {net_of[t]} does not "
                                 f"join {t.label()} and {refs[net_of[t]].label()}")
    nb = len(mesh.r)
    tree_bars = set(int(k) for k in pbar if k >= 0)
    cotree = [k for k in range(nb) if k not in tree_bars]
    rows, cols, vals = [], [], []
    for j, k in enumerate(cotree):
        rows.append(k)
        cols.append(j)
        vals.append(1.0)
        # the loop: bar k from a to b, then the tree back from b to a
        for bk, sgn in _path(int(mesh.b[k]), int(mesh.a[k]), parent, pbar, depth,
                             mesh).items():
            rows.append(bk)
            cols.append(j)
            vals.append(sgn)
    M = sp.csc_matrix((vals, (rows, cols)), shape=(nb, len(cotree)))
    Ip = np.zeros((nb, len(ports)))
    for j, t in enumerate(ports):
        for bk, sgn in _path(mesh.terminal_node[t], mesh.terminal_node[refs[net_of[t]]],
                             parent, pbar, depth, mesh).items():
            Ip[bk, j] = sgn
    return refs, ports, M, Ip


def _inductance(mesh: BarMesh, ex, keep, progress=None):
    """The partial-inductance blocks per axis: [(indices, matrix)] (shared memory in
    ``keep``)."""
    blocks = []
    for axis in (0, 1, 2):
        idx = np.nonzero(mesh.axis == axis)[0]
        if len(idx):
            blocks.append((idx, ind.matrix(mesh.bars[idx], axis, ex=ex, keep=keep,
                                           progress=progress)))
    return blocks


def _mesh_inductance(M: sp.csc_matrix, blocks, workers: int,
                     out: Optional[np.ndarray] = None) -> np.ndarray:
    """Mᵀ L M (m, m), axis by axis, without the dense (n_bars, m) product: rows of Mᵀ L
    by sparse times dense, then times M, in row blocks on threads."""
    from concurrent.futures import ThreadPoolExecutor
    m = M.shape[1]
    whole = out is None
    if whole:
        out = np.zeros((m, m))
    for idx, L in blocks:
        Ma = M[idx].tocsc()
        Mat = Ma.T.tocsr()
        # row blocks whose temporaries (k, n_a) and (k, m) take MESH_TEMP_BYTES in all
        step = max(16, min(m, MESH_TEMP_BYTES // (8 * (len(idx) + m) * max(1, workers))))

        def rows(r0, Mat=Mat, Ma=Ma, L=L, step=step):
            r1 = min(m, r0 + step)
            T = np.asarray(Mat[r0:r1] @ L)                # (k, n_a)
            out[r0:r1] += np.asarray((Ma.T @ T.T).T)       # (k, m)

        with ThreadPoolExecutor(max(1, workers)) as ex:
            list(ex.map(rows, range(0, m, step)))
    if whole:
        _symmetrize(out)
    return out


def _symmetrize(A: np.ndarray, step: int = 1024, add: bool = False) -> None:
    """A ← (A + Aᵀ) / 2 in place (``add``: A + Aᵀ), tile by tile (no full-size
    temporaries)."""
    n = len(A)
    for i0 in range(0, n, step):
        for j0 in range(i0, n, step):
            a = A[i0:i0 + step, j0:j0 + step]
            b = A[j0:j0 + step, i0:i0 + step]
            avg = (a + b.T) if add else (a + b.T) / 2
            a[...] = avg
            b[...] = avg.T


def _threads() -> int:
    from kipi.core.cores import spare
    return spare()


class _Dense:
    """The mesh matrix Mᵀ (R + jωL) M of one frequency, factored in single precision
    (solutions refined in double) or in double."""

    def __init__(self, MtRM: sp.csr_matrix, MtLM: np.ndarray, w: float, single: bool):
        m = MtLM.shape[0]
        self.MtRM, self.MtLM, self.w, self.single = MtRM, MtLM, w, single
        A = np.empty((m, m), np.complex64 if single else np.complex128)
        for r0 in range(0, m, 2048):                       # no full-size temporaries
            A[r0:r0 + 2048].real = 0.0
            A[r0:r0 + 2048].imag = w * MtLM[r0:r0 + 2048]
        coo = MtRM.tocoo()
        np.add.at(A.real, (coo.row, coo.col), coo.data)
        # A is symmetric: its transpose, in Fortran order, is factored in place
        self.lu = sla.lu_factor(A.T, overwrite_a=True, check_finite=False)
        self.steps = 0

    def rough(self, b: np.ndarray) -> np.ndarray:
        return sla.lu_solve(self.lu, b.astype(self.lu[0].dtype),
                            check_finite=False).astype(complex)

    def solve(self, b: np.ndarray) -> np.ndarray:
        """The solution, refined in double precision; ``converged`` says whether it met
        REFINE_TOL."""
        x = self.rough(b)
        self.converged = True
        if self.single:
            n_b = np.linalg.norm(b)
            self.converged = False
            for self.steps in range(1, REFINE_STEPS + 1):
                r = b - (self.MtRM @ x + 1j * self.w * _rmul(self.MtLM, x, exact=True))
                if np.linalg.norm(r) <= REFINE_TOL * n_b:
                    self.converged = True
                    break
                x += self.rough(r)
        return x


class _Cholesky:
    """The mesh matrix A = W + jωL' of one frequency (W = Mᵀ R M, L' = Mᵀ L M, both
    real, symmetric and positive definite) solved by flexible GMRES, preconditioned with
    the Cholesky factor of the real W + ωL' in single precision. The preconditioned
    matrix's eigenvalues lie between 1 and j, at a distance of at least 1/√2 from 0,
    whatever the frequency and the mesh: GMRES needs a few dozen steps at most. The
    factor takes half the memory of A's complex LU and an eighth of its work; the steps
    run on A itself, in double precision."""

    def __init__(self, MtRM: sp.csr_matrix, MtLM: np.ndarray, w: float):
        from scipy.linalg import lapack
        m = MtLM.shape[0]
        self.MtRM, self.MtLM, self.w = MtRM, MtLM, w
        H = np.empty((m, m), np.float32, order="F")
        for c0 in range(0, m, 2048):                      # no full-size temporaries
            H[:, c0:c0 + 2048] = w * MtLM[:, c0:c0 + 2048]
        coo = MtRM.tocoo()
        np.add.at(H, (coo.row, coo.col), coo.data)
        self.c, info = lapack.spotrf(H, lower=1, overwrite_a=1, clean=0)
        if info != 0:
            raise np.linalg.LinAlgError(f"not positive definite (spotrf: {info})")
        self.steps = 0
        self.converged = False

    def _pre(self, v: np.ndarray) -> np.ndarray:
        from scipy.linalg import lapack
        p = v.shape[1]
        x, _info = lapack.spotrs(self.c, np.hstack([v.real, v.imag]).astype(np.float32),
                                 lower=1)
        return x[:, :p].astype(float) + 1j * x[:, p:].astype(float)

    def _mul(self, v: np.ndarray) -> np.ndarray:
        return self.MtRM @ v + 1j * self.w * _rmul(self.MtLM, v, exact=True)

    def solve(self, b: np.ndarray) -> np.ndarray:
        x = np.zeros(b.shape, complex)
        n_b = np.linalg.norm(b, axis=0)
        r = b
        for _ in range(GMRES_RESTARTS):
            dx, k = _fgmres(self._mul, self._pre, r, REFINE_TOL * n_b, GMRES_STEPS)
            x += dx
            self.steps += k
            r = b - self._mul(x)
            if (np.linalg.norm(r, axis=0) <= 1.01 * REFINE_TOL * n_b).all():
                self.converged = True
                break
        return x


def _fgmres(mul, pre, b: np.ndarray, tol: np.ndarray, steps: int):
    """Flexible GMRES on every column of ``b`` at once (a Krylov space each), from zero,
    with the right preconditioner ``pre``: (solution, steps taken), stopping when every
    column's residual is within ``tol`` (by column)."""
    n, p = b.shape
    beta = np.linalg.norm(b, axis=0)
    safe = np.where(beta > 0, beta, 1.0)
    V = np.zeros((steps + 1, n, p), complex)
    Zs = np.zeros((steps, n, p), complex)
    V[0] = b / safe
    H = np.zeros((steps + 1, steps, p), complex)
    cs = np.zeros((steps, p))
    sn = np.zeros((steps, p), complex)
    g = np.zeros((steps + 1, p), complex)
    g[0] = beta
    k = 0
    for j in range(steps):
        Zs[j] = pre(V[j])
        w = mul(Zs[j])
        for _ in range(2):                              # Gram-Schmidt, twice
            for i in range(j + 1):
                h = np.einsum("np,np->p", V[i].conj(), w)
                w -= V[i] * h
                H[i, j] += h
        hn = np.linalg.norm(w, axis=0)
        H[j + 1, j] = hn
        V[j + 1] = w / np.where(hn > 0, hn, 1.0)
        for i in range(j):                              # the earlier rotations
            top = cs[i] * H[i, j] + sn[i] * H[i + 1, j]
            H[i + 1, j] = -sn[i].conj() * H[i, j] + cs[i] * H[i + 1, j]
            H[i, j] = top
        a, c = H[j, j], H[j + 1, j]
        den = np.sqrt(np.abs(a) ** 2 + np.abs(c) ** 2)
        den = np.where(den > 0, den, 1.0)
        mag = np.abs(a)
        phase = np.where(mag > 0, a / np.where(mag > 0, mag, 1.0), 1.0)
        cs[j] = mag / den
        sn[j] = phase * c.conj() / den
        H[j, j] = phase * den
        H[j + 1, j] = 0
        g[j + 1] = -sn[j].conj() * g[j]
        g[j] = cs[j] * g[j]
        k = j + 1
        if (np.abs(g[k]) <= tol).all():
            break
    y = np.zeros((k, p), complex)
    for col in range(p):
        if beta[col] > 0:
            y[:, col] = sla.solve_triangular(H[:k, :k, col], g[:k, col])
    return np.einsum("knp,kp->np", Zs[:k], y), k


# The peak memory over the dense matrices memory_need counts, and on top of it (the
# worker processes, numpy's own); measured with tools/loop_bench.py.
MEMORY_OVERHEAD = 1.15
MEMORY_BASE = 1.5 * 2**30


def mesh_count(mesh: BarMesh) -> int:
    """The number of mesh currents (loops) of ``mesh``: bars less nodes plus pieces."""
    n = mesh.n_nodes
    g = sp.coo_matrix((np.ones(len(mesh.a)), (mesh.a, mesh.b)), shape=(n, n))
    used = np.zeros(n, bool)
    used[mesh.a] = used[mesh.b] = True
    pieces = connected_components(g, directed=False)[1]
    return int(len(mesh.a) - used.sum() + len(np.unique(pieces[used])))


# Rough timings of this solve on a 24-thread desktop (a 50 000-bar loop, 23 000 mesh
# currents: 33 s for the mesh matrix, 5 s a frequency for the Cholesky factor and as
# much again for two dozen GMRES steps): the mesh matrix by pairs of bars, the factor
# by the cube of the mesh currents, the steps by their square.
SECONDS_PER_PAIR = 2.7e-8
SECONDS_PER_CUBE = 4.5e-13
SECONDS_PER_SQUARE = 1.8e-8


def solve_seconds(pm: BarMesh, m: int, n_freqs: int) -> float:
    """A rough time for the solve of ``pm`` (bars through the whole foil)."""
    pairs = sum(float((pm.axis == a).sum()) ** 2 for a in (0, 1, 2))
    per_freq = SECONDS_PER_CUBE * float(m) ** 3 + SECONDS_PER_SQUARE * float(m) ** 2
    return SECONDS_PER_PAIR * pairs + per_freq * max(1, n_freqs)


def memory_need(pm: BarMesh, count: np.ndarray, m: int, ports: int = 1):
    """The memory (bytes) the solve of position mesh ``pm`` with ``m`` mesh currents
    and ``ports`` ports needs, and whether its mesh matrix is summed in a file. Unsliced,
    the inductances are folded into the mesh matrix block by block as they come, in
    double precision (in a file when the disk has room for it, else in memory); the
    solves then hold it in single precision with its single-precision Cholesky factor
    and GMRES's vectors. Every GMRES step reads the whole mesh matrix, so it counts
    whole even when it is a file's: a file larger than the memory free is read from the
    disk at every step, and the solve crawls. Sliced, the inductances per axis are
    whole, three times over (the expansion's terms), with the mesh matrix and its
    factors."""
    sizes = [8.0 * int((pm.axis == a).sum()) ** 2 for a in (0, 1, 2)]
    on_disk = False
    if (count == 1).all():
        on_disk = _disk_free() > 1.2 * 8.0 * m * m
        krylov = 2 * (GMRES_STEPS + 1) * 16.0 * m * max(1, ports)
        if SINGLE_MESH_MATRIX:
            # single-precision matrix and factor; summed in memory, the double matrix
            # is there too while it is copied to single
            need = (8.0 if on_disk else 12.0) * m * m + krylov
        else:
            need = 12.0 * m * m + krylov
    else:
        need = 3 * sum(sizes) + 16.0 * m * m
    # The products' temporaries and the processes' own memory come on top.
    return need * MEMORY_OVERHEAD + MEMORY_BASE, on_disk


def _check_memory(pm: BarMesh, count: np.ndarray, m: int, ports: int = 1) -> bool:
    """Refuse a model that would not fit in the memory free (past it, Windows pages to
    disk and the solve crawls rather than fails); True if the mesh matrix goes in a
    file (see :func:`memory_need`)."""
    from kipi.core.memory import free_memory
    need, on_disk = memory_need(pm, count, m, ports)
    free = free_memory()
    if free is not None and need > 0.9 * free:
        from kipi.loop.bars.mesh import MeshError
        raise MeshError(f"The bar model needs about {need / 2**30:.1f} GB and "
                        f"{free / 2**30:.1f} GB is free: make the finest cell coarser, the "
                        "copper around the pads smaller, or use fewer layers")
    return on_disk


def _check_lu(m: int, f: float) -> None:
    """Refuse the LU of an (m, m) mesh matrix that would not fit in the memory free."""
    from kipi.core.memory import free_memory
    free = free_memory()
    need = 8.0 * m * m * MEMORY_OVERHEAD
    if free is not None and need > 0.9 * free:
        from kipi.loop.bars.mesh import MeshError
        raise MeshError(f"At {f:.3g} Hz the iterative solve did not converge, and the "
                        f"direct one needs about {need / 2**30:.1f} GB with "
                        f"{free / 2**30:.1f} GB free: make the finest cell coarser")


def _disk_free() -> float:
    try:
        return float(shutil.disk_usage(_scratch_dir()).free)
    except OSError:
        return 0.0


def _double_fits(m: int) -> bool:
    from kipi.core.memory import free_memory
    free = free_memory()
    return free is None or 16.0 * m * m <= DOUBLE_SHARE * free


def solve(mesh: BarMesh, terminals: Sequence[pp.Terminal], net_of: Dict[pp.Terminal, str],
          freqs: Sequence[float], refs: Optional[Dict[str, pp.Terminal]] = None,
          log=None, progress=None):
    """Port impedances and bar currents: (refs, ports, {f: Z (P, P)}, {f: I (P, n_bars)})."""
    pm, first, count = _positions(mesh)
    refs, ports, M, Ip = _loops(pm, terminals, net_of, refs)
    if log:
        log(f"  {len(mesh.r)} bars ({len(pm.r)} through the foil), {M.shape[1]} mesh "
            f"currents, {len(ports)} port(s)")
    on_disk = _check_memory(pm, count, M.shape[1], Ip.shape[1])
    _sweep_scratch(Path(_scratch_dir()))
    t0 = time.perf_counter()
    ex = ind.pool(len(mesh.r))
    keep: list = []
    scratch = _Scratch() if on_disk else None
    try:
        if (count == 1).all():
            MtLM, LIp = _direct_inductance(pm, M, Ip, ex, progress, scratch)
            if SINGLE_MESH_MATRIX:
                MtLM = _single(MtLM)
                if scratch is not None:     # the file's pages, no longer read
                    scratch.close()
                    scratch = None
            if log:
                log(f"  partial inductances and mesh matrix in {time.perf_counter() - t0:.1f} s"
                    + (f" on {ex._max_workers} processes" if ex is not None else "")
                    + (", the mesh matrix in a file" if scratch is not None else ""))
            if ex is not None:              # idle workers hold memory the factors need
                ex.shutdown(wait=True)
                ex = None
            return (refs, ports) + _direct(pm, M, Ip, MtLM, LIp, freqs, log, progress)
        blocks = _inductance(pm, ex, keep, progress)
        if log:
            log(f"  partial inductances in {time.perf_counter() - t0:.1f} s"
                + (f" on {ex._max_workers} processes" if ex is not None else ""))
        return (refs, ports) + _sliced(mesh, pm, first, count, M, Ip, blocks, keep, ex,
                                       freqs, log, progress)
    finally:
        if ex is not None:
            ex.shutdown(wait=False, cancel_futures=True)
        ind.release(keep)
        if scratch is not None:
            scratch.close()


class _Scratch:
    """Matrices in files rather than in memory: the system maps their pages in as they
    are read and writes them back, not to the page file, when memory runs short. The
    mesh matrix is read once a frequency to fill the factors and once a refinement step,
    each time from start to end, which a file serves well; the factors, read all over,
    stay in memory."""

    def __init__(self):
        self.folder = Path(tempfile.mkdtemp(prefix="kipi-bars-", dir=_scratch_dir()))
        self.arrays: list = []

    def zeros(self, shape, dtype=np.float64) -> np.ndarray:
        path = self.folder / f"m{len(self.arrays)}.bin"
        a = np.memmap(path, dtype=dtype, mode="w+", shape=shape)   # zero-filled
        self.arrays.append(a)
        return a

    def close(self) -> None:
        import gc
        for a in self.arrays:
            mm = getattr(a, "_mmap", None)
            if mm is not None:
                try:
                    mm.close()
                except (BufferError, ValueError):      # still viewed: freed at exit
                    pass
        self.arrays.clear()
        gc.collect()
        shutil.rmtree(self.folder, ignore_errors=True)


#: A scratch folder older than this (s) is taken for one a solve left behind.
STALE_SCRATCH_S = 600.0


def _sweep_scratch(folder: Path) -> None:
    """Delete the scratch folders earlier solves left behind: a process that dies in
    a solve (a crash, closed, killed) never deletes its mesh matrix's file, gigabytes of
    it. A solve running now keeps its folder: Windows deletes no file still mapped, and
    elsewhere the mapping outlives the file's name."""
    now = time.time()
    for d in folder.glob("kipi-bars-*"):
        try:
            if now - d.stat().st_mtime > STALE_SCRATCH_S:
                shutil.rmtree(d)
        except OSError:
            pass


def _scratch_dir() -> str:
    d = Path(tempfile.gettempdir()) / "kipi"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def _direct_inductance(mesh: BarMesh, M, Ip, ex, progress, scratch=None):
    """Mᵀ L M and L I_p, built from the partial inductances' row blocks as they come
    from the workers: no axis's inductance matrix is ever whole in memory. With
    ``scratch``, Mᵀ L M is in a file."""
    m = M.shape[1]
    MtLM = scratch.zeros((m, m)) if scratch is not None else np.zeros((m, m))
    LIp = np.zeros(Ip.shape)
    key = _morton(mesh.bars[:, :2] + mesh.bars[:, 3:5] / 2)
    for axis in (0, 1, 2):
        idx = np.nonzero(mesh.axis == axis)[0]
        if len(idx):
            # bars near each other in blocks together: each block meets fewer loops
            idx = idx[np.argsort(key[idx], kind="stable")]
            _fold_axis(mesh.bars[idx], axis, M[idx].tocsr(), Ip[idx], MtLM, LIp, idx, ex,
                       progress)
    _symmetrize(MtLM, add=True)
    return MtLM, LIp


def _fold_axis(bars, axis: int, Ma: sp.csr_matrix, Ipa: np.ndarray, H: np.ndarray,
               LIp: np.ndarray, idx: np.ndarray, ex, progress) -> None:
    """Add one axis's share to H, half of Mᵀ L M (H + Hᵀ is the whole: each row block's
    square on the diagonal counts half), and to L I_p, block by block: each block's
    product with the mesh (:func:`_block_products`) where the block is worked out, the
    sums here on threads."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    Mt = Ma.T.tocsc()                                   # (m, n_a): columns are bars
    lock = threading.Lock()
    threads = max(1, min(_threads(), FOLD_THREADS))
    room = threading.Semaphore(threads + 2)             # blocks waiting or in work

    def fold(i0, i1, done):
        try:
            a, b, T = done
            MR = Mt[:, i0:i1].tocsr()                  # (m, k): the loops through rows
            rows = np.nonzero(np.diff(MR.indptr))[0]
            MRr = MR[rows]
            with lock:
                LIp[idx[i0:i1]] += a
                LIp[idx[i1:]] += b
            for c0 in range(0, H.shape[1], FOLD_COLS):  # (loops, columns) at a time
                X = np.asarray(MRr @ T[c0:c0 + FOLD_COLS].T)
                with lock:
                    H[rows, c0:c0 + FOLD_COLS] += X
        finally:
            room.release()

    with ThreadPoolExecutor(threads) as pool:
        futs = []
        for i0, i1, done in ind.upper_blocks(
                bars, axis, ex=ex, progress=progress, max_rows=FOLD_ROWS, window=2,
                post=_block_products, post_args=lambda i0, i1: (Ma[i0:], Ipa[i0:], i1 - i0)):
            room.acquire()
            futs.append(pool.submit(fold, i0, i1, done))
            if len(futs) > 4 * threads:                 # errors surface as they come
                for f in [f for f in futs if f.done()]:
                    f.result()
                futs = [f for f in futs if not f.done()]
        for f in futs:
            f.result()


def _morton(xy: np.ndarray) -> np.ndarray:
    """Z-order keys of points ``xy`` (n, 2): points near each other get keys near each
    other, mostly."""
    span = float(np.ptp(xy, axis=0).max()) or 1.0
    q = ((xy - xy.min(axis=0)) / span * 65535).astype(np.uint64)

    def spread(v):
        for shift, mask in ((16, 0x0000FFFF0000FFFF), (8, 0x00FF00FF00FF00FF),
                            (4, 0x0F0F0F0F0F0F0F0F), (2, 0x3333333333333333),
                            (1, 0x5555555555555555)):
            v = (v | (v << np.uint64(shift))) & np.uint64(mask)
        return v
    return spread(q[:, 0]) | (spread(q[:, 1]) << np.uint64(1))


def _block_products(blk: np.ndarray, Ma_tail: sp.csr_matrix, Ip_tail: np.ndarray, k: int):
    """For a row block ``blk`` (k, n') of the upper triangle of an axis's inductances
    (rows i0..i1 against columns i0..): its share of L I_p in its rows and, through its
    transpose, in the later rows; and (blk' M_a[i0:])ᵀ (m, k), blk' with its own
    square halved."""
    a = blk @ Ip_tail
    b = blk[:, k:].T @ Ip_tail[:k]
    blk[:, :k] *= 0.5
    T = np.asarray(Ma_tail.T @ blk.T)
    return a, b, np.ascontiguousarray(T)


def _direct(mesh, M, Ip, MtLM, LIp, freqs, log, progress):
    """Unsliced bars: the mesh matrix solved per frequency, by GMRES on the Cholesky
    factor of its real counterpart (see :class:`_Cholesky`), or else by its LU."""
    t0 = time.perf_counter()
    Mt = M.T.tocsr()
    m, P = M.shape[1], Ip.shape[1]
    MtRM = (Mt @ sp.diags(mesh.r) @ M).tocsr()
    MtLIp = np.asarray(Mt @ LIp)
    MtRIp = np.asarray(Mt @ (mesh.r[:, None] * Ip))
    IpRIp = Ip.T @ (mesh.r[:, None] * Ip)
    IpLIp = Ip.T @ LIp
    Z: Dict[float, np.ndarray] = {}
    I: Dict[float, np.ndarray] = {}
    t0 = time.perf_counter()
    steps: list = []
    doubled: list = []
    gmres: list = []
    for f in freqs:
        if progress is not None:
            progress.check_cancel()
        w = 2 * np.pi * f
        rhs = -(MtRIp + 1j * w * MtLIp)
        if m:
            d = None
            try:
                d = _Cholesky(MtRM, MtLM, w)
                x = d.solve(rhs)
                if d.converged:
                    gmres.append(d.steps)
            except np.linalg.LinAlgError:
                pass
            if d is None or not d.converged:
                # the LU of the complex matrix, refined: twice the factor's memory, and
                # only when the preconditioned solve fails, which it has not been seen to
                del d
                _check_lu(m, f)
                d = _Dense(MtRM, MtLM, w, True)
                x = d.solve(rhs)
                steps.append(d.steps)
            if not d.converged:
                del d
                if _double_fits(m):
                    d = _Dense(MtRM, MtLM, w, False)
                    x = d.solve(rhs)
                    doubled.append(f)
                elif log:
                    log(f"  at {f:.3g} Hz the refinement stopped short of its tolerance")
            del d
        else:
            x = np.zeros((0, P), complex)
        Z[f] = IpRIp + 1j * w * IpLIp - rhs.T @ x
        I[f] = (Ip + M @ x).T
    if log:
        how = ", ".join(
            ([f"{len(gmres)} by GMRES in {min(gmres)}-{max(gmres)} steps"] if gmres else [])
            + ([f"{len(steps)} by LU in single precision, refined in {min(steps)}-"
                f"{max(steps)} steps"] if steps else []))
        if doubled:
            how += f", {len(doubled)} again in double precision"
        log(f"  solved {len(freqs)} frequencies ({how}) in {time.perf_counter() - t0:.1f} s")
    return Z, I


def _sliced(mesh, pm, first, count, M, Ip1, blocks, keep, ex, freqs, log, progress):
    """Sliced bars, by GMRES. The unknowns are the position mesh's loop currents (each
    position's current shared out over its slices by their thickness: E) and, per
    position, the currents that circulate between its slices (D: up one slice, back the
    next). Bars couple as whole bars (L_pos) except near pairs, which couple slice by
    slice (C, the difference). The preconditioner: the position system factored densely
    (it is the unsliced problem, the near couplings averaged in) and each position's
    slices on their own."""
    from scipy.sparse.linalg import LinearOperator, gmres
    t0 = time.perf_counter()
    nb, n_pos = len(mesh.r), len(pm.r)
    m1, P = M.shape[1], Ip1.shape[1]
    E = sp.csr_matrix((mesh.frac, (np.arange(nb), mesh.pos)), shape=(nb, n_pos))
    Pi = sp.csr_matrix((np.ones(nb), (np.arange(nb), mesh.pos)), shape=(nb, n_pos))
    # circulating currents: slice k up, slice k + 1 back
    sl = np.nonzero(count > 1)[0]
    k_in = np.concatenate([first[p] + np.arange(count[p] - 1) for p in sl])
    nd = len(k_in)
    D = sp.csc_matrix((np.r_[np.ones(nd), -np.ones(nd)],
                       (np.r_[k_in, k_in + 1], np.r_[np.arange(nd), np.arange(nd)])),
                      shape=(nb, nd))
    # Far pairs of slices couple as their whole bars do, to second order in the slices'
    # heights over the bars' middles (delta): f(dz + delta_j - delta_i) with f, f' and
    # f'' per pair of positions (F, F1, F2) from the whole bars at dz and dz + eps.
    delta = (mesh.bars[:, 2] + mesh.bars[:, 5] / 2) - (pm.bars[mesh.pos, 2]
                                                      + pm.bars[mesh.pos, 5] / 2)
    eps = float(np.abs(delta).max()) or 1e-6
    taylor = []
    for idx, F in blocks:
        axis = int(pm.axis[idx[0]])
        if axis == 2 or not (count[idx] > 1).any():
            taylor.append((idx, F, None, None))
            continue
        kp: list = []
        Fp = ind.matrix(pm.bars[idx], axis, ex=ex, keep=kp, progress=progress, shift=eps)
        taylor.append((idx, F) + _derivatives(F, Fp, eps, _threads()))
        del Fp
        ind.release(kp)
    Pd = sp.csr_matrix((delta, (np.arange(nb), mesh.pos)), shape=(nb, n_pos))
    Pd2 = sp.csr_matrix((delta ** 2, (np.arange(nb), mesh.pos)), shape=(nb, n_pos))
    # near pairs, slice by slice, less what that expansion gives them
    C = _near_slices(mesh, pm, first, count, taylor, delta, ex, progress)
    if log:
        log(f"  {C.nnz // nb} slice couplings per bar in {time.perf_counter() - t0:.1f} s")
    t0 = time.perf_counter()
    EtCE = (E.T @ C @ E).tocsr()
    Mt = M.T.tocsr()
    MtLM = _mesh_inductance(M, blocks, _threads())
    near = (Mt @ EtCE @ M).tocoo()
    np.add.at(MtLM, (near.row, near.col), near.data)
    MtRM = (Mt @ sp.diags(pm.r) @ M).tocsr()
    if log:
        log(f"  position mesh matrix ({m1} loops) in {time.perf_counter() - t0:.1f} s")
    # each position's slices alone: Dᵀ (R + jωL) D over its own slices
    S = int(count.max())
    own = np.stack([first[sl] + k for k in range(S)], 1)              # (n_sl, S)
    ii = np.repeat(own, S, axis=1).ravel()
    jj = np.tile(own, (1, S)).ravel()
    ax_ = mesh.axis[ii]
    Lown = np.empty(len(ii))
    for a in (0, 1):
        sel = ax_ == a
        if sel.any():
            Lown[sel] = ind.pairs(mesh.bars, a, ii[sel], jj[sel], ex=ex, progress=progress)
    Lown = Lown.reshape(len(sl), S, S)
    Rown = np.zeros_like(Lown)
    idx = np.arange(S)
    Rown[:, idx, idx] = mesh.r[own]
    Dl = np.zeros((S, S - 1))
    Dl[idx[:-1], idx[:-1]], Dl[idx[1:], idx[:-1]] = 1.0, -1.0

    def lmul(Ib):
        """L Ib: the expansion over the positions plus the near slices' difference."""
        m0, m1, m2 = Pi.T @ Ib, Pd.T @ Ib, Pd2.T @ Ib
        a = np.zeros(m0.shape, complex)
        b = np.zeros(m0.shape, complex)
        c = np.zeros(m0.shape, complex)
        for idx, F, F1, F2 in taylor:
            a[idx] = _rmul(F, m0[idx])
            if F1 is not None:
                k = m0.shape[1]
                g1 = _rmul(F1, np.hstack([m1[idx], m0[idx]]))
                g2 = _rmul(F2, np.hstack([m2[idx], m1[idx], m0[idx]]))
                a[idx] += g1[:, :k] + 0.5 * g2[:, :k]
                b[idx] = g1[:, k:] + g2[:, k:2 * k]
                c[idx] = 0.5 * g2[:, 2 * k:]
        return Pi @ a - Pd @ b + Pd2 @ c + C @ Ib

    def zbar(Ib, w):
        return mesh.r[:, None] * Ib + 1j * w * lmul(Ib)

    Z: Dict[float, np.ndarray] = {}
    I: Dict[float, np.ndarray] = {}
    t0 = time.perf_counter()
    its = []
    x_prev = None
    EIp = E @ Ip1
    for f in sorted(freqs):
        if progress is not None:
            progress.check_cancel()
        w = 2 * np.pi * f
        d = _Dense(MtRM, MtLM, w, True)        # a preconditioner: single precision will do
        Bown = np.linalg.inv(Dl.T @ (Rown + 1j * w * Lown) @ Dl)     # (n_sl, S-1, S-1)

        def mv(y, w=w):
            Ib = E @ (M @ y[:m1]) + D @ y[m1:]
            v = zbar(Ib[:, None], w)[:, 0]
            return np.concatenate([Mt @ (E.T @ v), D.T @ v])

        def pre(y, d=d, Bown=Bown):
            ys = y[m1:].reshape(len(sl), S - 1)
            return np.concatenate([d.rough(y[:m1]),
                                   np.einsum("pij,pj->pi", Bown, ys).ravel()])

        n = m1 + nd
        A = LinearOperator((n, n), matvec=mv, dtype=complex)
        Mp = LinearOperator((n, n), matvec=pre, dtype=complex)
        v0 = zbar(EIp.astype(complex), w)
        rhs = -np.vstack([Mt @ (E.T @ v0), D.T @ v0])
        X = np.zeros((n, P), complex)
        for j in range(P):
            count_it = [0]

            def cb(_, c=count_it):
                c[0] += 1
            x0 = x_prev[:, j] if x_prev is not None else pre(rhs[:, j])
            X[:, j], info = gmres(A, rhs[:, j], x0=x0, rtol=GMRES_RTOL, atol=0.0,
                                  restart=60, maxiter=20, M=Mp, callback=cb,
                                  callback_type="pr_norm")
            its.append(count_it[0])
            if info > 0 and log:
                log(f"  GMRES at {f:.3g} Hz stopped short of its tolerance")
        x_prev = X
        Ib = EIp + E @ (M @ X[:m1]) + D @ X[m1:]
        Z[f] = EIp.T @ zbar(Ib, w)
        I[f] = Ib.T
        del d, pre, Mp, mv, A                    # this frequency's factors, before the next
    if log:
        log(f"  solved {len(freqs)} frequencies by GMRES ({min(its)}-{max(its)} "
            f"iterations) in {time.perf_counter() - t0:.1f} s")
    return Z, I


def _rmul(A: np.ndarray, X: np.ndarray, exact: bool = False) -> np.ndarray:
    """A @ X for a real A (double or single) and a real or complex X, in one pass over A
    (the product is bound by reading A): the real and imaginary parts side by side.
    ``exact``: a single-precision A's entries are taken as they are, but the sums are
    in double precision (single-precision sums would stop the refinement at about 1e-6)."""
    cx = np.iscomplexobj(X)
    k = X.shape[1]
    Xr = np.hstack([X.real, X.imag]) if cx else X
    if exact and A.dtype != np.float64:
        Y = _rmul64(A, np.asarray(Xr, np.float64))
    else:
        Y = (A @ Xr.astype(A.dtype, copy=False)).astype(np.float64, copy=False)
    return Y[:, :k] + 1j * Y[:, k:] if cx else Y


#: Rows of a single-precision matrix taken to double at a time, by each thread.
RMUL_ROWS = 256


def _rmul64(A: np.ndarray, X: np.ndarray) -> np.ndarray:
    """A @ X in double precision for a single-precision A, row block by row block on
    threads (no double copy of A)."""
    from concurrent.futures import ThreadPoolExecutor
    m = A.shape[0]
    Y = np.empty((m, X.shape[1]))

    def rows(r0):
        Y[r0:r0 + RMUL_ROWS] = A[r0:r0 + RMUL_ROWS].astype(np.float64) @ X

    with ThreadPoolExecutor(max(1, _threads())) as ex:
        list(ex.map(rows, range(0, m, RMUL_ROWS)))
    return Y


#: The mesh matrix Mᵀ L M is summed in double precision, then kept in single for the
#: solves: half the memory, and its entries' rounding (a few parts in 1e8, each) moves
#: the impedances by far less than the mesh does. The products with it sum in double.
SINGLE_MESH_MATRIX = True


def _single(A: np.ndarray) -> np.ndarray:
    """A copy of ``A`` in single precision, row block by row block (no full-size double
    temporaries; ``A`` may be a file's)."""
    out = np.empty(A.shape, np.float32)
    for r0 in range(0, len(A), 2048):
        out[r0:r0 + 2048] = A[r0:r0 + 2048]
    return out


def _derivatives(F: np.ndarray, Fp: np.ndarray, eps: float, workers: int):
    """From f(dz) (F, symmetric) and f(dz + eps) (Fp: entry (i, j) with bar j raised by
    eps; f(dz - eps) is its transpose), f' (F1) and f'' (F2), tile by tile on threads.
    In single precision: they weigh the slices' small offsets from the bars' middles."""
    from concurrent.futures import ThreadPoolExecutor
    n = len(F)
    F1 = np.empty((n, n), np.float32)
    F2 = np.empty((n, n), np.float32)
    step = 1024

    def row(i0):
        for j0 in range(i0, n, step):
            a = Fp[i0:i0 + step, j0:j0 + step]
            b = Fp[j0:j0 + step, i0:i0 + step]
            F1[i0:i0 + step, j0:j0 + step] = (a - b.T) / (2 * eps)
            F1[j0:j0 + step, i0:i0 + step] = (b - a.T) / (2 * eps)
            F2[i0:i0 + step, j0:j0 + step] = (a + b.T - 2 * F[i0:i0 + step, j0:j0 + step]) / eps ** 2
            F2[j0:j0 + step, i0:i0 + step] = (b + a.T - 2 * F[j0:j0 + step, i0:i0 + step]) / eps ** 2

    with ThreadPoolExecutor(max(1, workers)) as ex:
        list(ex.map(row, range(0, n, step)))
    return F1, F2


def _near_slices(mesh, pm, first, count, taylor, delta, ex, progress) -> sp.csr_matrix:
    """C: for the slices of near bars, their partial inductances less what the expansion
    in the slices' heights gives them."""
    from scipy.spatial import cKDTree
    nb = len(mesh.r)
    radius = max(SLICE_NEAR_CELLS * mesh.h_fine_mm, SLICE_NEAR_MM) * 1e-3
    centre = pm.bars[:, :3] + pm.bars[:, 3:] / 2
    rows, cols, vals = [], [], []
    for idx, L, F1, F2 in taylor:
        axis = int(pm.axis[idx[0]])
        if axis == 2 or F1 is None:
            continue
        sel = count[idx] > 1
        loc = np.nonzero(sel)[0]                       # local indices of sliced positions
        if not len(loc):
            continue
        tree = cKDTree(centre[idx[loc]])
        pr = tree.query_pairs(radius, output_type="ndarray")
        pa = np.r_[np.arange(len(loc)), pr[:, 0], pr[:, 1]]
        pb = np.r_[np.arange(len(loc)), pr[:, 1], pr[:, 0]]
        la, lb = loc[pa], loc[pb]                      # local (block) indices
        S = int(count[idx[la]].max())
        ga, gb = idx[la], idx[lb]                      # position ids
        bi = (first[ga][:, None] + np.arange(S)[None, :])            # (pairs, S)
        bj = (first[gb][:, None] + np.arange(S)[None, :])
        bi = np.repeat(bi, S, axis=1).ravel()
        bj = np.tile(bj, (1, S)).ravel()
        lw = ind.pairs(mesh.bars, axis, bi, bj, ex=ex, progress=progress)
        dd = delta[bj] - delta[bi]
        lw -= (np.repeat(L[la, lb], S * S) + dd * np.repeat(F1[la, lb], S * S)
               + 0.5 * dd * dd * np.repeat(F2[la, lb], S * S))
        rows.append(bi)
        cols.append(bj)
        vals.append(lw)
    if not rows:
        return sp.csr_matrix((nb, nb))
    return sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                         shape=(nb, nb))


def extract(snap, nets: Sequence[str], others: Sequence[str], layers: Sequence[int], crop,
            terminals: Sequence[pp.Terminal], freqs: Sequence[float], h_fine_mm: float,
            h_max_mm: float, refs: Optional[Dict[str, pp.Terminal]] = None, slices: int = 1,
            refine: bool = True, log=None, progress=None, grade: Optional[float] = None
            ) -> pp.Board:
    """The board N-port between ``terminals`` from the bar model, as a
    :class:`kipi.loop.peec.Board` (the PyPEEC engine's)."""
    from kipi.loop.bars import mesh as bm
    t0 = time.perf_counter()
    net_of = {}
    for t in terminals:
        ns = {p.net for p in pp._pads(snap, t)}
        if len(ns) != 1:
            raise ValueError(f"{t.label()}: pads on several nets {sorted(ns)}")
        net_of[t] = ns.pop()
    mesh = bm.build(snap, nets, others, layers, crop, terminals, h_fine_mm, h_max_mm,
                    slices=slices, refine=refine, log=log,
                    grade=bm.GRADE if grade is None else grade)
    t_mesh = time.perf_counter() - t0
    t0 = time.perf_counter()
    refs, ports, Z, I = solve(mesh, terminals, net_of, freqs, refs, log, progress)
    t_solve = time.perf_counter() - t0

    # Current density per cell, A/mm² per A, for the field maps: along x the mean of the
    # x bars at the cell (through the whole foil), along y the same.
    lay = {c.id: c for c in snap.stackup.copper}
    nc = len(mesh.cell_xy)
    t_full = np.array([lay[l].thickness_mm * bm.MM if l in lay else 1.0 for l in mesh.layer])
    C = []
    for axis in (0, 1):
        rows_, cols_, frac = [], [], []
        for end in (0, 1):
            sel = np.nonzero((mesh.axis == axis) & (mesh.bar_cells[:, end] >= 0))[0]
            rows_.append(mesh.bar_cells[sel, end])
            cols_.append(sel)
            frac.append(mesh.bars[sel, 5] / t_full[sel])
        rows_, cols_, frac = (np.concatenate(v) for v in (rows_, cols_, frac))
        per_cell = np.bincount(rows_, weights=frac, minlength=nc)
        width = mesh.bars[cols_, 4 if axis == 0 else 3]
        vals = 1.0 / (width * t_full[cols_]) / per_cell[rows_] * bm.MM ** 2
        C.append(sp.csr_matrix((vals, (rows_, cols_)), shape=(nc, len(mesh.r))))
    J = {}
    for f in freqs:
        Jf = np.zeros((len(ports), nc, 3), complex)
        for axis in (0, 1):
            Jf[:, :, axis] = (C[axis] @ I[f].T).T
        J[f] = Jf
    centre = np.column_stack([mesh.cell_xy,
                              [lay[l].z_mid_mm for l in mesh.cell_layer]]).reshape(-1, 3)
    pad_polys = {l: [] for l in layers}
    crop_poly = shapely_box(crop)
    for p in snap.pads:
        for l, ps in p.shapes.items():
            if l in pad_polys:
                for q in ps:
                    g = pp.poly_to_shapely(q)
                    if g is not None and g.intersects(crop_poly):
                        pad_polys[l].append((p.footprint, g))
    stats = {"voxels": int(mesh.cells), "bars": int(len(mesh.r)), "t_mesh": t_mesh,
             "t_solve": t_solve, "dropped_pieces": 0, "idle": 0,
             "engine": "bars", "h_fine": mesh.h_fine_mm}
    # The grid the current density is drawn on: the finest cell, which narrow tracks can
    # make finer than h_fine (and not by a power of two); every cell is a whole number of
    # them, so the maps have no empty rows or columns between cells.
    h = float(mesh.cell_size.min()) if len(mesh.cell_size) else mesh.h_fine_mm
    return pp.Board(list(freqs), list(terminals), net_of, refs, ports, Z, J, centre,
                    mesh.cell_layer.copy(), {l: lay[l].name for l in layers},
                    (h, h, h), pad_polys, stats, size=mesh.cell_size.copy())


def shapely_box(crop):
    from shapely.geometry import box
    return box(*crop)
