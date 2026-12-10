"""Partial inductances of straight rectangular bars, as FastHenry takes them.

Every bar carries its current along one axis (x, y or z) with a rectangular cross-section.
Bars along different axes do not couple (their directions are orthogonal), so only
parallel pairs are needed:

* near pairs: the exact formula for two parallel rectangular bars of uniform current
  density (C. Hoer and C. Love, "Exact inductance equations for rectangular conductors
  with applications to more complicated geometries", J. Res. NBS 69C, 1965), a sum of 64
  terms of one function;
* far pairs: two filaments along the bars' centre lines (the closed form for parallel
  filaments of any length and offset), which the exact formula tends to and which does
  not lose digits to cancellation as the 64-term sum does far away.

Lengths are in metres, inductances in henries.
"""

from __future__ import annotations

import math
import os
from typing import Optional

import numpy as np

MU0 = 4e-7 * math.pi
K = MU0 / (4 * math.pi)                 # 1e-7 H/m

# Pairs closer than NEAR times their largest dimension take the exact formula, those
# closer than MID two filaments across each bar's width, the rest one filament each.
NEAR = 2.0
MID = 8.0


def _f(x, y, z):
    """Hoer and Love's F(x, y, z), with x along the current. Even in each argument; its
    terms vanish where their logarithm or arctangent has a zero factor."""
    x, y, z = np.abs(x), np.abs(y), np.abs(z)
    x2, y2, z2 = x * x, y * y, z * z
    r = np.sqrt(x2 + y2 + z2)
    with np.errstate(divide="ignore", invalid="ignore"):
        def log_term(a, b2c2):
            out = a * np.log((a + r) / np.sqrt(b2c2))
            return np.where((a > 0) & (b2c2 > 0), out, 0.0)

        def atan_term(a, b, c):
            out = np.arctan(a * b / (c * r))
            return np.where((a > 0) & (b > 0) & (c > 0), out, 0.0)

        out = ((y2 * z2 / 4 - y2 * y2 / 24 - z2 * z2 / 24) * log_term(x, y2 + z2)
               + (x2 * z2 / 4 - x2 * x2 / 24 - z2 * z2 / 24) * log_term(y, x2 + z2)
               + (x2 * y2 / 4 - x2 * x2 / 24 - y2 * y2 / 24) * log_term(z, x2 + y2)
               + r / 60 * (x2 * x2 + y2 * y2 + z2 * z2 - 3 * x2 * y2 - 3 * y2 * z2
                           - 3 * x2 * z2)
               - x * y * z * z2 / 6 * atan_term(x, y, z)
               - x * y * y2 * z / 6 * atan_term(x, z, y)
               - x * x2 * y * z / 6 * atan_term(y, z, x))
    return out


def exact(a, b):
    """Mutual partial inductance of parallel bars ``a`` and ``b`` (each (..., 6): the
    lower corner x0, y0, z0 and the sizes lx, ly, lz, with the current along x), by Hoer
    and Love. Broadcasts over leading axes. A bar with itself gives its self inductance."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    l1, w1, t1 = a[..., 3], a[..., 4], a[..., 5]
    l2, w2, t2 = b[..., 3], b[..., 4], b[..., 5]
    e = b[..., 0] - a[..., 0]
    p = b[..., 1] - a[..., 1]
    h = b[..., 2] - a[..., 2]
    q = (e - l1, e + l2 - l1, e + l2, e)
    s = (p - w1, p + w2 - w1, p + w2, p)
    u = (h - t1, h + t2 - t1, h + t2, h)
    total = 0.0
    for i in range(4):
        for j in range(4):
            for k in range(4):
                sign = 1.0 if (i + j + k) % 2 == 0 else -1.0
                total = total + sign * _f(q[i], s[j], u[k])
    return K * total / (w1 * t1 * w2 * t2)


def filament(a, b):
    """Mutual inductance of the centre lines of parallel bars ``a`` and ``b`` (as for
    :func:`exact`): the closed form for parallel filaments of lengths l1, l2."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    l1, l2 = a[..., 3], b[..., 3]
    e = b[..., 0] - a[..., 0]
    dy = (b[..., 1] + b[..., 4] / 2) - (a[..., 1] + a[..., 4] / 2)
    dz = (b[..., 2] + b[..., 5] / 2) - (a[..., 2] + a[..., 5] / 2)
    d2 = dy * dy + dz * dz

    def g(v):
        r = np.sqrt(v * v + d2)
        with np.errstate(divide="ignore", invalid="ignore"):
            t = np.where(d2 > 0, v * np.arcsinh(v / np.sqrt(np.where(d2 > 0, d2, 1.0))),
                         # on one line: the limit of v asinh(v/d), less the log d that
                         # cancels in the sum (the filaments do not overlap)
                         np.where(v != 0, np.abs(v) * np.log(2 * np.abs(v) + 1e-300), 0.0))
        return t - r
    return K * (g(e + l2) - g(e + l2 - l1) - g(e) + g(e - l1))


