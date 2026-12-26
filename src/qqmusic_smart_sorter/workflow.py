"""CLI workflow orchestrators backed by `services/` and rendered via `cli_views.py`."""

from __future__ import annotations

from collections.abc import Sequence
from secrets import randbelow
from typing import Literal

from qqmusic_api import Credential
from qqmusic_api.models.base import Song
from qqmusic_api.models.user import UserPlaylistSummary
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn

from .auth import KeyringCredentialStore, load_or_refresh_credential
from .cli_views import (
    energy_sparkline as _energy_sparkline,
)
from .cli_views import (
    format_singers as _format_singers,
)
from .cli_views import (
    render_ai_check_result,
    render_compare_table,
    render_diff_table,
    render_playlists_table,
    render_proof_report,
    render_snapshots_table,
)
from .cli_views import (
    render_sort_preview as _render_sort_preview,
)
from .config import AIProviderMode, Settings, SortMode
from .domain import PlaylistSafetyError
from .providers import (
    SongMusicProfile,
    SongNativeFeatures,
    close_provider_quietly,
    create_provider,
)
from .qqmusic import SafeQQMusicClient
from .qqmusic.client import validate_complete
from .services import (
    FULL_COMPARE_MODES,
    MODE_LABELS,
    TrackMeta,
    account_service,
    build_sort_proof_report,
    enrich_playlist_tracks,
    patrol_playlists_diff,
    select_playlist,
)
from .services.playlist_loader import resolve_compare_loop_closure
from .services.privacy import shared_lyric_gate, sync_lyric_privacy
from .services.writeback import execute, prepare, prepare_undo
from .sorting import SortResult, compute_fusion_similarity_matrix, sort_playlist
from .storage import PlaylistSnapshot, SnapshotManager, SongCacheDB
from .storage.operations import Journal

# Keep backwards-compatible aliases for existing tests and callers
_select_playlist = select_playlist
__all__ = [
    "_energy_sparkline",
    "_format_singers",
    "_render_sort_preview",
    "_select_playlist",
    "check_ai_workflow",
    "compare_playlist_workflow",
    "diff_playlists_workflow",
    "list_playlists_workflow",
    "list_snapshots_workflow",
    "parse_lock_specs",
    "proof_playlist_workflow",
    "recover_workflow",
    "sort_playlist_workflow",
    "undo_snapshot_workflow",
]


def parse_lock_specs(specs: Sequence[str], n: int) -> dict[int, int]:
    """Parse 1-based lock specs (`'1'` or `'14:1'`) into 0-based `{orig_idx: target_slot}`."""
    locked: dict[int, int] = {}
    for raw in specs:
        text = raw.strip()
        if not text:
            continue
        if ":" in text:
            left, right = text.split(":", 1)
            orig_1 = int(left.strip())
            target_1 = int(right.strip())
        else:
            orig_1 = int(text)
            target_1 = orig_1
        if not (1 <= orig_1 <= n) or not (1 <= target_1 <= n):
            raise ValueError(f"锁位参数 '{raw}' 超出当前歌单曲目范围 1..{n}。")
        locked[orig_1 - 1] = target_1 - 1
    return locked


def _credential_store(settings: Settings) -> KeyringCredentialStore:
    return KeyringCredentialStore(
        service_name=settings.keyring_service_name,
        account_name=settings.keyring_account_name,
    )


async def _require_credential(settings: Settings, console: Console) -> Credential:
    """Validate the stored credential online. Never saves: see `_require_account`."""
    cred = await load_or_refresh_credential(
        _credential_store(settings),
        device_path=settings.device_cache_path,
        on_status=console.print,
        persist_refreshed=False,
    )
    if cred is None:
        raise RuntimeError("未检测到有效本机登录态，请先运行 `qmss login --method wx`（或在网页端点击扫码登录）。")
    return cred


