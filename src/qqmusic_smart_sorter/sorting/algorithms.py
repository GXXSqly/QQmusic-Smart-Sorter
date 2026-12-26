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
    """O(n^2)-per-pass 2-Opt + exact O(1)-delta Or-Opt for cyclic Hamiltonian loop (#N -> #1)."""
    n = len(order)
    if n <= 3:
        return list(order)

    best = list(order)
    m = n - 1
    improved = True
    iters = 0

    while improved and iters < max_iters:
        improved = False
        iters += 1

        # 1) Cyclic 2-Opt segment reversal (exact O(1) delta)
        for i in range(n - 1):
            for j in range(i + 1, n):
                seg_len = j - i + 1
                if seg_len >= n - 1:
                    continue
                prev_node = best[(i - 1) % n]
                next_node = best[(j + 1) % n]
                before = sim_list[prev_node][best[i]] + sim_list[best[j]][next_node]
                after = sim_list[prev_node][best[j]] + sim_list[best[i]][next_node]
                if after > before + 1e-9:
                    best[i : j + 1] = reversed(best[i : j + 1])
                    improved = True

        # 2) Cyclic Or-Opt single-node relocation (exact O(1) removal + insertion delta)
        for i in range(n):
            node = best[i]
            node_row = sim_list[node]
            prev_n = best[(i - 1) % n]
            next_n = best[(i + 1) % n]
            rem_delta = sim_list[prev_n][next_n] - sim_list[prev_n][node] - node_row[next_n]

            reduced = best[:i] + best[i + 1 :]
            orig_gap = i % m
            best_pos = orig_gap
            best_delta = 1e-9

            for pos in range(m):
                if pos == orig_gap:
                    continue
                left = reduced[pos - 1]
                right = reduced[pos]
                delta = rem_delta + sim_list[left][node] + node_row[right] - sim_list[left][right]
                if delta > best_delta:
                    best_delta = delta
                    best_pos = pos

            if best_pos != orig_gap:
                reduced.insert(best_pos, node)
                best = reduced
                improved = True
                break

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
    """O(n^2)-per-pass 2-Opt + exact O(1)-delta Or-Opt relocation for open Hamiltonian path."""
    n = len(order)
    if n <= 2:
        return list(order)

    best = list(order)
    m = n - 1
    improved = True
    iters = 0

    while improved and iters < max_iters:
        improved = False
        iters += 1

        # 1) 2-Opt segment reversal (exact O(1) delta)
        for i in range(n - 1):
            for j in range(i + 1, n):
                if i == 0 and j == n - 1:
                    continue
                before = 0.0
                after = 0.0
                if i > 0:
                    prev_node = best[i - 1]
                    before += sim_list[prev_node][best[i]]
                    after += sim_list[prev_node][best[j]]
                if j < n - 1:
                    next_node = best[j + 1]
                    before += sim_list[best[j]][next_node]
                    after += sim_list[best[i]][next_node]
                if after > before + 1e-9:
                    best[i : j + 1] = reversed(best[i : j + 1])
                    improved = True

        # 2) Or-Opt single-node relocation (exact O(1) removal + insertion delta)
        for i in range(n):
            node = best[i]
            node_row = sim_list[node]
            if i == 0:
                rem_delta = -node_row[best[1]]
            elif i == m:
                rem_delta = -sim_list[best[m - 1]][node]
            else:
                prev_n = best[i - 1]
                next_n = best[i + 1]
                rem_delta = sim_list[prev_n][next_n] - sim_list[prev_n][node] - node_row[next_n]

            reduced = best[:i] + best[i + 1 :]
            best_pos = i
            best_delta = 1e-9

            # Try inserting at pos = 0..m (skipping pos == i)
            if i != 0:
                d0 = rem_delta + node_row[reduced[0]]
                if d0 > best_delta:
                    best_delta = d0
                    best_pos = 0

            for pos in range(1, m):
                if pos == i:
                    continue
                left = reduced[pos - 1]
                right = reduced[pos]
                delta = rem_delta + sim_list[left][node] + node_row[right] - sim_list[left][right]
                if delta > best_delta:
                    best_delta = delta
                    best_pos = pos

            if i != m:
                dm = rem_delta + sim_list[reduced[m - 1]][node]
                if dm > best_delta:
                    best_delta = dm
                    best_pos = m

            if best_pos != i:
                reduced.insert(best_pos, node)
                best = reduced
                improved = True
                break

    return best


