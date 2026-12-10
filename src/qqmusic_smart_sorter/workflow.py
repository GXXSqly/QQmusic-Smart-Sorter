"""CLI workflows backed by the shared `services/` layer (Rich terminal presentation)."""

from __future__ import annotations

from collections.abc import Sequence

from qqmusic_api import Credential
from qqmusic_api.models.base import Song
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.table import Table

from .auth import KeyringCredentialStore, load_or_refresh_credential
from .config import AIProviderMode, Settings, SortMode
from .providers import SongMusicProfile, SongNativeFeatures, create_provider
from .qqmusic import SafeQQMusicClient
from .services import (
    FULL_COMPARE_MODES,
    MODE_LABELS,
    TrackMeta,
    analyze_playlist_health,
    apply_playlist_order_safe,
    compute_undo_restore_pairs,
    enrich_playlist_tracks,
    patrol_playlists_diff,
    select_playlist,
    undo_snapshot_safe,
)
from .sorting import SortResult, compute_fusion_similarity_matrix, sort_playlist
from .storage import PlaylistSnapshot, SnapshotManager, SongCacheDB

# Keep backwards-compatible alias for existing tests and callers
_select_playlist = select_playlist
_SPARK_CHARS = "▁▂▃▄▅▆▇█"


def _energy_sparkline(profiles: Sequence[SongMusicProfile]) -> str:
    if not profiles:
        return ""
    chars: list[str] = []
    for p in profiles:
        idx = int(round((max(0.0, min(10.0, p.energy)) / 10.0) * (len(_SPARK_CHARS) - 1)))
        chars.append(_SPARK_CHARS[idx])
    return "".join(chars)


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


def _format_singers(song: Song) -> str:
    return "/".join(s.name for s in song.singer if s.name) or "未知歌手"


async def _require_credential(settings: Settings, console: Console) -> Credential:
    store = KeyringCredentialStore(
        service_name=settings.keyring_service_name,
        account_name=settings.keyring_account_name,
    )
    cred = await load_or_refresh_credential(
        store,
        device_path=settings.device_cache_path,
        on_status=console.print,
    )
    if cred is None:
        raise RuntimeError("未检测到有效本机登录态，请先运行 `qmss login --method wx`（或在网页端点击扫码登录）。")
    return cred


async def list_playlists_workflow(settings: Settings, *, console: Console) -> None:
    """Read-only display of all user-created playlists + local SQLite cache stats."""
    settings.ensure_local_dirs()
    cred = await _require_credential(settings, console)

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        playlists = await client.list_created_playlists()

    valid_pls = [pl for pl in playlists if not pl.invalid]
    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.save_playlist_catalog(
            [(pl.dirid, pl.id, pl.title, pl.songnum, pl.update_time) for pl in valid_pls]
        )
        cache_stats = db.stats()
        table = Table(title="你的 QQ 音乐自建歌单（只读巡检）", show_lines=False)
        table.add_column("dirid", style="cyan", justify="right", width=6)
        table.add_column("歌单名称", style="bold", max_width=38)
        table.add_column("曲目数", justify="right", width=6)
        table.add_column("tid", style="dim", justify="right", width=12)
        table.add_column("上次同步基线", style="dim", max_width=22)

        for pl in valid_pls:
            saved = db.get_playlist_state(pl.dirid)
            baseline = (
                f"{len(saved.song_ids)} 首 ({saved.updated_at[:10]})"
                if saved is not None
                else "尚未排序记录"
            )
            table.add_row(str(pl.dirid), pl.title, str(pl.songnum), str(pl.id), baseline)

    console.print(table)
    console.print(
        f"[dim]本地 SQLite 全局缓存：已缓存原生信号 {cache_stats['native_songs']} 首 | "
        f"AI/音乐画像 {cache_stats['ai_profiles']} 条 | 已跟踪歌单 {cache_stats['tracked_playlists']} 个[/dim]"
    )