async def _require_account(settings: Settings, console: Console) -> tuple[Credential, tuple[int, int]]:
    """Validate the login, then commit it only if nobody logged in/out meanwhile.

    Uses the shared account service (`services.account_service`): generation and keyring are
    captured BEFORE the slow check and re-checked inside the shared account mutex afterwards.
    A stale result is never saved to the keyring and never re-activates an old account.
    """
    db_path = settings.data_dir / "songs_profile.db"
    store = _credential_store(settings)
    before = account_service.snapshot(db_path, store)
    cred = await _require_credential(settings, console)
    session = account_service.commit_validated(db_path, store, before, cred)
    return cred, session


async def _enrich_with_rich_progress(
    *,
    client: SafeQQMusicClient,
    songs: Sequence[Song],
    tracks: Sequence[TrackMeta],
    db: SongCacheDB,
    provider,
    refresh_native: bool,
    refresh_ai: bool,
    include_lyric: bool,
    console: Console,
    auth_scope: object | None = None,
    source_scope: object | None = None,
    settings: Settings | None = None,
    playlist: tuple[int, int, int] | None = None,
) -> tuple[list[SongNativeFeatures], list[SongMusicProfile], int, int, int]:
    if settings is not None:
        include_lyric = include_lyric and sync_lyric_privacy(db.db_path, settings.include_lyric)
    lyric_gate = shared_lyric_gate(
        db.db_path, include_lyric, session=auth_scope if playlist else None, playlist=playlist,
        extra=settings.config_current if settings else None,
    )
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
        transient=True,
    ) as progress:
        native_task: int | None = None
        ai_announced = False

        def _on_progress(stage: str, current: int, total: int, message: str) -> None:
            nonlocal native_task, ai_announced
            if stage == "fetching_native":
                if native_task is None:
                    native_task = progress.add_task("拉取 QQ 音乐原生信号", total=total)
                progress.update(native_task, completed=current, description=message)
            elif stage == "analyzing_ai" and not ai_announced:
                ai_announced = True
                console.print(f"[cyan]{message}[/cyan]")

        return await enrich_playlist_tracks(
            songs=songs,
            tracks=tracks,
            db=db,
            provider=provider,
            include_lyric=include_lyric,
            fetch_native_fn=lambda s: client.fetch_song_native_features(
                s,
                include_related_playlists=True,
                include_lyric=include_lyric,
            ),
            refresh_native=refresh_native,
            refresh_ai=refresh_ai,
            on_progress=_on_progress,
            auth_scope=auth_scope,
            source_scope=source_scope,
            lyric_gate=lyric_gate,
        )


async def _load_cli_playlist_tracks(
    client: SafeQQMusicClient,
    *,
    playlist_selector: str,
    empty_error: str,
) -> tuple[UserPlaylistSummary, int, list[Song], list[TrackMeta]]:
    playlists = await client.list_created_playlists()
    target_pl = select_playlist(playlists, playlist_selector)
    detail_resp, songs = await client.get_playlist_all_songs(
        songlist_id=target_pl.id,
        dirid=target_pl.dirid,
    )
    validate_complete(detail_resp.total, songs)
    if not songs:
        raise RuntimeError(empty_error)
    tracks = [TrackMeta.from_song(s) for s in songs]
    return target_pl, detail_resp.total, songs, tracks


async def list_playlists_workflow(settings: Settings, *, console: Console) -> None:
    """Read-only display of all user-created playlists + local SQLite cache stats."""
    settings.ensure_local_dirs()
    cred, session = await _require_account(settings, console)
    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        revisions = db.playlist_revisions()

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        playlists = await client.list_created_playlists()

    valid_pls = [pl for pl in playlists if not pl.invalid]
    with SongCacheDB(settings.data_dir / "songs_profile.db") as db, db.atomic(session):
        db.check_catalog(revisions)
        db.save_playlist_catalog(
            [(pl.dirid, pl.id, pl.title, pl.songnum, pl.update_time) for pl in valid_pls]
        )
        cache_stats = db.stats()
        saved_states = db.list_playlist_states()

    render_playlists_table(valid_pls, saved_states, cache_stats, console=console)


