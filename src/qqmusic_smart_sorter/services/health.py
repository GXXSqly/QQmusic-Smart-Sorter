"""Read-only playlist health audit shared by Web UI and CLI (`qmss health`)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

import numpy as np

from ..providers.base import SongMusicProfile, SongNativeFeatures
from ..qqmusic.client import build_qqmusic_song_url, detect_song_version
from .models import TrackMeta

_TITLE_BRACKET_RE = re.compile(r"[\(（\[【][^\)）\]】]*[\)）\]】]")
_TITLE_PUNCT_RE = re.compile(r"[\s\-_·•—–.,，。!?！？'\"‘’“”]+")


def normalize_title_for_dup(title: str) -> str:
    stripped = _TITLE_BRACKET_RE.sub("", title or "")
    return _TITLE_PUNCT_RE.sub("", stripped).strip().lower()


def analyze_playlist_health(
    *,
    dirid: int,
    title: str,
    tracks: Sequence[TrackMeta],
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
    sim: np.ndarray,
) -> dict[str, Any]:
    """Run read-only audit: exact duplicates, multi-version titles, non-originals, and style outliers."""
    n = len(tracks)

    # 1) Exact duplicates (same song_id appearing multiple times)
    by_song_id: dict[int, list[int]] = {}
    for idx, track in enumerate(tracks):
        by_song_id.setdefault(track.song_id, []).append(idx)

    exact_duplicates: list[dict[str, Any]] = []
    for song_id, idxs in by_song_id.items():
        if len(idxs) > 1:
            t0 = tracks[idxs[0]]
            n0 = natives[idxs[0]]
            mid0 = t0.song_mid or n0.song_mid
            exact_duplicates.append(
                {
                    "song_id": song_id,
                    "song_mid": mid0,
                    "qqmusic_url": build_qqmusic_song_url(mid0),
                    "title": t0.title,
                    "singers": list(t0.singers) or list(n0.singers) or ["未知歌手"],
                    "cover_url": t0.cover_url or n0.cover_url,
                    "positions": [i + 1 for i in idxs],
                }
            )

    # 2) Same normalized title across different song_ids & 3) Non-original version audit
    by_norm_title: dict[str, list[dict[str, Any]]] = {}
    non_original_tracks: list[dict[str, Any]] = []
    original_count = 0
    version_priority = {
        "cover": 0,
        "live_cover": 1,
        "instrumental": 2,
        "remix": 3,
        "live": 4,
        "live_collab": 5,
        "live_original": 6,
        "acoustic": 7,
    }

    for idx, (track, native, prof) in enumerate(zip(tracks, natives, profiles, strict=True)):
        singers_list = list(track.singers) or list(native.singers) or ["未知歌手"]
        ver_code, ver_label = detect_song_version(
            track.title,
            subtitle=track.subtitle or native.subtitle,
            album=track.album or native.album,
            singers=singers_list,
            is_original=track.ov if track.ov is not None else native.is_original,
            ai_detected_version=prof.detected_version,
        )
        song_mid = track.song_mid or native.song_mid
        entry = {
            "pos": idx + 1,
            "orig_index": idx,
            "song_id": track.song_id,
            "song_mid": song_mid,
            "qqmusic_url": build_qqmusic_song_url(song_mid),
            "title": track.title,
            "singers": singers_list,
            "album": track.album or native.album,
            "cover_url": track.cover_url or native.cover_url,
            "version_type": ver_code,
            "version_label": ver_label,
        }
        norm = normalize_title_for_dup(track.title)
        if len(norm) >= 2:
            by_norm_title.setdefault(norm, []).append(entry)

        if ver_code == "original":
            original_count += 1
        else:
            non_original_tracks.append(entry)

    non_original_tracks.sort(
        key=lambda item: (version_priority.get(item["version_type"], 9), item["pos"])
    )

    title_duplicates: list[dict[str, Any]] = []
    for norm, entries in by_norm_title.items():
        distinct_ids = {e["song_id"] for e in entries}
        if len(distinct_ids) >= 2:
            title_duplicates.append(
                {
                    "normalized_title": norm,
                    "display_title": entries[0]["title"],
                    "entries": entries,
                }
            )

    # 4) Style / vibe outlier tracks
    outlier_tracks: list[dict[str, Any]] = []
    if n >= 5:
        top_k = min(3, n - 1)
        compat_scores: list[float] = []
        for i in range(n):
            others = sorted(
                (float(sim[i, j]) for j in range(n) if j != i),
                reverse=True,
            )
            compat_scores.append(sum(others[:top_k]) / top_k)

        mean_compat = float(np.mean(compat_scores))
        std_compat = float(np.std(compat_scores))
        avg_energy = float(np.mean([p.energy for p in profiles]))
        genre_counts = Counter(p.primary_genre for p in profiles if p.primary_genre)
        dominant_genre = genre_counts.most_common(1)[0][0] if genre_counts else ""

        candidates: list[tuple[float, int]] = []
        for i, score in enumerate(compat_scores):
            is_low = score < 0.28 or (
                std_compat > 0.02 and score < (mean_compat - 1.45 * std_compat) and score < 0.35
            )
            if is_low:
                candidates.append((score, i))
        candidates.sort(key=lambda pair: pair[0])

        for score, i in candidates[:5]:
            t = tracks[i]
            nat = natives[i]
            p = profiles[i]
            reasons: list[str] = []
            if dominant_genre and p.primary_genre and p.primary_genre != dominant_genre:
                reasons.append(f"曲风为「{p.primary_genre}」（歌单主体偏「{dominant_genre}」）")
            if abs(p.energy - avg_energy) >= 2.2:
                direction = "偏高" if p.energy > avg_energy else "偏低"
                reasons.append(f"能量{direction}（{p.energy:.1f} vs 歌单均值 {avg_energy:.1f}）")
            if not reasons:
                reasons.append("与歌单内其他歌曲的氛围/配器重合度偏低，切歌较易跳戏")
            outlier_mid = t.song_mid or nat.song_mid
            outlier_tracks.append(
                {
                    "pos": i + 1,
                    "orig_index": i,
                    "song_id": t.song_id,
                    "song_mid": outlier_mid,
                    "qqmusic_url": build_qqmusic_song_url(outlier_mid),
                    "title": t.title,
                    "singers": list(t.singers) or list(nat.singers) or ["未知歌手"],
                    "album": t.album or nat.album,
                    "cover_url": t.cover_url or nat.cover_url,
                    "primary_genre": p.primary_genre,
                    "sub_genre": p.sub_genre,
                    "energy": p.energy,
                    "valence": p.valence,
                    "compatibility": round(score, 3),
                    "reason": "；".join(reasons),
                }
            )

    cover_like_count = sum(
        1
        for x in non_original_tracks
        if x["version_type"] in {"cover", "live_cover", "instrumental"}
    )
    attention_total = (
        len(exact_duplicates) + len(title_duplicates) + cover_like_count + len(outlier_tracks)
    )
    if attention_total == 0:
        health_grade = "非常健康"
        summary_text = (
            f"全部 {n} 首曲目均无重复、无风格离群"
            + (
                f"（含 {len(non_original_tracks)} 首原唱 Live / 改编版，听感干净统一）。"
                if non_original_tracks
                else "，全部为干净原唱版本！"
            )
        )
    elif len(exact_duplicates) == 0 and attention_total <= 3:
        health_grade = "良好"
        summary_text = f"整体状态良好，检出 {attention_total} 项可顺手核对的小提醒（只读体检，不会改动你的歌单）。"
    else:
        health_grade = "建议核对"
        summary_text = (
            f"共检出 {attention_total} 项值得关注的曲目（重复 / 翻唱版本 / 风格跳戏项），"
            "可按需在 QQ 音乐 App 中微调。"
        )

    return {
        "dirid": dirid,
        "title": title,
        "total_tracks": n,
        "original_count": original_count,
        "non_original_count": len(non_original_tracks),
        "health_grade": health_grade,
        "summary_text": summary_text,
        "exact_duplicates": exact_duplicates,
        "title_duplicates": title_duplicates,
        "non_original_tracks": non_original_tracks,
        "outlier_tracks": outlier_tracks,
    }
