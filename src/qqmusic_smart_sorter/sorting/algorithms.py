"""Deterministic multi-mode playlist sorting engine (100% permutation-safe + position locking)."""

from __future__ import annotations

import itertools
import math
import random
from collections import Counter, defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from ..config import SortMode
from ..providers.base import SongMusicProfile, SongNativeFeatures
from .similarity import compute_fusion_similarity_matrix, compute_same_singer_matrix

# Modes designed for continuous loop playback (Repeat All): optimize wrap-around seam #N -> #1 by default
LOOP_FRIENDLY_MODES: frozenset[SortMode] = frozenset(
    {
        SortMode.SMOOTH_FLOW,
        SortMode.STYLE_BLOCKS,
        SortMode.SMART_SHUFFLE,
        SortMode.INCREMENTAL_INSERT,
    }
)


def default_loop_closure_for_mode(mode: SortMode) -> bool:
    """Return whether `mode` optimizes wrap-around (#N -> #1) loop transitions by default."""
    return mode in LOOP_FRIENDLY_MODES


@dataclass(frozen=True)
class SortResult:
    """Deterministic ordering outcome plus per-seam transition smoothness telemetry."""

    mode: SortMode
    ordered_indices: list[int]
    score_before: float
    score_after: float
    min_seam_before: float
    min_seam_after: float
    seams_before: list[float] = field(default_factory=list)
    seams_after: list[float] = field(default_factory=list)
    loop_closure: bool = False
    loop_seam_before: float | None = None
    loop_seam_after: float | None = None
    block_labels: list[int] | None = None
    inserted_indices: list[int] = field(default_factory=list)
    locked_positions: dict[int, int] = field(default_factory=dict)
    incremental_order_source: str = "history"
    has_old_order_conflict: bool = False
    baseline_ambiguous: bool = False
    lock_conflict_indices: list[int] = field(default_factory=list)


def _seam_list(order: Sequence[int], sim: np.ndarray) -> list[float]:
    if len(order) <= 1:
        return []
    return [round(float(sim[order[i], order[i + 1]]), 4) for i in range(len(order) - 1)]


def _loop_seam(order: Sequence[int], sim: np.ndarray) -> float | None:
    if len(order) <= 1:
        return None
    return round(float(sim[order[-1], order[0]]), 4)


def evaluate_order_smoothness(
    order: Sequence[int],
    sim: np.ndarray,
    *,
    cyclic: bool = False,
) -> tuple[float, float]:
    """Return `(avg_adjacent_similarity, min_adjacent_similarity)` for a sequence of indices.

    When `cyclic=True` and `len(order) >= 3`, includes the wrap-around loop seam `order[-1] -> order[0]`.
    """
    n = len(order)
    if n <= 1:
        return (1.0, 1.0)
    seams = [float(sim[order[i], order[i + 1]]) for i in range(n - 1)]
    if cyclic and n >= 3:
        seams.append(float(sim[order[-1], order[0]]))
    return (float(np.mean(seams)), float(np.min(seams)))


def _path_sum(order: Sequence[int], sim: np.ndarray) -> float:
    return sum(float(sim[order[i], order[i + 1]]) for i in range(len(order) - 1))


def _validate_locked_positions(
    n: int,
    locked_positions: Mapping[int, int] | None,
) -> dict[int, int]:
    """Validate `{orig_index: target_slot}` mapping (0-based indices)."""
    if not locked_positions:
        return {}
    cleaned: dict[int, int] = {}
    used_slots: set[int] = set()
    for orig_idx, target_slot in locked_positions.items():
        oi = int(orig_idx)
        ts = int(target_slot)
        if not (0 <= oi < n):
            raise ValueError(f"Locked track index {oi} out of range [0, {n - 1}].")
        if not (0 <= ts < n):
            raise ValueError(f"Locked target position {ts} out of range [0, {n - 1}].")
        if ts in used_slots:
            raise ValueError(f"Duplicate locked target position {ts}.")
        cleaned[oi] = ts
        used_slots.add(ts)
    return cleaned


def _path_sum_list(order: Sequence[int], sim_list: list[list[float]]) -> float:
    total = 0.0
    for i in range(len(order) - 1):
        total += sim_list[order[i]][order[i + 1]]
    return total


def _cycle_sum_list(order: Sequence[int], sim_list: list[list[float]]) -> float:
    n = len(order)
    if n <= 1:
        return 0.0
    total = _path_sum_list(order, sim_list)
    if n >= 3:
        total += sim_list[order[-1]][order[0]]
    return total


def _two_opt_cycle(
    order: list[int],
    sim_list: list[list[float]],
    *,
    max_iters: int = 200,
) -> list[int]:
    """O(n^2)-per-pass 2-Opt + in-place O(1)-delta Or-Opt for cyclic Hamiltonian loop (#N -> #1)."""
    n = len(order)
    if n <= 3:
        return list(order)

    best = list(order)
    use_dlb = n > 60
    dlb = [False] * n
    improved = True
    iters = 0

    while improved and iters < max_iters:
        improved = False
        iters += 1

        # 1) Cyclic 2-Opt segment reversal (exact O(1) delta + DLB for large N)
        for i in range(n - 1):
            ui = best[i]
            if use_dlb and dlb[ui]:
                continue
            row_improved = False
            prev_node = best[(i - 1) % n]
            prev_row = sim_list[prev_node]
            base_i = prev_row[ui]
            for j in range(i + 1, n):
                if j - i + 1 >= n - 1:
                    continue
                next_node = best[(j + 1) % n]
                bj = best[j]
                before = base_i + sim_list[bj][next_node]
                after = prev_row[bj] + sim_list[ui][next_node]
                if after > before + 1e-9:
                    best[i : j + 1] = reversed(best[i : j + 1])
                    if use_dlb:
                        dlb[prev_node] = dlb[best[i]] = dlb[best[j]] = dlb[next_node] = False
                    ui = best[i]
                    base_i = prev_row[ui]
                    improved = True
                    row_improved = True
            if use_dlb and not row_improved:
                dlb[ui] = True

        # 2) In-place Cyclic Or-Opt single-node relocation (zero list copies)
        i = 0
        while i < n:
            node = best[i]
            if use_dlb and dlb[node]:
                i += 1
                continue
            node_row = sim_list[node]
            prev_idx = (i - 1) % n
            next_idx = (i + 1) % n
            prev_n = best[prev_idx]
            next_n = best[next_idx]
            rem_delta = sim_list[prev_n][next_n] - sim_list[prev_n][node] - node_row[next_n]

            best_k = -1
            best_delta = 1e-9
            for k in range(n):
                if k == i or k == prev_idx:
                    continue
                left = best[k]
                right = best[(k + 1) % n]
                delta = rem_delta + node_row[left] + node_row[right] - sim_list[left][right]
                if delta > best_delta:
                    best_delta = delta
                    best_k = k

            if best_k != -1:
                left_n = best[best_k]
                right_n = best[(best_k + 1) % n]
                best.pop(i)
                insert_pos = best_k + 1 if best_k < i else best_k
                best.insert(insert_pos, node)
                if use_dlb:
                    dlb[node] = dlb[prev_n] = dlb[next_n] = dlb[left_n] = dlb[right_n] = False
                improved = True
                if not use_dlb:
                    break
            else:
                i += 1

    return best