async def check_ai_workflow(
    settings: Settings,
    *,
    override_provider: AIProviderMode | None = None,
    console: Console,
) -> None:
    """Verify configured AI provider with a single sanitized sample track."""
    from .providers.send_policy import reset_lyric_gate, set_lyric_gate

    gate = shared_lyric_gate(settings.data_dir / "songs_profile.db", False, extra=settings.config_current)
    gate()
    provider = create_provider(settings, override_mode=override_provider)
    token = set_lyric_gate(gate)
    try:
        console.print(f"正在校验特征引擎：[bold cyan]{provider.cache_key}[/bold cyan] ...")

        sample = SongNativeFeatures(
            song_id=97773,
            song_mid="0039MnYb0qxYhV",
            song_type=1,
            title="晴天",
            singers=["周杰伦"],
            album="叶惠美",
            bpm=0,
            genre="Pop",
            language="国语",
            pub_time="2003-07-31",
            official_labels=["华语流行", "校园怀旧"],
        )
        enriched = await provider.enrich_profiles([sample])
        gate()
        render_ai_check_result(provider.cache_key, enriched[0], console=console)
    finally:
        reset_lyric_gate(token)
        await close_provider_quietly(provider)


async def sort_playlist_workflow(
    settings: Settings,
    *,
    playlist_selector: str,
    mode: SortMode = SortMode.SMOOTH_FLOW,
    override_provider: AIProviderMode | None = None,
    apply: bool = False,
    operation_id: str = "",
    new_top_count: int = 0,
    incremental_order_source: Literal["current", "history"] = "current",
    shuffle_seed: int | None = None,
    lock_specs: Sequence[str] = (),
    refresh_native: bool = False,
    refresh_ai: bool = False,
    include_lyric: bool = True,
    loop_closure: bool | None = None,
    console: Console,
) -> SortResult | None:
    """Full sort pipeline backed by shared `services/`: fetch -> cache/enrich -> sort -> dry-run/apply."""
    settings.ensure_local_dirs()
    cred, session = await _require_account(settings, console)
    if apply and not operation_id:
        raise PlaylistSafetyError("请先预览，再用预览给出的 --operation 操作号确认。")

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        if apply:
            playlists = await client.list_created_playlists()
            target_pl = select_playlist(playlists, playlist_selector)
            with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
                journal = Journal(db, session)
                op = journal.get(operation_id)
                if (
                    op.plan["undo"]
                    or op.dirid != target_pl.dirid
                    or op.tid != target_pl.id
                    or op.plan["mode"] != mode.value
                ):
                    raise PlaylistSafetyError("歌单或模式与预览不符，请重新预览。")
                outcome, _ = await execute(client, journal, settings.snapshot_dir, op)
                if not outcome["ok"]:
                    raise PlaylistSafetyError(outcome["message"] + f" qmss recover {op.dirid}")
                console.print(outcome["message"])
                return None

        provider = create_provider(settings, override_mode=override_provider)
        try:
            if mode == SortMode.SMART_SHUFFLE and shuffle_seed is None:
                shuffle_seed = randbelow(2**31)

            with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
                revisions = db.playlist_revisions()
            target_pl, declared_total, songs, tracks = await _load_cli_playlist_tracks(
                client,
                playlist_selector=playlist_selector,
                empty_error="该歌单目前为空，无需排序。",
            )
            console.print(
                f"已定位目标歌单：[bold cyan]{target_pl.title}[/bold cyan] "
                f"(dirid={target_pl.dirid}, tid={target_pl.id}, 宣称曲目数={target_pl.songnum})"
            )

            with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
                with db.atomic(session):
                    db.check_revision(target_pl.dirid, revisions.get(target_pl.dirid, 0))
                    db.save_playlist_tracks_cache(
                        dirid=target_pl.dirid,
                        tid=target_pl.id,
                        title=target_pl.title,
                        declared_total=declared_total,
                        tracks=[t.to_dict() for t in tracks],
                        cloud_update_time=target_pl.update_time,
                    )
                    revision = db.playlist_revision(target_pl.dirid)

                (
                    ordered_natives,
                    ordered_profiles,
                    native_cache_hits,
                    ai_cache_hits,
                    degraded_count,
                ) = await _enrich_with_rich_progress(
                    client=client,
                    songs=songs,
                    tracks=tracks,
                    db=db,
                    provider=provider,
                    refresh_native=refresh_native,
                    refresh_ai=refresh_ai,
                    include_lyric=include_lyric and settings.include_lyric,
                    console=console,
                    auth_scope=session,
                    source_scope=("qqmusic_cli", id(client)),
                    settings=settings,
                    playlist=(target_pl.dirid, target_pl.id, revision),
                )
                db.check_session(session)
                db.check_revision(target_pl.dirid, revision)
                if degraded_count > 0:
                    console.print(
                        f"[yellow]⚠ 有 {degraded_count} 首歌曲的原生信号抓取遇到瞬时网络/限流异常，"
                        "已跳过写入永久缓存，下次运行时将自动重试补齐。[/yellow]"
                    )

                anchor_song_ids: list[int] | None = None
                anchor_song_pairs: list[tuple[int, int]] | None = None
                if mode == SortMode.INCREMENTAL_INSERT:
                    with db.atomic(session):
                        db.check_revision(target_pl.dirid, revision)
                        last_state = db.get_playlist_state(target_pl.dirid)
                    if last_state is not None and last_state.tid == target_pl.id:
                        anchor_song_ids = last_state.song_ids
                        anchor_song_pairs = last_state.song_pairs
                    elif not new_top_count:
                        console.print(
                            "[yellow]提示：该歌单尚无历史排序基线，若想把刚添加到顶部的 K 首新歌精准插空，"
                            "请追加 `--new-count K`，或先使用 `smooth_flow` 等模式完成首次排序。[/yellow]"
                        )

                locked_positions = parse_lock_specs(lock_specs, len(songs)) if lock_specs else {}
                result = sort_playlist(
                    ordered_natives,
                    ordered_profiles,
                    mode=mode,
                    anchor_song_ids=anchor_song_ids,
                    anchor_song_pairs=anchor_song_pairs,
                    track_pairs=[(t.song_id, t.song_type) for t in tracks],
                    incremental_order_source=incremental_order_source,
                    new_top_count=new_top_count,
                    shuffle_seed=shuffle_seed,
                    locked_positions=locked_positions,
                    loop_closure=loop_closure,
                )

                if new_top_count and anchor_song_ids is not None and not result.baseline_ambiguous:
                    console.print("已有精确基线，已忽略 --new-count。")
                    new_top_count = 0
                _render_sort_preview(
                    playlist_title=target_pl.title,
                    dirid=target_pl.dirid,
                    songs=songs,
                    natives=ordered_natives,
                    profiles=ordered_profiles,
                    result=result,
                    provider_key=provider.cache_key,
                    native_cache_hits=native_cache_hits,
                    ai_cache_hits=ai_cache_hits,
                    console=console,
                )

                key = prepare(
                    Journal(db, session),
                    target_pl.dirid,
                    target_pl.id,
                    tracks,
                    result.ordered_indices,
                    mode=mode.value,
                    provider=provider.cache_key,
                    before=result.score_before,
                    after=result.score_after,
                    params={
                        "locked_positions": locked_positions,
                        "new_top_count": new_top_count,
                        "incremental_order_source": incremental_order_source,
                        "shuffle_seed": shuffle_seed,
                        "loop_closure": result.loop_closure,
                    },
                )
                console.print("预演完成，未修改云端。确认这版顺序请执行")
                console.print(
                    f"qmss sort dir:{target_pl.dirid} --mode {mode.value} --apply --operation {key}"
                )
                return result
        finally:
            await close_provider_quietly(provider)


