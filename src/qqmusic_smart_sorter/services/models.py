"""Shared DTOs, constants, playlist selection, and sort memoization for CLI & Web."""

from __future__ import annotations

import threading
from collections import Counter, OrderedDict, defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4

import numpy as np
from qqmusic_api.models.base import Song
from qqmusic_api.models.user import UserPlaylistSummary

from ..config import SortMode
from ..providers.base import SongMusicProfile, SongNativeFeatures
from ..sorting import SortResult, default_loop_closure_for_mode, sort_playlist
from ..storage.cache import PlaylistCatalogItem

FULL_COMPARE_MODES: tuple[SortMode, ...] = (
    SortMode.SMOOTH_FLOW,
    SortMode.STYLE_BLOCKS,
    SortMode.MOOD_ARC,
    SortMode.ACTIVE_TO_CALM,
    SortMode.CALM_TO_ACTIVE,
    SortMode.SMART_SHUFFLE,
)

MODE_LABELS: dict[SortMode, str] = {
    SortMode.SMOOTH_FLOW: "丝滑渐变流 (Smooth Flow)",
    SortMode.STYLE_BLOCKS: "曲风分块聚类 (Style Blocks)",
    SortMode.MOOD_ARC: "情绪起伏曲线 (Mood Arc)",
    SortMode.ACTIVE_TO_CALM: "由动入静 (Active to Calm)",
    SortMode.CALM_TO_ACTIVE: "由静入动 (Calm to Active)",
    SortMode.SMART_SHUFFLE: "智能防腻洗牌 (Smart Shuffle)",
    SortMode.INCREMENTAL_INSERT: "增量精准插空 (Incremental Insert)",
}