async def check_ai_workflow(
    settings: Settings,
    *,
    override_provider: AIProviderMode | None = None,
    console: Console,
) -> None:
    """Verify configured AI provider with a single sanitized sample track."""
    provider = create_provider(settings, override_mode=override_provider)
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
        lyric_snippet="故事的小黄花 / 从出生那年就飘着 / 童年的荡秋千 / 随记忆一直晃到现在",
    )
    enriched = await provider.enrich_profiles([sample])
    prof = enriched[0]

    table = Table(title="AI Provider 连通性校验通过", show_header=False)
    table.add_column("字段", style="cyan")
    table.add_column("实测结果")
    table.add_row("Provider Key", provider.cache_key)
    table.add_row("主流派 / 细分风格", f"{prof.primary_genre} / {prof.sub_genre}")
    table.add_row("编曲质感", prof.instrumentation)
    table.add_row("版本识别", prof.detected_version or "(原生规则判定)")
    table.add_row(
        "四维评分 (0-10)",
        f"能量 {prof.energy:.1f} | 情绪 {prof.valence:.1f} | 速度感 {prof.tempo_feel:.1f} | 原声度 {prof.acousticness:.1f}",
    )
    table.add_row("一句话听感", prof.vibe_summary)
    table.add_row(
        "Embedding 向量",
        f"{len(prof.embedding)} 维 ({prof.embedding_model})" if prof.embedding else "(文本 TF-IDF 兜底)",
    )
    console.print(table)


def _render_sort_preview(
    *,
    playlist_title: str,
    dirid: int,
    songs: Sequence[Song],
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
    result: SortResult,
    provider_key: str,
    native_cache_hits: int,
    ai_cache_hits: int,
    console: Console,
) -> None:
    n = len(songs)
    before_profiles = list(profiles)
    after_profiles = [profiles[i] for i in result.ordered_indices]

    delta_avg = result.score_after - result.score_before
    delta_pct = (delta_avg / result.score_before * 100.0) if result.score_before > 1e-6 else 0.0
    delta_color = "green" if delta_avg >= 0 else "yellow"

    summary_lines = [
        f"[bold cyan]歌单：{playlist_title}[/bold cyan]（dirid={dirid}，共 {n} 首）",
        f"• 排序模式：[bold]{MODE_LABELS.get(result.mode, result.mode.value)}[/bold]",
        f"• 特征引擎：[bold]{provider_key}[/bold]（缓存命中：原生 {native_cache_hits}/{n}，AI画像 {ai_cache_hits}/{n}）",
        (
            f"• 平均相邻流畅度：{result.score_before:.3f} → [bold {delta_color}]{result.score_after:.3f}[/bold {delta_color}] "
            f"([{delta_color}]{delta_avg:+.3f} / {delta_pct:+.1f}%[/{delta_color}])"
            f"  |  最弱接缝：{result.min_seam_before:.3f} → [bold]{result.min_seam_after:.3f}[/bold]"
            + (
                f"  |  尾→首循环：{result.loop_seam_before:.3f} → [bold]{result.loop_seam_after:.3f}[/bold]"
                if result.loop_seam_before is not None and result.loop_seam_after is not None and n >= 3
                else ""
            )
        ),
        f"• 能量走势（排序前）：[dim]{_energy_sparkline(before_profiles)}[/dim]",
        f"• 能量走势（排序后）：[bold magenta]{_energy_sparkline(after_profiles)}[/bold magenta]",
    ]
    if result.inserted_indices:
        summary_lines.append(
            f"• 增量精准插空：共定位 [bold green]{len(result.inserted_indices)}[/bold green] 首新歌并保持其余老歌相对顺序完全不动"
        )
    if result.locked_positions:
        summary_lines.append(
            f"• 已手动锁定位次：[bold yellow]{len(result.locked_positions)}[/bold yellow] 首（其余曲目已围绕锁定锚点自动平滑编排）"
        )
    console.print(Panel("\n".join(summary_lines), title="听感流向与平滑度评估", border_style="cyan"))

    inserted_set = set(result.inserted_indices)
    locked_tracks = set(result.locked_positions.keys())
    table = Table(title="新曲序预览（含 AI 乐评画像）", show_lines=False)
    table.add_column("新位", style="cyan", justify="right", width=4)
    table.add_column("原位", style="dim", justify="right", width=4)
    if result.block_labels is not None:
        table.add_column("区块", style="magenta", justify="center", width=4)
    table.add_column("歌曲 / 歌手", style="bold", max_width=28)
    table.add_column("流派 / 细分", max_width=20)
    table.add_column("能/情/速", justify="center", width=11)
    table.add_column("BPM", justify="right", width=4)
    table.add_column("听感氛围概括", max_width=36)

    for new_pos, orig_idx in enumerate(result.ordered_indices, start=1):
        song = songs[orig_idx]
        native = natives[orig_idx]
        prof = profiles[orig_idx]
        prefixes: list[str] = []
        if orig_idx in locked_tracks:
            prefixes.append("[yellow][锁][/yellow]")
        if orig_idx in inserted_set:
            prefixes.append("[green][新][/green]")
        tag_prefix = (" ".join(prefixes) + " ") if prefixes else ""
        song_cell = f"{tag_prefix}{song.name}\n[dim]{_format_singers(song)}[/dim]"
        genre_cell = f"{prof.primary_genre}\n[dim]{prof.sub_genre}[/dim]"
        scores_cell = f"{prof.energy:.1f}/{prof.valence:.1f}/{prof.tempo_feel:.1f}"
        bpm_cell = str(native.bpm) if native.bpm > 0 else "-"

        row = [str(new_pos), f"#{orig_idx + 1}"]
        if result.block_labels is not None:
            row.append(f"B{result.block_labels[new_pos - 1]}")
        row.extend([song_cell, genre_cell, scores_cell, bpm_cell, prof.vibe_summary])
        table.add_row(*row)

    console.print(table)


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
) -> tuple[list[SongNativeFeatures], list[SongMusicProfile], int, int, int]:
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
            fetch_native_fn=lambda s: client.fetch_song_native_features(
                s,
                include_related_playlists=True,
                include_lyric=include_lyric,
            ),
            refresh_native=refresh_native,
            refresh_ai=refresh_ai,
            on_progress=_on_progress,
        )