def _rotate_cycle_for_opening(order: list[int], sim_list: list[list[float]]) -> list[int]:
    """Rotate a closed cycle to open at a natural chapter boundary without splitting tight clusters.

    All cyclic rotations share the exact same cyclic smoothness and min-seam; choosing a true
    inter-cluster boundary (preferring the smoothest wrap-around `#N -> #1` bridge among genuine
    boundaries) keeps every cohesive style cluster intact from top to bottom while ensuring both
    track `#1 -> #2` and wrap-around `#N -> #1` feel smooth.
    """
    n = len(order)
    if n <= 2:
        return order

    # incoming_edge[k] is the wrap-around seam (#N -> #1) if order[k] is placed at #1
    incoming = [sim_list[order[(k - 1) % n]][order[k]] for k in range(n)]
    e_min = min(incoming)
    e_max = max(incoming)

    best_k: int | None = None
    if n >= 4 and (e_max - e_min) >= 0.08:
        upper_cap = e_min + 0.65 * (e_max - e_min)
        boundaries = [
            k
            for k in range(n)
            if incoming[k] <= upper_cap
            and incoming[k] + 0.08 <= min(incoming[(k - 1) % n], incoming[(k + 1) % n])
        ]
        if not boundaries:
            boundaries = [
                k
                for k in range(n)
                if incoming[k] <= upper_cap
                and incoming[k] + 1e-6 < incoming[(k - 1) % n]
                and incoming[k] + 1e-6 < incoming[(k + 1) % n]
            ]
        if boundaries:
            best_k = max(
                boundaries,
                key=lambda k: (incoming[k], incoming[(k + 1) % n], -order[k]),
            )

    if best_k is None:
        best_k = max(
            range(n),
            key=lambda k: (incoming[(k + 1) % n], -order[k]),
        )
    if best_k == 0:
        return order
    return order[best_k:] + order[:best_k]


def _greedy_open_path(sim_list: list[list[float]], start: int) -> list[int]:
    n = len(sim_list)
    visited = [False] * n
    visited[start] = True
    path = [start]
    cur = start
    for _ in range(n - 1):
        best_next = -1
        best_val = -1.0
        row = sim_list[cur]
        for nxt in range(n):
            if not visited[nxt]:
                val = row[nxt]
                if val > best_val:
                    best_val = val
                    best_next = nxt
        visited[best_next] = True
        path.append(best_next)
        cur = best_next
    return path


def _two_opt_open_path(
    order: list[int],
    sim_list: list[list[float]],
    *,
    max_iters: int = 200,
) -> list[int]:
    """O(n^2)-per-pass 2-Opt + in-place O(1)-delta Or-Opt relocation for open Hamiltonian path."""
    n = len(order)
    if n <= 2:
        return list(order)

    best = list(order)
    m = n - 1
    use_dlb = n > 60
    dlb = [False] * n
    improved = True
    iters = 0

    while improved and iters < max_iters:
        improved = False
        iters += 1

        # 1) 2-Opt segment reversal (exact O(1) delta + DLB for large N)
        for i in range(n - 1):
            ui = best[i]
            if use_dlb and dlb[ui]:
                continue
            row_improved = False
            prev_node = best[i - 1] if i > 0 else -1
            prev_row = sim_list[prev_node] if prev_node >= 0 else None
            base_i = prev_row[ui] if prev_row is not None else 0.0
            for j in range(i + 1, n):
                if i == 0 and j == m:
                    continue
                bj = best[j]
                before = base_i
                after = prev_row[bj] if prev_row is not None else 0.0
                if j < m:
                    next_node = best[j + 1]
                    before += sim_list[bj][next_node]
                    after += sim_list[ui][next_node]
                if after > before + 1e-9:
                    best[i : j + 1] = reversed(best[i : j + 1])
                    if use_dlb:
                        if prev_node >= 0:
                            dlb[prev_node] = False
                        dlb[best[i]] = dlb[best[j]] = False
                        if j < m:
                            dlb[best[j + 1]] = False
                    ui = best[i]
                    base_i = prev_row[ui] if prev_row is not None else 0.0
                    improved = True
                    row_improved = True
            if use_dlb and not row_improved:
                dlb[ui] = True

        # 2) In-place Or-Opt single-node relocation (zero list copies)
        i = 0
        while i < n:
            node = best[i]
            if use_dlb and dlb[node]:
                i += 1
                continue
            node_row = sim_list[node]
            prev_n = best[i - 1] if i > 0 else -1
            next_n = best[i + 1] if i < m else -1
            if i == 0:
                rem_delta = -node_row[next_n]
            elif i == m:
                rem_delta = -sim_list[prev_n][node]
            else:
                rem_delta = sim_list[prev_n][next_n] - sim_list[prev_n][node] - node_row[next_n]

            best_k = -2
            best_delta = 1e-9

            if i != 0:
                d0 = rem_delta + node_row[best[0]]
                if d0 > best_delta:
                    best_delta = d0
                    best_k = -1

            for k in range(m):
                if k == i or k == i - 1:
                    continue
                left = best[k]
                right = best[k + 1]
                delta = rem_delta + node_row[left] + node_row[right] - sim_list[left][right]
                if delta > best_delta:
                    best_delta = delta
                    best_k = k

            if i != m:
                dm = rem_delta + node_row[best[m]]
                if dm > best_delta:
                    best_delta = dm
                    best_k = m

            if best_k != -2:
                left_n = best[best_k] if 0 <= best_k <= m else -1
                right_n = best[best_k + 1] if 0 <= best_k < m else (best[0] if best_k == -1 else -1)
                best.pop(i)
                if best_k == -1:
                    best.insert(0, node)
                elif best_k == m:
                    best.append(node)
                elif best_k < i:
                    best.insert(best_k + 1, node)
                else:
                    best.insert(best_k, node)
                if use_dlb:
                    dlb[node] = False
                    if prev_n >= 0:
                        dlb[prev_n] = False
                    if next_n >= 0:
                        dlb[next_n] = False
                    if left_n >= 0:
                        dlb[left_n] = False
                    if right_n >= 0:
                        dlb[right_n] = False
                improved = True
                if not use_dlb:
                    break
            else:
                i += 1

    return best


