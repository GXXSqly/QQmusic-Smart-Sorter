"""Phase 0 end-to-end protocol verification workflow.

Guarantees:
1. NEVER modifies or reads the contents of any existing user playlist.
2. Creates a brand-new temporary playlist prefixed with `[QMSS-Phase0-Test]`.
3. Populates 5~10 diverse public catalog tracks, probes native QQ Music signals
   (`get_detail`, `get_labels`, `get_similar_song`, plus native `Song.bpm`),
   tests `songlist.reorder_songs` (`SeqSonglist`), and reads back from cloud to verify.
4. Persists the temporary playlist metadata to `data/phase0_state.json` and deletes ONLY
   that exact temporary test playlist after user confirmation.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from qqmusic_api import Credential
from qqmusic_api.models.base import Song
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .auth import (
    KeyringCredentialStore,
    load_or_refresh_credential,
    parse_login_type,
    qr_login_interactive,
    summarize_credential,
)
from .config import Settings
from .qqmusic import (
    PHASE0_TEST_PLAYLIST_PREFIX,
    SafeQQMusicClient,
    SongNativeSignalReport,
    validate_test_playlist_deletion,
)
from .services import account_service

# Curated diverse catalog queries spanning genres, languages, and eras
DEFAULT_SAMPLE_QUERIES: tuple[str, ...] = (
    "晴天 周杰伦",
    "特别的人 方大同",
    "大风吹 草东没有派对",
    "光年之外 邓紫棋",
    "江南 林俊杰",
    "Yellow Coldplay",
    "Get Lucky Daft Punk",
    "Summer 久石让",
    "平凡之路 朴树",
    "红豆 王菲",
)


@dataclass(frozen=True)
class Phase0TempPlaylistState:
    """State persisted on disk so guarded cleanup can run safely in a separate step."""

    dirid: int
    tid: int
    name: str
    created_at: str
    musicid: int

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "dirid": self.dirid,
                    "tid": self.tid,
                    "name": self.name,
                    "created_at": self.created_at,
                    "musicid": self.musicid,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path) -> Phase0TempPlaylistState | None:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            dirid=int(data["dirid"]),
            tid=int(data["tid"]),
            name=str(data["name"]),
            created_at=str(data.get("created_at", "")),
            musicid=int(data.get("musicid", 0)),
        )


def build_distinct_reorder(songs: list[Song]) -> list[Song]:
    """Produce a deterministic derangement where every position changes (for n >= 2)."""
    if len(songs) <= 1:
        return list(songs)
    # Reverse the list; for odd length swap the fixed center element with index 0.
    reordered = list(reversed(songs))
    if len(reordered) % 2 == 1:
        mid = len(reordered) // 2
        reordered[0], reordered[mid] = reordered[mid], reordered[0]
    return reordered


def _format_song_label(song: Song) -> str:
    singers = "/".join(s.name for s in song.singer if s.name) or "未知歌手"
    return f"{song.name} - {singers}"


def _state_file(settings: Settings) -> Path:
    return settings.data_dir / "phase0_state.json"


async def _ensure_credential(
    settings: Settings,
    *,
    login_method: str | None,
    console: Console,
) -> Credential:
    store = KeyringCredentialStore(
        service_name=settings.keyring_service_name,
        account_name=settings.keyring_account_name,
    )
    db_path = settings.data_dir / "songs_profile.db"
    # Shared account service: a late validation never saves a stale refresh over a newer login.
    cred, _ = await account_service.validate_and_commit(
        db_path,
        store,
        lambda: load_or_refresh_credential(
            store,
            device_path=settings.device_cache_path,
            on_status=console.print,
            persist_refreshed=False,
        ),
        activate=False,
    )
    if cred is not None:
        summary = summarize_credential(cred)
        console.print(
            f"[green]已加载本机加密登录态[/green]：musicid={summary.musicid} "
            f"| 登录方式={summary.login_type_label} | encrypt_uin={summary.encrypt_uin_masked}"
        )
        return cred

    method = login_method
    if not method:
        console.print(
            "[yellow]未检测到有效本机登录凭证，需要先进行扫码登录（凭证将加密存入系统钥匙串）。[/yellow]"
        )
        method = console.input("请选择扫码方式 [bold](qq / wx / mobile)[/bold]，默认 qq: ").strip() or "qq"

    qr_type = parse_login_type(method)
    before = account_service.snapshot(db_path, store)
    cred = await qr_login_interactive(qr_type, store=None, on_status=console.print)
    account_service.save_new_login(db_path, store, cred, before)
    summary = summarize_credential(cred)
    console.print(
        f"[green]扫码登录成功！[/green] musicid={summary.musicid} "
        f"| 登录方式={summary.login_type_label}"
    )
    return cred


async def _collect_sample_songs(
    client: SafeQQMusicClient,
    count: int,
    console: Console,
) -> list[Song]:
    """Collect `count` distinct catalog tracks via public search (zero touch on user playlists)."""
    collected: list[Song] = []
    seen_ids: set[int] = set()

    for query in DEFAULT_SAMPLE_QUERIES:
        if len(collected) >= count:
            break
        results = await client.search_songs(query, num=3)
        picked = next(
            (s for s in results if s.id > 0 and s.id not in seen_ids),
            None,
        )
        if picked is not None:
            seen_ids.add(picked.id)
            collected.append(picked)
            console.print(
                f"  [dim]选曲 {len(collected)}/{count}:[/dim] "
                f"{_format_song_label(picked)} (id={picked.id}, type={picked.type})"
            )

    if len(collected) < 5:
        raise RuntimeError(f"从公开曲库仅收集到 {len(collected)} 首有效测试歌曲（至少需要 5 首）。")
    return collected


def _render_native_signal_table(reports: list[SongNativeSignalReport], console: Console) -> None:
    table = Table(
        title="Phase 0 原生音乐信号实测结果 (get_detail / get_labels / get_similar_song)",
        show_lines=True,
    )
    table.add_column("#", style="cyan", justify="right", width=3)
    table.add_column("歌曲", style="bold", max_width=26)
    table.add_column("BPM", justify="right", width=5)
    table.add_column("流派 / 语种 / 年代", max_width=24)
    table.add_column("官方标签 (get_labels)", max_width=26)
    table.add_column("相似歌曲 (get_similar_song)", max_width=32)

    for idx, r in enumerate(reports, start=1):
        singer_str = "/".join(r.singers[:2]) if r.singers else "未知"
        meta_parts = [
            "/".join(r.genres) or "-",
            "/".join(r.languages) or "-",
            "/".join(r.pub_times) or "-",
        ]
        labels_text = "、".join(r.official_labels[:6]) if r.official_labels else "(空)"
        sim_text = f"共 {r.similar_songs_count} 首"
        if r.similar_song_samples:
            sim_text += "\n" + " / ".join(r.similar_song_samples[:2])
        if r.errors:
            sim_text += f"\n[red]错误: {'; '.join(r.errors)}[/red]"

        table.add_row(
            str(idx),
            f"{r.title}\n[dim]{singer_str}[/dim]",
            str(r.bpm_from_track or "-"),
            "\n".join(meta_parts),
            labels_text,
            sim_text,
        )

    console.print(table)


def _render_reorder_comparison(
    before_songs: list[Song],
    target_songs: list[Song],
    after_songs: list[Song],
    console: Console,
) -> None:
    table = Table(title="Phase 0 SeqSonglist 原地重排前后对比校验", show_lines=False)
    table.add_column("位次", style="cyan", justify="right", width=4)
    table.add_column("排序前 (云端原顺序)", max_width=32)
    table.add_column("期望新顺序 (提交给 SeqSonglist)", max_width=32)
    table.add_column("排序后 (云端回读实测)", max_width=32)
    table.add_column("一致?", justify="center", width=6)

    max_len = max(len(before_songs), len(target_songs), len(after_songs))
    for i in range(max_len):
        b = _format_song_label(before_songs[i]) if i < len(before_songs) else "-"
        t = _format_song_label(target_songs[i]) if i < len(target_songs) else "-"
        a = _format_song_label(after_songs[i]) if i < len(after_songs) else "-"
        matched = (
            i < len(target_songs)
            and i < len(after_songs)
            and target_songs[i].id == after_songs[i].id
        )
        mark = "[green]PASS[/green]" if matched else "[red]DIFF[/red]"
        table.add_row(str(i + 1), b, t, a, mark)

    console.print(table)


async def run_phase0_verification(
    settings: Settings,
    *,
    song_count: int = 8,
    login_method: str | None = None,
    prompt_delete: bool = True,
    auto_delete: bool = False,
    console: Console | None = None,
) -> bool:
    """Execute end-to-end Phase 0 verification on an isolated temporary test playlist."""
    console = console or Console()
    song_count = max(5, min(10, song_count))
    settings.ensure_local_dirs()

    console.print(
        Panel.fit(
            "[bold cyan]QQmusic-Smart-Sorter · Phase 0 协议安全验真[/bold cyan]\n"
            "• 绝不触碰你现有的任何真实歌单\n"
            f"• 仅在当前账号下新建临时测试歌单（前缀 [bold]{PHASE0_TEST_PLAYLIST_PREFIX}[/bold]）\n"
            "• 端到端验证：原生流派/标签/相似歌曲读取 + SeqSonglist 原地重排 + 云端回读校验",
            border_style="cyan",
        )
    )

    # Guard against leftover previous test playlist
    existing_state = Phase0TempPlaylistState.load(_state_file(settings))
    if existing_state is not None:
        console.print(
            f"[yellow]提示：检测到上一次未清理的测试歌单记录："
            f"{existing_state.name} (dirid={existing_state.dirid}, tid={existing_state.tid})[/yellow]"
        )

    cred = await _ensure_credential(settings, login_method=login_method, console=console)

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        # 1) Pick 5~10 diverse songs from public search
        console.print(f"\n[bold][1/5] 从公开曲库选取 {song_count} 首多风格测试歌曲（不读取任何真实歌单）...[/bold]")
        sample_songs = await _collect_sample_songs(client, song_count, console)

        # 2) Create isolated temp test playlist
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        temp_name = f"{PHASE0_TEST_PLAYLIST_PREFIX} {timestamp}"
        console.print(f"\n[bold][2/5] 新建临时测试歌单：{temp_name}[/bold]")
        created = await client.create_playlist(temp_name)
        state = Phase0TempPlaylistState(
            dirid=created.dirid,
            tid=created.id,
            name=created.name or temp_name,
            created_at=timestamp,
            musicid=cred.musicid,
        )
        state.save(_state_file(settings))
        console.print(
            f"  [green]创建成功[/green]：dirid={state.dirid}, tid={state.tid}, name={state.name}"
        )

        # 3) Add sample songs & read back initial order
        console.print(f"\n[bold][3/5] 向临时测试歌单写入 {len(sample_songs)} 首歌曲并回读初始顺序...[/bold]")
        add_pairs = [(s.id, s.type) for s in sample_songs]
        add_ok = await client.add_songs(dirid=state.dirid, song_info=add_pairs, tid=state.tid)
        console.print(f"  add_songs 返回：{add_ok}")
        if not add_ok:
            raise RuntimeError("向临时测试歌单添加歌曲失败（add_songs 返回 False）。")

        # Brief wait for cloud eventual consistency before first read-back
        before_songs: list[Song] = []
        for attempt in range(3):
            await asyncio.sleep(1.5)
            _, before_songs = await client.get_playlist_all_songs(
                songlist_id=state.tid,
                dirid=state.dirid,
            )
            if len(before_songs) == len(sample_songs):
                break
            console.print(
                f"  [dim]等待云端同步中 ({attempt + 1}/3)：当前读到 {len(before_songs)}/{len(sample_songs)} 首...[/dim]"
            )

        if len(before_songs) != len(sample_songs):
            console.print(
                f"  [yellow]注意：写入 {len(sample_songs)} 首，回读到 {len(before_songs)} 首（继续使用回读全量集合测试重排）。[/yellow]"
            )
        else:
            console.print(f"  [green]回读一致[/green]：共 {len(before_songs)} 首歌曲。")

        # 4) Probe native features (detail / labels / similar_song)
        console.print(
            f"\n[bold][4/5] 实测读取全部 {len(before_songs)} 首歌曲的流派 / 官方标签 / 相似歌曲图谱...[/bold]"
        )
        reports: list[SongNativeSignalReport] = []
        for song in before_songs:
            reports.append(await client.probe_song_native_signals(song))
        _render_native_signal_table(reports, console)

        # 5) Test in-place reorder via SeqSonglist + read-back verification
        console.print("\n[bold][5/5] 实测 songlist.reorder_songs (SeqSonglist) 原地重排并回读校验...[/bold]")
        target_songs = build_distinct_reorder(before_songs)
        current_pairs = [(s.id, s.type) for s in before_songs]
        target_pairs = [(s.id, s.type) for s in target_songs]

        reorder_ok = await client.reorder_songs_safe(
            dirid=state.dirid,
            tid=state.tid,
            current_songs=current_pairs,
            target_songs=target_pairs,
        )
        console.print(f"  reorder_songs (SeqSonglist) 接口返回：{reorder_ok}")

        await asyncio.sleep(1.5)
        _, after_songs = await client.get_playlist_all_songs(
            songlist_id=state.tid,
            dirid=state.dirid,
        )
        _render_reorder_comparison(before_songs, target_songs, after_songs, console)

        before_ids = [s.id for s in before_songs]
        target_ids = [s.id for s in target_songs]
        after_ids = [s.id for s in after_songs]

        exact_order_match = after_ids == target_ids
        same_song_set = sorted(after_ids) == sorted(before_ids)
        actually_changed = after_ids != before_ids

        if reorder_ok and exact_order_match and same_song_set and actually_changed:
            console.print(
                Panel.fit(
                    "[bold green]✅ Phase 0 协议验真通过！[/bold green]\n"
                    "• `songlist.reorder_songs` (`SeqSonglist`) 原地重排生效且云端回读 100% 顺序一致！\n"
                    "• 无丢歌、无重复、原生流派/标签/相似歌曲与 BPM 信号可读。\n"
                    f"• 请现在打开你的手机或电脑 QQ 音乐 App，刷新自建歌单查看：\n"
                    f"  [bold cyan]{state.name}[/bold cyan] (dirid={state.dirid}, tid={state.tid})",
                    border_style="green",
                )
            )
            verified_ok = True
        else:
            console.print(
                Panel.fit(
                    "[bold red]⚠ Phase 0 原地重排校验未完全匹配！[/bold red]\n"
                    f"• reorder_ok={reorder_ok}, exact_order_match={exact_order_match}, "
                    f"same_song_set={same_song_set}, actually_changed={actually_changed}\n"
                    f"• 临时歌单保留供排查：[bold]{state.name}[/bold] (dirid={state.dirid}, tid={state.tid})\n"
                    "• 如需降级方案，Phase 1 可无缝采用“镜像排序歌单”写回路径。",
                    border_style="red",
                )
            )
            verified_ok = False

        # Cleanup handling
        if auto_delete:
            await _perform_guarded_delete(client, state, _state_file(settings), console)
        elif prompt_delete:
            answer = console.input(
                "\n请在 QQ 音乐 App 中确认上述临时测试歌单顺序后，输入 [bold green]y[/bold green] "
                "自动删除该临时测试歌单（输入其他键暂时保留）: "
            ).strip().lower()
            if answer in {"y", "yes"}:
                await _perform_guarded_delete(client, state, _state_file(settings), console)
            else:
                console.print(
                    "[yellow]已按你的选择暂时保留该临时测试歌单。确认检查完毕后，运行以下命令即可自动安全删除：[/yellow]\n"
                    "  [bold].\\.venv\\Scripts\\python.exe scripts\\verify_phase0.py --cleanup[/bold]"
                )
        else:
            console.print(
                "\n[cyan]临时测试歌单已保留供你在 QQ 音乐 App 中查看验证。[/cyan]\n"
                "确认无误后，可随时运行自动删除命令（仅删除本临时测试歌单）：\n"
                "  [bold].\\.venv\\Scripts\\python.exe scripts\\verify_phase0.py --cleanup[/bold]"
            )

        return verified_ok


async def _perform_guarded_delete(
    client: SafeQQMusicClient,
    state: Phase0TempPlaylistState,
    state_path: Path,
    console: Console,
) -> bool:
    validate_test_playlist_deletion(
        dirid=state.dirid,
        playlist_name=state.name,
        required_prefix=PHASE0_TEST_PLAYLIST_PREFIX,
    )
    console.print(
        f"\n[bold]正在安全删除临时测试歌单：{state.name} (dirid={state.dirid})...[/bold]"
    )
    del_resp = await client.delete_test_playlist_guarded(
        dirid=state.dirid,
        playlist_name=state.name,
        required_prefix=PHASE0_TEST_PLAYLIST_PREFIX,
    )
    await asyncio.sleep(1.0)
    playlists = await client.list_created_playlists()
    still_exists = any(p.dirid == state.dirid for p in playlists)

    if del_resp.retCode == 0 and not still_exists:
        if state_path.exists():
            state_path.unlink()
        console.print(
            f"[bold green]✅ 临时测试歌单已删除并回查确认消失[/bold green]（dirid={state.dirid}）。"
        )
        return True

    console.print(
        f"[yellow]删除返回 retCode={del_resp.retCode}，回查是否仍存在={still_exists}。[/yellow]"
    )
    return False


async def cleanup_last_phase0_playlist(
    settings: Settings,
    *,
    console: Console | None = None,
) -> bool:
    """Delete the temporary test playlist recorded in `data/phase0_state.json`."""
    console = console or Console()
    state_path = _state_file(settings)
    state = Phase0TempPlaylistState.load(state_path)
    if state is None:
        console.print("[yellow]未找到待清理的 Phase 0 临时测试歌单记录（data/phase0_state.json 不存在）。[/yellow]")
        return False

    store = KeyringCredentialStore(
        service_name=settings.keyring_service_name,
        account_name=settings.keyring_account_name,
    )
    cred, _ = await account_service.validate_and_commit(
        settings.data_dir / "songs_profile.db",
        store,
        lambda: load_or_refresh_credential(
            store,
            device_path=settings.device_cache_path,
            on_status=console.print,
            persist_refreshed=False,
        ),
        activate=False,
    )
    if cred is None:
        raise RuntimeError("未检测到有效登录态，请先运行 `qmss login` 后再执行清理。")

    async with SafeQQMusicClient(
        cred,
        delay_min=settings.request_delay_min,
        delay_max=settings.request_delay_max,
        device_path=settings.device_cache_path,
    ) as client:
        return await _perform_guarded_delete(client, state, state_path, console)
