"""Command-line interface (`qmss`) for QQmusic-Smart-Sorter."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from importlib import import_module
from typing import Annotated, Any, Literal

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import AIProviderMode, SortMode, get_settings

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "KeyringCredentialStore": (".auth", "KeyringCredentialStore"),
    "load_or_refresh_credential": (".auth", "load_or_refresh_credential"),
    "parse_login_type": (".auth", "parse_login_type"),
    "qr_login_interactive": (".auth", "qr_login_interactive"),
    "summarize_credential": (".auth", "summarize_credential"),
    "cleanup_last_phase0_playlist": (".phase0", "cleanup_last_phase0_playlist"),
    "run_phase0_verification": (".phase0", "run_phase0_verification"),
    "format_safe_upstream_error": (".providers", "format_safe_upstream_error"),
    "PlaylistSafetyError": (".domain", "PlaylistSafetyError"),
    "account_service": (".services", "account_service"),
    "SongCacheDB": (".storage", "SongCacheDB"),
    "check_ai_workflow": (".workflow", "check_ai_workflow"),
    "compare_playlist_workflow": (".workflow", "compare_playlist_workflow"),
    "diff_playlists_workflow": (".workflow", "diff_playlists_workflow"),
    "list_playlists_workflow": (".workflow", "list_playlists_workflow"),
    "list_snapshots_workflow": (".workflow", "list_snapshots_workflow"),
    "proof_playlist_workflow": (".workflow", "proof_playlist_workflow"),
    "recover_workflow": (".workflow", "recover_workflow"),
    "sort_playlist_workflow": (".workflow", "sort_playlist_workflow"),
    "undo_snapshot_workflow": (".workflow", "undo_snapshot_workflow"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    value = getattr(import_module(mod_name, __package__), attr_name)
    globals()[name] = value
    return value


def _lazy(name: str) -> Any:
    val = globals().get(name)
    return val if val is not None else __getattr__(name)


app = typer.Typer(
    name="qmss",
    help="QQmusic-Smart-Sorter: Safe AI-assisted & rule-based playlist sorter for QQ Music.",
    no_args_is_help=True,
)
console = Console()


def _build_store():
    settings = get_settings()
    return _lazy("KeyringCredentialStore")(
        service_name=settings.keyring_service_name,
        account_name=settings.keyring_account_name,
    )


@app.command()
def version() -> None:
    """Show package version and configured AI provider & model."""
    settings = get_settings()
    model_info = (
        f"{settings.gemini_model} + {settings.gemini_embedding_model}"
        if settings.ai_provider in {AIProviderMode.GEMINI_AI_STUDIO, AIProviderMode.GEMINI_VERTEX}
        else (settings.openai_model or "native")
    )
    console.print(
        f"qqmusic-smart-sorter v{__version__} "
        f"(provider={settings.ai_provider.value}, model={model_info})"
    )


@app.command()
def login(
    method: str = typer.Option(
        "wx",
        "--method",
        "-m",
        help="QR login method: wx (微信扫码), qq (QQ扫码), or mobile (QQ音乐手机App扫码).",
    ),
    no_open: bool = typer.Option(
        False,
        "--no-open",
        help="Do not automatically open the QR image in the OS image viewer.",
    ),
    timeout: float = typer.Option(
        180.0,
        "--timeout",
        help="Maximum seconds to wait for QR scan and confirmation.",
    ),
) -> None:
    """Log in to QQ Music via QR code and save the credential securely in OS keyring."""
    with _auth_error_boundary("登录失败"):
        acct_svc = _lazy("account_service")
        store = _build_store()
        db_path = get_settings().data_dir / "songs_profile.db"
        before = acct_svc.snapshot(db_path, store)
        qr_type = _lazy("parse_login_type")(method)
        cred = asyncio.run(
            _lazy("qr_login_interactive")(
                qr_type,
                store=None,
                open_viewer=not no_open,
                timeout_seconds=timeout,
                on_status=console.print,
            )
        )
        # Keyring write + generation bump + account switch share one short account mutex.
        acct_svc.save_new_login(db_path, store, cred, before)
        backend = store.backend_description()
        console.print(f"登录凭证已加密保存至本机系统钥匙串（{backend}），未写入任何明文文件。")
        summary = _lazy("summarize_credential")(cred)
    console.print(
        f"[bold green]登录成功！[/bold green] musicid={summary.musicid} "
        f"| 登录方式={summary.login_type_label} | 凭证存储={backend}"
    )


@contextmanager
def _auth_error_boundary(action: str):
    """One error boundary for auth commands: only reviewed fixed messages reach the terminal."""
    acct_svc = _lazy("account_service")
    try:
        yield
    except typer.Exit:
        raise
    except acct_svc.LoginChangedError as exc:
        console.print(str(exc), markup=False)
        raise typer.Exit(code=1) from None
    except Exception as exc:
        console.print(
            f"[bold red]{action}：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from None


@app.command()
def whoami() -> None:
    """Verify current credential stored in OS keyring (and auto-refresh if expired)."""
    with _auth_error_boundary("登录态校验失败"):
        settings = get_settings()
        store = _build_store()
        cred, _ = asyncio.run(
            _lazy("account_service").validate_and_commit(
                settings.data_dir / "songs_profile.db",
                store,
                lambda: _lazy("load_or_refresh_credential")(
                    store,
                    device_path=settings.device_cache_path,
                    on_status=console.print,
                    persist_refreshed=False,
                ),
                activate=False,
            )
        )
        if cred is None:
            console.print("[yellow]当前未登录或本机凭证已失效，请运行 `qmss login` 重新扫码登录。[/yellow]")
            raise typer.Exit(code=1)
        backend = store.backend_description()
        summary = _lazy("summarize_credential")(cred)
    table = Table(title="当前本机加密登录态（脱敏视图）", show_header=False)
    table.add_column("Field", style="cyan")
    table.add_column("Value")
    table.add_row("musicid", str(summary.musicid))
    table.add_row("encrypt_uin", summary.encrypt_uin_masked)
    table.add_row("登录方式", summary.login_type_label)
    table.add_row("在线校验", "[green]有效[/green]")
    table.add_row("存储后端", backend)
    console.print(table)


@app.command()
def logout() -> None:
    """Delete saved QQ Music credential from the local OS keyring."""
    with _auth_error_boundary("退出登录失败"):
        store = _build_store()
        removed = _lazy("account_service").logout(get_settings().data_dir / "songs_profile.db", store)
        backend = store.backend_description()
    if removed:
        console.print(f"[green]已从本机钥匙串（{backend}）清除登录凭证。[/green]")
    else:
        console.print("[yellow]本机钥匙串中当前没有保存的登录凭证。[/yellow]")


@app.command("check-ai")
def check_ai(
    provider: Annotated[
        AIProviderMode | None,
        typer.Option(
            "--provider",
            "-p",
            help="Override AI provider from .env (gemini_ai_studio / gemini_vertex / openai_compatible / native_only).",
        ),
    ] = None,
) -> None:
    """Run a 1-song sanitized connectivity test against the configured AI/Native feature provider."""
    settings = get_settings()
    try:
        asyncio.run(_lazy("check_ai_workflow")(settings, override_provider=provider, console=console))
    except Exception as exc:
        console.print(
            f"[bold red]AI Provider 校验失败：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from exc


@app.command()
def playlists() -> None:
    """List your created QQ Music playlists (read-only) and local cache status."""
    settings = get_settings()
    try:
        asyncio.run(_lazy("list_playlists_workflow")(settings, console=console))
    except Exception as exc:
        console.print(
            f"[bold red]获取歌单列表失败：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from exc


@app.command()
def sort(
    playlist: str = typer.Argument(
        ...,
        help="Target playlist name (exact or substring) or dirid (run `qmss playlists` to inspect).",
    ),
    mode: Annotated[
        SortMode,
        typer.Option(
            "--mode",
            "-m",
            help=(
                "Listening mode: smooth_flow | style_blocks | mood_arc | "
                "active_to_calm | calm_to_active | smart_shuffle | incremental_insert"
            ),
        ),
    ] = SortMode.SMOOTH_FLOW,
    provider: Annotated[
        AIProviderMode | None,
        typer.Option(
            "--provider",
            "-p",
            help="Override AI provider (gemini_ai_studio / gemini_vertex / openai_compatible / native_only).",
        ),
    ] = None,
    operation: str = typer.Option("", "--operation", help="Confirmation ID from the preview."),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Confirm a preview with --operation (default is preview only).",
    ),
    new_count: int = typer.Option(
        0,
        "--new-count",
        min=0,
        help="For incremental_insert: treat the top K tracks as newly added when no prior baseline exists.",
    ),
    base_order: Annotated[
        Literal["current", "history"],
        typer.Option(
            "--base-order",
            help="For incremental_insert: preserve 'current' cloud old-track order (default) or last synced 'history' order.",
        ),
    ] = "current",
    seed: int | None = typer.Option(
        None,
        "--seed",
        help="Optional random seed for reproducible smart_shuffle runs.",
    ),
    lock: Annotated[
        list[str] | None,
        typer.Option(
            "--lock",
            "-l",
            help="Pin track position(s), 1-based: e.g. `--lock 1` (keep #1 at #1) or `--lock 14:1` (pin #14 at #1). Repeatable.",
        ),
    ] = None,
    refresh_native: bool = typer.Option(
        False,
        "--refresh-native",
        help="Ignore local SQLite cache and re-fetch QQ Music native signals.",
    ),
    refresh_ai: bool = typer.Option(
        False,
        "--refresh-ai",
        help="Ignore local SQLite cache and re-run AI music profiling & embeddings.",
    ),
    no_lyric: bool = typer.Option(
        False,
        "--no-lyric",
        help="Skip fetching and sending lyrics, including cached snippets.",
    ),
    loop: bool | None = typer.Option(
        None,
        "--loop/--no-loop",
        help="Optimize cyclic wrap-around seam (#N -> #1) for Repeat-All listening (default: auto by mode).",
    ),
) -> None:
    """Analyze and smart-sort a QQ Music playlist (safe dry-run by default; pass --apply to sync)."""
    settings = get_settings()
    safety_err = _lazy("PlaylistSafetyError")
    try:
        asyncio.run(
            _lazy("sort_playlist_workflow")(
                settings,
                playlist_selector=playlist,
                mode=mode,
                override_provider=provider,
                apply=apply,
                operation_id=operation,
                new_top_count=new_count,
                incremental_order_source=base_order,
                shuffle_seed=seed,
                lock_specs=lock or (),
                refresh_native=refresh_native,
                refresh_ai=refresh_ai,
                include_lyric=not no_lyric,
                loop_closure=loop,
                console=console,
            )
        )
    except safety_err as exc:
        console.print(str(exc), markup=False)
        raise typer.Exit(1) from None
    except Exception as exc:
        console.print(
            f"[bold red]歌单排序失败：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from exc


@app.command()
def compare(
    playlist: str = typer.Argument(
        ...,
        help="Target playlist name or `dir:<dirid>` (run `qmss playlists` to inspect).",
    ),
    provider: Annotated[
        AIProviderMode | None,
        typer.Option(
            "--provider",
            "-p",
            help="Override AI provider (gemini_ai_studio / gemini_vertex / openai_compatible / native_only).",
        ),
    ] = None,
    seed: int = typer.Option(42, "--seed", help="Random seed for smart_shuffle comparison."),
    lock: Annotated[
        list[str] | None,
        typer.Option("--lock", "-l", help="Pin track position(s), 1-based, e.g. `--lock 14:1`."),
    ] = None,
    loop: bool | None = typer.Option(
        None,
        "--loop/--no-loop",
        help="Compare all 6 modes under a unified cyclic wrap-around (#N -> #1) or linear denominator (default: unified cyclic).",
    ),
) -> None:
    """Fetch a playlist once and compare all 6 full-playlist listening modes side-by-side."""
    settings = get_settings()
    try:
        asyncio.run(
            _lazy("compare_playlist_workflow")(
                settings,
                playlist_selector=playlist,
                override_provider=provider,
                shuffle_seed=seed,
                lock_specs=lock or (),
                loop_closure=loop,
                console=console,
            )
        )
    except Exception as exc:
        console.print(
            f"[bold red]模式对比失败：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from exc


@app.command()
def proof(
    playlist: str = typer.Argument(
        ...,
        help="Target playlist name or `dir:<dirid>` (run `qmss playlists` to inspect).",
    ),
    mode: Annotated[
        SortMode,
        typer.Option(
            "--mode",
            "-m",
            help=(
                "Listening mode to evaluate: smooth_flow | style_blocks | mood_arc | "
                "active_to_calm | calm_to_active | smart_shuffle | incremental_insert"
            ),
        ),
    ] = SortMode.SMOOTH_FLOW,
    provider: Annotated[
        AIProviderMode | None,
        typer.Option(
            "--provider",
            "-p",
            help="Override AI provider (gemini_ai_studio / gemini_vertex / openai_compatible / native_only).",
        ),
    ] = None,
    seed: int | None = typer.Option(
        None,
        "--seed",
        help="Optional random seed for smart_shuffle evaluation.",
    ),
    lock: Annotated[
        list[str] | None,
        typer.Option("--lock", "-l", help="Pin track position(s), 1-based, e.g. `--lock 14:1`."),
    ] = None,
    loop: bool | None = typer.Option(
        None,
        "--loop/--no-loop",
        help="Evaluate with cyclic wrap-around seam (#N -> #1) enabled or disabled (default: auto by mode).",
    ),
    base_order: Annotated[
        Literal["current", "history"],
        typer.Option(
            "--base-order",
            help="For incremental_insert: evaluate against 'current' cloud old-track order (default) or 'history'.",
        ),
    ] = "current",
) -> None:
    """Show non-circular before-vs-after empirical sort proof (Top 3 hard-cuts & objective metrics)."""
    settings = get_settings()
    try:
        asyncio.run(
            _lazy("proof_playlist_workflow")(
                settings,
                playlist_selector=playlist,
                mode=mode,
                override_provider=provider,
                incremental_order_source=base_order,
                shuffle_seed=seed,
                lock_specs=lock or (),
                loop_closure=loop,
                console=console,
            )
        )
    except Exception as exc:
        console.print(
            f"[bold red]排序实证对比失败：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from exc


@app.command()
def diff(
    all_playlists: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Also include untracked playlists in the summary table.",
    ),
) -> None:
    """Patrol tracked playlists against QQ Music cloud and report additions/deletions."""
    settings = get_settings()
    try:
        asyncio.run(_lazy("diff_playlists_workflow")(settings, show_all=all_playlists, console=console))
    except Exception as exc:
        console.print(
            f"[bold red]歌单变更巡检失败：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from exc


@app.command()
def cache(
    search: str = typer.Option("", "--search", "-s", help="Filter cached songs by title, singer, album, or genre."),
    version: str = typer.Option(
        "",
        "--version",
        "-v",
        help="Filter by version type: original | live | cover | remix | acoustic | instrumental.",
    ),
    limit: int = typer.Option(50, "--limit", "-n", min=1, max=500, help="Max rows to display."),
    backfill_versions: bool = typer.Option(
        False,
        "--backfill-versions",
        help="Incrementally refresh legacy cached AI profiles that are missing `detected_version`.",
    ),
    backfill_embeddings: bool = typer.Option(
        False,
        "--backfill-embeddings",
        help="Incrementally fill missing semantic embedding vectors for cached AI profiles without re-running LLM tagging.",
    ),
    provider: Annotated[
        AIProviderMode | None,
        typer.Option(
            "--provider",
            "-p",
            help="Optional AI provider override when using `--backfill-versions` or `--backfill-embeddings`.",
        ),
    ] = None,
) -> None:
    """Inspect all songs currently cached in local SQLite (`data/songs_profile.db`)."""
    from .services import refresh_missing_embeddings, refresh_missing_version_profiles
    from .services.privacy import shared_lyric_gate, sync_lyric_privacy

    song_cache_db = _lazy("SongCacheDB")
    settings = get_settings()
    db_path = settings.data_dir / "songs_profile.db"

    if backfill_versions:
        from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn

        try:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                console=console,
                transient=True,
            ) as progress:
                task_id: int | None = None

                def _on_progress(current: int, total: int, message: str) -> None:
                    nonlocal task_id
                    if task_id is None and total > 0:
                        task_id = progress.add_task(message, total=total)
                    if task_id is not None:
                        progress.update(task_id, completed=current, description=message)

                with song_cache_db(db_path) as db:
                    outcome = asyncio.run(
                        refresh_missing_version_profiles(
                            settings,
                            db,
                            override_mode=provider,
                            on_progress=_on_progress,
                            lyric_gate=shared_lyric_gate(
                                db_path, sync_lyric_privacy(db_path, settings.include_lyric),
                                session=db.session(), extra=settings.config_current,
                            ),
                        )
                    )
            if not outcome.ok:
                console.print(f"[bold yellow]{outcome.message}[/bold yellow]")
            elif outcome.updated_count == 0:
                console.print(f"[green]{outcome.message}[/green]")
            else:
                console.print(f"[bold green]✅ {outcome.message}[/bold green]")
                if outcome.changes:
                    diff_tbl = Table(title=f"版本标签变化明细（共纠正 {len(outcome.changes)} 首）")
                    diff_tbl.add_column("歌曲 / 歌手", style="bold")
                    diff_tbl.add_column("识别前", style="dim")
                    diff_tbl.add_column("→", justify="center", width=3)
                    diff_tbl.add_column("识别后", style="yellow bold")
                    for ch in outcome.changes:
                        diff_tbl.add_row(
                            f"{ch['title']} - {'/'.join(ch['singers'])}",
                            str(ch["old_version_label"]),
                            "→",
                            str(ch["new_version_label"]),
                        )
                    console.print(diff_tbl)
        except Exception as exc:
            from .providers import format_safe_upstream_error

            secrets = [s for s in (settings.gemini_api_key, settings.openai_api_key) if s]
            safe_msg = format_safe_upstream_error(
                exc, action="增量补全版本识别失败", extra_secrets=secrets
            )
            console.print(f"[bold red]{safe_msg}[/bold red]")
            raise typer.Exit(code=1) from exc

    if backfill_embeddings:
        from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn

        try:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                console=console,
                transient=True,
            ) as progress:
                task_id: int | None = None

                def _on_emb_progress(current: int, total: int, message: str) -> None:
                    nonlocal task_id
                    if task_id is None and total > 0:
                        task_id = progress.add_task(message, total=total)
                    if task_id is not None:
                        progress.update(task_id, completed=current, description=message)

                with song_cache_db(db_path) as db:
                    emb_outcome = asyncio.run(
                        refresh_missing_embeddings(
                            settings,
                            db,
                            override_mode=provider,
                            on_progress=_on_emb_progress,
                            lyric_gate=shared_lyric_gate(
                                db_path, settings.include_lyric, session=db.session(), extra=settings.config_current
                            ),
                        )
                    )
            if not emb_outcome.ok:
                console.print(f"[bold yellow]⚠️ {emb_outcome.message}[/bold yellow]")
                raise typer.Exit(code=1)
            if emb_outcome.updated_count == 0:
                console.print(f"[green]{emb_outcome.message}[/green]")
            else:
                console.print(f"[bold green]✅ {emb_outcome.message}[/bold green]")
        except typer.Exit:
            raise
        except Exception as exc:
            from .providers import format_safe_upstream_error

            secrets = [s for s in (settings.gemini_api_key, settings.openai_api_key) if s]
            safe_msg = format_safe_upstream_error(
                exc, action="增量补全语义向量失败", extra_secrets=secrets
            )
            console.print(f"[bold red]{safe_msg}[/bold red]")
            raise typer.Exit(code=1) from exc

    with song_cache_db(db_path) as db:
        items = db.list_cached_songs(search=search, version_filter=version, limit=limit)
        stats = db.stats()
        size_kb = db.db_size_bytes() / 1024.0
        resolved_db_path = db.db_path.resolve()
        missing_ver_cnt = db.count_profiles_missing_version()
        missing_emb_cnt = db.count_profiles_missing_embedding()

    table = Table(
        title=f"本地 SQLite 已缓存歌曲库（共 {stats['native_songs']} 首 · 显示 {len(items)} 首）",
        show_lines=False,
    )
    table.add_column("ID", style="dim", justify="right", width=10)
    table.add_column("歌曲 / 歌手", style="bold", max_width=28)
    table.add_column("版本", justify="center", width=10)
    table.add_column("专辑", style="dim", max_width=22)
    table.add_column("AI 曲风", max_width=18)
    table.add_column("能/情", justify="center", width=9)
    table.add_column("BPM", justify="right", width=4)

    for item in items:
        prof = item.get("profile")
        singers = "/".join(item.get("singers") or [])  # type: ignore[arg-type]
        genre_str = f"{prof['primary_genre']}\n[dim]{prof['sub_genre']}[/dim]" if isinstance(prof, dict) else "-"
        ev_str = f"{prof['energy']:.1f}/{prof['valence']:.1f}" if isinstance(prof, dict) else "-"
        ver_label = str(item["version_label"])
        ver_styled = f"[yellow]{ver_label}[/yellow]" if item["version_type"] != "original" else f"[dim]{ver_label}[/dim]"
        table.add_row(
            str(item["song_id"]),
            f"{item['title']}\n[dim]{singers}[/dim]",
            ver_styled,
            str(item.get("album") or "-"),
            genre_str,
            ev_str,
            str(item["bpm"] or "-"),
        )

    console.print(table)
    console.print(
        f"[dim]缓存文件：{resolved_db_path}（{size_kb:.1f} KB）| AI 画像条数：{stats['ai_profiles']}[/dim]"
    )
    if missing_ver_cnt > 0:
        console.print(
            f"[yellow]提示：检测到 {missing_ver_cnt} 条旧缓存缺少 AI 细粒度版本识别，"
            "可运行 `qmss cache --backfill-versions` 一键按需补全。[/yellow]"
        )
    if missing_emb_cnt > 0:
        console.print(
            f"[yellow]提示：检测到 {missing_emb_cnt} 条旧缓存缺少语义向量（Embedding），"
            "可运行 `qmss cache --backfill-embeddings` 一键极速补全（不重跑大模型打标）。[/yellow]"
        )


@app.command()
def snapshots(
    dirid: int | None = typer.Option(
        None,
        "--dirid",
        help="Optional playlist dirid filter.",
    ),
    limit: int = typer.Option(
        20,
        "--limit",
        min=1,
        max=100,
        help="Maximum snapshots to display.",
    ),
) -> None:
    """List saved pre-sort playlist snapshots available for `qmss undo`."""
    with _auth_error_boundary("读取快照失败"):
        settings = get_settings()
        _lazy("list_snapshots_workflow")(settings, dirid=dirid, limit=limit, console=console)


@app.command()
def recover(
    dirid: int,
    dismiss: bool = typer.Option(
        False,
        "--dismiss",
        help="After inspecting a verified conflict, acknowledge and lift the write pause without retrying.",
    ),
    operation: str = typer.Option(
        "",
        "--operation",
        help="Pending operation ID required together with --dismiss.",
    ),
    token: str = typer.Option(
        "",
        "--token",
        help="Conflict token printed by the last read-only check (binds --dismiss to what you saw).",
    ),
) -> None:
    """Check an interrupted sync or restore without sending a reorder."""
    safety_err = _lazy("PlaylistSafetyError")
    try:
        ok = asyncio.run(
            _lazy("recover_workflow")(
                get_settings(),
                dirid,
                console,
                dismiss=dismiss,
                operation_id=operation,
                conflict_token=token,
            )
        )
    except safety_err as exc:
        console.print(str(exc), markup=False)
        raise typer.Exit(1) from None
    except Exception as exc:
        console.print(_lazy("format_safe_upstream_error")(exc, action="核验失败"))
        raise typer.Exit(1) from None
    if not ok:
        raise typer.Exit(1)


@app.command()
def undo(
    snapshot_id: str = typer.Argument(
        ...,
        help="Snapshot ID to restore (run `qmss snapshots` to list available IDs).",
    ),
    operation: str = typer.Option("", "--operation", help="Confirmation ID from the preview."),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Actually write the restored order to QQ Music cloud (defaults to safe preview).",
    ),
    allow_diff: bool = typer.Option(
        False,
        "--allow-diff",
        help="Allow restoring surviving songs even if tracks were added/removed since the snapshot.",
    ),
) -> None:
    """Restore a playlist to its pre-sort order from a saved JSON snapshot."""
    settings = get_settings()
    safety_err = _lazy("PlaylistSafetyError")
    try:
        ok = asyncio.run(
            _lazy("undo_snapshot_workflow")(
                settings,
                snapshot_id=snapshot_id,
                apply=apply,
                operation_id=operation,
                allow_diff=allow_diff,
                console=console,
            )
        )
        raise typer.Exit(code=0 if ok else 1)
    except typer.Exit:
        raise
    except safety_err as exc:
        # Only our own reviewed safety messages are shown verbatim; everything else is summarized.
        console.print(str(exc), markup=False)
        raise typer.Exit(1) from None
    except Exception as exc:
        console.print(
            f"[bold red]回滚失败：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from None


@app.command()
def ui(
    port: int = typer.Option(
        8799,
        "--port",
        "-p",
        min=1024,
        max=65535,
        help="Localhost port to bind the Web UI server (strictly 127.0.0.1 only; auto-increments if busy).",
    ),
    no_open: bool = typer.Option(
        False,
        "--no-open",
        help="Do not automatically open the Web UI window.",
    ),
    app_window: bool = typer.Option(
        False,
        "--app/--browser",
        help="Open in OS default browser tab (default) or standalone Chromium --app window.",
    ),
    auto_exit: bool = typer.Option(
        False,
        "--auto-exit",
        help="Automatically exit the local backend after all Studio windows close (sleep-safe grace window).",
    ),
    auto_exit_grace: float = typer.Option(
        14.0,
        "--auto-exit-grace",
        min=5.0,
        max=120.0,
        help="Grace period in seconds after the last window closes before auto-exit (default 14s).",
    ),
    demo: bool = typer.Option(
        False,
        "--demo",
        help="Launch zero-account, zero-API-key offline interactive demo sandbox with classic OST & mixed playlists.",
    ),
) -> None:
    """Launch the lightweight localhost-only Web UI studio (<100 MB RAM)."""
    from .launcher import find_free_port, find_running_studio_port, run_studio_server

    running_port = find_running_studio_port(port, demo_mode=demo)
    if running_port is not None:
        label = "零账号体验沙盒" if demo else "QQ 音乐智能理歌台"
        console.print(
            f"[bold green]检测到 {label} 已在运行：[/bold green]http://127.0.0.1:{running_port}"
            + ("（正在打开窗口...）" if not no_open else "")
        )
        run_studio_server(
            port=port,
            open_browser=not no_open,
            prefer_app_window=app_window,
            auto_exit_grace_seconds=0.0,
            demo=demo,
        )
        return

    chosen_port = find_free_port(port)
    if chosen_port != port:
        console.print(f"[yellow]端口 {port} 已被占用，已自动顺延至空闲端口 {chosen_port}。[/yellow]")

    def _announce(_bound_port: int, url: str) -> None:
        exit_hint = (
            f"关闭窗口约 {int(round(auto_exit_grace))} 秒后自动退出"
            if auto_exit
            else "按 Ctrl+C 停止"
        )
        if demo:
            console.print(
                f"[bold green]正在启动 QQ 音乐智能理歌台【零账号离线体验沙盒】：[/bold green]"
                f"[link={url}]{url}[/link]\n"
                f"[dim]✨ 无需登录 QQ 音乐、无需任何 API Key · 内置「影视金曲 · 经典 OST 混搭」等 4 个公开示例歌单，"
                f"所有写回与快照还原均在临时隔离沙盒中运行（{exit_hint}）[/dim]"
            )
        else:
            console.print(
                f"[bold green]正在启动 QQmusic-Smart-Sorter 本地 Web UI：[/bold green][link={url}]{url}[/link] "
                f"[dim]（仅监听 127.0.0.1 本机回环，{exit_hint}）[/dim]"
            )

    run_studio_server(
        port=chosen_port,
        open_browser=not no_open,
        prefer_app_window=app_window,
        auto_exit_grace_seconds=auto_exit_grace if auto_exit else 0.0,
        demo=demo,
        on_started=_announce,
    )


@app.command("verify-phase0")
def verify_phase0(
    method: str | None = typer.Option(
        None,
        "--method",
        "-m",
        help="If login is needed, choose QR method: qq / wx / mobile.",
    ),
    count: int = typer.Option(
        8,
        "--count",
        "-n",
        min=5,
        max=10,
        help="Number of sample public tracks to add to the temporary test playlist (5~10).",
    ),
    keep: bool = typer.Option(
        False,
        "--keep",
        help="Keep the temporary test playlist without prompting so you can inspect and run --cleanup later.",
    ),
    auto_delete: bool = typer.Option(
        False,
        "--auto-delete",
        help="Automatically delete the temporary test playlist immediately after verification.",
    ),
    cleanup: bool = typer.Option(
        False,
        "--cleanup",
        help="Only delete the temporary test playlist created by the previous Phase 0 run.",
    ),
) -> None:
    """Run Phase 0 protocol verification on an isolated temporary test playlist."""
    settings = get_settings()
    try:
        if cleanup:
            ok = asyncio.run(_lazy("cleanup_last_phase0_playlist")(settings, console=console))
            raise typer.Exit(code=0 if ok else 1)

        ok = asyncio.run(
            _lazy("run_phase0_verification")(
                settings,
                song_count=count,
                login_method=method,
                prompt_delete=not keep and not auto_delete,
                auto_delete=auto_delete,
                console=console,
            )
        )
        raise typer.Exit(code=0 if ok else 1)
    except typer.Exit:
        raise
    except Exception as exc:
        console.print(
            f"[bold red]Phase 0 验真异常中止：[/bold red]{_lazy('format_safe_upstream_error')(exc, action='请求失败')}"
        )
        raise typer.Exit(code=1) from exc