def list_snapshots_workflow(
    settings: Settings,
    *,
    dirid: int | None = None,
    limit: int = 20,
    console: Console,
) -> list[PlaylistSnapshot]:
    """List locally saved playlist order snapshots."""
    mgr = SnapshotManager(settings.snapshot_dir)
    cred = account_service.snapshot(
        settings.data_dir / "songs_profile.db", _credential_store(settings)
    ).credential
    owner_id = cred.musicid if cred else 0
    snaps = mgr.list_snapshots(dirid=dirid, limit=limit, owner=owner_id, include_unowned=True)
    if mgr.damaged_count:
        console.print("[yellow]部分快照损坏，已跳过。[/yellow]")
    if not snaps:
        console.print("[yellow]snapshots/ 目录下暂无历史快照。[/yellow]")
        return []

    render_snapshots_table(snaps, owner_id=owner_id, console=console)
    return snaps


async def undo_snapshot_workflow(
    settings: Settings,
    *,
    snapshot_id: str,
    apply: bool = False,
    operation_id: str = "",
    allow_diff: bool = False,
    console: Console,
) -> bool:
    """Restore a playlist to its exact pre-sort order via shared `services/`."""
    mgr = SnapshotManager(settings.snapshot_dir)
    try:
        snapshot = mgr.load_snapshot(snapshot_id)
    except FileNotFoundError:
        raise PlaylistSafetyError("快照不存在。") from None
    except ValueError:
        raise PlaylistSafetyError("快照损坏或版本不兼容，无法还原。") from None
    except OSError:
        raise PlaylistSafetyError("快照无法读取，未还原。") from None
    cred, session = await _require_account(settings, console)

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            journal = Journal(db, session)
            if not apply:
                preview = await prepare_undo(client, journal, snapshot, allow_diff)
                console.print(preview["message"], markup=False)
                if preview.get("added_tracks"):
                    added_names = "、".join(t["title"] for t in preview["added_tracks"][:5])
                    console.print(f"新增置顶曲目：{added_names}", markup=False)
                if preview.get("removed_tracks"):
                    removed_names = "、".join(t["title"] for t in preview["removed_tracks"][:5])
                    console.print(f"已移除曲目（无法找回）：{removed_names}", markup=False)
                console.print(" → ".join(preview["titles"]), markup=False)
                flag = " --allow-diff" if allow_diff else ""
                console.print(
                    f"qmss undo {snapshot.snapshot_id}{flag} --apply --operation {preview['operation_id']}"
                )
                return True
            op = journal.get(operation_id)
            if (
                snapshot.owner != session[0]
                or snapshot.snapshot_id != op.plan["undo"]
                or op.plan["params"]["allow_diff"] != allow_diff
                or op.tid != snapshot.tid
                or op.dirid != snapshot.dirid
            ):
                raise PlaylistSafetyError("快照或还原选项已变化，请重新预览。")
            result, _ = await execute(client, journal, settings.snapshot_dir, op)
            console.print(result["message"], markup=False)
            if not result["ok"]:
                console.print(f"qmss recover {op.dirid}")
            return result["ok"]