def _polish_unlocked_slots(
    order: list[int],
    locked_slots: set[int],
    objective_fn,
    *,
    max_iters: int = 120,
) -> list[int]:
    """Local search strictly over unlocked slots while keeping every locked anchor immovable."""
    best = list(order)
    unlocked_slots = [pos for pos in range(len(best)) if pos not in locked_slots]
    if len(unlocked_slots) <= 1:
        return best

    best_obj = float(objective_fn(best))
    improved = True
    iters = 0
    while improved and iters < max_iters:
        improved = False
        iters += 1

        # 1) Pairwise swap across unlocked slots
        for idx_a in range(len(unlocked_slots) - 1):
            pa = unlocked_slots[idx_a]
            for idx_b in range(idx_a + 1, len(unlocked_slots)):
                pb = unlocked_slots[idx_b]
                best[pa], best[pb] = best[pb], best[pa]
                cand_obj = float(objective_fn(best))
                if cand_obj > best_obj + 1e-8:
                    best_obj = cand_obj
                    improved = True
                else:
                    best[pa], best[pb] = best[pb], best[pa]

        # 2) Segment reversal within contiguous unlocked spans
        span_start = 0
        while span_start < len(best):
            if span_start in locked_slots:
                span_start += 1
                continue
            span_end = span_start
            while span_end + 1 < len(best) and (span_end + 1) not in locked_slots:
                span_end += 1
            if span_end - span_start >= 2:
                for i in range(span_start, span_end):
                    for j in range(i + 2, span_end + 1):
                        best[i : j + 1] = reversed(best[i : j + 1])
                        cand_obj = float(objective_fn(best))
                        if cand_obj > best_obj + 1e-8:
                            best_obj = cand_obj
                            improved = True
                        else:
                            best[i : j + 1] = reversed(best[i : j + 1])
            span_start = span_end + 1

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
        # Exhaustive multi-start for normal playlists (<=50); evenly sampled starts for large Favorites
        if n <= 50:
            starts = list(range(n))
            opt_iters = 200
        else:
            start_count = 24
            starts = sorted({int(k * n / start_count) for k in range(start_count)})
            opt_iters = 60 if n > 100 else 100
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
    return _polish_unlocked_slots(initial, locked_slots, lambda seq: score_fn(seq, sim_list))


def _balanced_cluster_labels(sim: np.ndarray) -> list[list[int]]:
    """Build compact, musically balanced clusters using complete linkage (avoids 14-1-1 chaining)."""
    # Lazy import keeps app cold startup ~0.9s faster until Style Blocks is requested
    from sklearn.cluster import AgglomerativeClustering

    n = sim.shape[0]
    k = max(2, min(6, int(round(math.sqrt(n / 1.5))), n - 1))
    dist = np.clip(1.0 - sim, 0.0, 1.0)
    np.fill_diagonal(dist, 0.0)

    clustering = AgglomerativeClustering(
        n_clusters=k,
        metric="precomputed",
        linkage="complete",
    )
    raw_labels = clustering.fit_predict(dist)

    clusters: list[list[int]] = []
    for cid in range(k):
        members = [i for i, lbl in enumerate(raw_labels) if lbl == cid]
        if members:
            clusters.append(members)

    # If one giant cluster still holds > 65% of a playlist (n >= 10), split it once cleanly
    if n >= 10 and len(clusters) < 6:
        largest_idx = max(range(len(clusters)), key=lambda idx: len(clusters[idx]))
        largest = clusters[largest_idx]
        if len(largest) > max(6, int(0.65 * n)):
            sub_dist = dist[np.ix_(largest, largest)]
            sub_labels = AgglomerativeClustering(
                n_clusters=2,
                metric="precomputed",
                linkage="complete",
            ).fit_predict(sub_dist)
            part_a = [largest[i] for i, lbl in enumerate(sub_labels) if lbl == 0]
            part_b = [largest[i] for i, lbl in enumerate(sub_labels) if lbl == 1]
            if part_a and part_b:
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
    return _polish_unlocked_slots(
        order,
        locked_slots,
        lambda seq: _curve_objective_fast(
            seq,
            sim_list,
            energies_list,
            curve_list,
            cyclic=cyclic,
        ),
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
                weights.append(math.exp(score / 0.22))
            chosen = rng.choices(candidates, weights=weights, k=1)[0]
        else:
            cur = order[-1]
            rem_slots = len(remaining)
            last_genre = profiles[cur].primary_genre.lower()
            streak_same_genre = (
                len(order) >= 2 and profiles[order[-2]].primary_genre.lower() == last_genre
            )
            next_locked = slot_to_locked.get(slot + 1)
            # On final slot in cyclic mode, treat track #1 as the next neighbor for smooth repeat wrap
            wrap_target = order[0] if (cyclic and n >= 3 and slot == n - 1) else None
            lookahead = next_locked if next_locked is not None else wrap_target

            has_other_singer = any(not bool(same_singer[cur, c]) for c in candidates)

            weights = []
            for c in candidates:
                s_val = float(sim[cur, c])
                score = s_val
                if lookahead is not None:
                    score = 0.60 * score + 0.40 * float(sim[c, lookahead])

                if s_val < median_sim * 0.75:
                    score -= 0.45

                is_same_as_prev = bool(same_singer[cur, c])
                is_same_as_prev2 = len(order) >= 2 and bool(same_singer[order[-2], c])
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

                if lookahead is not None and bool(same_singer[c, lookahead]) and len(candidates) > 1:
                    score -= 0.55

                if streak_same_genre and profiles[c].primary_genre.lower() == last_genre:
                    score -= 0.22
                if abs(c - cur) == 1:
                    score -= 0.18

                weights.append(math.exp(score / 0.14))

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

    for new_idx in unlocked_new:
        if not result:
            result.append(new_idx)
            continue
        best_pos = 0
        best_gain = -1e9
        m = len(result)
        if cyclic and m >= 2:
            for pos in range(m):
                left, right = result[pos - 1], result[pos]
                gain = float(sim[left, new_idx]) + float(sim[new_idx, right]) - float(sim[left, right])
                if gain > best_gain:
                    best_gain = gain
                    best_pos = pos
        else:
            for pos in range(m + 1):
                if pos == 0:
                    gain = float(sim[new_idx, result[0]])
                elif pos == m:
                    gain = float(sim[result[-1], new_idx])
                else:
                    left, right = result[pos - 1], result[pos]
                    gain = float(sim[left, new_idx]) + float(sim[new_idx, right]) - float(sim[left, right])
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