@dataclass(frozen=True)
class TrackMeta:
    """Lightweight, JSON-serializable playlist track identity & display metadata."""

    song_id: int
    song_type: int
    song_mid: str
    title: str
    subtitle: str = ""
    singers: tuple[str, ...] = ()
    album: str = ""
    cover_url: str = ""
    ov: int | None = None

    @classmethod
    def from_song(cls, song: Song) -> TrackMeta:
        return cls(
            song_id=song.id,
            song_type=song.type,
            song_mid=song.mid,
            title=song.name,
            subtitle=song.subtitle or "",
            singers=tuple(s.name for s in song.singer if s.name),
            album=song.album.name if song.album else "",
            cover_url=song.cover_url(150) or "",
            ov=song.ov,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "song_id": self.song_id,
            "song_type": self.song_type,
            "song_mid": self.song_mid,
            "title": self.title,
            "subtitle": self.subtitle,
            "singers": list(self.singers),
            "album": self.album,
            "cover_url": self.cover_url,
            "ov": self.ov,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrackMeta:
        return cls(
            song_id=int(data["song_id"]),
            song_type=int(data.get("song_type", 0)),
            song_mid=str(data.get("song_mid", "")),
            title=str(data.get("title", "")),
            subtitle=str(data.get("subtitle", "")),
            singers=tuple(str(s) for s in data.get("singers", []) if s),
            album=str(data.get("album", "")),
            cover_url=str(data.get("cover_url", "")),
            ov=int(data["ov"]) if data.get("ov") is not None else None,
        )


@dataclass
class LoadedPlaylistContext:
    """In-memory snapshot of one loaded playlist for instant (<10 ms) sorting & lock tweaks."""

    dirid: int
    tid: int
    title: str
    declared_total: int
    tracks: list[TrackMeta]
    natives: list[SongNativeFeatures]
    profiles: list[SongMusicProfile]
    sim: np.ndarray
    provider_key: str
    native_cache_hits: int
    ai_cache_hits: int
    anchor_song_ids: list[int] | None = None
    anchor_song_pairs: list[tuple[int, int]] | None = None
    baseline_ambiguous: bool = False
    added_since_baseline: int = 0
    removed_since_baseline: int = 0
    cached_at: str = ""
    degraded_native_count: int = 0
    operation_id: str = ""
    native_versions: dict[int, str] | None = None
    analysis_id: str = field(default_factory=lambda: uuid4().hex)
    sort_cache: OrderedDict[tuple[Any, ...], SortResult] = field(default_factory=OrderedDict)
    _sort_lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    baseline_added_set: set[int] | None = field(default=None, repr=False)
    version_cache: list[tuple[str, str]] | None = field(default=None, repr=False)

    def inputs_current(self, db) -> bool:
        return (self.native_versions is None or
                db.native_versions(t.song_id for t in self.tracks) == self.native_versions)


@dataclass(frozen=True)
class PlaylistDiffItem:
    """Diff status for one tracked playlist during cloud patrol."""

    dirid: int
    title: str
    status: str = "ok"  # "ok" | "deleted"
    tid: int = 0
    total: int = 0
    added_count: int = 0
    added_titles: list[str] = field(default_factory=list)
    removed_count: int = 0
    order_drifted: bool = False

    def to_dict(self) -> dict[str, Any]:
        if self.status == "deleted":
            return {"dirid": self.dirid, "title": self.title, "status": "deleted"}
        return {
            "dirid": self.dirid,
            "tid": self.tid,
            "title": self.title,
            "total": self.total,
            "added_count": self.added_count,
            "added_titles": list(self.added_titles),
            "removed_count": self.removed_count,
            "order_drifted": self.order_drifted,
        }


@dataclass(frozen=True)
class DiffPatrolResult:
    """Result of patrolling all tracked playlists with `(songnum, update_time)` fingerprint skip."""

    saved_catalog: list[PlaylistCatalogItem]
    diffs: list[PlaylistDiffItem]
    changed_dirids: set[int]
    invalidated_dirids: set[int]
    fetched_count: int
    skipped_count: int
    active_changed: bool
    stale: bool = False


@dataclass(frozen=True)
class ApplySortOutcome:
    """Outcome of guarded cloud write-back via SeqSonglist."""

    ok: bool
    changed: bool
    message: str
    snapshot_id: str | None = None
    snapshot_path: str | None = None
    verified_count: int = 0
    total: int = 0
    cloud_update_time: int = 0
    verified_tracks: list[TrackMeta] = field(default_factory=list)
    saved_catalog: list[PlaylistCatalogItem] = field(default_factory=list)


@dataclass(frozen=True)
class UndoSnapshotOutcome:
    """Outcome of restoring a playlist from a saved JSON snapshot."""

    ok: bool
    snapshot_id: str
    dirid: int
    playlist_title: str
    message: str
    diff_note: str = ""
    cloud_update_time: int = 0
    saved_catalog: list[PlaylistCatalogItem] = field(default_factory=list)


@dataclass(frozen=True)
class VersionBackfillOutcome:
    """Outcome of incrementally refreshing cached AI profiles missing `detected_version`."""

    ok: bool
    provider_key: str
    updated_count: int
    updated_song_ids: set[int]
    remaining_missing: int
    message: str
    changes: list[dict[str, Any]] = field(default_factory=list)
    version_breakdown: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class EmbeddingBackfillOutcome:
    """Outcome of incrementally filling missing semantic embedding vectors without re-running LLM profiling."""

    ok: bool
    provider_key: str
    embedding_model: str
    updated_count: int
    updated_song_ids: set[int]
    remaining_missing: int
    embedding_dim: int
    message: str


def compute_baseline_diff(
    song_ids: Sequence[int],
    anchor_ids: Sequence[int] | None,
) -> tuple[int, int]:
    """Return multiset `(added_count, removed_count)` relative to the last synced baseline."""
    if anchor_ids is None:
        return (0, 0)
    old_counts = Counter(anchor_ids)
    cur_counts = Counter(song_ids)
    added = sum((cur_counts - old_counts).values())
    removed = sum((old_counts - cur_counts).values())
    return (added, removed)


def compute_track_baseline_diff(
    track_pairs: Sequence[tuple[int, int]],
    anchor_ids: Sequence[int] | None,
    anchor_pairs: Sequence[tuple[int, int]] | None = None,
) -> tuple[int, int, list[int], bool, bool]:
    """Pair-aware multiset diff returning `(added_count, removed_count, added_indices, baseline_ambiguous, order_drifted)`."""
    if anchor_pairs is not None:
        buckets: dict[tuple[int, int], deque[int]] = defaultdict(deque)
        for idx, pair in enumerate(track_pairs):
            buckets[pair].append(idx)
        existing_set: set[int] = set()
        for pair in anchor_pairs:
            if buckets[pair]:
                existing_set.add(buckets[pair].popleft())
        added_indices = [i for i in range(len(track_pairs)) if i not in existing_set]
        removed_count = len(anchor_pairs) - len(existing_set)
        order_drifted = (
            not added_indices
            and removed_count == 0
            and list(track_pairs) != list(anchor_pairs)
        )
        return (len(added_indices), removed_count, added_indices, False, order_drifted)

    if anchor_ids is None:
        return (0, 0, [], False, False)

    types_by_id: dict[int, set[int]] = defaultdict(set)
    for sid, stype in track_pairs:
        types_by_id[sid].add(stype)
    ambiguous_ids = {sid for sid, stypes in types_by_id.items() if len(stypes) > 1}
    if ambiguous_ids & set(anchor_ids):
        return (0, 0, [], True, False)

    id_buckets: dict[int, deque[int]] = defaultdict(deque)
    for idx, (sid, _stype) in enumerate(track_pairs):
        id_buckets[sid].append(idx)
    existing_set = set()
    for sid in anchor_ids:
        if id_buckets[sid]:
            existing_set.add(id_buckets[sid].popleft())
    added_indices = [i for i in range(len(track_pairs)) if i not in existing_set]
    removed_count = len(anchor_ids) - len(existing_set)
    cur_ids = [sid for sid, _ in track_pairs]
    order_drifted = (
        not added_indices
        and removed_count == 0
        and cur_ids != list(anchor_ids)
    )
    return (len(added_indices), removed_count, added_indices, False, order_drifted)


def get_or_compute_sort(
    ctx: LoadedPlaylistContext,
    *,
    mode: SortMode,
    locked_positions: dict[int, int] | None = None,
    new_top_count: int = 0,
    shuffle_seed: int | None = None,
    loop_closure: bool | None = None,
    incremental_order_source: Literal["current", "history"] = "current",
) -> SortResult:
    """Memoize deterministic SortResult per playlist & parameters for instant (<1 ms) switching."""
    effective_loop = (
        default_loop_closure_for_mode(mode) if loop_closure is None else bool(loop_closure)
    )
    can_cache = not (mode == SortMode.SMART_SHUFFLE and shuffle_seed is None)
    cache_key: tuple[Any, ...] | None = None
    track_pairs = [(t.song_id, t.song_type) for t in ctx.tracks]
    if can_cache:
        locks_key = tuple(sorted((int(k), int(v)) for k, v in (locked_positions or {}).items()))
        anchor_key = (
            tuple(ctx.anchor_song_ids)
            if (mode == SortMode.INCREMENTAL_INSERT and ctx.anchor_song_ids is not None)
            else None
        )
        anchor_pairs_key = (
            tuple(ctx.anchor_song_pairs)
            if (mode == SortMode.INCREMENTAL_INSERT and ctx.anchor_song_pairs is not None)
            else None
        )
        cache_key = (
            mode.value,
            locks_key,
            anchor_key,
            anchor_pairs_key,
            incremental_order_source if mode == SortMode.INCREMENTAL_INSERT else None,
            int(new_top_count),
            shuffle_seed,
            effective_loop,
        )
        with ctx._sort_lock:
            cached = ctx.sort_cache.get(cache_key)
            if cached is not None:
                ctx.sort_cache.move_to_end(cache_key)
                return cached

    res = sort_playlist(
        ctx.natives,
        ctx.profiles,
        mode=mode,
        anchor_song_ids=ctx.anchor_song_ids,
        anchor_song_pairs=ctx.anchor_song_pairs,
        track_pairs=track_pairs,
        incremental_order_source=incremental_order_source,
        new_top_count=new_top_count,
        shuffle_seed=shuffle_seed,
        locked_positions=locked_positions,
        precomputed_sim=ctx.sim,
        loop_closure=effective_loop,
    )
    if cache_key is not None:
        with ctx._sort_lock:
            ctx.sort_cache[cache_key] = res
            ctx.sort_cache.move_to_end(cache_key)
            while len(ctx.sort_cache) > 64:
                ctx.sort_cache.popitem(last=False)
    return res


def select_playlist(
    playlists: Sequence[UserPlaylistSummary],
    selector: str,
) -> UserPlaylistSummary:
    """Select one created playlist safely, guarding against numeric title vs dirid collisions."""
    needle = selector.strip()
    if not needle:
        raise ValueError("请指定歌单名称或 dirid（可先运行 `qmss playlists` 查看）。")

    if needle.lower().startswith("dir:") or needle.startswith("#"):
        raw_id = needle[4:] if needle.lower().startswith("dir:") else needle[1:]
        if not raw_id.strip().isdigit():
            raise ValueError(f"无效的 dirid 指定格式：'{selector}'，示例：`dir:54`。")
        target_dirid = int(raw_id.strip())
        for pl in playlists:
            if pl.dirid == target_dirid:
                return pl
        raise ValueError(f"未找到 dirid={target_dirid} 的自建歌单。")

    if needle.isdigit():
        num = int(needle)
        by_id = [pl for pl in playlists if pl.dirid == num or pl.id == num]
        by_title = [pl for pl in playlists if pl.title.strip() == needle]
        combined = {pl.dirid: pl for pl in [*by_id, *by_title]}
        if len(combined) == 1:
            return next(iter(combined.values()))
        if len(combined) > 1:
            options = " | ".join(
                f"歌单「{p.title}」(请用 dir:{p.dirid})" for p in combined.values()
            )
            raise ValueError(
                f"输入 '{selector}' 同时命中了 dirid 与歌单名称，为防误操作已中止！请改用精确指定：{options}"
            )

    exact = [pl for pl in playlists if pl.title.strip().lower() == needle.lower()]
    if len(exact) == 1:
        return exact[0]

    partial = [pl for pl in playlists if needle.lower() in pl.title.strip().lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        names = "、".join(f"「{p.title}」(dir:{p.dirid})" for p in partial[:6])
        raise ValueError(f"关键词 '{selector}' 匹配到多个歌单：{names}，请改用 `dir:<dirid>` 精确指定。")

    raise ValueError(f"未找到匹配 '{selector}' 的自建歌单，请先运行 `qmss playlists` 查看列表。")