async def sort_playlist_workflow(
    settings: Settings,
    *,
    playlist_selector: str,
    mode: SortMode = SortMode.SMOOTH_FLOW,
    override_provider: AIProviderMode | None = None,
    apply: bool = False,
    new_top_count: int = 0,
    shuffle_seed: int | None = None,
    lock_specs: Sequence[str] = (),
    refresh_native: bool = False,
    refresh_ai: bool = False,
    include_lyric: bool = True,
    loop_closure: bool | None = None,
    console: Console,
) -> SortResult:
    """Full sort pipeline backed by shared `services/`: fetch -> cache/enrich -> sort -> dry-run/apply."""
    settings.ensure_local_dirs()
    cred = await _require_credential(settings, console)
    provider = create_provider(settings, override_mode=override_provider)

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        playlists = await client.list_created_playlists()
        target_pl = select_playlist(playlists, playlist_selector)
        console.print(
            f"已定位目标歌单：[bold cyan]{target_pl.title}[/bold cyan] "
            f"(dirid={target_pl.dirid}, tid={target_pl.id}, 宣称曲目数={target_pl.songnum})"
        )

        detail_resp, songs = await client.get_playlist_all_songs(
            songlist_id=target_pl.id,
            dirid=target_pl.dirid,
        )
        if not songs:
            raise RuntimeError("该歌单目前为空，无需排序。")

        if len(songs) != detail_resp.total:
            console.print(
                f"[bold yellow]⚠ 安全警告：歌单宣称 total={detail_resp.total} 首，"
                f"实际分页读取到 {len(songs)} 首。为防 SeqSonglist 打乱未提交曲目，将禁止写回！[/bold yellow]"
            )
            if apply:
                raise RuntimeError("曲目总数校验未通过，已中止 --apply 写回以保护歌单完整。")

        tracks = [TrackMeta.from_song(s) for s in songs]

        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            db.save_playlist_tracks_cache(
                dirid=target_pl.dirid,
                tid=target_pl.id,
                title=target_pl.title,
                declared_total=detail_resp.total,
                tracks=[t.to_dict() for t in tracks],
                cloud_update_time=target_pl.update_time,
            )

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
                include_lyric=include_lyric,
                console=console,
            )
            if degraded_count > 0:
                console.print(
                    f"[yellow]⚠ 有 {degraded_count} 首歌曲的原生信号抓取遇到瞬时网络/限流异常，"
                    "已跳过写入永久缓存，下次运行时将自动重试补齐。[/yellow]"
                )

            anchor_song_ids: list[int] | None = None
            if mode == SortMode.INCREMENTAL_INSERT and new_top_count == 0:
                last_state = db.get_playlist_state(target_pl.dirid)
                if last_state is not None:
                    anchor_song_ids = last_state.song_ids
                else:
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
                new_top_count=new_top_count,
                shuffle_seed=shuffle_seed,
                locked_positions=locked_positions,
                loop_closure=loop_closure,
            )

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

            if not apply:
                console.print(
                    Panel.fit(
                        "[bold yellow]当前为默认 --dry-run 安全预演模式，未修改云端歌单。[/bold yellow]\n"
                        "若对上述听感顺序满意，请追加 [bold green]--apply[/bold green] 执行原地安全同步：\n"
                        f"  [bold].\\.venv\\Scripts\\qmss.exe sort dir:{target_pl.dirid} --mode {mode.value} --apply[/bold]\n"
                        "（写回前会自动在 snapshots/ 生成原始顺序备份，随时支持 `qmss undo` 一键还原）",
                        border_style="yellow",
                    )
                )
                return result

            reordered_tracks = [tracks[i] for i in result.ordered_indices]
            outcome = await apply_playlist_order_safe(
                client=client,
                db=db,
                snapshot_dir=settings.snapshot_dir,
                dirid=target_pl.dirid,
                tid=target_pl.id,
                title=target_pl.title,
                mode_value=mode.value,
                provider_key=provider.cache_key,
                target_tracks=reordered_tracks,
                score_before=result.score_before,
                score_after=result.score_after,
                known_cloud_update_time=target_pl.update_time,
            )

            if outcome.snapshot_path:
                console.print(f"[green]已自动保存原始顺序快照：[/green]{outcome.snapshot_path}")

            if not outcome.changed:
                console.print(f"[green]{outcome.message}[/green]")
            elif outcome.ok:
                console.print(
                    Panel.fit(
                        f"[bold green]✅ {outcome.message}[/bold green]\n"
                        f"• 手机/电脑 QQ 音乐官方 App 刷新歌单「{target_pl.title}」即可生效。\n"
                        f"• 如需随时一键恢复原顺序，执行：\n"
                        f"  [bold].\\.venv\\Scripts\\qmss.exe undo {outcome.snapshot_id} --apply[/bold]",
                        border_style="green",
                    )
                )
            else:
                console.print(
                    f"[bold red]⚠ {outcome.message}[/bold red]"
                    f"（如需还原，请立即运行：`qmss undo {outcome.snapshot_id} --apply`）"
                )

            return result