async def recover_workflow(
    settings: Settings,
    dirid: int,
    console: Console,
    *,
    dismiss: bool = False,
    operation_id: str = "",
    conflict_token: str = "",
):
    cred, session = await _require_account(settings, console)
    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        journal = Journal(db, session)
        key = journal.pending(dirid)
        if not key:
            raise PlaylistSafetyError("没有待核验的操作。")
        if dismiss and operation_id != key:
            raise PlaylistSafetyError(
                "核验操作号不匹配，请先运行 `qmss recover` 只读核验再确认解除暂停。"
            )
        async with SafeQQMusicClient(
            cred,
            delay_min=settings.request_delay_min,
            delay_max=settings.request_delay_max,
            device_path=settings.device_cache_path,
        ) as client:
            result, _ = await execute(
                client,
                journal,
                settings.snapshot_dir,
                journal.get(key),
                recover=True,
                acknowledge_conflict=dismiss,
                conflict_token=conflict_token,
            )
            console.print(result["message"], markup=False)
            if not result["ok"] and result.get("can_dismiss"):
                diff = result.get("cloud_diff") or {}
                console.print(f"歌单「{diff.get('playlist_title', '')}」与确认目标不同的位置", markup=False)
                for item in diff.get("changed_positions", []):
                    neighbors = " → ".join(filter(None, (
                        item["previous"], f"【{item['title'] or '该位置已无曲目'}】", item["next"]
                    )))
                    console.print(f"第 {item['position']} 位及邻曲  {neighbors}", markup=False)
                console.print(
                    "确认以上差异且不自动重试时，可在 10 分钟内解除暂停："
                    f"qmss recover {dirid} --dismiss --operation {key} --token {result['conflict_token']}",
                    markup=False,
                )
            return result["ok"]