def _swap_sim_delta(
    best: list[int],
    pa: int,
    pb: int,
    sim_list: list[list[float]],
    n: int,
    cyclic: bool,
) -> float:
    """Exact O(1) adjacent-similarity delta for swapping positions `pa < pb`."""
    a = best[pa]
    b = best[pb]
    row_a = sim_list[a]
    row_b = sim_list[b]
    if pb == pa + 1:
        before = 0.0
        after = 0.0
        if pa > 0:
            p = best[pa - 1]
            before += row_a[p]
            after += row_b[p]
        elif cyclic and n >= 3:
            p = best[n - 1]
            before += row_a[p]
            after += row_b[p]
        if pb + 1 < n:
            q = best[pb + 1]
            before += row_b[q]
            after += row_a[q]
        elif cyclic and n >= 3:
            q = best[0]
            before += row_b[q]
            after += row_a[q]
        return after - before
    if cyclic and n >= 3 and pa == 0 and pb == n - 1:
        q = best[1]
        p = best[n - 2]
        return (row_b[q] + row_a[p]) - (row_a[q] + row_b[p])

    before = 0.0
    after = 0.0
    if pa > 0:
        p = best[pa - 1]
        before += row_a[p]
        after += row_b[p]
    elif cyclic and n >= 3:
        p = best[n - 1]
        before += row_a[p]
        after += row_b[p]
    pa_next = best[pa + 1]
    before += row_a[pa_next]
    after += row_b[pa_next]
    pb_prev = best[pb - 1]
    before += row_b[pb_prev]
    after += row_a[pb_prev]
    if pb + 1 < n:
        q = best[pb + 1]
        before += row_b[q]
        after += row_a[q]
    elif cyclic and n >= 3:
        q = best[0]
        before += row_b[q]
        after += row_a[q]
    return after - before


def _rev_sim_delta(
    best: list[int],
    i: int,
    j: int,
    sim_list: list[list[float]],
    n: int,
    cyclic: bool,
) -> float:
    """Exact O(1) adjacent-similarity delta for reversing segment `best[i : j + 1]`."""
    if cyclic and n >= 3:
        if j - i + 1 >= n - 1:
            return 0.0
        p = best[(i - 1) % n]
        q = best[(j + 1) % n]
        return (sim_list[p][best[j]] + sim_list[best[i]][q]) - (
            sim_list[p][best[i]] + sim_list[best[j]][q]
        )
    before = 0.0
    after = 0.0
    if i > 0:
        p = best[i - 1]
        before += sim_list[p][best[i]]
        after += sim_list[p][best[j]]
    if j + 1 < n:
        q = best[j + 1]
        before += sim_list[best[j]][q]
        after += sim_list[best[i]][q]
    return after - before