def list_snapshots_workflow(
    settings: Settings,
    *,
    dirid: int | None = None,
    limit: int = 20,
    console: Console,
) -> list[PlaylistSnapshot]:
    """List locally saved playlist order snapshots."""
    mgr = SnapshotManager(settings.snapshot_dir)
    snaps = mgr.list_snapshots(dirid=dirid, limit=limit)
    if not snaps:
        console.print("[yellow]snapshots/ 目录下暂无历史快照。[/yellow]")
        return []

    table = Table(title="历史歌单顺序快照（可用于 `qmss undo` 一键回滚）")
    table.add_column("snapshot_id", style="cyan")
    table.add_column("歌单名称", style="bold")
    table.add_column("dirid", justify="right")
    table.add_column("模式")
    table.add_column("曲目数", justify="right")
    table.add_column("流畅度变化", justify="right")
    table.add_column("创建时间", style="dim")

    for snap in snaps:
        table.add_row(
            snap.snapshot_id,
            snap.playlist_title,
            str(snap.dirid),
            snap.mode,
            str(len(snap.before_songs)),
            f"{snap.score_before:.3f} → {snap.score_after:.3f}",
            snap.created_at,
        )
    console.print(table)
    return snaps


async def undo_snapshot_workflow(
    settings: Settings,
    *,
    snapshot_id: str,
    apply: bool = False,
    allow_diff: bool = False,
    console: Console,
) -> bool:
    """Restore a playlist to its exact pre-sort order via shared `services/`."""
    mgr = SnapshotManager(settings.snapshot_dir)
    snapshot = mgr.load_snapshot(snapshot_id)
    cred = await _require_credential(settings, console)

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        if not apply:
            _, current_songs = await client.get_playlist_all_songs(
                songlist_id=snapshot.tid,
                dirid=snapshot.dirid,
            )
            _, diff_note = compute_undo_restore_pairs(
                current_songs,
                snapshot,
                allow_diff=allow_diff,
            )
            console.print(
                Panel.fit(
                    f"[bold cyan]回滚目标快照：{snapshot.snapshot_id}[/bold cyan]\n"
                    f"• 歌单：{snapshot.playlist_title} (dirid={snapshot.dirid}, tid={snapshot.tid})\n"
                    f"• 快照时间：{snapshot.created_at}（原排序模式：{snapshot.mode}）\n"
                    f"• 校验状态：{diff_note}",
                    border_style="cyan",
                )
            )
            console.print(
                "[yellow]当前为 --dry-run 预演，未修改云端。确认回滚请追加 `--apply`：[/yellow]\n"
                f"  [bold].\\.venv\\Scripts\\qmss.exe undo {snapshot.snapshot_id} --apply[/bold]"
            )
            return True

        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            outcome = await undo_snapshot_safe(
                client=client,
                db=db,
                snapshot=snapshot,
                allow_diff=allow_diff,
            )
        console.print(
            Panel.fit(
                f"[bold cyan]回滚目标快照：{snapshot.snapshot_id}[/bold cyan]\n"
                f"• 歌单：{snapshot.playlist_title} (dirid={snapshot.dirid}, tid={snapshot.tid})\n"
                f"• 校验状态：{outcome.diff_note}",
                border_style="cyan",
            )
        )
        if outcome.ok:
            console.print(f"[bold green]✅ {outcome.message}[/bold green]")
            return True
        console.print(f"[bold red]⚠ {outcome.message}[/bold red]")
        return False