def gauss_width(a, b):
    """Mutual inductance of parallel bars with each split into two filaments across its
    width (two-point Gauss): within 0.1 % of :func:`exact` from two bar sizes apart."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    g = (1 - 1 / math.sqrt(3)) / 2, (1 + 1 / math.sqrt(3)) / 2
    total = 0.0
    for ga in g:
        fa = a.copy()
        fa[..., 1] = a[..., 1] + ga * a[..., 4]
        fa[..., 4] = 0.0
        for gb in g:
            fb = b.copy()
            fb[..., 1] = b[..., 1] + gb * b[..., 4]
            fb[..., 4] = 0.0
            total = total + filament(fa, fb)
    return total / 4


def mutual(a, b):
    """Partial inductance of parallel bars (as for :func:`exact`): exact when they are
    within :data:`NEAR` sizes of each other, two filaments across each one's width out to
    :data:`MID` sizes, their centre lines beyond. Errors of a few per cent at middle
    distances (the centre lines' alone) leave the matrix of a fine mesh indefinite."""
    a, b = np.broadcast_arrays(np.asarray(a, float), np.asarray(b, float))
    ca = a[..., :3] + a[..., 3:] / 2
    cb = b[..., :3] + b[..., 3:] / 2
    dist = np.sqrt(((cb - ca) ** 2).sum(-1))
    size = np.maximum(a[..., 3:].max(-1), b[..., 3:].max(-1))
    near = dist < NEAR * size
    mid = ~near & (dist < MID * size)
    out = np.array(filament(a, b), float, ndmin=1).reshape(near.shape)
    if np.any(mid):
        out[mid] = gauss_width(a[mid], b[mid])
    if np.any(near):
        out[near] = exact(a[near], b[near])
    return out


def along_x(bars: np.ndarray, axis: int) -> np.ndarray:
    """``bars`` (n, 6) along ``axis`` (0 x, 1 y, 2 z) rotated so the current runs along x,
    as the formulas take them."""
    # (the formulas are even in every coordinate, so a reflection serves as a rotation;
    # the second axis stays the width in the board plane, which gauss_width splits)
    order = {0: (0, 1, 2), 1: (1, 0, 2), 2: (2, 0, 1)}[axis]
    idx = list(order) + [3 + o for o in order]
    return bars[:, idx]


def _upper(rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
    """A row block of the upper triangle: ``rows`` (k, 6) against ``cols`` (m, 6), the
    block's own rows first among them. Worked in pieces of about :data:`CACHE_PAIRS`,
    whose temporaries stay in the processor's cache."""
    out = np.empty((len(rows), len(cols)))
    step = max(1, CACHE_PAIRS // max(len(rows), 1))
    for j0 in range(0, len(cols), step):
        out[:, j0:j0 + step] = mutual(rows[:, None, :], cols[None, j0:j0 + step, :])
    return out


CACHE_PAIRS = 65_536


def _upper_into(name: str, n: int, i0: int, rows: np.ndarray, cols: np.ndarray,
                c0: int) -> None:
    """:func:`_upper`, written into the shared (n, n) matrix ``name`` at row ``i0`` and
    column ``c0``."""
    from multiprocessing import shared_memory
    shm = shared_memory.SharedMemory(name=name)
    try:
        out = np.ndarray((n, n), np.float64, buffer=shm.buf)
        out[i0:i0 + len(rows), c0:] = _upper(rows, cols)
        del out
    finally:
        shm.close()


def _blocks(n: int, chunk: int, full: bool = False):
    """Row blocks (i0, i1) of the upper triangle of an (n, n) matrix (``full``: of all
    of it), each about ``chunk`` pairs."""
    out, i0 = [], 0
    while i0 < n:
        k = max(1, min(n - i0, chunk // max(n if full else n - i0, 1)))
        out.append((i0, i0 + k))
        i0 += k
    return out


def pool(n_bars: int):
    """Worker processes for :func:`matrix` (a context manager), or None where the bars
    are few or no process can be started: the formulas are numpy, which keeps one core
    busy per process."""
    from kipi.core import workers
    n = workers.workers(n_bars // 200) if n_bars >= 3000 else 0
    if n < 2:
        return None
    import concurrent.futures as cf
    import multiprocessing
    if workers._renamed():
        workers._spawn_renamed()
    # One BLAS thread per worker: each would otherwise reserve buffers for a thread per
    # core, and two dozen such processes outgrow Windows' page file. The workers inherit
    # the environment as they start, so they are all started here.
    saved = {k: os.environ.get(k) for k in _ONE_THREAD}
    os.environ.update({k: "1" for k in _ONE_THREAD})
    try:
        ex = cf.ProcessPoolExecutor(n, mp_context=multiprocessing.get_context("spawn"))
        for f in [ex.submit(_ready) for _ in range(n)]:
            f.result()
        return ex
    except workers.POOL_ERRORS:
        return None
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


_ONE_THREAD = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")


def _ready() -> int:
    return os.getpid()


def matrix(bars: np.ndarray, axis: int, chunk: int = 400_000, ex=None,
           progress=None, keep: Optional[list] = None, shift: float = 0.0) -> np.ndarray:
    """The partial-inductance matrix (n, n) of ``bars`` (n, 6: corner and sizes, metres),
    all along ``axis``. Symmetric: the upper triangle is built in row blocks of about
    ``chunk`` pairs and mirrored. With ``ex`` (from :func:`pool`) and ``keep`` (a list),
    the blocks run on the processes of ``ex`` straight into shared memory, whose handle
    goes to ``keep``: the caller drops the matrix, then closes and unlinks it.

    With ``shift`` (metres), entry (i, j) is bar i's with bar j moved that far along z:
    not symmetric, so built whole."""
    b = along_x(np.asarray(bars, float), axis)
    n = len(b)
    full = shift != 0.0
    cols = b.copy()
    cols[:, 2] += shift                      # z stays the third axis for x and y bars
    out = None
    if ex is not None and keep is not None and n > 1000:
        from multiprocessing import shared_memory

        from kipi.core import workers
        chunk = max(20_000, min(chunk, n * n // (8 * ex._max_workers)))
        blocks = _blocks(n, chunk, full)
        try:
            shm = shared_memory.SharedMemory(create=True, size=n * n * 8)
        except OSError:                      # the system's mapping refused: build it here
            shm = None
        try:
            if shm is None:
                raise OSError("no shared memory")
            futs = {ex.submit(_upper_into, shm.name, n, i0, b[i0:i1],
                              cols if full else cols[i0:], 0 if full else i0)
                    for i0, i1 in blocks}
            for f in workers.finished(futs, progress or _NULL()):
                f.result()
            out = np.ndarray((n, n), np.float64, buffer=shm.buf)
            keep.append(shm)
        except workers.POOL_ERRORS:
            if shm is not None:
                shm.close()
                shm.unlink()
        if out is None:
            # No shared memory (Windows refuses a large mapping when much memory is
            # committed): the workers send their row blocks back instead.
            out = _gathered(ex, n, b, cols, blocks, full, progress)
    if out is None:
        blocks = _blocks(n, chunk, full)
        out = np.empty((n, n))
        for i0, i1 in blocks:
            if progress is not None:
                progress.check_cancel()
            c0 = 0 if full else i0
            out[i0:i1, c0:] = _upper(b[i0:i1], cols[c0:])
    if full:
        return out
    for i0, i1 in blocks:                    # the lower triangle, mirrored
        out[i1:, i0:i1] = out[i0:i1, i1:].T
    return out


def upper_blocks(bars: np.ndarray, axis: int, ex=None, progress=None,
                 chunk: int = 400_000, window: int = 3, max_rows: int = 0,
                 post=None, post_args=None):
    """The upper triangle of :func:`matrix`'s matrix of ``bars``, as row blocks in no set
    order: (i0, i1, block), the block being rows i0..i1 against columns i0.. (its own
    rows' columns first), of ``max_rows`` rows at most if given. On the processes of
    ``ex`` when given, with ``window`` blocks a process in flight at most: the matrix is
    never whole in memory. With ``post`` (a module-level function), each block is
    ``post(block, *post_args(i0, i1))`` instead, worked out where the block is."""
    import concurrent.futures as cf
    b = along_x(np.asarray(bars, float), axis)
    n = len(b)
    todo = [(r0, min(i1, r0 + max_rows) if max_rows else i1)
            for i0, i1 in _blocks(n, chunk)
            for r0 in range(i0, i1, max_rows or (i1 - i0))]
    todo.reverse()
    if ex is not None and n > 1000:
        from kipi.core import workers
        futs: dict = {}
        limit = window * max(1, ex._max_workers)
        try:
            while todo or futs:
                while todo and len(futs) < limit:
                    i0, i1 = todo.pop()
                    futs[ex.submit(_upper_post, b[i0:i1], b[i0:], post,
                                   post_args(i0, i1) if post else ())] = (i0, i1)
                (progress or _NULL()).check_cancel()
                done, _ = cf.wait(futs, timeout=0.2, return_when=cf.FIRST_COMPLETED)
                for f in done:
                    block = f.result()
                    i0, i1 = futs.pop(f)
                    yield i0, i1, block
        except workers.POOL_ERRORS:
            # the pool broke: the blocks not yielded yet are worked out here
            for f in futs:
                f.cancel()
            todo.extend(futs.values())
    while todo:
        i0, i1 = todo.pop()
        if progress is not None:
            progress.check_cancel()
        yield i0, i1, _upper_post(b[i0:i1], b[i0:], post,
                                  post_args(i0, i1) if post else ())


def _upper_post(rows: np.ndarray, cols: np.ndarray, post, args):
    block = _upper(rows, cols)
    return block if post is None else post(block, *args)


def _gathered(ex, n: int, b: np.ndarray, cols: np.ndarray, blocks, full: bool, progress):
    """:func:`matrix`'s blocks on the processes of ``ex``, returned to this one and
    copied in; None if the pool fails."""
    from kipi.core import workers
    try:
        out = np.empty((n, n))
        futs = {ex.submit(_upper, b[i0:i1], cols if full else cols[i0:]): (i0, i1)
                for i0, i1 in blocks}
        for f in workers.finished(set(futs), progress or _NULL()):
            i0, i1 = futs[f]
            out[i0:i1, 0 if full else i0:] = f.result()
        return out
    except workers.POOL_ERRORS:
        return None


def _pairs(b: np.ndarray, i: np.ndarray, j: np.ndarray) -> np.ndarray:
    out = np.empty(len(i))
    for k0 in range(0, len(i), CACHE_PAIRS):
        out[k0:k0 + CACHE_PAIRS] = mutual(b[i[k0:k0 + CACHE_PAIRS]], b[j[k0:k0 + CACHE_PAIRS]])
    return out


def pairs(bars: np.ndarray, axis: int, i: np.ndarray, j: np.ndarray, ex=None,
          progress=None, chunk: int = 1_000_000) -> np.ndarray:
    """The partial inductances of the pairs (``i[k]``, ``j[k]``) of ``bars`` (n, 6), all
    along ``axis``; on the processes of ``ex`` when given."""
    b = along_x(np.asarray(bars, float), axis)
    i = np.asarray(i, np.int64)
    j = np.asarray(j, np.int64)
    out = np.empty(len(i))
    starts = range(0, len(i), chunk)
    if ex is not None and len(i) > chunk // 4:
        from kipi.core import workers
        try:
            futs = {ex.submit(_pairs, b, i[k0:k0 + chunk], j[k0:k0 + chunk]): k0 for k0 in starts}
            for f in workers.finished(set(futs), progress or _NULL()):
                k0 = futs[f]
                out[k0:k0 + chunk] = f.result()
            return out
        except workers.POOL_ERRORS:
            pass
    for k0 in starts:
        if progress is not None:
            progress.check_cancel()
        out[k0:k0 + chunk] = _pairs(b, i[k0:k0 + chunk], j[k0:k0 + chunk])
    return out


def release(keep: list) -> None:
    """Free the shared memory :func:`matrix` put in ``keep`` (its matrices dropped)."""
    import gc
    gc.collect()
    while keep:
        shm = keep.pop()
        try:
            shm.close()
        except BufferError:                  # a matrix still held: freed at exit
            continue
        shm.unlink()


def _NULL():
    from kipi.core.progress import NULL
    return NULL