def _unlocked_spans(n: int, locked_slots: set[int]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    pos = 0
    while pos < n:
        if pos in locked_slots:
            pos += 1
            continue
        end = pos
        while end + 1 < n and (end + 1) not in locked_slots:
            end += 1
        if end - pos >= 2:
            spans.append((pos, end))
        pos = end + 1
    return spans


def _polish_unlocked_smooth(
    order: list[int],
    locked_slots: set[int],
    sim_list: list[list[float]],
    *,
    cyclic: bool = False,
    max_iters: int = 120,
) -> list[int]:
    """O(1)-delta local search over unlocked slots maximizing adjacent similarity."""
    best = list(order)
    n = len(best)
    unlocked_slots = [pos for pos in range(n) if pos not in locked_slots]
    if len(unlocked_slots) <= 1:
        return best

    spans = _unlocked_spans(n, locked_slots)
    iter_cap = min(max_iters, 50 if n > 100 else max_iters)
    improved = True
    iters = 0
    while improved and iters < iter_cap:
        improved = False
        iters += 1

        u_len = len(unlocked_slots)
        for idx_a in range(u_len - 1):
            pa = unlocked_slots[idx_a]
            for idx_b in range(idx_a + 1, u_len):
                pb = unlocked_slots[idx_b]
                if _swap_sim_delta(best, pa, pb, sim_list, n, cyclic) > 1e-8:
                    best[pa], best[pb] = best[pb], best[pa]
                    improved = True

        for span_start, span_end in spans:
            for i in range(span_start, span_end):
                for j in range(i + 2, span_end + 1):
                    if _rev_sim_delta(best, i, j, sim_list, n, cyclic) > 1e-8:
                        best[i : j + 1] = reversed(best[i : j + 1])
                        improved = True

    return best


def _polish_unlocked_curve(
    order: list[int],
    locked_slots: set[int],
    sim_list: list[list[float]],
    energies_list: list[float],
    curve_list: list[float],
    *,
    cyclic: bool = False,
    smooth_weight: float = 0.58,
    curve_weight: float = 0.42,
    max_iters: int = 120,
) -> list[int]:
    """O(1)-delta + upper-bound pruned local search over unlocked slots for energy-curve modes."""
    best = list(order)
    n = len(best)
    unlocked_slots = [pos for pos in range(n) if pos not in locked_slots]
    if len(unlocked_slots) <= 1:
        return best

    use_cycle = bool(cyclic and n >= 3)
    denom = n if use_cycle else (n - 1)
    sw = smooth_weight / denom
    cw = curve_weight / n
    max_swap_sim_gain = 4.0 * sw
    spans = _unlocked_spans(n, locked_slots)
    max_rev_span = 24 if n > 50 else n
    iter_cap = min(max_iters, 50 if n > 100 else (80 if n > 50 else max_iters))

    improved = True
    iters = 0
    while improved and iters < iter_cap:
        improved = False
        iters += 1
        pass_gain = 0.0

        # 1) Pairwise swap across unlocked slots: exact O(1) delta + upper-bound pruning
        u_len = len(unlocked_slots)
        for idx_a in range(u_len - 1):
            pa = unlocked_slots[idx_a]
            ca = curve_list[pa]
            ea = energies_list[best[pa]]
            err_a = ea - ca
            if err_a < 0.0:
                err_a = -err_a
            for idx_b in range(idx_a + 1, u_len):
                pb = unlocked_slots[idx_b]
                cb = curve_list[pb]
                eb = energies_list[best[pb]]
                err_b = eb - cb
                if err_b < 0.0:
                    err_b = -err_b
                ea_cb = ea - cb
                if ea_cb < 0.0:
                    ea_cb = -ea_cb
                eb_ca = eb - ca
                if eb_ca < 0.0:
                    eb_ca = -eb_ca
                curve_delta = cw * ((err_a + err_b) - (eb_ca + ea_cb))
                if curve_delta + max_swap_sim_gain <= 1e-8:
                    continue
                total_delta = sw * _swap_sim_delta(best, pa, pb, sim_list, n, use_cycle) + curve_delta
                if total_delta > 1e-8:
                    best[pa], best[pb] = best[pb], best[pa]
                    ea = energies_list[best[pa]]
                    err_a = ea - ca
                    if err_a < 0.0:
                        err_a = -err_a
                    pass_gain += total_delta
                    improved = True

        # 2) Segment reversal within contiguous unlocked spans (O(1) sim delta + bounded window)
        for span_start, span_end in spans:
            for i in range(span_start, span_end):
                j_limit = min(span_end, i + max_rev_span)
                for j in range(i + 2, j_limit + 1):
                    sim_gain = sw * _rev_sim_delta(best, i, j, sim_list, n, use_cycle)
                    if n > 80 and sim_gain <= 0.0:
                        continue
                    err_diff = 0.0
                    left = i
                    right = j
                    while left < right:
                        el = energies_list[best[left]]
                        er = energies_list[best[right]]
                        cl = curve_list[left]
                        cr = curve_list[right]
                        err_diff += (abs(el - cl) + abs(er - cr)) - (abs(er - cl) + abs(el - cr))
                        left += 1
                        right -= 1
                    total_delta = sim_gain + cw * err_diff
                    if total_delta > 1e-8:
                        best[i : j + 1] = reversed(best[i : j + 1])
                        pass_gain += total_delta
                        improved = True

        if n > 80 and pass_gain < 1e-5:
            break

    return best


def _weave_locked(
    n: int,
    unlocked_order: Sequence[int],
    locked_positions: dict[int, int],
) -> list[int]:
    """Place locked indices at exact target slots and fill remaining slots with `unlocked_order`."""
    slot_to_locked = {slot: orig for orig, slot in locked_positions.items()}
    result: list[int] = []
    u_iter = iter(unlocked_order)
    for slot in range(n):
        if slot in slot_to_locked:
            result.append(slot_to_locked[slot])
        else:
            result.append(next(u_iter))
    return result


def _sort_smooth_flow(
    sim: np.ndarray,
    locked_positions: dict[int, int],
    *,
    cyclic: bool = False,
) -> list[int]:
    """Multi-start greedy + 2-Opt/Or-Opt maximizing adjacent similarity (open path or closed loop)."""
    n = sim.shape[0]
    if n <= 2 and not locked_positions:
        return list(range(n))

    sim_list: list[list[float]] = sim.tolist()
    use_cycle = bool(cyclic and n >= 3)
    score_fn = _cycle_sum_list if use_cycle else _path_sum_list

    if not locked_positions:
        best_order: list[int] = list(range(n))
        best_score = -1.0
        # Exhaustive multi-start for normal playlists (<=50); adaptive sampled starts for large Favorites
        if n <= 50:
            starts = list(range(n))
            opt_iters = 200
        else:
            start_count = min(16, max(6, 900 // n))
            starts = sorted({int(k * n / start_count) for k in range(start_count)})
            opt_iters = 40 if n > 200 else (60 if n > 100 else 100)
        for start in starts:
            greedy = _greedy_open_path(sim_list, start)
            cand = (
                _two_opt_cycle(greedy, sim_list, max_iters=opt_iters)
                if use_cycle
                else _two_opt_open_path(greedy, sim_list, max_iters=opt_iters)
            )
            score = score_fn(cand, sim_list)
            if score > best_score:
                best_score = score
                best_order = cand
        if use_cycle:
            best_order = _rotate_cycle_for_opening(best_order, sim_list)
        return best_order

    locked_tracks = set(locked_positions.keys())
    locked_slots = set(locked_positions.values())
    unlocked_tracks = [i for i in range(n) if i not in locked_tracks]

    if len(unlocked_tracks) <= 1:
        return _weave_locked(n, unlocked_tracks, locked_positions)

    # Optimize unlocked subset first, weave around locked anchors, then polish full-path/cycle seams
    sub_sim = sim[np.ix_(unlocked_tracks, unlocked_tracks)]
    local_best = _sort_smooth_flow(sub_sim, {}, cyclic=use_cycle)
    unlocked_seq = [unlocked_tracks[i] for i in local_best]

    cand_fwd = _weave_locked(n, unlocked_seq, locked_positions)
    cand_rev = _weave_locked(n, list(reversed(unlocked_seq)), locked_positions)
    initial = (
        cand_fwd
        if score_fn(cand_fwd, sim_list) >= score_fn(cand_rev, sim_list)
        else cand_rev
    )
    return _polish_unlocked_smooth(initial, locked_slots, sim_list, cyclic=use_cycle)


def _complete_linkage_clusters(dist: np.ndarray, k: int) -> list[list[int]]:
    """Exact O(n^2) complete-linkage hierarchical clustering in pure NumPy (zero sklearn)."""
    n = dist.shape[0]
    if n <= k:
        return [[i] for i in range(n)]
    if k <= 1:
        return [list(range(n))]

    d = np.array(dist, dtype=np.float64, copy=True)
    np.fill_diagonal(d, np.inf)
    active = np.ones(n, dtype=bool)
    members: list[list[int]] = [[i] for i in range(n)]

    nn = np.argmin(d, axis=1)
    nn_dist = d[np.arange(n), nn]

    for _ in range(n - k):
        a = int(np.argmin(nn_dist))
        b = int(nn[a])
        if a > b:
            a, b = b, a
        members[a].extend(members[b])
        members[b] = []
        active[b] = False

        updated = np.maximum(d[a], d[b])
        d[a] = updated
        d[:, a] = updated
        d[a, a] = np.inf
        d[b, :] = np.inf
        d[:, b] = np.inf
        nn_dist[b] = np.inf

        nn_a = int(np.argmin(d[a]))
        nn[a] = nn_a
        nn_dist[a] = d[a, nn_a]

        # Complete linkage distances only increase, so only rows whose nearest neighbor was a or b change
        affected = np.flatnonzero(active & ((nn == a) | (nn == b)))
        for x in affected:
            xi = int(x)
            if xi == a:
                continue
            nn_x = int(np.argmin(d[xi]))
            nn[xi] = nn_x
            nn_dist[xi] = d[xi, nn_x]

    return [members[i] for i in range(n) if active[i]]


def _balanced_cluster_labels(sim: np.ndarray) -> list[list[int]]:
    """Build compact, musically balanced clusters using complete linkage (avoids 14-1-1 chaining)."""
    n = sim.shape[0]
    k = max(2, min(6, int(round(math.sqrt(n / 1.5))), n - 1))
    dist = np.clip(1.0 - sim, 0.0, 1.0)
    np.fill_diagonal(dist, 0.0)

    clusters = _complete_linkage_clusters(dist, k)

    # If one giant cluster still holds > 65% of a playlist (n >= 10), split it once cleanly
    if n >= 10 and len(clusters) < 6:
        largest_idx = max(range(len(clusters)), key=lambda idx: len(clusters[idx]))
        largest = clusters[largest_idx]
        if len(largest) > max(6, int(0.65 * n)):
            sub_dist = dist[np.ix_(largest, largest)]
            sub_clusters = _complete_linkage_clusters(sub_dist, 2)
            if len(sub_clusters) == 2 and sub_clusters[0] and sub_clusters[1]:
                part_a = [largest[i] for i in sub_clusters[0]]
                part_b = [largest[i] for i in sub_clusters[1]]
                clusters[largest_idx : largest_idx + 1] = [part_a, part_b]

    return clusters


def _sort_style_blocks(
    sim: np.ndarray,
    locked_positions: dict[int, int],
    *,
    cyclic: bool = False,
) -> tuple[list[int], list[int]]:
    """Cluster into compact style blocks, order blocks optimally (open or cyclic), then smooth each block."""
    n = sim.shape[0]
    if n <= 3:
        order = _sort_smooth_flow(sim, locked_positions, cyclic=cyclic)
        return order, [1] * n

    clusters = _balanced_cluster_labels(sim)
    if len(clusters) == 1:
        order = _sort_smooth_flow(sim, locked_positions, cyclic=cyclic)
        return order, [1] * n

    # 1) Smooth the interior of each cluster via open-path 2-Opt
    smoothed_clusters: list[list[int]] = []
    for members in clusters:
        if len(members) <= 2:
            smoothed_clusters.append(list(members))
        else:
            sub_sim = sim[np.ix_(members, members)]
            local_order = _sort_smooth_flow(sub_sim, {}, cyclic=False)
            smoothed_clusters.append([members[idx] for idx in local_order])

    # 2) Find optimal cluster order (k <= 6)
    m = len(smoothed_clusters)
    cluster_sim = np.zeros((m, m), dtype=np.float64)
    for a in range(m):
        for b in range(a + 1, m):
            avg = float(np.mean(sim[np.ix_(smoothed_clusters[a], smoothed_clusters[b])]))
            cluster_sim[a, b] = avg
            cluster_sim[b, a] = avg

    best_perm = tuple(range(m))
    best_perm_score = -1.0
    if cyclic and m >= 3:
        for tail_perm in itertools.permutations(range(1, m)):
            perm = (0, *tail_perm)
            score = sum(float(cluster_sim[perm[i], perm[(i + 1) % m]]) for i in range(m))
            if score > best_perm_score:
                best_perm_score = score
                best_perm = perm
    else:
        for perm in itertools.permutations(range(m)):
            score = sum(float(cluster_sim[perm[i], perm[i + 1]]) for i in range(m - 1))
            if score > best_perm_score:
                best_perm_score = score
                best_perm = perm

    ordered_clusters = [smoothed_clusters[idx] for idx in best_perm]

    # 3) Orient each cluster (forward vs reversed) via exact DP to maximize inter-block seams (incl. wrap-around)
    oriented: list[list[list[int]]] = [[c, list(reversed(c))] for c in ordered_clusters]
    if cyclic and m >= 2:
        best_total = -1.0
        chosen_orient = [0] * m
        for o0 in (0, 1):
            dp = np.full((m, 2), -1e9, dtype=np.float64)
            parent = np.zeros((m, 2), dtype=int)
            dp[0, o0] = 0.0
            for c in range(1, m):
                for cur_o in (0, 1):
                    best_prev = 0
                    best_val = -1e9
                    cur_head = oriented[c][cur_o][0]
                    for prev_o in (0, 1):
                        prev_tail = oriented[c - 1][prev_o][-1]
                        val = dp[c - 1, prev_o] + float(sim[prev_tail, cur_head])
                        if val > best_val:
                            best_val = val
                            best_prev = prev_o
                    dp[c, cur_o] = best_val
                    parent[c, cur_o] = best_prev
            first_head = oriented[0][o0][0]
            for last_o in (0, 1):
                last_tail = oriented[m - 1][last_o][-1]
                total_val = float(dp[m - 1, last_o]) + float(sim[last_tail, first_head])
                if total_val > best_total:
                    best_total = total_val
                    cand_orient = [0] * m
                    cand_orient[m - 1] = last_o
                    for c in range(m - 1, 0, -1):
                        cand_orient[c - 1] = int(parent[c, cand_orient[c]])
                    chosen_orient = cand_orient
    else:
        dp = np.zeros((m, 2), dtype=np.float64)
        parent = np.zeros((m, 2), dtype=int)
        for c in range(1, m):
            for cur_o in (0, 1):
                best_prev = 0
                best_val = -1.0
                cur_head = oriented[c][cur_o][0]
                for prev_o in (0, 1):
                    prev_tail = oriented[c - 1][prev_o][-1]
                    val = dp[c - 1, prev_o] + float(sim[prev_tail, cur_head])
                    if val > best_val:
                        best_val = val
                        best_prev = prev_o
                dp[c, cur_o] = best_val
                parent[c, cur_o] = best_prev

        chosen_orient = [0] * m
        chosen_orient[m - 1] = int(np.argmax(dp[m - 1]))
        for c in range(m - 1, 0, -1):
            chosen_orient[c - 1] = int(parent[c, chosen_orient[c]])

    track_to_block: dict[int, int] = {}
    full_order: list[int] = []
    for block_idx, (c_variants, o) in enumerate(zip(oriented, chosen_orient, strict=True), start=1):
        for track in c_variants[o]:
            full_order.append(track)
            track_to_block[track] = block_idx

    if locked_positions:
        locked_tracks = set(locked_positions.keys())
        unlocked_seq = [t for t in full_order if t not in locked_tracks]
        final_order = _weave_locked(n, unlocked_seq, locked_positions)
    else:
        final_order = full_order

    block_labels = [track_to_block[t] for t in final_order]
    return final_order, block_labels


def _normalized_energy_vector(profiles: Sequence[SongMusicProfile]) -> np.ndarray:
    """Compute playlist-normalized intensity score in [0, 1] combining energy & tempo_feel."""
    raw = np.asarray([0.70 * p.energy + 0.30 * p.tempo_feel for p in profiles], dtype=np.float64)
    if not np.all(np.isfinite(raw)):
        raw = np.nan_to_num(raw, nan=5.0, posinf=10.0, neginf=0.0)
    if len(raw) <= 1:
        return np.array([0.5] * len(raw), dtype=np.float64)
    lo, hi = float(np.min(raw)), float(np.max(raw))
    if hi - lo < 1e-6:
        return np.full(len(raw), 0.5, dtype=np.float64)
    return (raw - lo) / (hi - lo)


def _target_curve(n: int, mode: SortMode) -> np.ndarray:
    if n <= 1:
        return np.array([0.5] * n, dtype=np.float64)
    t = np.linspace(0.0, 1.0, n)
    if mode == SortMode.ACTIVE_TO_CALM:
        return 1.0 - t
    if mode == SortMode.CALM_TO_ACTIVE:
        return t
    # MOOD_ARC: warm-up (0.38) -> build-up -> peak (~0.98 at t=0.62) -> gentle cool-down (0.18)
    keyframes_x = np.array([0.0, 0.25, 0.62, 0.85, 1.0])
    keyframes_y = np.array([0.38, 0.68, 0.98, 0.55, 0.18])
    return np.interp(t, keyframes_x, keyframes_y)


def _curve_objective_fast(
    order: Sequence[int],
    sim_list: list[list[float]],
    energies_list: list[float],
    curve_list: list[float],
    *,
    smooth_weight: float = 0.58,
    curve_weight: float = 0.42,
    cyclic: bool = False,
) -> float:
    n = len(order)
    if n <= 1:
        return 1.0
    sim_sum = 0.0
    for i in range(n - 1):
        sim_sum += sim_list[order[i]][order[i + 1]]
    denom = n - 1
    if cyclic and n >= 3:
        sim_sum += sim_list[order[-1]][order[0]]
        denom = n
    err_sum = 0.0
    for pos in range(n):
        diff = energies_list[order[pos]] - curve_list[pos]
        err_sum += diff if diff >= 0.0 else -diff
    return smooth_weight * (sim_sum / denom) + curve_weight * (1.0 - err_sum / n)


def _sort_with_energy_curve(
    sim: np.ndarray,
    profiles: Sequence[SongMusicProfile],
    mode: SortMode,
    locked_positions: dict[int, int],
    *,
    cyclic: bool = False,
) -> list[int]:
    """Energy-curve guided ordering refined with smoothness-aware local search & lock support."""
    n = sim.shape[0]
    if n <= 2 and not locked_positions:
        if n == 2 and mode == SortMode.ACTIVE_TO_CALM and profiles[1].energy > profiles[0].energy:
            return [1, 0]
        if n == 2 and mode == SortMode.CALM_TO_ACTIVE and profiles[1].energy < profiles[0].energy:
            return [1, 0]
        return list(range(n))

    energies = _normalized_energy_vector(profiles)
    curve = _target_curve(n, mode)

    locked_tracks = set(locked_positions.keys())
    locked_slots = set(locked_positions.values())
    unlocked_tracks = [i for i in range(n) if i not in locked_tracks]
    unlocked_slots = [pos for pos in range(n) if pos not in locked_slots]

    # Match rank-sorted unlocked track energies to rank-sorted unlocked curve slots
    sorted_u_tracks = sorted(unlocked_tracks, key=lambda idx: float(energies[idx]))
    sorted_u_slots = sorted(unlocked_slots, key=lambda pos: float(curve[pos]))

    order = [0] * n
    for track, slot in locked_positions.items():
        order[slot] = track
    for track, slot in zip(sorted_u_tracks, sorted_u_slots, strict=True):
        order[slot] = track

    sim_list: list[list[float]] = sim.tolist()
    energies_list: list[float] = energies.tolist()
    curve_list: list[float] = curve.tolist()
    return _polish_unlocked_curve(
        order,
        locked_slots,
        sim_list,
        energies_list,
        curve_list,
        cyclic=cyclic,
    )


def _primary_singer_key(native: SongNativeFeatures) -> str:
    return native.singers[0].strip().lower() if native.singers else ""


def _sort_smart_shuffle(
    sim: np.ndarray,
    same_singer: np.ndarray,
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
    locked_positions: dict[int, int],
    *,
    seed: int | None = None,
    cyclic: bool = False,
) -> list[int]:
    """Anti-fatigue smart shuffle with proportional majority-artist spreading, locks & optional loop closure."""
    n = sim.shape[0]
    if n <= 2 and not locked_positions:
        return list(reversed(range(n)))

    rng = random.Random(seed)
    off_diag = sim[~np.eye(n, dtype=bool)]
    median_sim = float(np.median(off_diag)) if len(off_diag) else 0.5

    slot_to_locked = {slot: orig for orig, slot in locked_positions.items()}
    locked_tracks = set(locked_positions.keys())
    remaining = set(range(n)) - locked_tracks

    singer_keys = [_primary_singer_key(item) for item in natives]
    rem_singer_counts = Counter(singer_keys[i] for i in remaining if singer_keys[i])
    sim_list: list[list[float]] = sim.tolist()
    same_singer_list: list[list[bool]] = same_singer.tolist()
    genres_lower = [p.primary_genre.lower() for p in profiles]

    order: list[int] = []
    for slot in range(n):
        if slot in slot_to_locked:
            order.append(slot_to_locked[slot])
            continue

        candidates = sorted(remaining)
        if not order:
            rem_slots = len(remaining)
            weights = []
            for c in candidates:
                sk = singer_keys[c]
                share = (rem_singer_counts[sk] / rem_slots) if (sk and rem_slots > 0) else 0.0
                score = 0.25 if c != 0 else 0.0
                if share >= 0.42:
                    score += 0.65 * share
                weights.append(math.exp(max(-30.0, min(30.0, score / 0.22))))
            chosen = rng.choices(candidates, weights=weights, k=1)[0]
        else:
            cur = order[-1]
            cur_sim_row = sim_list[cur]
            cur_ss_row = same_singer_list[cur]
            prev2_ss_row = same_singer_list[order[-2]] if len(order) >= 2 else None
            rem_slots = len(remaining)
            last_genre = genres_lower[cur]
            streak_same_genre = len(order) >= 2 and genres_lower[order[-2]] == last_genre
            next_locked = slot_to_locked.get(slot + 1)
            # On final slot in cyclic mode, treat track #1 as the next neighbor for smooth repeat wrap
            wrap_target = order[0] if (cyclic and n >= 3 and slot == n - 1) else None
            lookahead = next_locked if next_locked is not None else wrap_target
            lookahead_sim_row = sim_list[lookahead] if lookahead is not None else None
            lookahead_ss_row = same_singer_list[lookahead] if lookahead is not None else None

            has_other_singer = any(not cur_ss_row[c] for c in candidates)
            low_sim_thresh = median_sim * 0.75
            multi_cand = len(candidates) > 1

            weights = []
            for c in candidates:
                s_val = cur_sim_row[c]
                score = s_val
                if lookahead_sim_row is not None:
                    score = 0.60 * score + 0.40 * lookahead_sim_row[c]

                if s_val < low_sim_thresh:
                    score -= 0.45

                is_same_as_prev = cur_ss_row[c]
                is_same_as_prev2 = prev2_ss_row is not None and prev2_ss_row[c]
                if is_same_as_prev and has_other_singer:
                    score -= 0.90
                elif not is_same_as_prev:
                    sk = singer_keys[c]
                    if sk and rem_slots > 0:
                        share = rem_singer_counts[sk] / rem_slots
                        if share >= 0.40:
                            score += 0.85 * share
                        elif is_same_as_prev2:
                            score -= 0.22

                if lookahead_ss_row is not None and lookahead_ss_row[c] and multi_cand:
                    score -= 0.55

                if streak_same_genre and genres_lower[c] == last_genre:
                    score -= 0.22
                if abs(c - cur) == 1:
                    score -= 0.18

                weights.append(math.exp(max(-30.0, min(30.0, score / 0.14))))

            chosen = rng.choices(candidates, weights=weights, k=1)[0]

        order.append(chosen)
        remaining.remove(chosen)
        sk_chosen = singer_keys[chosen]
        if sk_chosen:
            rem_singer_counts[sk_chosen] -= 1

    return order


def _pair_incremental_tracks(
    track_pairs: Sequence[tuple[int, int]],
    *,
    anchor_song_ids: Sequence[int] | None = None,
    anchor_song_pairs: Sequence[tuple[int, int]] | None = None,
    new_top_count: int = 0,
) -> tuple[list[int], list[int], list[int], bool, bool]:
    """Pair tracks by `(song_id, song_type)` + occurrence order.

    Returns `(current_old_indices, history_old_indices, new_indices, has_old_order_conflict, baseline_ambiguous)`.
    """
    n = len(track_pairs)
    if new_top_count > 0 and anchor_song_pairs is None and anchor_song_ids is None:
        k = min(int(new_top_count), n)
        old_indices = list(range(k, n))
        return old_indices, list(old_indices), list(range(k)), False, False

    if anchor_song_pairs is not None:
        buckets: dict[tuple[int, int], deque[int]] = defaultdict(deque)
        for idx, pair in enumerate(track_pairs):
            buckets[pair].append(idx)
        history_old: list[int] = []
        existing_set: set[int] = set()
        for pair in anchor_song_pairs:
            if buckets[pair]:
                idx = buckets[pair].popleft()
                history_old.append(idx)
                existing_set.add(idx)
        current_old = [i for i in range(n) if i in existing_set]
        new_indices = [i for i in range(n) if i not in existing_set]
        return current_old, history_old, new_indices, (current_old != history_old), False

    if anchor_song_ids is not None:
        types_by_id: dict[int, set[int]] = defaultdict(set)
        for sid, stype in track_pairs:
            types_by_id[sid].add(stype)
        ambiguous_ids = {sid for sid, stypes in types_by_id.items() if len(stypes) > 1}
        if ambiguous_ids & set(anchor_song_ids):
            if new_top_count > 0:
                current, history, added, _, _ = _pair_incremental_tracks(
                    track_pairs, new_top_count=new_top_count
                )
                return current, history, added, False, True
            all_idx = list(range(n))
            return all_idx, list(all_idx), [], False, True

        id_buckets: dict[int, deque[int]] = defaultdict(deque)
        for idx, (sid, _stype) in enumerate(track_pairs):
            id_buckets[sid].append(idx)
        history_old = []
        existing_set = set()
        for sid in anchor_song_ids:
            if id_buckets[sid]:
                idx = id_buckets[sid].popleft()
                history_old.append(idx)
                existing_set.add(idx)
        current_old = [i for i in range(n) if i in existing_set]
        new_indices = [i for i in range(n) if i not in existing_set]
        return current_old, history_old, new_indices, (current_old != history_old), False

    all_idx = list(range(n))
    return all_idx, list(all_idx), [], False, False


def _find_lock_order_conflicts(
    ordered: Sequence[int],
    chosen_old: Sequence[int],
    locked_positions: Mapping[int, int],
) -> list[int]:
    """Return locked track `orig_index` values whose pinned slot inverts relative order of existing tracks."""
    if not locked_positions or len(chosen_old) <= 1:
        return []
    old_rank = {orig_idx: pos for pos, orig_idx in enumerate(chosen_old)}
    out_pos = {orig_idx: pos for pos, orig_idx in enumerate(ordered)}
    conflicts: list[int] = []
    for locked_orig in sorted(locked_positions.keys()):
        if locked_orig not in old_rank:
            continue
        r_i = old_rank[locked_orig]
        p_i = out_pos[locked_orig]
        for other_orig, r_j in old_rank.items():
            if other_orig == locked_orig:
                continue
            p_j = out_pos[other_orig]
            if (r_i < r_j) != (p_i < p_j):
                conflicts.append(locked_orig)
                break
    return conflicts


def _insert_between_pins(sim, old, new, locks, cyclic):
    """Reserve every old track's place between pinned old tracks before scoring gaps."""
    n = len(old) + len(new)
    occupied = set(locks.values())
    free = [i for i in range(n) if i not in occupied]
    pins = [(rank, locks[item]) for rank, item in enumerate(old) if item in locks]
    # The number of free slots in each interval fixes its quota of new songs.
    segments = []
    start_rank = start_pos = 0
    for rank, pos in [*pins, (len(old), n)]:
        room = sum(start_pos <= slot < pos for slot in free)
        if pos < start_pos or room < rank - start_rank:
            return None
        segments.append([list(old[start_rank:rank]), room - (rank - start_rank)])
        start_rank, start_pos = rank + 1, pos + 1

    matrix = sim.tolist()
    for item in new:
        if item in locks:
            continue
        best = None
        for index, (block, quota) in enumerate(segments):
            if quota == 0:
                continue
            for gap in range(len(block) + 1):
                left = block[gap - 1] if gap else (old[pins[index - 1][0]] if index else None)
                right = block[gap] if gap < len(block) else (
                    old[pins[index][0]] if index < len(pins) else None
                )
                if cyclic and left is None:
                    left = segments[-1][0][-1] if segments[-1][0] else old[pins[-1][0]]
                if cyclic and right is None:
                    right = segments[0][0][0] if segments[0][0] else old[pins[0][0]]
                gain = (matrix[left][item] if left is not None else 0.0)
                gain += matrix[item][right] if right is not None else 0.0
                if left is not None and right is not None:
                    gain -= matrix[left][right]
                if best is None or gain > best[0]:
                    best = gain, index, gap
        assert best is not None
        _, index, gap = best
        segments[index][0].insert(gap, item)
        segments[index][1] -= 1
    return _weave_locked(n, [i for block, _ in segments for i in block], locks)


def _sort_incremental_insert(
    sim: np.ndarray,
    natives: Sequence[SongNativeFeatures],
    locked_positions: dict[int, int],
    *,
    anchor_song_ids: Sequence[int] | None = None,
    anchor_song_pairs: Sequence[tuple[int, int]] | None = None,
    track_pairs: Sequence[tuple[int, int]] | None = None,
    new_top_count: int = 0,
    incremental_order_source: Literal["current", "history"] = "history",
    cyclic: bool = False,
) -> tuple[list[int], list[int], bool, bool, list[int]]:
    """Keep existing tracks' relative order per selected source; slot new tracks into optimal gaps."""
    n = len(natives)
    if n <= 1:
        return list(range(n)), [], False, False, []

    pairs = (
        list(track_pairs)
        if track_pairs is not None
        else [(item.song_id, int(getattr(item, "song_type", 0))) for item in natives]
    )
    current_old, history_old, new_indices, has_conflict, baseline_ambiguous = _pair_incremental_tracks(
        pairs,
        anchor_song_ids=anchor_song_ids,
        anchor_song_pairs=anchor_song_pairs,
        new_top_count=new_top_count,
    )
    chosen_old = current_old if incremental_order_source == "current" else history_old

    if not chosen_old:
        return (
            _sort_smooth_flow(sim, locked_positions, cyclic=cyclic),
            list(range(n)),
            has_conflict,
            baseline_ambiguous,
            [],
        )

    locked_tracks = set(locked_positions.keys())
    result = [i for i in chosen_old if i not in locked_tracks]
    unlocked_new = [i for i in new_indices if i not in locked_tracks]

    if locked_tracks.intersection(chosen_old):
        feasible = _insert_between_pins(sim, chosen_old, new_indices, locked_positions, cyclic)
        if feasible is not None:
            return feasible, new_indices, has_conflict, baseline_ambiguous, []

    sim_list: list[list[float]] = sim.tolist()
    for new_idx in unlocked_new:
        if not result:
            result.append(new_idx)
            continue
        best_pos = 0
        best_gain = -1e9
        m = len(result)
        new_row = sim_list[new_idx]
        if cyclic and m >= 2:
            for pos in range(m):
                left, right = result[pos - 1], result[pos]
                gain = new_row[left] + new_row[right] - sim_list[left][right]
                if gain > best_gain:
                    best_gain = gain
                    best_pos = pos
        else:
            for pos in range(m + 1):
                if pos == 0:
                    gain = new_row[result[0]]
                elif pos == m:
                    gain = new_row[result[-1]]
                else:
                    left, right = result[pos - 1], result[pos]
                    gain = new_row[left] + new_row[right] - sim_list[left][right]
                if gain > best_gain:
                    best_gain = gain
                    best_pos = pos
        result.insert(best_pos, new_idx)

    if locked_positions:
        result = _weave_locked(n, result, locked_positions)

    lock_conflicts = _find_lock_order_conflicts(result, chosen_old, locked_positions)
    return result, new_indices, has_conflict, baseline_ambiguous, lock_conflicts


def sort_playlist(
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
    *,
    mode: SortMode = SortMode.SMOOTH_FLOW,
    anchor_song_ids: Sequence[int] | None = None,
    anchor_song_pairs: Sequence[tuple[int, int]] | None = None,
    track_pairs: Sequence[tuple[int, int]] | None = None,
    incremental_order_source: Literal["current", "history"] = "history",
    new_top_count: int = 0,
    shuffle_seed: int | None = None,
    locked_positions: Mapping[int, int] | None = None,
    precomputed_sim: np.ndarray | None = None,
    loop_closure: bool | None = None,
) -> SortResult:
    """Compute a deterministic, 100%-exact permutation of the playlist for the chosen mode."""
    n = len(natives)
    if n != len(profiles):
        raise ValueError("`natives` and `profiles` must have identical length.")
    if incremental_order_source not in ("current", "history"):
        raise ValueError("`incremental_order_source` must be 'current' or 'history'.")

    effective_loop = default_loop_closure_for_mode(mode) if loop_closure is None else bool(loop_closure)
    locks = _validate_locked_positions(n, locked_positions)
    sim = precomputed_sim if precomputed_sim is not None else compute_fusion_similarity_matrix(natives, profiles)
    if precomputed_sim is not None and sim.size and not np.all(np.isfinite(sim)):
        sim = np.nan_to_num(sim, nan=0.5, posinf=1.0, neginf=0.0)
        sim = np.clip(0.5 * (sim + sim.T), 0.0, 1.0)
        np.fill_diagonal(sim, 1.0)
    before_order = list(range(n))
    score_before, min_before = evaluate_order_smoothness(before_order, sim, cyclic=effective_loop)
    seams_before = _seam_list(before_order, sim)
    loop_before = _loop_seam(before_order, sim)

    block_labels: list[int] | None = None
    inserted_indices: list[int] = []
    has_old_order_conflict = False
    baseline_ambiguous = False
    lock_conflict_indices: list[int] = []

    if n <= 1:
        ordered = list(range(n))
    elif mode == SortMode.SMOOTH_FLOW:
        ordered = _sort_smooth_flow(sim, locks, cyclic=effective_loop)
    elif mode == SortMode.STYLE_BLOCKS:
        ordered, block_labels = _sort_style_blocks(sim, locks, cyclic=effective_loop)
    elif mode in {SortMode.MOOD_ARC, SortMode.ACTIVE_TO_CALM, SortMode.CALM_TO_ACTIVE}:
        ordered = _sort_with_energy_curve(sim, profiles, mode, locks, cyclic=effective_loop)
    elif mode == SortMode.SMART_SHUFFLE:
        same_singer = compute_same_singer_matrix(natives)
        ordered = _sort_smart_shuffle(
            sim,
            same_singer,
            natives,
            profiles,
            locks,
            seed=shuffle_seed,
            cyclic=effective_loop,
        )
    elif mode == SortMode.INCREMENTAL_INSERT:
        (
            ordered,
            inserted_indices,
            has_old_order_conflict,
            baseline_ambiguous,
            lock_conflict_indices,
        ) = _sort_incremental_insert(
            sim,
            natives,
            locks,
            anchor_song_ids=anchor_song_ids,
            anchor_song_pairs=anchor_song_pairs,
            track_pairs=track_pairs,
            new_top_count=new_top_count,
            incremental_order_source=incremental_order_source,
            cyclic=effective_loop,
        )
    else:
        raise ValueError(f"Unsupported sort mode: {mode}")

    # Hard mathematical invariants: bijection of 0..n-1 AND every locked track at exact target slot
    if len(ordered) != n or sorted(ordered) != list(range(n)):
        raise RuntimeError(f"Internal invariant violated: mode={mode} did not produce a permutation.")
    for orig_idx, target_slot in locks.items():
        if ordered[target_slot] != orig_idx:
            raise RuntimeError(
                f"Lock invariant violated: track {orig_idx} expected at slot {target_slot}, got {ordered[target_slot]}."
            )

    score_after, min_after = evaluate_order_smoothness(ordered, sim, cyclic=effective_loop)
    seams_after = _seam_list(ordered, sim)
    loop_after = _loop_seam(ordered, sim)
    return SortResult(
        mode=mode,
        ordered_indices=ordered,
        score_before=score_before,
        score_after=score_after,
        min_seam_before=min_before,
        min_seam_after=min_after,
        seams_before=seams_before,
        seams_after=seams_after,
        loop_closure=effective_loop,
        loop_seam_before=loop_before,
        loop_seam_after=loop_after,
        block_labels=block_labels,
        inserted_indices=inserted_indices,
        locked_positions=locks,
        incremental_order_source=incremental_order_source,
        has_old_order_conflict=has_old_order_conflict,
        baseline_ambiguous=baseline_ambiguous,
        lock_conflict_indices=lock_conflict_indices,
    )