async def compare_playlist_workflow(
    settings: Settings,
    *,
    playlist_selector: str,
    override_provider: AIProviderMode | None = None,
    shuffle_seed: int = 42,
    lock_specs: Sequence[str] = (),
    include_lyric: bool = True,
    loop_closure: bool | None = None,
    console: Console,
) -> dict[SortMode, SortResult]:
    """Fetch a playlist ONCE, enrich/hit cache ONCE, and compare all 6 full-playlist modes side-by-side."""
    settings.ensure_local_dirs()
    cred, session = await _require_account(settings, console)
    provider = create_provider(settings, override_mode=override_provider)
    try:
        async with SafeQQMusicClient(
            cred,
            delay_min=settings.request_delay_min,
            delay_max=settings.request_delay_max,
            device_path=settings.device_cache_path,
        ) as client:
            with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
                revisions = db.playlist_revisions()
            target_pl, declared_total, songs, tracks = await _load_cli_playlist_tracks(
                client,
                playlist_selector=playlist_selector,
                empty_error="该歌单目前为空，无法对比排序模式。",
            )
            with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
                with db.atomic(session):
                    db.check_revision(target_pl.dirid, revisions.get(target_pl.dirid, 0))
                    db.save_playlist_tracks_cache(
                        dirid=target_pl.dirid,
                        tid=target_pl.id,
                        title=target_pl.title,
                        declared_total=declared_total,
                        tracks=[t.to_dict() for t in tracks],
                        cloud_update_time=target_pl.update_time,
                    )
                    revision = db.playlist_revision(target_pl.dirid)
                ordered_natives, ordered_profiles, _, _, _ = await _enrich_with_rich_progress(
                    client=client,
                    songs=songs,
                    tracks=tracks,
                    db=db,
                    provider=provider,
                    refresh_native=False,
                    refresh_ai=False,
                    include_lyric=include_lyric and settings.include_lyric,
                    console=console,
                    auth_scope=session,
                    source_scope=("qqmusic_cli", id(client)),
                    settings=settings,
                    playlist=(target_pl.dirid, target_pl.id, revision),
                )
                db.check_session(session)
                db.check_revision(target_pl.dirid, revision)
    finally:
        await close_provider_quietly(provider)

    sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)
    locked_positions = parse_lock_specs(lock_specs, len(songs)) if lock_specs else {}
    loop_closure = resolve_compare_loop_closure(loop_closure)  # one basis for all 6 rows
    results: dict[SortMode, SortResult] = {}
    for mode in FULL_COMPARE_MODES:
        results[mode] = sort_playlist(
            ordered_natives,
            ordered_profiles,
            mode=mode,
            shuffle_seed=shuffle_seed if mode == SortMode.SMART_SHUFFLE else None,
            locked_positions=locked_positions,
            precomputed_sim=sim,
            loop_closure=loop_closure,
        )

    render_compare_table(
        playlist_title=target_pl.title,
        dirid=target_pl.dirid,
        songs=songs,
        ordered_profiles=ordered_profiles,
        results=results,
        loop_closure=loop_closure,
        console=console,
    )
    return results


