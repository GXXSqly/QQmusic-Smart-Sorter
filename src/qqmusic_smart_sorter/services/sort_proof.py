"""Non-circular empirical sort comparison ("排序实证对比") shared by Web UI and CLI.

Replaces the legacy preachy "playlist health" audit (see ADR-020) with
independent, human-verifiable before-vs-after evidence:
1. Top-K most jarring original hard-cuts and where each track moved (its new neighbors).
2. Independent external objective metrics (energy hard jumps & step, official octave-aware
   BPM span, official language switches, QQ Music official similar-song / public-playlist
   co-occurrence hits, release-era span, and cyclic `#N -> #1` wrap-around seam).
3. Zero-presence neutral reminder for hidden cross-album same-title duplicates (distinct
   `song_id`s that QQ Music's built-in exact-ID deduplication does not block).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import numpy as np

from ..domain import detect_song_version
from ..providers.base import SongMusicProfile, SongNativeFeatures
from ..sorting import evaluate_order_smoothness
from .models import TrackMeta

_TITLE_BRACKET_RE = re.compile(r"[\(（\[【][^\)）\]】]*[\)）\]】]")
_TITLE_PUNCT_RE = re.compile(r"[\s\-_·•—–.,，。!?！？'\"‘’“”]+")

ENERGY_HARD_JUMP_THRESHOLD = 3.5
BPM_MIN = 40
BPM_MAX = 240


def normalize_title_for_dup(title: str) -> str:
    """Normalize a song title by stripping bracketed suffixes and punctuation for duplicate detection."""
    stripped = _TITLE_BRACKET_RE.sub("", title or "")
    return _TITLE_PUNCT_RE.sub("", stripped).strip().lower()


def octave_aware_bpm_gap(bpm_a: int, bpm_b: int) -> int | None:
    """Return octave/half-time-aware BPM distance when both tracks have valid official BPMs."""
    if not (BPM_MIN <= bpm_a <= BPM_MAX and BPM_MIN <= bpm_b <= BPM_MAX):
        return None
    return min(
        abs(bpm_a - bpm_b),
        abs(bpm_a - 2 * bpm_b),
        abs(2 * bpm_a - bpm_b),
    )


def _norm_lang(lang: str) -> str:
    return (lang or "").strip()


def _is_language_switch(lang_a: str, lang_b: str) -> bool:
    la = _norm_lang(lang_a)
    lb = _norm_lang(lang_b)
    return bool(la and lb and la != lb)


def _official_graph_relation(
    nat_a: SongNativeFeatures,
    nat_b: SongNativeFeatures,
) -> dict[str, Any]:
    sim_a = set(nat_a.similar_song_ids)
    sim_b = set(nat_b.similar_song_ids)
    rel_a = set(nat_a.related_playlist_titles)
    rel_b = set(nat_b.related_playlist_titles)

    direct = (nat_b.song_id in sim_a) or (nat_a.song_id in sim_b)
    shared_similar = len(sim_a & sim_b) if (sim_a and sim_b) else 0
    shared_playlists = len(rel_a & rel_b) if (rel_a and rel_b) else 0
    connected = direct or shared_similar > 0 or shared_playlists > 0
    return {
        "direct": direct,
        "shared_similar_count": shared_similar,
        "shared_playlist_count": shared_playlists,
        "connected": connected,
    }


def _track_brief(
    orig_idx: int,
    *,
    pos: int,
    track: TrackMeta,
    native: SongNativeFeatures,
    profile: SongMusicProfile,
) -> dict[str, Any]:
    singers = list(track.singers) or list(native.singers) or ["未知歌手"]
    ver_code, ver_label = detect_song_version(
        track.title,
        subtitle=track.subtitle or native.subtitle,
        album=track.album or native.album,
        singers=singers,
        is_original=track.ov if track.ov is not None else native.is_original,
        ai_detected_version=profile.detected_version,
    )
    return {
        "orig_index": orig_idx,
        "orig_pos": orig_idx + 1,
        "pos": pos,
        "song_id": track.song_id,
        "title": track.title,
        "singers": singers,
        "album": track.album or native.album,
        "cover_url": track.cover_url or native.cover_url,
        "version_type": ver_code,
        "version_label": ver_label,
        "primary_genre": profile.primary_genre,
        "sub_genre": profile.sub_genre,
        "energy": round(float(profile.energy), 1),
        "valence": round(float(profile.valence), 1),
        "bpm": int(native.bpm) if BPM_MIN <= native.bpm <= BPM_MAX else 0,
        "language": _norm_lang(native.language),
        "release_year": native.release_year,
    }


def _describe_transition(
    a_idx: int,
    b_idx: int,
    *,
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
    sim: np.ndarray,
) -> dict[str, Any]:
    na, nb = natives[a_idx], natives[b_idx]
    pa, pb = profiles[a_idx], profiles[b_idx]

    energy_delta = round(float(pb.energy - pa.energy), 2)
    energy_diff = round(abs(energy_delta), 2)
    valence_diff = round(abs(float(pb.valence - pa.valence)), 2)
    bpm_diff = octave_aware_bpm_gap(na.bpm, nb.bpm)
    bpm_half_double = bool(bpm_diff is not None and abs(na.bpm - nb.bpm) > bpm_diff)
    lang_a = _norm_lang(na.language)
    lang_b = _norm_lang(nb.language)
    lang_switch = _is_language_switch(lang_a, lang_b)

    ya, yb = na.release_year, nb.release_year
    era_diff = abs(ya - yb) if (ya is not None and yb is not None) else None

    genre_a = (pa.primary_genre or "").strip()
    genre_b = (pb.primary_genre or "").strip()
    genre_diff = bool(genre_a and genre_b and genre_a != genre_b)

    graph = _official_graph_relation(na, nb)
    seam_score = round(float(sim[a_idx, b_idx]), 4)

    # Objective shock index emphasizing human-audible contrasts (energy, BPM, language, genre, era)
    # rather than relying circularly on the fused similarity score alone.
    shock_score = (
        (energy_diff / 10.0) * 1.60
        + (valence_diff / 10.0) * 0.70
        + ((min(bpm_diff, 60) / 60.0) * 0.80 if bpm_diff is not None else 0.0)
        + (0.45 if lang_switch else 0.0)
        + (0.35 if genre_diff else 0.0)
        + (0.25 if (era_diff is not None and era_diff >= 15) else 0.0)
        + (0.25 if not graph["connected"] else 0.0)
        + (1.0 - seam_score) * 0.55
    )

    contrast_tags: list[str] = []
    if energy_diff >= 2.0:
        verb = "骤升" if energy_delta > 0 else "骤降"
        contrast_tags.append(f"能量{verb} {energy_diff:.1f}（{pa.energy:.1f} → {pb.energy:.1f}）")
    if lang_switch:
        contrast_tags.append(f"语种硬切（{lang_a} → {lang_b}）")
    if bpm_diff is not None and bpm_diff >= 15:
        contrast_tags.append(f"BPM 跨度 {bpm_diff}（{na.bpm} → {nb.bpm}）")
    if genre_diff:
        contrast_tags.append(f"跨曲风（{genre_a} → {genre_b}）")
    if valence_diff >= 2.5:
        contrast_tags.append(f"情绪落差 {valence_diff:.1f}（{pa.valence:.1f} → {pb.valence:.1f}）")
    if era_diff is not None and era_diff >= 15:
        contrast_tags.append(f"年代跨度 {era_diff} 年（{ya} → {yb}）")
    if not contrast_tags:
        if not graph["connected"]:
            contrast_tags.append("官方相似图谱与热门歌单无交集")
        else:
            contrast_tags.append(f"能量差 {energy_diff:.1f} · 情绪差 {valence_diff:.1f}")

    smooth_tags: list[str] = []
    if energy_diff <= 1.2:
        smooth_tags.append(f"动静接近（差 {energy_diff:.1f}）")
    elif energy_diff >= ENERGY_HARD_JUMP_THRESHOLD:
        smooth_tags.append(f"动静跨度大（差 {energy_diff:.1f}）")
    else:
        smooth_tags.append(f"能量差 {energy_diff:.1f}")

    if lang_a and lang_b and not lang_switch:
        smooth_tags.append(f"同{lang_a}")
    elif lang_switch:
        smooth_tags.append(f"{lang_a}→{lang_b}")

    if bpm_diff is not None:
        if bpm_diff <= 10:
            suffix = "·倍频" if bpm_half_double else ""
            smooth_tags.append(f"BPM 差 {bpm_diff}{suffix}")
        else:
            smooth_tags.append(f"BPM 差 {bpm_diff}")

    if graph["direct"]:
        smooth_tags.append("QQ音乐官方相似推荐")
    elif graph["shared_playlist_count"] > 0:
        smooth_tags.append(f"同现于 {graph['shared_playlist_count']} 个热门歌单")
    elif graph["shared_similar_count"] > 0:
        smooth_tags.append(f"有 {graph['shared_similar_count']} 首共同相似曲")

    if genre_a and genre_b and not genre_diff:
        smooth_tags.append(f"同属{genre_a}")

    return {
        "energy_diff": energy_diff,
        "energy_delta": energy_delta,
        "valence_diff": valence_diff,
        "bpm_diff": bpm_diff,
        "bpm_half_double": bpm_half_double,
        "language_switch": lang_switch,
        "lang_a": lang_a,
        "lang_b": lang_b,
        "era_diff": era_diff,
        "genre_diff": genre_diff,
        "official_graph": graph,
        "seam_score": seam_score,
        "shock_score": round(shock_score, 4),
        "contrast_tags": contrast_tags,
        "smooth_tags": smooth_tags[:4],
    }


def _compute_order_objective_stats(
    order: Sequence[int],
    *,
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
) -> dict[str, Any]:
    n = len(order)
    total_pairs = max(0, n - 1)
    if total_pairs == 0:
        return {
            "total_pairs": 0,
            "energy_hard_jumps": 0,
            "avg_energy_step": 0.0,
            "max_energy_step": 0.0,
            "bpm_avg_gap": None,
            "bpm_pairs": 0,
            "language_switches": 0,
            "graph_hits": 0,
            "graph_direct_hits": 0,
            "graph_shared_similar_hits": 0,
            "graph_shared_playlist_hits": 0,
            "era_avg_gap": None,
            "era_pairs": 0,
            "same_singer_pairs": 0,
        }

    energy_steps: list[float] = []
    energy_hard_jumps = 0
    bpm_gaps: list[int] = []
    lang_switches = 0
    graph_hits = 0
    graph_direct = 0
    graph_shared_sim = 0
    graph_shared_pl = 0
    era_gaps: list[int] = []
    same_singer_pairs = 0

    for pos in range(total_pairs):
        a = order[pos]
        b = order[pos + 1]
        na, nb = natives[a], natives[b]
        pa, pb = profiles[a], profiles[b]

        de = abs(float(pa.energy) - float(pb.energy))
        energy_steps.append(de)
        if de >= ENERGY_HARD_JUMP_THRESHOLD:
            energy_hard_jumps += 1

        gap = octave_aware_bpm_gap(na.bpm, nb.bpm)
        if gap is not None:
            bpm_gaps.append(gap)

        if _is_language_switch(na.language, nb.language):
            lang_switches += 1

        rel = _official_graph_relation(na, nb)
        if rel["connected"]:
            graph_hits += 1
        if rel["direct"]:
            graph_direct += 1
        if rel["shared_similar_count"] > 0:
            graph_shared_sim += 1
        if rel["shared_playlist_count"] > 0:
            graph_shared_pl += 1

        ya, yb = na.release_year, nb.release_year
        if ya is not None and yb is not None:
            era_gaps.append(abs(ya - yb))

        sa = {s.strip().lower() for s in na.singers if s.strip()}
        sb = {s.strip().lower() for s in nb.singers if s.strip()}
        if sa and sb and (sa & sb):
            same_singer_pairs += 1

    return {
        "total_pairs": total_pairs,
        "energy_hard_jumps": energy_hard_jumps,
        "avg_energy_step": round(sum(energy_steps) / total_pairs, 2),
        "max_energy_step": round(max(energy_steps), 2),
        "bpm_avg_gap": round(sum(bpm_gaps) / len(bpm_gaps), 1) if bpm_gaps else None,
        "bpm_pairs": len(bpm_gaps),
        "language_switches": lang_switches,
        "graph_hits": graph_hits,
        "graph_direct_hits": graph_direct,
        "graph_shared_similar_hits": graph_shared_sim,
        "graph_shared_playlist_hits": graph_shared_pl,
        "era_avg_gap": round(sum(era_gaps) / len(era_gaps), 1) if era_gaps else None,
        "era_pairs": len(era_gaps),
        "same_singer_pairs": same_singer_pairs,
    }


def _detect_cross_album_title_duplicates(
    ordered_indices: Sequence[int],
    *,
    tracks: Sequence[TrackMeta],
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
) -> list[dict[str, Any]]:
    """Detect distinct `song_id`s sharing a normalized title (cross-album/compilation/version overlap)."""
    by_norm: dict[str, list[dict[str, Any]]] = {}
    for new_pos0, orig_idx in enumerate(ordered_indices):
        track = tracks[orig_idx]
        native = natives[orig_idx]
        prof = profiles[orig_idx]
        norm = normalize_title_for_dup(track.title)
        if len(norm) < 2:
            continue
        brief = _track_brief(
            orig_idx,
            pos=new_pos0 + 1,
            track=track,
            native=native,
            profile=prof,
        )
        by_norm.setdefault(norm, []).append(brief)

    groups: list[dict[str, Any]] = []
    for norm, entries in by_norm.items():
        distinct_ids = {e["song_id"] for e in entries}
        if len(distinct_ids) < 2:
            continue

        # Check whether at least two distinct song_ids share a singer (strongest cross-album match)
        singer_sets_by_id: dict[int, set[str]] = {}
        for e in entries:
            s_set = {s.strip().lower() for s in e["singers"] if s.strip() and s != "未知歌手"}
            singer_sets_by_id.setdefault(e["song_id"], set()).update(s_set)
        id_list = list(singer_sets_by_id.keys())
        same_artist = any(
            bool(singer_sets_by_id[id_list[i]] & singer_sets_by_id[id_list[j]])
            for i in range(len(id_list))
            for j in range(i + 1, len(id_list))
        )
        hint = (
            "同歌手跨专辑 / 精选集 / 版本收录（QQ 音乐防重仅拦同 ID，不会拦截）"
            if same_artist
            else "不同歌手同名曲目（如原版与翻唱 / Live，如为刻意保留忽略即可）"
        )
        groups.append(
            {
                "normalized_title": norm,
                "display_title": entries[0]["title"],
                "same_artist": same_artist,
                "hint": hint,
                "entries": entries,
            }
        )

    groups.sort(key=lambda g: (not g["same_artist"], g["entries"][0]["pos"]))
    return groups


def _build_neighbor_context(
    target_orig_idx: int,
    *,
    ordered_indices: Sequence[int],
    pos_after_map: dict[int, int],
    loop_closure: bool,
    tracks: Sequence[TrackMeta],
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
    sim: np.ndarray,
) -> dict[str, Any]:
    n = len(ordered_indices)
    pos0 = pos_after_map[target_orig_idx]

    prev_info: dict[str, Any] | None = None
    next_info: dict[str, Any] | None = None

    if pos0 > 0:
        prev_idx = ordered_indices[pos0 - 1]
        prev_pos = pos0
        prev_wrap = False
    elif loop_closure and n >= 3:
        prev_idx = ordered_indices[-1]
        prev_pos = n
        prev_wrap = True
    else:
        prev_idx = None
        prev_pos = 0
        prev_wrap = False

    if pos0 < n - 1:
        next_idx = ordered_indices[pos0 + 1]
        next_pos = pos0 + 2
        next_wrap = False
    elif loop_closure and n >= 3:
        next_idx = ordered_indices[0]
        next_pos = 1
        next_wrap = True
    else:
        next_idx = None
        next_pos = 0
        next_wrap = False

    if prev_idx is not None:
        trans = _describe_transition(
            prev_idx,
            target_orig_idx,
            natives=natives,
            profiles=profiles,
            sim=sim,
        )
        prev_info = {
            "track": _track_brief(
                prev_idx,
                pos=prev_pos,
                track=tracks[prev_idx],
                native=natives[prev_idx],
                profile=profiles[prev_idx],
            ),
            "is_loop_wrap": prev_wrap,
            "energy_diff": trans["energy_diff"],
            "bpm_diff": trans["bpm_diff"],
            "language_switch": trans["language_switch"],
            "official_graph_connected": trans["official_graph"]["connected"],
            "seam_score": trans["seam_score"],
            "smooth_tags": trans["smooth_tags"],
        }

    if next_idx is not None:
        trans = _describe_transition(
            target_orig_idx,
            next_idx,
            natives=natives,
            profiles=profiles,
            sim=sim,
        )
        next_info = {
            "track": _track_brief(
                next_idx,
                pos=next_pos,
                track=tracks[next_idx],
                native=natives[next_idx],
                profile=profiles[next_idx],
            ),
            "is_loop_wrap": next_wrap,
            "energy_diff": trans["energy_diff"],
            "bpm_diff": trans["bpm_diff"],
            "language_switch": trans["language_switch"],
            "official_graph_connected": trans["official_graph"]["connected"],
            "seam_score": trans["seam_score"],
            "smooth_tags": trans["smooth_tags"],
        }

    return {
        "new_pos": pos0 + 1,
        "prev_neighbor": prev_info,
        "next_neighbor": next_info,
    }


def _has_any_playlist_graph_signal(natives: Sequence[SongNativeFeatures]) -> bool:
    n = len(natives)
    if n <= 1:
        return False
    for i in range(n):
        for j in range(i + 1, n):
            if _official_graph_relation(natives[i], natives[j])["connected"]:
                return True
    return False


def build_sort_proof_report(
    *,
    dirid: int,
    title: str,
    mode_value: str,
    mode_label: str,
    tracks: Sequence[TrackMeta],
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
    sim: np.ndarray,
    ordered_indices: Sequence[int],
    loop_closure: bool = False,
    is_custom_order: bool = False,
    top_k_cases: int = 3,
    provider_key: str = "",
) -> dict[str, Any]:
    """Build an independent, non-circular before-vs-after empirical proof report for a sort order."""
    n = len(tracks)
    order_list = [int(i) for i in ordered_indices]
    if len(order_list) != n or sorted(order_list) != list(range(n)):
        raise ValueError("`ordered_indices` 必须是当前歌单曲目的合法全排列。")

    orig_order = list(range(n))
    order_changed = order_list != orig_order
    pos_after_map = {orig_idx: new_pos0 for new_pos0, orig_idx in enumerate(order_list)}

    # 1) Independent external objective metrics
    before_stats = _compute_order_objective_stats(orig_order, natives=natives, profiles=profiles)
    after_stats = _compute_order_objective_stats(order_list, natives=natives, profiles=profiles)

    distinct_languages = sorted({_norm_lang(nat.language) for nat in natives if _norm_lang(nat.language)})
    has_graph_data = _has_any_playlist_graph_signal(natives)
    total_pairs = before_stats["total_pairs"]

    score_before, min_before = evaluate_order_smoothness(orig_order, sim, cyclic=loop_closure)
    score_after, min_after = evaluate_order_smoothness(order_list, sim, cyclic=loop_closure)

    loop_seam_report: dict[str, Any] | None = None
    if n >= 3:
        loop_before_trans = _describe_transition(
            orig_order[-1], orig_order[0], natives=natives, profiles=profiles, sim=sim
        )
        loop_after_trans = _describe_transition(
            order_list[-1], order_list[0], natives=natives, profiles=profiles, sim=sim
        )
        loop_seam_report = {
            "enabled": bool(loop_closure),
            "before": {
                "tail": _track_brief(
                    orig_order[-1],
                    pos=n,
                    track=tracks[orig_order[-1]],
                    native=natives[orig_order[-1]],
                    profile=profiles[orig_order[-1]],
                ),
                "head": _track_brief(
                    orig_order[0],
                    pos=1,
                    track=tracks[orig_order[0]],
                    native=natives[orig_order[0]],
                    profile=profiles[orig_order[0]],
                ),
                "energy_diff": loop_before_trans["energy_diff"],
                "bpm_diff": loop_before_trans["bpm_diff"],
                "language_switch": loop_before_trans["language_switch"],
                "official_graph_connected": loop_before_trans["official_graph"]["connected"],
                "seam_score": loop_before_trans["seam_score"],
                "tags": loop_before_trans["smooth_tags"],
            },
            "after": {
                "tail": _track_brief(
                    order_list[-1],
                    pos=n,
                    track=tracks[order_list[-1]],
                    native=natives[order_list[-1]],
                    profile=profiles[order_list[-1]],
                ),
                "head": _track_brief(
                    order_list[0],
                    pos=1,
                    track=tracks[order_list[0]],
                    native=natives[order_list[0]],
                    profile=profiles[order_list[0]],
                ),
                "energy_diff": loop_after_trans["energy_diff"],
                "bpm_diff": loop_after_trans["bpm_diff"],
                "language_switch": loop_after_trans["language_switch"],
                "official_graph_connected": loop_after_trans["official_graph"]["connected"],
                "seam_score": loop_after_trans["seam_score"],
                "tags": loop_after_trans["smooth_tags"],
            },
        }

    metrics = {
        "total_pairs": total_pairs,
        "energy_hard_jumps": {
            "threshold": ENERGY_HARD_JUMP_THRESHOLD,
            "before": before_stats["energy_hard_jumps"],
            "after": after_stats["energy_hard_jumps"],
            "avg_step_before": before_stats["avg_energy_step"],
            "avg_step_after": after_stats["avg_energy_step"],
            "max_step_before": before_stats["max_energy_step"],
            "max_step_after": after_stats["max_energy_step"],
        },
        "official_bpm_span": {
            "available": (
                before_stats["bpm_avg_gap"] is not None and after_stats["bpm_avg_gap"] is not None
            ),
            "before_avg": before_stats["bpm_avg_gap"],
            "after_avg": after_stats["bpm_avg_gap"],
            "before_pairs": before_stats["bpm_pairs"],
            "after_pairs": after_stats["bpm_pairs"],
            "bpm_covered_tracks": sum(1 for nat in natives if BPM_MIN <= nat.bpm <= BPM_MAX),
        },
        "language_switches": {
            "before": before_stats["language_switches"],
            "after": after_stats["language_switches"],
            "distinct_languages": distinct_languages,
            "single_language": len(distinct_languages) <= 1,
        },
        "official_graph_hits": {
            "has_graph_data": has_graph_data,
            "before": before_stats["graph_hits"],
            "after": after_stats["graph_hits"],
            "total_pairs": total_pairs,
            "before_rate": round(before_stats["graph_hits"] / total_pairs * 100.0, 1)
            if total_pairs
            else 0.0,
            "after_rate": round(after_stats["graph_hits"] / total_pairs * 100.0, 1)
            if total_pairs
            else 0.0,
            "direct_before": before_stats["graph_direct_hits"],
            "direct_after": after_stats["graph_direct_hits"],
            "shared_similar_before": before_stats["graph_shared_similar_hits"],
            "shared_similar_after": after_stats["graph_shared_similar_hits"],
            "shared_playlist_before": before_stats["graph_shared_playlist_hits"],
            "shared_playlist_after": after_stats["graph_shared_playlist_hits"],
        },
        "release_era_span": {
            "available": (
                before_stats["era_avg_gap"] is not None and after_stats["era_avg_gap"] is not None
            ),
            "before_avg": before_stats["era_avg_gap"],
            "after_avg": after_stats["era_avg_gap"],
            "before_pairs": before_stats["era_pairs"],
            "after_pairs": after_stats["era_pairs"],
        },
        "same_singer_pairs": {
            "before": before_stats["same_singer_pairs"],
            "after": after_stats["same_singer_pairs"],
        },
        "loop_seam": loop_seam_report,
    }

    # 2) Top-K most jarring original hard-cuts vs after-sort new neighbors
    jarring_cases: list[dict[str, Any]] = []
    if n >= 2:
        candidates: list[tuple[int, dict[str, Any]]] = []
        for idx in range(n - 1):
            trans = _describe_transition(idx, idx + 1, natives=natives, profiles=profiles, sim=sim)
            candidates.append((idx, trans))

        candidates.sort(
            key=lambda item: (
                -item[1]["shock_score"],
                -item[1]["energy_diff"],
                item[1]["seam_score"],
                item[0],
            )
        )

        # Prefer non-overlapping original transitions so one outlier track doesn't monopolize Top 3
        chosen: list[tuple[int, dict[str, Any]]] = []
        used_nodes: set[int] = set()
        for idx, trans in candidates:
            if len(chosen) >= top_k_cases:
                break
            if idx not in used_nodes and (idx + 1) not in used_nodes:
                chosen.append((idx, trans))
                used_nodes.add(idx)
                used_nodes.add(idx + 1)
        if len(chosen) < min(top_k_cases, len(candidates)):
            chosen_idxs = {c[0] for c in chosen}
            for idx, trans in candidates:
                if len(chosen) >= min(top_k_cases, len(candidates)):
                    break
                if idx not in chosen_idxs:
                    chosen.append((idx, trans))
                    chosen_idxs.add(idx)

        for rank, (orig_i, trans) in enumerate(chosen, start=1):
            a_idx = orig_i
            b_idx = orig_i + 1
            pos_a = pos_after_map[a_idx]
            pos_b = pos_after_map[b_idx]
            linear_gap = abs(pos_a - pos_b)
            cyclic_adj = bool(loop_closure and n >= 3 and (pos_a - pos_b) % n in {1, n - 1})
            still_adjacent = (linear_gap == 1) or cyclic_adj

            ctx_a = _build_neighbor_context(
                a_idx,
                ordered_indices=order_list,
                pos_after_map=pos_after_map,
                loop_closure=loop_closure,
                tracks=tracks,
                natives=natives,
                profiles=profiles,
                sim=sim,
            )
            ctx_b = _build_neighbor_context(
                b_idx,
                ordered_indices=order_list,
                pos_after_map=pos_after_map,
                loop_closure=loop_closure,
                tracks=tracks,
                natives=natives,
                profiles=profiles,
                sim=sim,
            )

            if not order_changed:
                resolution_status = "unchanged_order"
                resolution_summary = "当前已处于该模式曲序（未重排），此对为当前歌单最明显的过渡落差。"
            elif not still_adjacent:
                resolution_status = "separated"
                resolution_summary = (
                    f"已拆开：两首现相隔 {linear_gap} 位"
                    f"（#{pos_a + 1} 与 #{pos_b + 1}），各自改接更协调的新邻接。"
                )
            else:
                resolution_status = "still_adjacent"
                resolution_summary = (
                    f"仍相邻（现位次 #{pos_a + 1} / #{pos_b + 1}）：受歌单曲风分布或锁位约束，暂保留相邻。"
                )

            jarring_cases.append(
                {
                    "rank": rank,
                    "orig_pos_a": a_idx + 1,
                    "orig_pos_b": b_idx + 1,
                    "track_a": _track_brief(
                        a_idx,
                        pos=a_idx + 1,
                        track=tracks[a_idx],
                        native=natives[a_idx],
                        profile=profiles[a_idx],
                    ),
                    "track_b": _track_brief(
                        b_idx,
                        pos=b_idx + 1,
                        track=tracks[b_idx],
                        native=natives[b_idx],
                        profile=profiles[b_idx],
                    ),
                    "before_transition": trans,
                    "after_pos_a": pos_a + 1,
                    "after_pos_b": pos_b + 1,
                    "new_gap": linear_gap,
                    "still_adjacent": still_adjacent,
                    "resolution_status": resolution_status,
                    "resolution_summary": resolution_summary,
                    "track_a_after": ctx_a,
                    "track_b_after": ctx_b,
                }
            )

    # 3) Zero-presence neutral reminder for cross-album same-title duplicates
    cross_album_duplicates = _detect_cross_album_title_duplicates(
        order_list,
        tracks=tracks,
        natives=natives,
        profiles=profiles,
    )

    # 4) Honest, non-circular verdict & headline summary (improved / unchanged / regressed / mixed / insufficient_data)
    separated_count = sum(1 for c in jarring_cases if c["resolution_status"] == "separated")
    is_native_estimate = bool(provider_key and provider_key.startswith("native_only"))
    bpm_covered_tracks = metrics["official_bpm_span"]["bpm_covered_tracks"]
    era_covered_tracks = sum(1 for nat in natives if nat.release_year is not None)
    lang_covered_tracks = sum(1 for nat in natives if _norm_lang(nat.language))

    coverage = {
        "total_tracks": n,
        "total_pairs": total_pairs,
        "loop_closure": bool(loop_closure),
        "bpm_tracks": bpm_covered_tracks,
        "bpm_pairs_before": before_stats["bpm_pairs"],
        "bpm_pairs_after": after_stats["bpm_pairs"],
        "era_tracks": era_covered_tracks,
        "era_pairs_before": before_stats["era_pairs"],
        "era_pairs_after": after_stats["era_pairs"],
        "language_tracks": lang_covered_tracks,
        "has_graph_data": has_graph_data,
    }

    improvements: list[str] = []
    regressions: list[str] = []

    if n < 2 or total_pairs == 0:
        verdict = "insufficient_data"
        verdict_label = "数据不足"
        headline = "曲目数量不足 2 首，暂无相邻切歌可对比"
        summary_note = "至少需要 2 首曲目才能计算相邻切歌落差与外部客观指标。"
    elif not order_changed:
        verdict = "unchanged"
        verdict_label = "持平（未重排）"
        headline = "当前曲序与排前一致（未产生位置变动）"
        summary_note = (
            "无需重复写入云端；下方展示当前顺序的客观指标基准与最明显的过渡接缝，"
            "你可切换其他听歌模式、调整锁位或手动拖拽后再次打开对比。"
        )
    else:
        ehj_before = before_stats["energy_hard_jumps"]
        ehj_after = after_stats["energy_hard_jumps"]
        step_before = before_stats["avg_energy_step"]
        step_after = after_stats["avg_energy_step"]
        if (
            jarring_cases
            and separated_count > 0
            and ehj_after <= ehj_before
            and step_after <= step_before + 0.15
        ):
            improvements.append(f"拆开 {separated_count}/{len(jarring_cases)} 处排前最跳戏硬切")

        if ehj_after < ehj_before:
            improvements.append(f"能量骤变 {ehj_before} → {ehj_after} 次")
        elif ehj_after > ehj_before:
            regressions.append(f"能量骤变增加（{ehj_before} → {ehj_after} 次）")
        elif step_after < step_before - 0.05:
            improvements.append(f"平均相邻能量落差 {step_before:.2f} → {step_after:.2f}")
        elif step_after > step_before + 0.15:
            regressions.append(f"平均相邻能量落差增大（{step_before:.2f} → {step_after:.2f}）")

        if not metrics["language_switches"]["single_language"]:
            ls_before = before_stats["language_switches"]
            ls_after = after_stats["language_switches"]
            if ls_after < ls_before:
                improvements.append(f"语种硬切 {ls_before} → {ls_after} 次")
            elif ls_after > ls_before:
                regressions.append(f"语种硬切增加（{ls_before} → {ls_after} 次）")

        if has_graph_data:
            gr_before = before_stats["graph_hits"]
            gr_after = after_stats["graph_hits"]
            if gr_after > gr_before:
                improvements.append(f"QQ 音乐官方认证顺耳切歌 {gr_before} → {gr_after} 对")
            elif gr_after < gr_before:
                regressions.append(f"官方认证顺耳切歌减少（{gr_before} → {gr_after} 对）")

        if (
            metrics["official_bpm_span"]["available"]
            and after_stats["bpm_avg_gap"] is not None
            and before_stats["bpm_avg_gap"] is not None
        ):
            bpm_b = before_stats["bpm_avg_gap"]
            bpm_a = after_stats["bpm_avg_gap"]
            if bpm_a < bpm_b - 0.3:
                improvements.append(f"官方真实 BPM 跨度 {bpm_b:.1f} → {bpm_a:.1f}")
            elif bpm_a > bpm_b + 0.5:
                regressions.append(f"官方真实 BPM 跨度增大（{bpm_b:.1f} → {bpm_a:.1f}）")

        if loop_seam_report and loop_closure:
            lb_seam = loop_seam_report["before"]["seam_score"]
            la_seam = loop_seam_report["after"]["seam_score"]
            lb_e = loop_seam_report["before"]["energy_diff"]
            la_e = loop_seam_report["after"]["energy_diff"]
            if la_seam - lb_seam >= 0.015 or (la_e - lb_e < -0.5 and la_seam >= lb_seam - 0.005):
                improvements.append(f"循环尾→首顺滑 {lb_seam:.2f} → {la_seam:.2f}")
            elif lb_seam - la_seam >= 0.015 and la_e - lb_e > 0.5:
                regressions.append(f"循环尾→首变弱（{lb_seam:.2f} → {la_seam:.2f}）")

        if regressions and not improvements:
            verdict = "regressed"
            verdict_label = "退步"
            headline = "排后外部客观指标弱于排前（切歌跨度增大）"
            summary_note = "需注意：" + " · ".join(regressions) + "。建议检查锁位、手调顺序或换其他模式对比。"
        elif improvements and regressions:
            verdict = "mixed"
            verdict_label = "各有得失"
            headline = "排后各项外部客观指标各有得失（改善与退步并存）"
            summary_note = (
                f"改善：{' · '.join(improvements)}；"
                f"退步：{' · '.join(regressions)}。"
            )
        elif improvements:
            verdict = "improved"
            verdict_label = "改善"
            headline = "外部客观指标与具体切歌案例显示整体更顺滑"
            summary_note = " · ".join(improvements) + "。"
        else:
            verdict = "unchanged"
            verdict_label = "持平"
            headline = f"已按「{mode_label}」完成重排对比（外部客观指标基本持平）"
            summary_note = (
                "该模式侧重整体结构、情绪走势或防腻打散，外部指标无明显单边增减，以下明细供直观核对。"
            )

    return {
        "dirid": dirid,
        "title": title,
        "total_tracks": n,
        "mode": mode_value,
        "mode_label": mode_label,
        "is_custom_order": is_custom_order,
        "loop_closure": bool(loop_closure),
        "order_changed": order_changed,
        "provider_key": provider_key,
        "is_native_estimate": is_native_estimate,
        "verdict": verdict,
        "verdict_label": verdict_label,
        "improvements": improvements,
        "regressions": regressions,
        "coverage": coverage,
        "headline": headline,
        "summary_note": summary_note,
        "fusion_reference": {
            "score_before": round(score_before, 4),
            "score_after": round(score_after, 4),
            "min_seam_before": round(min_before, 4),
            "min_seam_after": round(min_after, 4),
        },
        "metrics": metrics,
        "jarring_cases": jarring_cases,
        "cross_album_duplicates": cross_album_duplicates,
    }