async def compare_playlist_workflow(
    settings: Settings,
    *,
    playlist_selector: str,
    override_provider: AIProviderMode | None = None,
    shuffle_seed: int = 42,
    lock_specs: Sequence[str] = (),
    include_lyric: bool = True,
    console: Console,
) -> dict[SortMode, SortResult]:
    """Fetch a playlist ONCE, enrich/hit cache ONCE, and compare all 6 full-playlist modes side-by-side."""
    settings.ensure_local_dirs()
    cred = await _require_credential(settings, console)
    provider = create_provider(settings, override_mode=override_provider)

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        playlists = await client.list_created_playlists()
        target_pl = select_playlist(playlists, playlist_selector)
        detail_resp, songs = await client.get_playlist_all_songs(
            songlist_id=target_pl.id, dirid=target_pl.dirid
        )
        if not songs:
            raise RuntimeError("该歌单目前为空，无法对比排序模式。")

        tracks = [TrackMeta.from_song(s) for s in songs]
        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            db.save_playlist_tracks_cache(
                dirid=target_pl.dirid,
                tid=target_pl.id,
                title=target_pl.title,
                declared_total=detail_resp.total,
                tracks=[t.to_dict() for t in tracks],
                cloud_update_time=target_pl.update_time,
            )
            ordered_natives, ordered_profiles, _, _, _ = await _enrich_with_rich_progress(
                client=client,
                songs=songs,
                tracks=tracks,
                db=db,
                provider=provider,
                refresh_native=False,
                refresh_ai=False,
                include_lyric=include_lyric,
                console=console,
            )

    sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)
    locked_positions = parse_lock_specs(lock_specs, len(songs)) if lock_specs else {}
    results: dict[SortMode, SortResult] = {}
    for mode in FULL_COMPARE_MODES:
        results[mode] = sort_playlist(
            ordered_natives,
            ordered_profiles,
            mode=mode,
            shuffle_seed=shuffle_seed if mode == SortMode.SMART_SHUFFLE else None,
            locked_positions=locked_positions,
            precomputed_sim=sim,
        )

    table = Table(
        title=f"单次读取全模式速览对比 · 歌单「{target_pl.title}」(dir:{target_pl.dirid}, {len(songs)} 首)",
        show_lines=True,
    )
    table.add_column("模式", style="cyan bold", max_width=22)
    table.add_column("流畅度 (原→新)", justify="right", width=18)
    table.add_column("最弱接缝", justify="right", width=14)
    table.add_column("能量走势", width=18)
    table.add_column("曲序骨架（开场 → 中段 → 收尾）", max_width=40)

    for mode in FULL_COMPARE_MODES:
        res = results[mode]
        delta_pct = (
            ((res.score_after - res.score_before) / res.score_before * 100.0)
            if res.score_before > 1e-6
            else 0.0
        )
        color = "green" if res.score_after >= res.score_before else "yellow"
        after_profiles = [ordered_profiles[i] for i in res.ordered_indices]
        head = songs[res.ordered_indices[0]].name
        mid = songs[res.ordered_indices[len(songs) // 2]].name
        tail = songs[res.ordered_indices[-1]].name
        extra = ""
        if res.block_labels is not None:
            block_counts = [
                sum(1 for b in res.block_labels if b == bid)
                for bid in sorted(set(res.block_labels))
            ]
            extra = f"\n[dim]分块大小：{' / '.join(str(c) for c in block_counts)}[/dim]"

        table.add_row(
            f"{mode.value}\n[dim]{MODE_LABELS[mode]}[/dim]",
            f"{res.score_before:.3f} → [{color}]{res.score_after:.3f}[/{color}]\n[{color}]({delta_pct:+.1f}%)[/{color}]",
            f"{res.min_seam_before:.3f} → [bold]{res.min_seam_after:.3f}[/bold]",
            f"[magenta]{_energy_sparkline(after_profiles)}[/magenta]",
            f"1. {head}\n…  {mid}\n{len(songs)}. {tail}{extra}",
        )

    console.print(table)
    console.print(
        f"[dim]选定任一模式后执行 `qmss sort dir:{target_pl.dirid} --mode <模式名> --apply` 即可安全同步。[/dim]"
    )
    return results


async def health_playlist_workflow(
    settings: Settings,
    *,
    playlist_selector: str,
    override_provider: AIProviderMode | None = None,
    console: Console,
) -> dict[str, object]:
    """Read-only CLI playlist health check powered by shared `services.analyze_playlist_health`."""
    settings.ensure_local_dirs()
    cred = await _require_credential(settings, console)
    provider = create_provider(settings, override_mode=override_provider)

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        playlists = await client.list_created_playlists()
        target_pl = select_playlist(playlists, playlist_selector)
        detail_resp, songs = await client.get_playlist_all_songs(
            songlist_id=target_pl.id, dirid=target_pl.dirid
        )
        if not songs:
            raise RuntimeError("该歌单目前为空，无法体检。")

        tracks = [TrackMeta.from_song(s) for s in songs]
        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            db.save_playlist_tracks_cache(
                dirid=target_pl.dirid,
                tid=target_pl.id,
                title=target_pl.title,
                declared_total=detail_resp.total,
                tracks=[t.to_dict() for t in tracks],
                cloud_update_time=target_pl.update_time,
            )
            ordered_natives, ordered_profiles, _, _, _ = await _enrich_with_rich_progress(
                client=client,
                songs=songs,
                tracks=tracks,
                db=db,
                provider=provider,
                refresh_native=False,
                refresh_ai=False,
                include_lyric=True,
                console=console,
            )

    sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)
    report = analyze_playlist_health(
        dirid=target_pl.dirid,
        title=target_pl.title,
        tracks=tracks,
        natives=ordered_natives,
        profiles=ordered_profiles,
        sim=sim,
    )

    grade_color = "green" if report["health_grade"] == "非常健康" else "yellow"
    console.print(
        Panel.fit(
            f"[bold cyan]歌单体检：{report['title']}[/bold cyan]（共 {report['total_tracks']} 首，"
            f"原唱 {report['original_count']}/{report['total_tracks']}）\n"
            f"• 体检评级：[bold {grade_color}]{report['health_grade']}[/bold {grade_color}]\n"
            f"• 结论：{report['summary_text']}\n"
            f"• 完全重复 {len(report['exact_duplicates'])} | 同名多版本 {len(report['title_duplicates'])} | "
            f"非原唱 {report['non_original_count']} | 风格离群 {len(report['outlier_tracks'])}",
            title="歌单健康体检报告（只读）",
            border_style=grade_color,
        )
    )

    if report["exact_duplicates"]:
        t_dup = Table(title="1. 完全重复曲目")
        t_dup.add_column("歌曲", style="bold")
        t_dup.add_column("歌手")
        t_dup.add_column("出现位次", style="yellow")
        for item in report["exact_duplicates"]:
            t_dup.add_row(
                item["title"],
                " / ".join(item["singers"]),
                "、".join(f"#{p}" for p in item["positions"]),
            )
        console.print(t_dup)

    if report["title_duplicates"]:
        t_td = Table(title="2. 同名不同版本")
        t_td.add_column("曲目组", style="bold")
        t_td.add_column("收录明细")
        for g in report["title_duplicates"]:
            details = "\n".join(
                f"#{e['pos']} {e['title']} [{e['version_label']}] - {'/'.join(e['singers'])}"
                for e in g["entries"]
            )
            t_td.add_row(g["display_title"], details)
        console.print(t_td)

    if report["non_original_tracks"]:
        t_no = Table(title="3. 非原唱版本清点")
        t_no.add_column("位次", justify="right", width=5)
        t_no.add_column("歌曲", style="bold")
        t_no.add_column("版本", style="yellow")
        t_no.add_column("歌手 / 专辑", style="dim")
        for item in report["non_original_tracks"]:
            t_no.add_row(
                f"#{item['pos']}",
                item["title"],
                item["version_label"],
                f"{'/'.join(item['singers'])} · {item['album'] or '-'}",
            )
        console.print(t_no)

    if report["outlier_tracks"]:
        t_out = Table(title="4. 风格离群曲目（契合度偏低）")
        t_out.add_column("位次", justify="right", width=5)
        t_out.add_column("歌曲", style="bold")
        t_out.add_column("契合度", justify="right", width=7)
        t_out.add_column("离群原因")
        for item in report["outlier_tracks"]:
            t_out.add_row(
                f"#{item['pos']}",
                f"{item['title']} - {'/'.join(item['singers'])}",
                f"{item['compatibility']:.3f}",
                item["reason"],
            )
        console.print(t_out)

    return report


async def diff_playlists_workflow(
    settings: Settings,
    *,
    show_all: bool = False,
    console: Console,
) -> list[dict[str, object]]:
    """Patrol tracked playlists with shared `(songnum, update_time)` fingerprint skip."""
    settings.ensure_local_dirs()
    cred = await _require_credential(settings, console)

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
            patrol = await patrol_playlists_diff(client, db)

    table = Table(
        title=(
            f"多歌单变更巡检报告 (Diff Engine · 指纹跳过 {patrol.skipped_count} 个未改动，"
            f"实读 {patrol.fetched_count} 个)"
        ),
        show_lines=False,
    )
    table.add_column("dirid", style="cyan", justify="right", width=6)
    table.add_column("歌单名称", style="bold", max_width=28)
    table.add_column("曲目数", justify="right", width=6)
    table.add_column("变更状态", max_width=32)
    table.add_column("建议操作", max_width=38)

    report_rows: list[dict[str, object]] = []
    for d in patrol.diffs:
        if d.status == "deleted":
            table.add_row(str(d.dirid), d.title, "-", "[red]云端已不存在[/red]", "-")
            continue
        if d.added_count or d.removed_count:
            status_parts = []
            if d.added_count:
                names = "、".join(d.added_titles[:3])
                more = f" 等{d.added_count}首" if d.added_count > 3 else ""
                status_parts.append(f"[green]+{d.added_count} 新歌[/green] ({names}{more})")
            if d.removed_count:
                status_parts.append(f"[yellow]-{d.removed_count} 移除[/yellow]")
            status_text = " / ".join(status_parts)
            suggestion = (
                f"qmss sort dir:{d.dirid} --mode incremental_insert"
                if d.added_count
                else "仅删歌，剩余顺序保持完好"
            )
        elif d.order_drifted:
            status_text = "[yellow]曲目未增删，顺序已在外部调整[/yellow]"
            suggestion = f"qmss sort dir:{d.dirid} --mode smooth_flow"
        else:
            status_text = "[green]无变化（已与上次同步一致）[/green]"
            suggestion = "无需操作"

        table.add_row(str(d.dirid), d.title, str(d.total), status_text, suggestion)
        report_rows.append(
            {
                "dirid": d.dirid,
                "title": d.title,
                "total": d.total,
                "added": d.added_count,
                "removed": d.removed_count,
                "tracked": True,
            }
        )

    if show_all:
        for pl in patrol.saved_catalog:
            if pl.dirid in tracked:
                continue
            table.add_row(
                str(pl.dirid),
                pl.title,
                str(pl.songnum),
                "[dim]尚未纳入基线跟踪[/dim]",
                f"qmss compare dir:{pl.dirid}",
            )

    console.print(table)
    return report_rows