async def proof_playlist_workflow(
    settings: Settings,
    *,
    playlist_selector: str,
    mode: SortMode = SortMode.SMOOTH_FLOW,
    override_provider: AIProviderMode | None = None,
    incremental_order_source: Literal["current", "history"] = "current",
    shuffle_seed: int | None = None,
    lock_specs: Sequence[str] = (),
    loop_closure: bool | None = None,
    console: Console,
) -> dict[str, object]:
    """Read-only empirical sort proof report powered by shared `services.build_sort_proof_report`."""
    settings.ensure_local_dirs()
    cred, session = await _require_account(settings, console)
    provider = create_provider(settings, override_mode=override_provider)
    provider_key = provider.cache_key
    try:
        async with SafeQQMusicClient(
            cred,
            delay_min=settings.request_delay_min,
            delay_max=settings.request_delay_max,
            device_path=settings.device_cache_path,
        ) as client:
            with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
                revisions = db.playlist_revisions()
            target_pl, declared_total, songs, tracks = await _load_cli_playlist_tracks(
                client,
                playlist_selector=playlist_selector,
                empty_error="该歌单目前为空，无法生成排序实证对比。",
            )
            with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
                with db.atomic(session):
                    db.check_revision(target_pl.dirid, revisions.get(target_pl.dirid, 0))
                    db.save_playlist_tracks_cache(
                        dirid=target_pl.dirid,
                        tid=target_pl.id,
                        title=target_pl.title,
                        declared_total=declared_total,
                        tracks=[t.to_dict() for t in tracks],
                        cloud_update_time=target_pl.update_time,
                    )
                    revision = db.playlist_revision(target_pl.dirid)
                ordered_natives, ordered_profiles, _, _, _ = await _enrich_with_rich_progress(
                    client=client,
                    songs=songs,
                    tracks=tracks,
                    db=db,
                    provider=provider,
                    refresh_native=False,
                    refresh_ai=False,
                    include_lyric=settings.include_lyric,
                    console=console,
                    auth_scope=session,
                    source_scope=("qqmusic_cli", id(client)),
                    settings=settings,
                    playlist=(target_pl.dirid, target_pl.id, revision),
                )
                db.check_session(session)
                db.check_revision(target_pl.dirid, revision)
                anchor_song_ids: list[int] | None = None
                anchor_song_pairs: list[tuple[int, int]] | None = None
                if mode == SortMode.INCREMENTAL_INSERT:
                    last_state = db.get_playlist_state(target_pl.dirid)
                    if last_state is not None:
                        anchor_song_ids = last_state.song_ids
                        anchor_song_pairs = last_state.song_pairs
    finally:
        await close_provider_quietly(provider)

    sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)
    locked_positions = parse_lock_specs(lock_specs, len(songs)) if lock_specs else {}
    res = sort_playlist(
        ordered_natives,
        ordered_profiles,
        mode=mode,
        anchor_song_ids=anchor_song_ids,
        anchor_song_pairs=anchor_song_pairs,
        track_pairs=[(t.song_id, t.song_type) for t in tracks],
        incremental_order_source=incremental_order_source,
        shuffle_seed=shuffle_seed,
        locked_positions=locked_positions,
        precomputed_sim=sim,
        loop_closure=loop_closure,
    )
    report = build_sort_proof_report(
        dirid=target_pl.dirid,
        title=target_pl.title,
        mode_value=mode.value,
        mode_label=MODE_LABELS.get(mode, mode.value),
        tracks=tracks,
        natives=ordered_natives,
        profiles=ordered_profiles,
        sim=sim,
        ordered_indices=res.ordered_indices,
        loop_closure=res.loop_closure,
        provider_key=provider_key,
    )
    render_proof_report(report, console=console)
    return report


async def diff_playlists_workflow(
    settings: Settings,
    *,
    show_all: bool = False,
    console: Console,
) -> list[dict[str, object]]:
    """Patrol tracked playlists with shared `(songnum, update_time)` fingerprint skip."""
    settings.ensure_local_dirs()
    cred, session = await _require_account(settings, console)

    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        tracked = db.list_playlist_states()
        if not tracked and not show_all:
            console.print(
                "[yellow]目前还没有已同步基线的歌单（对任意歌单执行一次 `qmss sort ... --apply` 后会自动纳入巡检）。[/yellow]\n"
                "[dim]提示：可运行 `qmss diff --all` 或 `qmss playlists` 查看全部自建歌单。[/dim]"
            )
            return []

        async with SafeQQMusicClient(
            cred,
            delay_min=settings.request_delay_min,
            delay_max=settings.request_delay_max,
            device_path=settings.device_cache_path,
        ) as client:
            patrol = await patrol_playlists_diff(client, db, session=session)

    if patrol.stale:
        raise PlaylistSafetyError("巡检期间歌单已更新，已丢弃过期结果，请重新巡检。")
    return render_diff_table(patrol, tracked, show_all=show_all, console=console)
