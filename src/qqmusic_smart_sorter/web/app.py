"""Localhost-only FastAPI backend for QQmusic-Smart-Sorter Web UI (`qmss ui`).

Security invariants:
- Intended strictly for 127.0.0.1 loopback binding.
- NEVER returns raw account cookies, keyring tokens, or LLM API keys.
- All cloud writes enforce total-count check, exact multiset validation, automatic snapshot
  backup, and cloud read-back verification.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import numpy as np
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from qqmusic_api import Credential
from qqmusic_api.models.base import Song

from .. import __version__
from ..auth import KeyringCredentialStore, summarize_credential
from ..config import AIProviderMode, Settings, SortMode, get_settings
from ..providers import SongMusicProfile, SongNativeFeatures, create_provider
from ..qqmusic import SafeQQMusicClient, detect_song_version
from ..sorting import (
    SortResult,
    compute_fusion_similarity_matrix,
    evaluate_order_smoothness,
    sort_playlist,
)
from ..storage import (
    PlaylistCatalogItem,
    SnapshotManager,
    SnapshotSongEntry,
    SongCacheDB,
)
from ..workflow import FULL_COMPARE_MODES, MODE_LABELS

STATIC_INDEX_PATH = Path(__file__).parent / "static" / "index.html"
APP_ICON_PATH = Path(__file__).resolve().parents[3] / "assets" / "app_icon.ico"
_T = TypeVar("_T")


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
    added_since_baseline: int = 0
    removed_since_baseline: int = 0
    cached_at: str = ""
    sort_cache: dict[tuple[Any, ...], SortResult] = field(default_factory=dict)


def _get_or_compute_sort(
    ctx: LoadedPlaylistContext,
    *,
    mode: SortMode,
    locked_positions: dict[int, int] | None = None,
    new_top_count: int = 0,
    shuffle_seed: int | None = None,
) -> SortResult:
    """Memoize deterministic SortResult per playlist & parameters for instant (<1 ms) mode/playlist switching."""
    can_cache = not (mode == SortMode.SMART_SHUFFLE and shuffle_seed is None)
    cache_key: tuple[Any, ...] | None = None
    if can_cache:
        locks_key = tuple(sorted((int(k), int(v)) for k, v in (locked_positions or {}).items()))
        anchor_key = (
            tuple(ctx.anchor_song_ids)
            if (mode == SortMode.INCREMENTAL_INSERT and ctx.anchor_song_ids is not None)
            else None
        )
        cache_key = (mode.value, locks_key, anchor_key, int(new_top_count), shuffle_seed)
        cached = ctx.sort_cache.get(cache_key)
        if cached is not None:
            return cached

    res = sort_playlist(
        ctx.natives,
        ctx.profiles,
        mode=mode,
        anchor_song_ids=ctx.anchor_song_ids,
        new_top_count=new_top_count,
        shuffle_seed=shuffle_seed,
        locked_positions=locked_positions,
        precomputed_sim=ctx.sim,
    )
    if cache_key is not None:
        if len(ctx.sort_cache) > 64:
            ctx.sort_cache.clear()
        ctx.sort_cache[cache_key] = res
    return res


@dataclass
class LoadProgressState:
    """Live status for polling while an uncached playlist is being enriched."""

    stage: str = "idle"
    message: str = ""
    current: int = 0
    total: int = 0


class LoadPlaylistRequest(BaseModel):
    provider: AIProviderMode | None = None
    force_cloud: bool = False
    refresh_native: bool = False
    refresh_ai: bool = False
    include_lyric: bool = True


class PreviewSortRequest(BaseModel):
    mode: SortMode = SortMode.SMOOTH_FLOW
    locked_positions: dict[int, int] = Field(default_factory=dict)
    new_top_count: int = Field(default=0, ge=0)
    shuffle_seed: int | None = None


class CompareModesRequest(BaseModel):
    locked_positions: dict[int, int] = Field(default_factory=dict)
    shuffle_seed: int = 42


class ApplySortRequest(BaseModel):
    mode: SortMode = SortMode.SMOOTH_FLOW
    ordered_indices: list[int]
    score_before: float = 0.0
    score_after: float = 0.0


class UndoSnapshotRequest(BaseModel):
    allow_diff: bool = False


class RefreshVersionsRequest(BaseModel):
    provider: AIProviderMode | None = None


class DiffPatrolRequest(BaseModel):
    active_dirid: int | None = None


class EvaluateCustomOrderRequest(BaseModel):
    ordered_indices: list[int]
    base_mode: SortMode = SortMode.SMOOTH_FLOW
    locked_positions: dict[int, int] = Field(default_factory=dict)


_TITLE_BRACKET_RE = re.compile(r"[\(（\[【][^\)）\]】]*[\)）\]】]")
_TITLE_PUNCT_RE = re.compile(r"[\s\-_·•—–.,，。!?！？'\"‘’“”]+")


def _normalize_title_for_dup(title: str) -> str:
    stripped = _TITLE_BRACKET_RE.sub("", title or "")
    return _TITLE_PUNCT_RE.sub("", stripped).strip().lower()


class _WebRuntimeState:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.settings.ensure_local_dirs()
        self.loaded: dict[int, LoadedPlaylistContext] = {}
        self.progress: dict[int, LoadProgressState] = {}
        self.io_lock = asyncio.Lock()
        self._keyring_cred: Credential | None = None
        self._keyring_loaded_at: float = 0.0
        self._cred_checked_at: float = 0.0
        self._client: SafeQQMusicClient | None = None
        self._catalog_by_dirid: dict[int, PlaylistCatalogItem] = {}

    def _make_store(self) -> KeyringCredentialStore:
        return KeyringCredentialStore(
            service_name=self.settings.keyring_service_name,
            account_name=self.settings.keyring_account_name,
        )

    def load_keyring_credential(self, *, force_reload: bool = False) -> tuple[Credential | None, str]:
        """Read credential from OS keyring with a 60s in-memory TTL for valid logins."""
        store = self._make_store()
        backend = store.backend_description()
        now = time.monotonic()
        if (
            not force_reload
            and self._keyring_cred is not None
            and (now - self._keyring_loaded_at) < 60.0
        ):
            return self._keyring_cred, backend

        cred = store.load()
        if cred is not None and cred.is_valid():
            self._keyring_cred = cred
            self._keyring_loaded_at = now
            return cred, backend

        self._keyring_cred = None
        self._keyring_loaded_at = 0.0
        return None, backend

    async def get_client(self) -> SafeQQMusicClient:
        """Return a persistent, device-cached `SafeQQMusicClient` (must hold `self.io_lock`)."""
        cred, _ = self.load_keyring_credential()
        if cred is None:
            await self.close_client()
            raise HTTPException(
                status_code=401,
                detail="未检测到有效 QQ 音乐登录态，请先在终端运行 `qmss login` 完成扫码登录。",
            )

        if self._client is None:
            client = SafeQQMusicClient(
                cred,
                delay_min=self.settings.request_delay_min,
                delay_max=self.settings.request_delay_max,
                device_path=self.settings.device_cache_path,
            )
            await client.open()
            self._client = client

        now = time.monotonic()
        if (now - self._cred_checked_at) >= 1800.0:
            expired = await self._client.check_expired()
            if expired:
                refreshed = await self._client.refresh_credential()
                if refreshed is None:
                    await self.close_client()
                    self._keyring_cred = None
                    self._keyring_loaded_at = 0.0
                    self._cred_checked_at = 0.0
                    raise HTTPException(
                        status_code=401,
                        detail="QQ 音乐登录态已过期且自动刷新失败，请在终端重新运行 `qmss login`。",
                    )
                self._make_store().save(refreshed)
                self._keyring_cred = refreshed
                self._keyring_loaded_at = now
                await self.close_client()
                new_client = SafeQQMusicClient(
                    refreshed,
                    delay_min=self.settings.request_delay_min,
                    delay_max=self.settings.request_delay_max,
                    device_path=self.settings.device_cache_path,
                )
                await new_client.open()
                self._client = new_client
            self._cred_checked_at = now

        return self._client

    async def close_client(self) -> None:
        if self._client is not None:
            client = self._client
            self._client = None
            try:
                await client.close()
            except Exception:
                pass

    async def run_cloud_read(
        self,
        op: Callable[[SafeQQMusicClient], Awaitable[_T]],
    ) -> _T:
        """Execute an idempotent cloud read on the persistent client; reconnect once if stale."""
        async with self.io_lock:
            was_warm = self._client is not None
            try:
                client = await self.get_client()
                return await op(client)
            except HTTPException:
                raise
            except Exception:
                await self.close_client()
                if not was_warm:
                    raise
                client = await self.get_client()
                return await op(client)


def _serialize_catalog_items(
    catalog: Sequence[PlaylistCatalogItem],
    tracked_map: dict[int, Any],
    loaded_dirids: set[int],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for pl in catalog:
        saved = tracked_map.get(pl.dirid)
        items.append(
            {
                "dirid": pl.dirid,
                "tid": pl.tid,
                "title": pl.title,
                "songnum": pl.songnum,
                "tracked": saved is not None,
                "baseline_count": len(saved.song_ids) if saved else None,
                "baseline_updated_at": saved.updated_at if saved else None,
                "loaded_in_session": pl.dirid in loaded_dirids,
            }
        )
    return items


def _compute_baseline_diff(
    song_ids: Sequence[int],
    anchor_ids: Sequence[int] | None,
) -> tuple[int, int]:
    if anchor_ids is None:
        return (0, 0)
    old_set = set(anchor_ids)
    cur_set = set(song_ids)
    return (len(cur_set - old_set), len(old_set - cur_set))


def _serialize_preview(
    ctx: LoadedPlaylistContext,
    result: SortResult,
    *,
    load_source: str = "memory",
) -> dict[str, Any]:
    ordered_tracks = []
    inserted_set = set(result.inserted_indices)
    locked_set = set(result.locked_positions.keys())

    for new_pos, orig_idx in enumerate(result.ordered_indices):
        track = ctx.tracks[orig_idx]
        native = ctx.natives[orig_idx]
        prof = ctx.profiles[orig_idx]
        seam_next = result.seams_after[new_pos] if new_pos < len(result.seams_after) else None
        singers_list = list(track.singers) or list(native.singers) or ["未知歌手"]
        ver_code, ver_label = detect_song_version(
            track.title,
            subtitle=track.subtitle or native.subtitle,
            album=track.album or native.album,
            singers=singers_list,
            is_original=track.ov if track.ov is not None else native.is_original,
            ai_detected_version=prof.detected_version,
        )
        cover = track.cover_url or native.cover_url
        ordered_tracks.append(
            {
                "new_pos": new_pos + 1,
                "orig_index": orig_idx,
                "orig_pos": orig_idx + 1,
                "song_id": track.song_id,
                "song_type": track.song_type,
                "title": track.title,
                "subtitle": track.subtitle or native.subtitle,
                "singers": singers_list,
                "album": track.album or native.album,
                "cover_url": cover,
                "version_type": ver_code,
                "version_label": ver_label,
                "bpm": native.bpm,
                "language": native.language,
                "pub_time": native.pub_time,
                "primary_genre": prof.primary_genre,
                "sub_genre": prof.sub_genre,
                "instrumentation": prof.instrumentation,
                "energy": prof.energy,
                "valence": prof.valence,
                "tempo_feel": prof.tempo_feel,
                "acousticness": prof.acousticness,
                "vibe_summary": prof.vibe_summary,
                "block_label": (
                    result.block_labels[new_pos] if result.block_labels is not None else None
                ),
                "is_locked": orig_idx in locked_set,
                "is_inserted": orig_idx in inserted_set,
                "seam_to_next": seam_next,
            }
        )

    before_energies = [round(p.energy, 2) for p in ctx.profiles]
    after_energies = [round(ctx.profiles[i].energy, 2) for i in result.ordered_indices]
    before_valences = [round(p.valence, 2) for p in ctx.profiles]
    after_valences = [round(ctx.profiles[i].valence, 2) for i in result.ordered_indices]

    mosaic_covers: list[str] = []
    seen_covers: set[str] = set()
    for t in ordered_tracks:
        url = t["cover_url"]
        if url and url not in seen_covers:
            seen_covers.add(url)
            mosaic_covers.append(url)
            if len(mosaic_covers) >= 4:
                break

    return {
        "dirid": ctx.dirid,
        "tid": ctx.tid,
        "title": ctx.title,
        "count": len(ctx.tracks),
        "declared_total": ctx.declared_total,
        "mosaic_covers": mosaic_covers,
        "mode": result.mode.value,
        "mode_label": MODE_LABELS.get(result.mode, result.mode.value),
        "is_custom_order": False,
        "provider_key": ctx.provider_key,
        "load_source": load_source,
        "cached_at": ctx.cached_at,
        "native_cache_hits": ctx.native_cache_hits,
        "ai_cache_hits": ctx.ai_cache_hits,
        "score_before": round(result.score_before, 4),
        "score_after": round(result.score_after, 4),
        "min_seam_before": round(result.min_seam_before, 4),
        "min_seam_after": round(result.min_seam_after, 4),
        "seams_before": result.seams_before,
        "seams_after": result.seams_after,
        "before_energies": before_energies,
        "after_energies": after_energies,
        "before_valences": before_valences,
        "after_valences": after_valences,
        "ordered_indices": result.ordered_indices,
        "locked_positions": result.locked_positions,
        "inserted_count": len(result.inserted_indices),
        "added_since_baseline": ctx.added_since_baseline,
        "removed_since_baseline": ctx.removed_since_baseline,
        "has_baseline": ctx.anchor_song_ids is not None,
        "tracks": ordered_tracks,
    }


def create_web_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure the FastAPI app for local studio interaction."""
    cfg = settings or get_settings()
    state = _WebRuntimeState(cfg)
    db_path = cfg.data_dir / "songs_profile.db"

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            await state.close_client()

    app = FastAPI(title="QQmusic-Smart-Sorter Studio", version=__version__, lifespan=lifespan)

    @app.get("/", response_class=HTMLResponse)
    async def index_page() -> HTMLResponse:
        if not STATIC_INDEX_PATH.exists():
            raise HTTPException(status_code=500, detail="Web UI asset missing.")
        return HTMLResponse(STATIC_INDEX_PATH.read_text(encoding="utf-8"))

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        if not APP_ICON_PATH.exists():
            raise HTTPException(status_code=404, detail="Icon not found.")
        return FileResponse(APP_ICON_PATH, media_type="image/x-icon")

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        cred, backend = state.load_keyring_credential()
        auth_info: dict[str, Any] = {
            "logged_in": False,
            "keyring_backend": backend,
        }
        if cred is not None and cred.is_valid():
            summary = summarize_credential(cred)
            auth_info.update(
                {
                    "logged_in": True,
                    "musicid": summary.musicid,
                    "encrypt_uin_masked": summary.encrypt_uin_masked,
                    "login_type_label": summary.login_type_label,
                }
            )

        with SongCacheDB(db_path) as db:
            cache_stats = db.stats()

        return {
            "version": __version__,
            "auth": auth_info,
            "default_provider": cfg.ai_provider.value,
            "gemini_model": cfg.gemini_model,
            "gemini_embedding_model": cfg.gemini_embedding_model,
            "has_gemini_key": bool(cfg.gemini_api_key),
            "has_openai_endpoint": bool(cfg.openai_base_url and cfg.openai_model),
            "cache_stats": cache_stats,
            "modes": [{"id": m.value, "label": MODE_LABELS[m]} for m in SortMode],
        }

    @app.get("/api/playlists")
    async def list_playlists(force_cloud: bool = Query(default=False)) -> dict[str, Any]:
        # Fast path: serve sidebar catalog instantaneously from local SQLite (<15 ms, 0 network calls)
        if not force_cloud:
            with SongCacheDB(db_path) as db:
                cached_catalog = db.load_playlist_catalog()
                if cached_catalog:
                    tracked_map = db.list_playlist_states()
                    cache_stats = db.stats()
                    state._catalog_by_dirid = {pl.dirid: pl for pl in cached_catalog}
                    items = _serialize_catalog_items(
                        cached_catalog, tracked_map, set(state.loaded.keys())
                    )
                    return {
                        "playlists": items,
                        "cache_stats": cache_stats,
                        "from_cache": True,
                        "catalog_updated_at": cached_catalog[0].updated_at,
                    }

        playlists = await state.run_cloud_read(lambda c: c.list_created_playlists())
        valid_playlists = [pl for pl in playlists if not pl.invalid]

        with SongCacheDB(db_path) as db:
            db.save_playlist_catalog(
                [(pl.dirid, pl.id, pl.title, pl.songnum, pl.update_time) for pl in valid_playlists]
            )
            saved_catalog = db.load_playlist_catalog()
            tracked_map = db.list_playlist_states()
            cache_stats = db.stats()

        state._catalog_by_dirid = {pl.dirid: pl for pl in saved_catalog}
        items = _serialize_catalog_items(saved_catalog, tracked_map, set(state.loaded.keys()))
        return {
            "playlists": items,
            "cache_stats": cache_stats,
            "from_cache": False,
            "catalog_updated_at": saved_catalog[0].updated_at if saved_catalog else "",
        }

    @app.post("/api/diff")
    async def patrol_diff(req: DiffPatrolRequest | None = None) -> dict[str, Any]:
        active_dirid = req.active_dirid if req is not None else None
        with SongCacheDB(db_path) as db:
            tracked_map = db.list_playlist_states()
            cached_tracks_map = db.load_all_playlist_tracks_cache()

        async def _run_patrol(
            client: SafeQQMusicClient,
        ) -> tuple[
            list[Any],
            list[dict[str, Any]],
            dict[int, tuple[int, str, int, int, list[TrackMeta]]],
            int,
            int,
            bool,
        ]:
            # Single O(1) directory call returns live `(songnum, update_time)` for ALL playlists!
            playlists = await client.list_created_playlists()
            valid = [pl for pl in playlists if not pl.invalid]
            pl_by_dirid = {pl.dirid: pl for pl in valid}

            target_dirids = sorted(
                set(tracked_map.keys())
                | ({active_dirid} if active_dirid is not None and active_dirid in pl_by_dirid else set())
            )

            diffs_local: list[dict[str, Any]] = []
            fresh_tracks_by_dirid: dict[int, tuple[int, str, int, int, list[TrackMeta]]] = {}
            fetched_changed = 0
            skipped_unchanged = 0
            active_changed_local = False

            for dirid in sorted(tracked_map.keys()):
                if dirid not in pl_by_dirid:
                    diffs_local.append(
                        {"dirid": dirid, "title": tracked_map[dirid].title, "status": "deleted"}
                    )

            for dirid in target_dirids:
                pl = pl_by_dirid.get(dirid)
                if pl is None:
                    continue
                cached = cached_tracks_map.get(dirid)
                fingerprint_unchanged = (
                    cached is not None
                    and cached.cloud_update_time > 0
                    and pl.update_time > 0
                    and cached.cloud_update_time == pl.update_time
                    and len(cached.tracks) == pl.songnum
                )

                if fingerprint_unchanged:
                    skipped_unchanged += 1
                    cur_ids = [int(t["song_id"]) for t in cached.tracks]
                    cur_names = {int(t["song_id"]): str(t.get("title", "")) for t in cached.tracks}
                else:
                    detail_resp, current_songs = await client.get_playlist_all_songs(
                        songlist_id=pl.id,
                        dirid=pl.dirid,
                    )
                    fetched_changed += 1
                    track_metas = [TrackMeta.from_song(s) for s in current_songs]
                    fresh_tracks_by_dirid[dirid] = (
                        pl.id,
                        pl.title,
                        detail_resp.total,
                        pl.update_time,
                        track_metas,
                    )
                    cur_ids = [s.id for s in current_songs]
                    cur_names = {s.id: s.name for s in current_songs}

                    if dirid == active_dirid:
                        prev_ids = (
                            [t.song_id for t in state.loaded[dirid].tracks]
                            if dirid in state.loaded
                            else ([int(t["song_id"]) for t in cached.tracks] if cached else None)
                        )
                        if prev_ids is not None and prev_ids != cur_ids:
                            active_changed_local = True

                saved = tracked_map.get(dirid)
                if saved is not None:
                    old_set = set(saved.song_ids)
                    cur_set = set(cur_ids)
                    added = [cur_names.get(sid, "") for sid in cur_ids if sid not in old_set]
                    removed_cnt = len(old_set - cur_set)
                    diffs_local.append(
                        {
                            "dirid": dirid,
                            "tid": pl.id,
                            "title": pl.title,
                            "total": len(cur_ids),
                            "added_count": len(added),
                            "added_titles": added[:5],
                            "removed_count": removed_cnt,
                            "order_drifted": (
                                not added and removed_cnt == 0 and cur_ids != saved.song_ids
                            ),
                        }
                    )

            return (
                valid,
                diffs_local,
                fresh_tracks_by_dirid,
                fetched_changed,
                skipped_unchanged,
                active_changed_local,
            )

        (
            valid_playlists,
            diffs,
            fresh_tracks,
            fetched_changed,
            skipped_unchanged,
            active_changed,
        ) = await state.run_cloud_read(_run_patrol)

        with SongCacheDB(db_path) as db:
            db.save_playlist_catalog(
                [(pl.dirid, pl.id, pl.title, pl.songnum, pl.update_time) for pl in valid_playlists]
            )
            saved_catalog = db.load_playlist_catalog()
            # Persist fresh tracks + latched cloud_update_time for playlists we actually fetched
            for dirid, (tid, title, declared_total, cloud_ut, track_metas) in fresh_tracks.items():
                db.save_playlist_tracks_cache(
                    dirid=dirid,
                    tid=tid,
                    title=title,
                    declared_total=declared_total,
                    tracks=[t.to_dict() for t in track_metas],
                    cloud_update_time=cloud_ut,
                )
                existing_ctx = state.loaded.get(dirid)
                if existing_ctx is not None:
                    if [t.song_id for t in existing_ctx.tracks] != [t.song_id for t in track_metas]:
                        state.loaded.pop(dirid, None)

            # For all other cached playlists, auto-invalidate if either songnum or update_time drifted
            for pl in valid_playlists:
                if pl.dirid in fresh_tracks:
                    continue
                cached_pl = cached_tracks_map.get(pl.dirid)
                if cached_pl is None:
                    continue
                songnum_drifted = len(cached_pl.tracks) != pl.songnum
                time_drifted = (
                    cached_pl.cloud_update_time > 0
                    and pl.update_time > 0
                    and cached_pl.cloud_update_time != pl.update_time
                )
                if songnum_drifted or time_drifted:
                    db.invalidate_playlist_tracks_cache(pl.dirid)
                    state.loaded.pop(pl.dirid, None)

        state._catalog_by_dirid = {pl.dirid: pl for pl in saved_catalog}
        refreshed_playlists = _serialize_catalog_items(
            saved_catalog, tracked_map, set(state.loaded.keys())
        )
        return {
            "diffs": diffs,
            "playlists": refreshed_playlists,
            "from_cache": False,
            "active_changed": active_changed,
            "fetched_count": fetched_changed,
            "skipped_count": skipped_unchanged,
        }

    @app.get("/api/playlists/{dirid}/load_progress")
    async def get_load_progress(dirid: int) -> dict[str, Any]:
        prog = state.progress.get(dirid, LoadProgressState())
        return {
            "stage": prog.stage,
            "message": prog.message,
            "current": prog.current,
            "total": prog.total,
        }

    @app.post("/api/playlists/{dirid}/load")
    async def load_playlist(dirid: int, req: LoadPlaylistRequest) -> dict[str, Any]:
        try:
            provider = create_provider(cfg, override_mode=req.provider)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        provider_key = provider.cache_key

        # Fast Path 1: In-memory session cache (<5 ms, 0 network calls)
        if not req.force_cloud and not req.refresh_native and not req.refresh_ai:
            existing_ctx = state.loaded.get(dirid)
            if existing_ctx is not None and existing_ctx.provider_key == provider_key:
                with SongCacheDB(db_path) as db:
                    saved_state = db.get_playlist_state(dirid)
                anchor_ids = saved_state.song_ids if saved_state else None
                added_cnt, removed_cnt = _compute_baseline_diff(
                    [t.song_id for t in existing_ctx.tracks], anchor_ids
                )
                existing_ctx.anchor_song_ids = anchor_ids
                existing_ctx.added_since_baseline = added_cnt
                existing_ctx.removed_since_baseline = removed_cnt

                default_mode = (
                    SortMode.INCREMENTAL_INSERT if added_cnt > 0 else SortMode.SMOOTH_FLOW
                )
                res = _get_or_compute_sort(existing_ctx, mode=default_mode)
                return _serialize_preview(existing_ctx, res, load_source="memory")

        # Fast Path 2: Persistent SQLite track + native (+ AI) cache (<35 ms across F5 & restarts!)
        if not req.force_cloud and not req.refresh_native:
            with SongCacheDB(db_path) as db:
                cached_pl = db.load_playlist_tracks_cache(dirid)
                if cached_pl is not None and cached_pl.tracks:
                    tracks = [TrackMeta.from_dict(t) for t in cached_pl.tracks]
                    song_ids = [t.song_id for t in tracks]
                    native_map = db.get_native_map(song_ids)

                    if all(sid in native_map for sid in song_ids):
                        ordered_natives = [native_map[sid] for sid in song_ids]
                        # Backfill cover_url from cached track meta if missing
                        cover_updates: list[SongNativeFeatures] = []
                        for idx, t in enumerate(tracks):
                            if not ordered_natives[idx].cover_url and t.cover_url:
                                updated = ordered_natives[idx].model_copy(
                                    update={"cover_url": t.cover_url}
                                )
                                ordered_natives[idx] = updated
                                native_map[t.song_id] = updated
                                cover_updates.append(updated)
                        if cover_updates:
                            db.upsert_native(cover_updates)

                        profile_map = (
                            {} if req.refresh_ai else db.get_profile_map(song_ids, provider_key)
                        )
                        missing_ai = [
                            native_map[sid]
                            for sid in dict.fromkeys(song_ids)
                            if sid not in profile_map
                        ]
                        ai_hits = len(tracks) - len(missing_ai)

                        if missing_ai:
                            prog = LoadProgressState(
                                stage="analyzing_ai",
                                current=0,
                                total=len(missing_ai),
                                message=f"正在调用 {provider_key} 为 {len(missing_ai)} 首歌生成乐评画像与向量...",
                            )
                            state.progress[dirid] = prog
                            new_profiles = await provider.enrich_profiles(missing_ai)
                            db.upsert_profiles(new_profiles, provider_key)
                            for p in new_profiles:
                                profile_map[p.song_id] = p
                            prog.stage = "done"
                            prog.message = "加载完成"

                        ordered_profiles = [profile_map[sid] for sid in song_ids]
                        saved_state = db.get_playlist_state(dirid)
                        anchor_ids = saved_state.song_ids if saved_state else None
                        added_cnt, removed_cnt = _compute_baseline_diff(song_ids, anchor_ids)

                        sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)
                        ctx = LoadedPlaylistContext(
                            dirid=cached_pl.dirid,
                            tid=cached_pl.tid,
                            title=cached_pl.title,
                            declared_total=cached_pl.declared_total,
                            tracks=tracks,
                            natives=ordered_natives,
                            profiles=ordered_profiles,
                            sim=sim,
                            provider_key=provider_key,
                            native_cache_hits=len(tracks),
                            ai_cache_hits=ai_hits,
                            anchor_song_ids=anchor_ids,
                            added_since_baseline=added_cnt,
                            removed_since_baseline=removed_cnt,
                            cached_at=cached_pl.updated_at,
                        )
                        state.loaded[dirid] = ctx

                        default_mode = (
                            SortMode.INCREMENTAL_INSERT if added_cnt > 0 else SortMode.SMOOTH_FLOW
                        )
                        res = _get_or_compute_sort(ctx, mode=default_mode)
                        return _serialize_preview(ctx, res, load_source="sqlite")

        # Cloud Fetch Path: reuse persistent SafeQQMusicClient (~0.8s warm) + persist to SQLite
        prog = LoadProgressState(stage="reading_playlist", message="正在从 QQ 音乐云端读取歌单曲目...")
        state.progress[dirid] = prog

        try:
            target_pl = state._catalog_by_dirid.get(dirid)
            if target_pl is None:
                with SongCacheDB(db_path) as db:
                    for item in db.load_playlist_catalog():
                        state._catalog_by_dirid[item.dirid] = item
                    target_pl = state._catalog_by_dirid.get(dirid)

            async def _fetch_playlist_from_cloud(
                client: SafeQQMusicClient,
            ) -> tuple[PlaylistCatalogItem, int, list[Song]]:
                nonlocal target_pl
                if target_pl is None:
                    playlists = await client.list_created_playlists()
                    valid_pls = [p for p in playlists if not p.invalid]
                    with SongCacheDB(db_path) as db_inner:
                        db_inner.save_playlist_catalog(
                            [(p.dirid, p.id, p.title, p.songnum, p.update_time) for p in valid_pls]
                        )
                        saved_cat = db_inner.load_playlist_catalog()
                    state._catalog_by_dirid = {p.dirid: p for p in saved_cat}
                    target_pl = state._catalog_by_dirid.get(dirid)
                if target_pl is None:
                    raise HTTPException(status_code=404, detail=f"未找到 dirid={dirid} 的自建歌单。")

                detail_resp, songs_list = await client.get_playlist_all_songs(
                    songlist_id=target_pl.tid,
                    dirid=target_pl.dirid,
                )
                return target_pl, detail_resp.total, songs_list

            resolved_pl, declared_total, songs = await state.run_cloud_read(_fetch_playlist_from_cloud)
            if not songs:
                raise HTTPException(status_code=400, detail="该歌单为空，无需排序。")

            tracks = [TrackMeta.from_song(s) for s in songs]
            song_ids = [s.id for s in songs]

            with SongCacheDB(db_path) as db:
                db.save_playlist_tracks_cache(
                    dirid=resolved_pl.dirid,
                    tid=resolved_pl.tid,
                    title=resolved_pl.title,
                    declared_total=declared_total,
                    tracks=[t.to_dict() for t in tracks],
                    cloud_update_time=resolved_pl.cloud_update_time,
                )
                cached_meta = db.load_playlist_tracks_cache(resolved_pl.dirid)
                cached_at = cached_meta.updated_at if cached_meta else ""

                native_map = {} if req.refresh_native else db.get_native_map(song_ids)
                missing_native = [s for s in songs if s.id not in native_map]
                native_hits = len(songs) - len(missing_native)

                if missing_native:
                    prog.stage = "fetching_native"
                    prog.total = len(missing_native)
                    prog.current = 0
                    async with state.io_lock:
                        client = await state.get_client()
                        batch: list[SongNativeFeatures] = []
                        for idx, s in enumerate(missing_native, start=1):
                            prog.current = idx
                            prog.message = f"限速拉取原生信号 ({idx}/{len(missing_native)}): {s.name}"
                            feat = await client.fetch_song_native_features(
                                s,
                                include_related_playlists=True,
                                include_lyric=req.include_lyric,
                            )
                            native_map[s.id] = feat
                            batch.append(feat)
                            if len(batch) >= 5:
                                db.upsert_native(batch)
                                batch.clear()
                        if batch:
                            db.upsert_native(batch)

                ordered_natives = [native_map[s.id] for s in songs]
                # Backfill missing cover_url for songs cached prior to cover_url support (0 extra API calls)
                cover_updates: list[SongNativeFeatures] = []
                for idx, t in enumerate(tracks):
                    if not ordered_natives[idx].cover_url and t.cover_url:
                        updated = ordered_natives[idx].model_copy(
                            update={"cover_url": t.cover_url}
                        )
                        ordered_natives[idx] = updated
                        native_map[t.song_id] = updated
                        cover_updates.append(updated)
                if cover_updates:
                    db.upsert_native(cover_updates)

                profile_map = {} if req.refresh_ai else db.get_profile_map(song_ids, provider_key)
                missing_ai = [
                    native_map[sid]
                    for sid in dict.fromkeys(song_ids)
                    if sid not in profile_map
                ]
                ai_hits = len(songs) - len(missing_ai)

                if missing_ai:
                    prog.stage = "analyzing_ai"
                    prog.current = 0
                    prog.total = len(missing_ai)
                    prog.message = f"正在调用 {provider_key} 为 {len(missing_ai)} 首歌生成乐评画像与向量..."
                    new_profiles = await provider.enrich_profiles(missing_ai)
                    cacheable_profiles = [
                        p
                        for p in new_profiles
                        if not native_map[p.song_id].fetch_degraded
                    ]
                    db.upsert_profiles(cacheable_profiles, provider_key)
                    for p in new_profiles:
                        profile_map[p.song_id] = p

                ordered_profiles = [profile_map[s.id] for s in songs]
                saved_state = db.get_playlist_state(dirid)

            anchor_ids = saved_state.song_ids if saved_state else None
            added_cnt, removed_cnt = _compute_baseline_diff(song_ids, anchor_ids)

            prog.stage = "computing"
            prog.message = "正在计算融合相似度矩阵..."
            sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)

            ctx = LoadedPlaylistContext(
                dirid=resolved_pl.dirid,
                tid=resolved_pl.tid,
                title=resolved_pl.title,
                declared_total=declared_total,
                tracks=tracks,
                natives=ordered_natives,
                profiles=ordered_profiles,
                sim=sim,
                provider_key=provider_key,
                native_cache_hits=native_hits,
                ai_cache_hits=ai_hits,
                anchor_song_ids=anchor_ids,
                added_since_baseline=added_cnt,
                removed_since_baseline=removed_cnt,
                cached_at=cached_at,
            )
            state.loaded[dirid] = ctx
            prog.stage = "done"
            prog.message = "加载完成"

            default_mode = (
                SortMode.INCREMENTAL_INSERT if added_cnt > 0 else SortMode.SMOOTH_FLOW
            )
            res = _get_or_compute_sort(ctx, mode=default_mode)
            return _serialize_preview(ctx, res, load_source="cloud")
        except HTTPException:
            prog.stage = "error"
            raise
        except Exception as exc:
            prog.stage = "error"
            prog.message = str(exc)
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/playlists/{dirid}/preview")
    async def preview_sort(dirid: int, req: PreviewSortRequest) -> dict[str, Any]:
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")
        try:
            res = _get_or_compute_sort(
                ctx,
                mode=req.mode,
                new_top_count=req.new_top_count,
                shuffle_seed=req.shuffle_seed,
                locked_positions=req.locked_positions,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _serialize_preview(ctx, res, load_source="memory")

    @app.post("/api/playlists/{dirid}/evaluate_custom")
    async def evaluate_custom_order(
        dirid: int, req: EvaluateCustomOrderRequest
    ) -> dict[str, Any]:
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")

        n = len(ctx.tracks)
        if len(req.ordered_indices) != n or sorted(req.ordered_indices) != list(range(n)):
            raise HTTPException(status_code=400, detail="提交的自定义曲目顺序不是合法全排列。")

        orig_order = list(range(n))
        custom_order = list(req.ordered_indices)
        score_before, min_before = evaluate_order_smoothness(orig_order, ctx.sim)
        score_after, min_after = evaluate_order_smoothness(custom_order, ctx.sim)
        seams_before = [
            round(float(ctx.sim[orig_order[i], orig_order[i + 1]]), 4) for i in range(n - 1)
        ]
        seams_after = [
            round(float(ctx.sim[custom_order[i], custom_order[i + 1]]), 4) for i in range(n - 1)
        ]

        inserted_indices: list[int] = []
        if ctx.anchor_song_ids is not None and ctx.added_since_baseline > 0:
            old_set = set(ctx.anchor_song_ids)
            inserted_indices = [
                idx for idx, track in enumerate(ctx.tracks) if track.song_id not in old_set
            ]

        cleaned_locks = {
            int(k): int(v)
            for k, v in req.locked_positions.items()
            if 0 <= int(k) < n and 0 <= int(v) < n
        }
        res = SortResult(
            mode=req.base_mode,
            ordered_indices=custom_order,
            score_before=score_before,
            score_after=score_after,
            min_seam_before=min_before,
            min_seam_after=min_after,
            seams_before=seams_before,
            seams_after=seams_after,
            block_labels=None,
            inserted_indices=inserted_indices,
            locked_positions=cleaned_locks,
        )
        payload = _serialize_preview(ctx, res, load_source="memory")
        payload["is_custom_order"] = True
        payload["mode_label"] = f"{MODE_LABELS.get(req.base_mode, req.base_mode.value)}（已手动微调）"
        return payload

    @app.get("/api/playlists/{dirid}/health")
    async def playlist_health(dirid: int) -> dict[str, Any]:
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")

        n = len(ctx.tracks)
        # 1) Exact duplicates (same song_id appearing multiple times)
        by_song_id: dict[int, list[int]] = {}
        for idx, track in enumerate(ctx.tracks):
            by_song_id.setdefault(track.song_id, []).append(idx)

        exact_duplicates: list[dict[str, Any]] = []
        for song_id, idxs in by_song_id.items():
            if len(idxs) > 1:
                t0 = ctx.tracks[idxs[0]]
                n0 = ctx.natives[idxs[0]]
                exact_duplicates.append(
                    {
                        "song_id": song_id,
                        "title": t0.title,
                        "singers": list(t0.singers) or list(n0.singers) or ["未知歌手"],
                        "cover_url": t0.cover_url or n0.cover_url,
                        "positions": [i + 1 for i in idxs],
                    }
                )

        # 2) Same normalized title across different song_ids (e.g., studio original + Live/Cover)
        # 3) Non-original version audit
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

        for idx, (track, native, prof) in enumerate(
            zip(ctx.tracks, ctx.natives, ctx.profiles, strict=True)
        ):
            singers_list = list(track.singers) or list(native.singers) or ["未知歌手"]
            ver_code, ver_label = detect_song_version(
                track.title,
                subtitle=track.subtitle or native.subtitle,
                album=track.album or native.album,
                singers=singers_list,
                is_original=track.ov if track.ov is not None else native.is_original,
                ai_detected_version=prof.detected_version,
            )
            entry = {
                "pos": idx + 1,
                "orig_index": idx,
                "song_id": track.song_id,
                "title": track.title,
                "singers": singers_list,
                "album": track.album or native.album,
                "cover_url": track.cover_url or native.cover_url,
                "version_type": ver_code,
                "version_label": ver_label,
            }
            norm = _normalize_title_for_dup(track.title)
            if len(norm) >= 2:
                by_norm_title.setdefault(norm, []).append(entry)

            if ver_code == "original":
                original_count += 1
            else:
                non_original_tracks.append(entry)

        non_original_tracks.sort(key=lambda item: (version_priority.get(item["version_type"], 9), item["pos"]))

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

        # 4) Style / vibe outlier tracks (tracks that clash most with the rest of the playlist)
        outlier_tracks: list[dict[str, Any]] = []
        if n >= 5:
            top_k = min(3, n - 1)
            compat_scores: list[float] = []
            for i in range(n):
                others = sorted(
                    (float(ctx.sim[i, j]) for j in range(n) if j != i),
                    reverse=True,
                )
                compat_scores.append(sum(others[:top_k]) / top_k)

            mean_compat = float(np.mean(compat_scores))
            std_compat = float(np.std(compat_scores))
            avg_energy = float(np.mean([p.energy for p in ctx.profiles]))
            genre_counts = Counter(p.primary_genre for p in ctx.profiles if p.primary_genre)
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
                t = ctx.tracks[i]
                nat = ctx.natives[i]
                p = ctx.profiles[i]
                reasons: list[str] = []
                if dominant_genre and p.primary_genre and p.primary_genre != dominant_genre:
                    reasons.append(f"曲风为「{p.primary_genre}」（歌单主体偏「{dominant_genre}」）")
                if abs(p.energy - avg_energy) >= 2.2:
                    direction = "偏高" if p.energy > avg_energy else "偏低"
                    reasons.append(f"能量{direction}（{p.energy:.1f} vs 歌单均值 {avg_energy:.1f}）")
                if not reasons:
                    reasons.append("与歌单内其他歌曲的氛围/配器重合度偏低，切歌较易跳戏")
                outlier_tracks.append(
                    {
                        "pos": i + 1,
                        "orig_index": i,
                        "song_id": t.song_id,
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

        # Health summary
        cover_like_count = sum(
            1 for x in non_original_tracks if x["version_type"] in {"cover", "live_cover", "instrumental"}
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
            summary_text = f"共检出 {attention_total} 项值得关注的曲目（重复 / 翻唱版本 / 风格跳戏项），可按需在 QQ 音乐 App 中微调。"

        return {
            "dirid": ctx.dirid,
            "title": ctx.title,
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

    @app.post("/api/playlists/{dirid}/compare")
    async def compare_modes(dirid: int, req: CompareModesRequest) -> dict[str, Any]:
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先加载目标歌单。")

        comparisons = []
        for mode in FULL_COMPARE_MODES:
            res = _get_or_compute_sort(
                ctx,
                mode=mode,
                shuffle_seed=req.shuffle_seed if mode == SortMode.SMART_SHUFFLE else None,
                locked_positions=req.locked_positions,
            )
            delta_pct = (
                ((res.score_after - res.score_before) / res.score_before * 100.0)
                if res.score_before > 1e-6
                else 0.0
            )
            comparisons.append(
                {
                    "mode": mode.value,
                    "label": MODE_LABELS[mode],
                    "score_before": round(res.score_before, 4),
                    "score_after": round(res.score_after, 4),
                    "delta_pct": round(delta_pct, 1),
                    "min_seam_before": round(res.min_seam_before, 4),
                    "min_seam_after": round(res.min_seam_after, 4),
                    "after_energies": [round(ctx.profiles[i].energy, 2) for i in res.ordered_indices],
                    "head_title": ctx.tracks[res.ordered_indices[0]].title,
                    "mid_title": ctx.tracks[res.ordered_indices[len(ctx.tracks) // 2]].title,
                    "tail_title": ctx.tracks[res.ordered_indices[-1]].title,
                    "block_count": len(set(res.block_labels)) if res.block_labels else None,
                }
            )
        return {"dirid": dirid, "title": ctx.title, "comparisons": comparisons}

    async def _latch_cloud_update_time(
        client: SafeQQMusicClient,
        dirid: int,
        *,
        fallback: int = 0,
    ) -> int:
        """Query cloud playlist catalog once after write-back to latch exact post-write `update_time`."""
        try:
            playlists = await client.list_created_playlists()
            valid_pls = [p for p in playlists if not p.invalid]
            with SongCacheDB(db_path) as db_cat:
                db_cat.save_playlist_catalog(
                    [(p.dirid, p.id, p.title, p.songnum, p.update_time) for p in valid_pls]
                )
                saved_cat = db_cat.load_playlist_catalog()
            state._catalog_by_dirid = {p.dirid: p for p in saved_cat}
            matched_pl = state._catalog_by_dirid.get(dirid)
            if matched_pl is not None and matched_pl.cloud_update_time > 0:
                return matched_pl.cloud_update_time
        except Exception:
            pass
        return fallback

    @app.post("/api/playlists/{dirid}/apply")
    async def apply_sort(dirid: int, req: ApplySortRequest) -> dict[str, Any]:
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先加载并预览歌单后再执行同步。")

        n = len(ctx.tracks)
        if len(req.ordered_indices) != n or sorted(req.ordered_indices) != list(range(n)):
            raise HTTPException(status_code=400, detail="提交的曲目索引不是合法全排列，已拒绝写回。")

        reordered_tracks = [ctx.tracks[i] for i in req.ordered_indices]
        target_pairs = [(t.song_id, t.song_type) for t in reordered_tracks]

        async with state.io_lock:
            client = await state.get_client()
            # Fresh cloud read right before write-back to guarantee zero drift/truncation
            detail_resp, live_songs = await client.get_playlist_all_songs(
                songlist_id=ctx.tid,
                dirid=ctx.dirid,
            )
            if len(live_songs) != detail_resp.total:
                raise HTTPException(
                    status_code=409,
                    detail=f"歌单总数校验未通过（宣称 {detail_resp.total}，实读 {len(live_songs)}），已中止写回。",
                )
            live_pairs = [(s.id, s.type) for s in live_songs]
            if sorted(live_pairs) != sorted(target_pairs):
                raise HTTPException(
                    status_code=409,
                    detail="云端歌单曲目在预览后发生了增删变化，请点击左侧「同步云端 & 检查新歌」后再同步。",
                )

            if live_pairs == target_pairs:
                live_ids = [s.id for s in live_songs]
                live_metas = [TrackMeta.from_song(s) for s in live_songs]
                known_ut = 0
                cat_item = state._catalog_by_dirid.get(ctx.dirid)
                if cat_item is not None and cat_item.cloud_update_time > 0:
                    known_ut = cat_item.cloud_update_time
                with SongCacheDB(db_path) as db:
                    if known_ut <= 0:
                        prev_cache = db.load_playlist_tracks_cache(ctx.dirid)
                        if prev_cache is not None and prev_cache.cloud_update_time > 0:
                            known_ut = prev_cache.cloud_update_time
                if known_ut <= 0:
                    known_ut = await _latch_cloud_update_time(client, ctx.dirid, fallback=0)
                with SongCacheDB(db_path) as db:
                    db.save_playlist_state(
                        dirid=ctx.dirid,
                        tid=ctx.tid,
                        title=ctx.title,
                        song_ids=live_ids,
                    )
                    db.save_playlist_tracks_cache(
                        dirid=ctx.dirid,
                        tid=ctx.tid,
                        title=ctx.title,
                        declared_total=detail_resp.total,
                        tracks=[t.to_dict() for t in live_metas],
                        cloud_update_time=known_ut,
                    )
                ctx.tracks = live_metas
                ctx.anchor_song_ids = live_ids
                ctx.added_since_baseline = 0
                ctx.removed_since_baseline = 0
                ctx.sort_cache.clear()
                return {
                    "ok": True,
                    "changed": False,
                    "cloud_update_time": known_ut,
                    "message": "云端顺序已与目标完全一致，已更新本地基线（新歌标识已归档）。",
                }

            snap_mgr = SnapshotManager(cfg.snapshot_dir)
            snapshot, _ = snap_mgr.create_snapshot(
                dirid=ctx.dirid,
                tid=ctx.tid,
                playlist_title=ctx.title,
                mode=req.mode.value,
                provider_key=ctx.provider_key,
                before_songs=[
                    SnapshotSongEntry(
                        song_id=s.id,
                        song_type=s.type,
                        song_mid=s.mid,
                        title=s.name,
                        singers=[sg.name for sg in s.singer if sg.name],
                    )
                    for s in live_songs
                ],
                after_songs=[
                    SnapshotSongEntry(
                        song_id=t.song_id,
                        song_type=t.song_type,
                        song_mid=t.song_mid,
                        title=t.title,
                        singers=list(t.singers),
                    )
                    for t in reordered_tracks
                ],
                score_before=req.score_before,
                score_after=req.score_after,
            )

            ok = await client.reorder_songs_safe(
                dirid=ctx.dirid,
                tid=ctx.tid,
                current_songs=live_pairs,
                target_songs=target_pairs,
            )
            if not ok:
                raise HTTPException(status_code=502, detail="QQ 音乐 SeqSonglist 接口返回失败。")

            await asyncio.sleep(1.5)
            verified_detail, verified_songs = await client.get_playlist_all_songs(
                songlist_id=ctx.tid,
                dirid=ctx.dirid,
            )
            verified_ids = [s.id for s in verified_songs]
            expected_ids = [t.song_id for t in reordered_tracks]
            verified = verified_ids == expected_ids

            latched_ut = 0
            if verified:
                latched_ut = await _latch_cloud_update_time(client, ctx.dirid, fallback=0)
                verified_metas = [TrackMeta.from_song(s) for s in verified_songs]
                with SongCacheDB(db_path) as db:
                    db.save_playlist_state(
                        dirid=ctx.dirid,
                        tid=ctx.tid,
                        title=ctx.title,
                        song_ids=verified_ids,
                    )
                    db.save_playlist_tracks_cache(
                        dirid=ctx.dirid,
                        tid=ctx.tid,
                        title=ctx.title,
                        declared_total=verified_detail.total,
                        tracks=[t.to_dict() for t in verified_metas],
                        cloud_update_time=latched_ut,
                    )
                # Update session baseline to reflect new cloud order cleanly
                ctx.tracks = verified_metas
                ctx.natives = [ctx.natives[i] for i in req.ordered_indices]
                ctx.profiles = [ctx.profiles[i] for i in req.ordered_indices]
                ctx.sim = compute_fusion_similarity_matrix(ctx.natives, ctx.profiles)
                ctx.anchor_song_ids = verified_ids
                ctx.added_since_baseline = 0
                ctx.removed_since_baseline = 0
                ctx.sort_cache.clear()

            return {
                "ok": verified,
                "changed": True,
                "snapshot_id": snapshot.snapshot_id,
                "verified_count": len(verified_ids),
                "total": len(expected_ids),
                "cloud_update_time": latched_ut,
                "message": (
                    f"已同步至 QQ 音乐云端并回读验证一致（{len(verified_ids)}/{len(expected_ids)}）！"
                    if verified
                    else "写回已提交，但回读顺序存在差异，请检查或使用快照还原。"
                ),
            }

    @app.get("/api/cache/songs")
    async def list_cache_songs(
        q: str = Query(default=""),
        version: str = Query(default=""),
        limit: int = Query(default=300, ge=1, le=1000),
    ) -> dict[str, Any]:
        default_provider_key: str | None = None
        try:
            default_provider_key = create_provider(cfg).cache_key
        except Exception:
            default_provider_key = None

        with SongCacheDB(db_path) as db:
            songs = db.list_cached_songs(search=q, version_filter=version, limit=limit)
            stats = db.stats()
            size_bytes = db.db_size_bytes()
            resolved_db_path = str(db.db_path.resolve())
            missing_ver_count = db.count_profiles_missing_version(default_provider_key)
        return {
            "songs": songs,
            "stats": stats,
            "db_path": resolved_db_path,
            "db_size_kb": round(size_bytes / 1024.0, 1),
            "missing_version_count": missing_ver_count,
            "default_provider_key": default_provider_key or "",
        }

    @app.post("/api/cache/refresh_versions")
    async def refresh_missing_versions(
        req: RefreshVersionsRequest | None = None,
    ) -> dict[str, Any]:
        override_mode = req.provider if req is not None else None
        try:
            provider = create_provider(cfg, override_mode=override_mode)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        provider_key = provider.cache_key
        if provider_key.startswith("native_only"):
            raise HTTPException(
                status_code=400,
                detail="无 API Key 原生模式不支持 AI 版本识别补全，请切换至 Gemini 或 OpenAI 兼容引擎。",
            )

        with SongCacheDB(db_path) as db:
            targets = db.list_natives_missing_version(provider_key)
            if not targets:
                return {
                    "ok": True,
                    "updated_count": 0,
                    "provider_key": provider_key,
                    "remaining_missing": 0,
                    "message": "当前引擎下的已缓存曲目均已包含 AI 版本识别，无需补全。",
                }

        refreshed = await provider.enrich_profiles(targets)
        updated_ids = {p.song_id for p in refreshed}
        with SongCacheDB(db_path) as db:
            db.upsert_profiles(refreshed, provider_key)
            remaining = db.count_profiles_missing_version(provider_key)

        for dirid in list(state.loaded.keys()):
            if any(t.song_id in updated_ids for t in state.loaded[dirid].tracks):
                state.loaded.pop(dirid, None)

        return {
            "ok": True,
            "updated_count": len(refreshed),
            "provider_key": provider_key,
            "remaining_missing": remaining,
            "message": f"已增量补全 {len(refreshed)} 首旧缓存曲目的 AI 版本识别！",
        }

    @app.delete("/api/cache/songs/{song_id}")
    async def delete_cache_song(song_id: int) -> dict[str, Any]:
        with SongCacheDB(db_path) as db:
            deleted = db.delete_song_cache(song_id)
        # Clear any in-memory playlist sessions containing this song so next load re-fetches it
        for dirid in list(state.loaded.keys()):
            if any(t.song_id == song_id for t in state.loaded[dirid].tracks):
                state.loaded.pop(dirid, None)
        return {"ok": deleted, "song_id": song_id}

    @app.get("/api/snapshots")
    async def list_snapshots(
        dirid: int | None = Query(default=None),
        limit: int = Query(default=30, ge=1, le=100),
    ) -> dict[str, Any]:
        mgr = SnapshotManager(cfg.snapshot_dir)
        snaps = mgr.list_snapshots(dirid=dirid, limit=limit)
        return {
            "snapshots": [
                {
                    "snapshot_id": s.snapshot_id,
                    "dirid": s.dirid,
                    "tid": s.tid,
                    "playlist_title": s.playlist_title,
                    "mode": s.mode,
                    "track_count": len(s.before_songs),
                    "score_before": s.score_before,
                    "score_after": s.score_after,
                    "created_at": s.created_at,
                }
                for s in snaps
            ]
        }

    @app.post("/api/snapshots/{snapshot_id}/undo")
    async def undo_snapshot(snapshot_id: str, req: UndoSnapshotRequest) -> dict[str, Any]:
        mgr = SnapshotManager(cfg.snapshot_dir)
        try:
            snapshot = mgr.load_snapshot(snapshot_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        async with state.io_lock:
            client = await state.get_client()
            _, current_songs = await client.get_playlist_all_songs(
                songlist_id=snapshot.tid,
                dirid=snapshot.dirid,
            )
            current_pairs = [(s.id, s.type) for s in current_songs]
            snap_pairs = [e.as_pair() for e in snapshot.before_songs]

            if sorted(current_pairs) == sorted(snap_pairs):
                restore_pairs = snap_pairs
            elif req.allow_diff:
                cur_by_id: dict[int, list[Song]] = {}
                for s in current_songs:
                    cur_by_id.setdefault(s.id, []).append(s)
                used: dict[int, int] = {}
                surviving: list[tuple[int, int]] = []
                for entry in snapshot.before_songs:
                    matches = cur_by_id.get(entry.song_id, [])
                    u = used.get(entry.song_id, 0)
                    if u < len(matches):
                        surviving.append((matches[u].id, matches[u].type))
                        used[entry.song_id] = u + 1
                added: list[tuple[int, int]] = []
                for s in current_songs:
                    u = used.get(s.id, 0)
                    if u > 0:
                        used[s.id] = u - 1
                    else:
                        added.append((s.id, s.type))
                restore_pairs = added + surviving
            else:
                raise HTTPException(
                    status_code=409,
                    detail="歌单自快照后已有曲目增删，若要保留新增曲目并还原其余顺序，请勾选允许差异还原。",
                )

            ok = await client.reorder_songs_safe(
                dirid=snapshot.dirid,
                tid=snapshot.tid,
                current_songs=current_pairs,
                target_songs=restore_pairs,
            )
            if not ok:
                raise HTTPException(status_code=502, detail="SeqSonglist 还原返回失败。")

            await asyncio.sleep(1.5)
            verified_detail, verified = await client.get_playlist_all_songs(
                songlist_id=snapshot.tid,
                dirid=snapshot.dirid,
            )
            actual_ids = [s.id for s in verified]
            matched = actual_ids == [p[0] for p in restore_pairs]
            latched_ut = 0
            if matched:
                latched_ut = await _latch_cloud_update_time(client, snapshot.dirid, fallback=0)
                verified_metas = [TrackMeta.from_song(s) for s in verified]
                with SongCacheDB(db_path) as db:
                    db.save_playlist_state(
                        dirid=snapshot.dirid,
                        tid=snapshot.tid,
                        title=snapshot.playlist_title,
                        song_ids=actual_ids,
                    )
                    db.save_playlist_tracks_cache(
                        dirid=snapshot.dirid,
                        tid=snapshot.tid,
                        title=snapshot.playlist_title,
                        declared_total=verified_detail.total,
                        tracks=[t.to_dict() for t in verified_metas],
                        cloud_update_time=latched_ut,
                    )
                state.loaded.pop(snapshot.dirid, None)

            return {
                "ok": matched,
                "snapshot_id": snapshot.snapshot_id,
                "playlist_title": snapshot.playlist_title,
                "cloud_update_time": latched_ut,
                "message": (
                    f"已将歌单「{snapshot.playlist_title}」还原至快照顺序并回读一致！"
                    if matched
                    else "回滚完成但云端回读不完全一致，请在 App 内核对。"
                ),
            }

    return app
