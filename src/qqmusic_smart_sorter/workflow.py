"""End-to-end Phase 1 workflows: playlist listing, cached enrichment, sorting, safe apply & undo."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from qqmusic_api import Credential
from qqmusic_api.models.base import Song
from qqmusic_api.models.user import UserPlaylistSummary
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.table import Table

from .auth import KeyringCredentialStore, load_or_refresh_credential
from .config import AIProviderMode, Settings, SortMode
from .providers import SongMusicProfile, SongNativeFeatures, create_provider
from .qqmusic import SafeQQMusicClient
from .sorting import SortResult, compute_fusion_similarity_matrix, sort_playlist
from .storage import PlaylistSnapshot, SnapshotManager, SnapshotSongEntry, SongCacheDB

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


def _song_to_snapshot_entry(song: Song) -> SnapshotSongEntry:
    return SnapshotSongEntry(
        song_id=song.id,
        song_type=song.type,
        song_mid=song.mid,
        title=song.name,
        singers=[s.name for s in song.singer if s.name],
    )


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
        raise RuntimeError("未检测到有效本机登录态，请先运行 `qmss login --method wx`（或 qq/mobile）。")
    return cred


def _select_playlist(
    playlists: Sequence[UserPlaylistSummary],
    selector: str,
) -> UserPlaylistSummary:
    needle = selector.strip()
    if not needle:
        raise ValueError("请指定歌单名称或 dirid（可先运行 `qmss playlists` 查看）。")

    # Explicit dirid prefix: `dir:54` or `#54`
    if needle.lower().startswith("dir:") or needle.startswith("#"):
        raw_id = needle[4:] if needle.lower().startswith("dir:") else needle[1:]
        if not raw_id.strip().isdigit():
            raise ValueError(f"无效的 dirid 指定格式：'{selector}'，示例：`dir:54`。")
        target_dirid = int(raw_id.strip())
        for pl in playlists:
            if pl.dirid == target_dirid:
                return pl
        raise ValueError(f"未找到 dirid={target_dirid} 的自建歌单。")

    # Purely numeric input: guard against collision between a playlist's dirid and another playlist's numeric title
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

    # Exact title match (case-insensitive)
    exact = [pl for pl in playlists if pl.title.strip().lower() == needle.lower()]
    if len(exact) == 1:
        return exact[0]

    # Substring match
    partial = [pl for pl in playlists if needle.lower() in pl.title.strip().lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        names = "、".join(f"「{p.title}」(dir:{p.dirid})" for p in partial[:6])
        raise ValueError(f"关键词 '{selector}' 匹配到多个歌单：{names}，请改用 `dir:<dirid>` 精确指定。")

    raise ValueError(f"未找到匹配 '{selector}' 的自建歌单，请先运行 `qmss playlists` 查看列表。")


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

    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        cache_stats = db.stats()
        table = Table(title="你的 QQ 音乐自建歌单（只读巡检）", show_lines=False)
        table.add_column("dirid", style="cyan", justify="right", width=6)
        table.add_column("歌单名称", style="bold", max_width=38)
        table.add_column("曲目数", justify="right", width=6)
        table.add_column("tid", style="dim", justify="right", width=12)
        table.add_column("上次同步基线", style="dim", max_width=22)

        for pl in playlists:
            if pl.invalid:
                continue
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
    console: Console,
) -> SortResult:
    """Full Phase 1 sort pipeline: fetch -> cached native/AI enrichment -> sort -> dry-run/apply."""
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
        target_pl = _select_playlist(playlists, playlist_selector)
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

        song_ids = [s.id for s in songs]

        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            # 1) Native features (SQLite global cache)
            native_map = {} if refresh_native else db.get_native_map(song_ids)
            missing_native_songs = [s for s in songs if s.id not in native_map]
            native_cache_hits = len(songs) - len(missing_native_songs)

            if missing_native_songs:
                console.print(
                    f"本地缓存命中 {native_cache_hits}/{len(songs)} 首，"
                    f"正在限速拉取剩余 {len(missing_native_songs)} 首歌曲的原生信号（每首歌终身只查一次）..."
                )
                with Progress(
                    SpinnerColumn(),
                    TextColumn("[progress.description]{task.description}"),
                    BarColumn(),
                    TaskProgressColumn(),
                    console=console,
                ) as progress:
                    task_id = progress.add_task("拉取 QQ 音乐原生信号", total=len(missing_native_songs))
                    fetched_batch: list[SongNativeFeatures] = []
                    degraded_native_count = 0
                    for s in missing_native_songs:
                        feat = await client.fetch_song_native_features(
                            s,
                            include_related_playlists=True,
                            include_lyric=include_lyric,
                        )
                        native_map[s.id] = feat
                        if feat.fetch_degraded:
                            degraded_native_count += 1
                        else:
                            fetched_batch.append(feat)
                        # Persist incrementally every 5 tracks so interrupted runs never lose work
                        if len(fetched_batch) >= 5:
                            db.upsert_native(fetched_batch)
                            fetched_batch.clear()
                        progress.advance(task_id)
                    if fetched_batch:
                        db.upsert_native(fetched_batch)
                    if degraded_native_count > 0:
                        console.print(
                            f"[yellow]⚠ 有 {degraded_native_count} 首歌曲的原生信号抓取遇到瞬时网络/限流异常，"
                            "已跳过写入永久缓存，下次运行时将自动重试补齐。[/yellow]"
                        )

            ordered_natives = [native_map[s.id] for s in songs]

            # 2) AI / Native music profiles + semantic embeddings (SQLite cached by provider_key)
            provider_key = provider.cache_key
            profile_map = {} if refresh_ai else db.get_profile_map(song_ids, provider_key)
            missing_ai_natives = [
                native_map[sid]
                for sid in dict.fromkeys(song_ids)
                if sid not in profile_map
            ]
            ai_cache_hits = len(songs) - len(missing_ai_natives)

            if missing_ai_natives:
                console.print(
                    f"正在调用 [bold cyan]{provider_key}[/bold cyan] 为 {len(missing_ai_natives)} 首未缓存歌曲"
                    "生成结构化音乐画像与语义向量（脱敏文本元数据，绝不发送 Cookie）..."
                )
                new_profiles = await provider.enrich_profiles(missing_ai_natives)
                cacheable_profiles = [
                    p for p in new_profiles if not native_map[p.song_id].fetch_degraded
                ]
                db.upsert_profiles(cacheable_profiles, provider_key)
                for prof in new_profiles:
                    profile_map[prof.song_id] = prof

            ordered_profiles = [profile_map[s.id] for s in songs]

            # 3) Resolve historical baseline for incremental_insert if needed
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

            # 4) Deterministic local mathematical sort
            locked_positions = parse_lock_specs(lock_specs, len(songs)) if lock_specs else {}
            result = sort_playlist(
                ordered_natives,
                ordered_profiles,
                mode=mode,
                anchor_song_ids=anchor_song_ids,
                new_top_count=new_top_count,
                shuffle_seed=shuffle_seed,
                locked_positions=locked_positions,
            )

            _render_sort_preview(
                playlist_title=target_pl.title,
                dirid=target_pl.dirid,
                songs=songs,
                natives=ordered_natives,
                profiles=ordered_profiles,
                result=result,
                provider_key=provider_key,
                native_cache_hits=native_cache_hits,
                ai_cache_hits=ai_cache_hits,
                console=console,
            )

            reordered_songs = [songs[i] for i in result.ordered_indices]
            changed = [s.id for s in reordered_songs] != [s.id for s in songs]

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

            if not changed:
                console.print("[green]歌单当前顺序与计算结果完全一致，无需调用云端写接口。[/green]")
                db.save_playlist_state(
                    dirid=target_pl.dirid,
                    tid=target_pl.id,
                    title=target_pl.title,
                    song_ids=[s.id for s in songs],
                )
                return result

            # 5) Mandatory Safety Guardrails before write-back
            snap_mgr = SnapshotManager(settings.snapshot_dir)
            snapshot, snap_path = snap_mgr.create_snapshot(
                dirid=target_pl.dirid,
                tid=target_pl.id,
                playlist_title=target_pl.title,
                mode=mode.value,
                provider_key=provider_key,
                before_songs=[_song_to_snapshot_entry(s) for s in songs],
                after_songs=[_song_to_snapshot_entry(s) for s in reordered_songs],
                score_before=result.score_before,
                score_after=result.score_after,
            )
            console.print(f"[green]已自动保存原始顺序快照：[/green]{snap_path}")

            current_pairs = [(s.id, s.type) for s in songs]
            target_pairs = [(s.id, s.type) for s in reordered_songs]
            ok = await client.reorder_songs_safe(
                dirid=target_pl.dirid,
                tid=target_pl.id,
                current_songs=current_pairs,
                target_songs=target_pairs,
            )
            if not ok:
                raise RuntimeError(
                    f"SeqSonglist 返回 False，云端未确认重排成功（快照已保留：{snapshot.snapshot_id}）。"
                )

            # 6) Cloud read-back verification
            await asyncio.sleep(1.5)
            _, verified_songs = await client.get_playlist_all_songs(
                songlist_id=target_pl.id,
                dirid=target_pl.dirid,
            )
            expected_ids = [s.id for s in reordered_songs]
            actual_ids = [s.id for s in verified_songs]
            if actual_ids != expected_ids:
                console.print(
                    "[bold red]⚠ 云端回读顺序与期望存在差异！[/bold red]"
                    f"（如需还原，请立即运行：`qmss undo {snapshot.snapshot_id} --apply`）"
                )
            else:
                db.save_playlist_state(
                    dirid=target_pl.dirid,
                    tid=target_pl.id,
                    title=target_pl.title,
                    song_ids=actual_ids,
                )
                console.print(
                    Panel.fit(
                        f"[bold green]✅ 云端原地重排同步成功并回读验证一致（{len(actual_ids)}/{len(expected_ids)}）！[/bold green]\n"
                        f"• 手机/电脑 QQ 音乐官方 App 刷新歌单「{target_pl.title}」即可生效。\n"
                        f"• 如需随时一键恢复原顺序，执行：\n"
                        f"  [bold].\\.venv\\Scripts\\qmss.exe undo {snapshot.snapshot_id} --apply[/bold]",
                        border_style="green",
                    )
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
    """Restore a playlist to its exact pre-sort order from a saved JSON snapshot."""
    mgr = SnapshotManager(settings.snapshot_dir)
    snapshot = mgr.load_snapshot(snapshot_id)
    cred = await _require_credential(settings, console)

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        _, current_songs = await client.get_playlist_all_songs(
            songlist_id=snapshot.tid,
            dirid=snapshot.dirid,
        )
        current_pairs = [(s.id, s.type) for s in current_songs]
        snap_pairs = [e.as_pair() for e in snapshot.before_songs]

        current_by_id: dict[int, list[Song]] = {}
        for s in current_songs:
            current_by_id.setdefault(s.id, []).append(s)

        if sorted(current_pairs) == sorted(snap_pairs):
            restore_pairs = snap_pairs
            diff_note = "云端曲目集合与快照 100% 一致，可无损恢复原顺序。"
        else:
            snap_id_set = {e.song_id for e in snapshot.before_songs}
            cur_id_set = {s.id for s in current_songs}
            added_cnt = len(cur_id_set - snap_id_set)
            removed_cnt = len(snap_id_set - cur_id_set)
            if not allow_diff:
                raise RuntimeError(
                    f"自快照创建以来，歌单曲目已发生增删（新增 {added_cnt} 首、移除 {removed_cnt} 首）。"
                    "为避免异常，已中止自动回滚；若确认仅恢复尚存老歌顺序并保留新歌在顶部，请追加 `--allow-diff`。"
                )
            # Keep newly added songs at top, then restore surviving snapshot tracks in exact order
            used_ids: dict[int, int] = {}
            restored_surviving: list[tuple[int, int]] = []
            for entry in snapshot.before_songs:
                matches = current_by_id.get(entry.song_id, [])
                used = used_ids.get(entry.song_id, 0)
                if used < len(matches):
                    s = matches[used]
                    restored_surviving.append((s.id, s.type))
                    used_ids[entry.song_id] = used + 1

            added_pairs: list[tuple[int, int]] = []
            for s in current_songs:
                used = used_ids.get(s.id, 0)
                if used > 0:
                    used_ids[s.id] = used - 1
                else:
                    added_pairs.append((s.id, s.type))

            restore_pairs = added_pairs + restored_surviving
            diff_note = (
                f"已启用 --allow-diff：保留 {len(added_pairs)} 首新增曲目在顶部，"
                f"按快照恢复其余 {len(restored_surviving)} 首曲目顺序。"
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

        if not apply:
            console.print(
                "[yellow]当前为 --dry-run 预演，未修改云端。确认回滚请追加 `--apply`：[/yellow]\n"
                f"  [bold].\\.venv\\Scripts\\qmss.exe undo {snapshot.snapshot_id} --apply[/bold]"
            )
            return True

        ok = await client.reorder_songs_safe(
            dirid=snapshot.dirid,
            tid=snapshot.tid,
            current_songs=current_pairs,
            target_songs=restore_pairs,
        )
        if not ok:
            raise RuntimeError("SeqSonglist 回滚返回 False。")

        await asyncio.sleep(1.5)
        _, verified_songs = await client.get_playlist_all_songs(
            songlist_id=snapshot.tid,
            dirid=snapshot.dirid,
        )
        actual_ids = [s.id for s in verified_songs]
        expected_ids = [pair[0] for pair in restore_pairs]
        if actual_ids == expected_ids:
            with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
                db.save_playlist_state(
                    dirid=snapshot.dirid,
                    tid=snapshot.tid,
                    title=snapshot.playlist_title,
                    song_ids=actual_ids,
                )
            console.print(
                f"[bold green]✅ 已成功还原歌单「{snapshot.playlist_title}」至快照顺序并回读验证一致！[/bold green]"
            )
            return True

        console.print("[bold red]⚠ 回滚后云端回读顺序未完全匹配，请在 App 中核查。[/bold red]")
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
        target_pl = _select_playlist(playlists, playlist_selector)
        _, songs = await client.get_playlist_all_songs(songlist_id=target_pl.id, dirid=target_pl.dirid)
        if not songs:
            raise RuntimeError("该歌单目前为空，无法对比排序模式。")

        song_ids = [s.id for s in songs]
        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            native_map = db.get_native_map(song_ids)
            missing_native = [s for s in songs if s.id not in native_map]
            if missing_native:
                console.print(f"首次拉取 {len(missing_native)} 首未缓存歌曲的原生信号...")
                fetched: list[SongNativeFeatures] = []
                for s in missing_native:
                    feat = await client.fetch_song_native_features(
                        s,
                        include_related_playlists=True,
                        include_lyric=include_lyric,
                    )
                    native_map[s.id] = feat
                    fetched.append(feat)
                db.upsert_native(fetched)

            ordered_natives = [native_map[s.id] for s in songs]
            provider_key = provider.cache_key
            profile_map = db.get_profile_map(song_ids, provider_key)
            missing_ai = [
                native_map[sid]
                for sid in dict.fromkeys(song_ids)
                if sid not in profile_map
            ]
            if missing_ai:
                console.print(f"正在调用 {provider_key} 为 {len(missing_ai)} 首歌曲生成画像...")
                new_profiles = await provider.enrich_profiles(missing_ai)
                cacheable_profiles = [
                    p for p in new_profiles if not native_map[p.song_id].fetch_degraded
                ]
                db.upsert_profiles(cacheable_profiles, provider_key)
                for p in new_profiles:
                    profile_map[p.song_id] = p

            ordered_profiles = [profile_map[s.id] for s in songs]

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


async def diff_playlists_workflow(
    settings: Settings,
    *,
    show_all: bool = False,
    console: Console,
) -> list[dict[str, object]]:
    """Patrol tracked playlists against QQ Music cloud and report additions/deletions."""
    settings.ensure_local_dirs()
    cred = await _require_credential(settings, console)

    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        tracked = db.list_playlist_states()

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        playlists = await client.list_created_playlists()
        pl_by_dirid = {pl.dirid: pl for pl in playlists if not pl.invalid}

        report_rows: list[dict[str, object]] = []
        if not tracked and not show_all:
            console.print(
                "[yellow]目前还没有已同步基线的歌单（对任意歌单执行一次 `qmss sort ... --apply` 后会自动纳入巡检）。[/yellow]\n"
                "[dim]提示：可运行 `qmss diff --all` 或 `qmss playlists` 查看全部自建歌单。[/dim]"
            )
            return report_rows

        table = Table(title="多歌单变更巡检报告 (Diff Engine)", show_lines=False)
        table.add_column("dirid", style="cyan", justify="right", width=6)
        table.add_column("歌单名称", style="bold", max_width=28)
        table.add_column("曲目数", justify="right", width=6)
        table.add_column("变更状态", max_width=32)
        table.add_column("建议操作", max_width=38)

        for dirid, state in sorted(tracked.items()):
            pl = pl_by_dirid.get(dirid)
            if pl is None:
                table.add_row(str(dirid), state.title, "-", "[red]云端已不存在[/red]", "-")
                continue
            _, current_songs = await client.get_playlist_all_songs(songlist_id=pl.id, dirid=pl.dirid)
            cur_ids = [s.id for s in current_songs]
            old_set = set(state.song_ids)
            cur_set = set(cur_ids)
            added = [s for s in current_songs if s.id not in old_set]
            removed_cnt = len(old_set - cur_set)

            if added or removed_cnt:
                status_parts = []
                if added:
                    names = "、".join(s.name for s in added[:3])
                    more = f" 等{len(added)}首" if len(added) > 3 else ""
                    status_parts.append(f"[green]+{len(added)} 新歌[/green] ({names}{more})")
                if removed_cnt:
                    status_parts.append(f"[yellow]-{removed_cnt} 移除[/yellow]")
                status_text = " / ".join(status_parts)
                suggestion = (
                    f"qmss sort dir:{dirid} --mode incremental_insert"
                    if added
                    else "仅删歌，剩余顺序保持完好"
                )
            elif cur_ids != state.song_ids:
                status_text = "[yellow]曲目未增删，顺序已在外部调整[/yellow]"
                suggestion = f"qmss sort dir:{dirid} --mode smooth_flow"
            else:
                status_text = "[green]无变化（已与上次同步一致）[/green]"
                suggestion = "无需操作"

            table.add_row(str(dirid), pl.title, str(len(current_songs)), status_text, suggestion)
            report_rows.append(
                {
                    "dirid": dirid,
                    "title": pl.title,
                    "total": len(current_songs),
                    "added": len(added),
                    "removed": removed_cnt,
                    "tracked": True,
                }
            )

        if show_all:
            for pl in playlists:
                if pl.invalid or pl.dirid in tracked:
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
