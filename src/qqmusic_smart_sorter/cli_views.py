"""Rich terminal presentation helpers for CLI workflows.

Keeping all Rich table/panel formatting isolated here lets `workflow.py` focus purely on
async business orchestration, credential/session guards, and shared service invocation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from qqmusic_api.models.base import Song
from qqmusic_api.models.user import UserPlaylistSummary
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .config import SortMode
from .providers import SongMusicProfile, SongNativeFeatures
from .services import (
    FULL_COMPARE_MODES,
    MODE_LABELS,
    DiffPatrolResult,
    TrackMeta,
    build_sort_proof_report,
)
from .sorting import SortResult, compute_fusion_similarity_matrix
from .storage import PlaylistSnapshot, PlaylistStateRecord

_SPARK_CHARS = "▁▂▃▄▅▆▇█"


def energy_sparkline(profiles: Sequence[SongMusicProfile]) -> str:
    if not profiles:
        return ""
    chars: list[str] = []
    for p in profiles:
        idx = int(round((max(0.0, min(10.0, p.energy)) / 10.0) * (len(_SPARK_CHARS) - 1)))
        chars.append(_SPARK_CHARS[idx])
    return "".join(chars)


def format_singers(song: Song) -> str:
    return "/".join(s.name for s in song.singer if s.name) or "未知歌手"


def render_playlists_table(
    playlists: Sequence[UserPlaylistSummary],
    saved_states: Mapping[int, PlaylistStateRecord],
    cache_stats: Mapping[str, int],
    *,
    console: Console,
) -> None:
    table = Table(title="你的 QQ 音乐自建歌单（只读巡检）", show_lines=False)
    table.add_column("dirid", style="cyan", justify="right", width=6)
    table.add_column("歌单名称", style="bold", max_width=38)
    table.add_column("曲目数", justify="right", width=6)
    table.add_column("tid", style="dim", justify="right", width=12)
    table.add_column("上次同步基线", style="dim", max_width=22)

    for pl in playlists:
        saved = saved_states.get(pl.dirid)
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


def render_ai_check_result(
    provider_key: str,
    prof: SongMusicProfile,
    *,
    console: Console,
) -> None:
    table = Table(title="AI Provider 连通性校验通过", show_header=False)
    table.add_column("字段", style="cyan")
    table.add_column("实测结果")
    table.add_row("Provider Key", provider_key)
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


def render_sort_preview(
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
        f"• 能量走势（排序前）：[dim]{energy_sparkline(before_profiles)}[/dim]",
        f"• 能量走势（排序后）：[bold magenta]{energy_sparkline(after_profiles)}[/bold magenta]",
    ]
    if n >= 2:
        sim_ref = compute_fusion_similarity_matrix(natives, profiles)
        quick_proof = build_sort_proof_report(
            dirid=dirid,
            title=playlist_title,
            mode_value=result.mode.value,
            mode_label=MODE_LABELS.get(result.mode, result.mode.value),
            tracks=[TrackMeta.from_song(s) for s in songs],
            natives=natives,
            profiles=profiles,
            sim=sim_ref,
            ordered_indices=result.ordered_indices,
            loop_closure=result.loop_closure,
            provider_key=provider_key,
        )
        m = quick_proof["metrics"]
        obj_parts = [
            f"结论：{quick_proof.get('verdict_label', '已对比')}",
            f"能量骤变 {m['energy_hard_jumps']['before']}→{m['energy_hard_jumps']['after']} 次",
        ]
        if not m["language_switches"]["single_language"]:
            obj_parts.append(
                f"语种硬切 {m['language_switches']['before']}→{m['language_switches']['after']} 次"
            )
        if m["official_graph_hits"]["has_graph_data"]:
            obj_parts.append(
                f"官方图谱命中 {m['official_graph_hits']['before']}→{m['official_graph_hits']['after']}/{m['total_pairs']} 对"
            )
        summary_lines.append(
            f"• 独立客观实证：{' | '.join(obj_parts)}（运行 `qmss proof dir:{dirid} --mode {result.mode.value}` 查看完整排前/排后硬切案例）"
        )
    if result.inserted_indices:
        src_label = (
            "保留云端当前老歌顺序"
            if result.incremental_order_source == "current"
            else "沿用上次历史老歌顺序"
        )
        summary_lines.append(
            f"• 增量精准插空（{src_label}）：共定位 [bold green]{len(result.inserted_indices)}[/bold green] 首新歌并保持其余老歌相对顺序"
        )
        for orig_idx in result.inserted_indices[:5]:
            pos = result.ordered_indices.index(orig_idx)
            prev_name = songs[result.ordered_indices[pos - 1]].name if pos > 0 else "开场"
            next_name = songs[result.ordered_indices[pos + 1]].name if pos + 1 < n else "收尾"
            summary_lines.append(
                f"  ↳ 新歌《{songs[orig_idx].name}》落位 #{pos + 1}（前接 {prev_name} · 后接 {next_name}）"
            )
    if result.has_old_order_conflict:
        alt_flag = "history" if result.incremental_order_source == "current" else "current"
        summary_lines.append(
            f"• [yellow]检测到手机/云端老歌顺序与上次记录不一致[/yellow]：当前采用 `{result.incremental_order_source}`，可加 `--base-order {alt_flag}` 切换"
        )
    if result.baseline_ambiguous:
        summary_lines.append(
            "• [yellow]旧基线缺少曲目类型且当前存在同 ID 异类型曲目，已保留旧记录；请先用 `--new-count K` 或全单模式重建基线。[/yellow]"
        )
    if result.lock_conflict_indices:
        locked_names = "、".join(f"#{i + 1}《{songs[i].name}》" for i in result.lock_conflict_indices)
        summary_lines.append(
            f"• [yellow]锁位与老歌相对顺序冲突[/yellow]（{locked_names}）：已按锁位优先排布，移除对应 `--lock` 即可恢复原老歌顺序"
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
        song_cell = f"{tag_prefix}{song.name}\n[dim]{format_singers(song)}[/dim]"
        genre_cell = f"{prof.primary_genre}\n[dim]{prof.sub_genre}[/dim]"
        scores_cell = f"{prof.energy:.1f}/{prof.valence:.1f}/{prof.tempo_feel:.1f}"
        bpm_cell = str(native.bpm) if native.bpm > 0 else "-"

        row = [str(new_pos), f"#{orig_idx + 1}"]
        if result.block_labels is not None:
            row.append(f"B{result.block_labels[new_pos - 1]}")
        row.extend([song_cell, genre_cell, scores_cell, bpm_cell, prof.vibe_summary])
        table.add_row(*row)

    console.print(table)


def render_snapshots_table(
    snaps: Sequence[PlaylistSnapshot],
    *,
    owner_id: int,
    console: Console,
) -> None:
    table = Table(title="历史歌单顺序快照（可用于 `qmss undo` 一键回滚）")
    table.add_column("snapshot_id", style="cyan")
    table.add_column("歌单名称", style="bold")
    table.add_column("dirid", justify="right")
    table.add_column("模式")
    table.add_column("曲目数", justify="right")
    table.add_column("流畅度变化", justify="right")
    table.add_column("创建时间", style="dim")
    table.add_column("状态", style="dim")

    for snap in snaps:
        read_only = snap.owner != owner_id or snap.version != 2
        table.add_row(
            snap.snapshot_id,
            snap.playlist_title,
            str(snap.dirid),
            snap.mode,
            str(len(snap.before_songs)),
            f"{snap.score_before:.3f} → {snap.score_after:.3f}",
            snap.created_at,
            "[yellow]归属不明 · 仅只读查看[/yellow]" if read_only else "[green]可还原[/green]",
        )
    console.print(table)


def render_compare_table(
    *,
    playlist_title: str,
    dirid: int,
    songs: Sequence[Song],
    ordered_profiles: Sequence[SongMusicProfile],
    results: Mapping[SortMode, SortResult],
    loop_closure: bool | None = None,
    console: Console,
) -> None:
    scope_suffix = ""
    if loop_closure is True:
        scope_suffix = " · 统一闭环口径"
    elif loop_closure is False:
        scope_suffix = " · 统一线性口径"
    table = Table(
        title=f"单次读取全模式速览对比 · 歌单「{playlist_title}」(dir:{dirid}, {len(songs)} 首{scope_suffix})",
        show_lines=True,
    )
    table.add_column("模式", style="cyan bold", max_width=22)
    table.add_column("流畅度 (原→新)", justify="right", width=18)
    table.add_column("最弱接缝", justify="right", width=14)
    table.add_column("尾→首循环", justify="right", width=14)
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
        loop_cell = (
            f"{res.loop_seam_before:.3f} → [bold]{res.loop_seam_after:.3f}[/bold]"
            if res.loop_seam_before is not None and res.loop_seam_after is not None
            else "-"
        )

        table.add_row(
            f"{mode.value}\n[dim]{MODE_LABELS[mode]}[/dim]",
            f"{res.score_before:.3f} → [{color}]{res.score_after:.3f}[/{color}]\n[{color}]({delta_pct:+.1f}%)[/{color}]",
            f"{res.min_seam_before:.3f} → [bold]{res.min_seam_after:.3f}[/bold]",
            loop_cell,
            f"[magenta]{energy_sparkline(after_profiles)}[/magenta]",
            f"1. {head}\n…  {mid}\n{len(songs)}. {tail}{extra}",
        )

    console.print(table)
    console.print(
        f"[dim]选定任一模式后先运行 `qmss sort dir:{dirid} --mode <模式名>` 预览，再按提示执行 `--apply --operation <操作号>` 安全同步。[/dim]"
    )


def render_proof_report(report: Mapping[str, Any], *, console: Console) -> None:
    fref = report["fusion_reference"]
    verdict = str(report.get("verdict") or "")
    verdict_label = str(report.get("verdict_label") or "")
    verdict_color = {
        "improved": "green",
        "mixed": "yellow",
        "regressed": "red",
    }.get(verdict, "cyan")
    verdict_prefix = f"[{verdict_color}][{verdict_label}][/{verdict_color}] " if verdict_label else ""

    header_lines = [
        f"[bold cyan]排序实证对比：{report['title']}[/bold cyan]（共 {report['total_tracks']} 首 · 模式：{report['mode_label']}）",
        f"• 结论：{verdict_prefix}[bold]{report['headline']}[/bold]",
        f"• 实证摘要：{report['summary_note']}",
    ]
    improvements = report.get("improvements") or []
    regressions = report.get("regressions") or []
    if regressions:
        if improvements:
            header_lines.append(f"• [green]改善项[/green]：{' · '.join(improvements)}")
        header_lines.append(f"• [red]退步 / 需注意[/red]：{' · '.join(regressions)}")

    provider_key = str(report.get("provider_key") or "")
    is_native = bool(report.get("is_native_estimate")) or provider_key.startswith("native_only")
    cov = report.get("coverage") or {}
    loop_scope = "含尾→首循环" if report.get("loop_closure") else "首尾开路"
    cov_parts = [f"口径：{loop_scope}"]
    if "total_pairs" in cov:
        cov_parts.append(f"切歌 {cov['total_pairs']} 对")
    if "bpm_tracks" in cov:
        cov_parts.append(f"BPM 覆盖 {cov['bpm_tracks']}/{report['total_tracks']} 首")
    if provider_key:
        engine_desc = "无 Key 原生模式（规则估计）" if is_native else provider_key
        cov_parts.insert(0, f"实际引擎：{engine_desc}")
    header_lines.append(f"• [dim]{' | '.join(cov_parts)}[/dim]")
    if is_native:
        header_lines.append(
            "• [yellow]说明：当前为无 Key 原生模式，能量/情绪为官方标签规则估计值；BPM、语种、图谱与年代均来自 QQ 音乐官方曲库。[/yellow]"
        )
    header_lines.append(
        f"• [dim]算法内部参考分（非主证）：顺滑度 {fref['score_before']:.3f} → {fref['score_after']:.3f} | 最弱接缝 {fref['min_seam_before']:.3f} → {fref['min_seam_after']:.3f}[/dim]"
    )

    console.print(
        Panel.fit(
            "\n".join(header_lines),
            title="排序前后实证对比（独立外部客观指标 + 具体硬切案例）",
            border_style="cyan",
        )
    )

    m = report["metrics"]
    tbl = Table(title="1. 独立外部客观指标前后对比", show_lines=False)
    tbl.add_column("客观指标（非 AI 内部黑盒分）", style="bold")
    tbl.add_column("排序前", justify="right")
    tbl.add_column("→", justify="center", width=3)
    tbl.add_column("排序后", justify="right")
    tbl.add_column("说明 / 数据覆盖", style="dim")

    ehj = m["energy_hard_jumps"]
    tbl.add_row(
        f"能量骤变硬切（Δ能量 ≥ {ehj['threshold']}）",
        f"{ehj['before']} 次",
        "→",
        f"[green]{ehj['after']} 次[/green]" if ehj["after"] < ehj["before"] else f"{ehj['after']} 次",
        f"相邻平均能量落差 {ehj['avg_step_before']:.2f} → {ehj['avg_step_after']:.2f}",
    )

    bpm_m = m["official_bpm_span"]
    if bpm_m["available"]:
        tbl.add_row(
            "官方真实 BPM 倍频跨度",
            f"{bpm_m['before_avg']:.1f} BPM",
            "→",
            f"[green]{bpm_m['after_avg']:.1f} BPM[/green]"
            if bpm_m["after_avg"] < bpm_m["before_avg"]
            else f"{bpm_m['after_avg']:.1f} BPM",
            f"基于 {bpm_m['before_pairs']}→{bpm_m['after_pairs']} 对有官方 BPM 的相邻曲目（支持倍频/半拍衔接）",
        )
    else:
        tbl.add_row("官方真实 BPM 倍频跨度", "—", "→", "—", "该歌单官方曲库 BPM 收录不足，跳过评估")

    lang_m = m["language_switches"]
    if lang_m["single_language"]:
        only_lang = lang_m["distinct_languages"][0] if lang_m["distinct_languages"] else "未知"
        tbl.add_row("语种硬切次数", "0 次", "→", "0 次", f"全单单一语种（{only_lang}）")
    else:
        tbl.add_row(
            "语种硬切次数",
            f"{lang_m['before']} 次",
            "→",
            f"[green]{lang_m['after']} 次[/green]"
            if lang_m["after"] < lang_m["before"]
            else f"{lang_m['after']} 次",
            f"含 {'/'.join(lang_m['distinct_languages'])}",
        )

    gr_m = m["official_graph_hits"]
    if gr_m["has_graph_data"]:
        tbl.add_row(
            "QQ 音乐官方认证顺耳切歌",
            f"{gr_m['before']} 对 ({gr_m['before_rate']:.0f}%)",
            "→",
            f"[green]{gr_m['after']} 对 ({gr_m['after_rate']:.0f}%)[/green]"
            if gr_m["after"] > gr_m["before"]
            else f"{gr_m['after']} 对 ({gr_m['after_rate']:.0f}%)",
            f"全单共 {gr_m['total_pairs']} 处切歌 · 互为相似曲 {gr_m['direct_before']}→{gr_m['direct_after']} 对 · 同现热门歌单 {gr_m['shared_playlist_before']}→{gr_m['shared_playlist_after']} 对",
        )
    else:
        tbl.add_row("QQ 音乐官方认证顺耳切歌", "—", "→", "—", "该歌单内暂无官方相似推荐/热门歌单交集")

    era_m = m["release_era_span"]
    if era_m["available"]:
        tbl.add_row(
            "相邻发行年代平均跨度",
            f"{era_m['before_avg']:.1f} 年",
            "→",
            f"{era_m['after_avg']:.1f} 年",
            f"基于 {era_m['before_pairs']}→{era_m['after_pairs']} 对有发行年份曲目",
        )

    loop_m = m["loop_seam"]
    if loop_m is not None:
        lb = loop_m["before"]
        la = loop_m["after"]
        tbl.add_row(
            "尾 → 首循环接缝 (#N → #1)",
            f"Δ能 {lb['energy_diff']:.1f} · 顺滑 {lb['seam_score']:.3f}",
            "→",
            f"Δ能 {la['energy_diff']:.1f} · 顺滑 {la['seam_score']:.3f}",
            f"排后：《{la['tail']['title']}》→《{la['head']['title']}》（闭环{'已开启' if loop_m['enabled'] else '未开启'}）",
        )

    console.print(tbl)

    if report["jarring_cases"]:
        case_tbl = Table(title="2. 排前最跳戏 Top 3 硬切 vs 排后新邻接", show_lines=True)
        case_tbl.add_column("#", justify="right", width=3)
        case_tbl.add_column("排前突兀切歌（原相邻）", max_width=34)
        case_tbl.add_column("排后新去处与新邻接", max_width=52)
        for case in report["jarring_cases"]:
            ta = case["track_a"]
            tb = case["track_b"]
            bt = case["before_transition"]
            before_cell = (
                f"[bold]原 #{case['orig_pos_a']} 《{ta['title']}》[/bold] → [bold]#{case['orig_pos_b']} 《{tb['title']}》[/bold]\n"
                f"[yellow]{' · '.join(bt['contrast_tags'][:3])}[/yellow]"
            )

            def _fmt_ctx(track_title: str, ctx: Mapping[str, Any]) -> str:
                parts: list[str] = []
                pn = ctx["prev_neighbor"]
                nn = ctx["next_neighbor"]
                if isinstance(pn, dict):
                    pt = pn["track"]
                    wrap = "🔁" if pn["is_loop_wrap"] else ""
                    parts.append(f"前接 {wrap}#{pt['pos']}《{pt['title']}》({'·'.join(pn['smooth_tags'][:2])})")
                if isinstance(nn, dict):
                    nt = nn["track"]
                    wrap = "🔁" if nn["is_loop_wrap"] else ""
                    parts.append(f"后接 {wrap}#{nt['pos']}《{nt['title']}》({'·'.join(nn['smooth_tags'][:2])})")
                return f"• #{ctx['new_pos']}《{track_title}》：" + ("；".join(parts) if parts else "端点曲目")

            after_cell = (
                f"[green]{case['resolution_summary']}[/green]\n"
                + _fmt_ctx(ta["title"], case["track_a_after"])
                + "\n"
                + _fmt_ctx(tb["title"], case["track_b_after"])
            )
            case_tbl.add_row(str(case["rank"]), before_cell, after_cell)
        console.print(case_tbl)

    if report["cross_album_duplicates"]:
        dup_lines = [
            "QQ 音乐官方仅拦截完全同 ID 重复，跨专辑/精选集/多版本同名收录不会拦截（如为刻意保留忽略即可）："
        ]
        for grp in report["cross_album_duplicates"]:
            entries_str = " / ".join(
                f"#{e['pos']}《{e['title']}》[{e['version_label']}] ({e['album'] or '未知专辑'})"
                for e in grp["entries"]
            )
            dup_lines.append(f"• {grp['display_title']}（{grp['hint']}）：{entries_str}")
        console.print(
            Panel("\n".join(dup_lines), title="顺手提醒 · 不同专辑/版本同名曲目", border_style="dim")
        )


def render_diff_table(
    patrol: DiffPatrolResult,
    tracked: Mapping[int, PlaylistStateRecord],
    *,
    show_all: bool,
    console: Console,
) -> list[dict[str, object]]:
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
