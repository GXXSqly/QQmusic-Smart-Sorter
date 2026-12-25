"""Architecture boundary, dependency-direction, and extracted-module unit tests."""

from __future__ import annotations

import ast
from io import StringIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rich.console import Console

from qqmusic_smart_sorter import domain, qqmusic
from qqmusic_smart_sorter.cli_views import (
    energy_sparkline,
    render_diff_table,
    render_proof_report,
    render_snapshots_table,
)
from qqmusic_smart_sorter.config import SortMode
from qqmusic_smart_sorter.providers.base import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.services import (
    DiffPatrolResult,
    PlaylistDiffItem,
    TrackMeta,
    backfill_missing_covers,
    build_loaded_playlist_context,
    build_sort_proof_report,
    compare_playlist_modes,
    default_sort_mode_for_context,
    evaluate_custom_order_result,
    patrol_demo_playlists_diff,
    refresh_context_after_apply,
    update_context_baseline,
)
from qqmusic_smart_sorter.storage import PlaylistSnapshot, PlaylistStateRecord, SongCacheDB
from qqmusic_smart_sorter.web import create_demo_web_app

SRC_ROOT = Path(__file__).resolve().parent.parent / "src" / "qqmusic_smart_sorter"


def _imported_module_names(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            mod = node.module or ""
            found.add(f"{prefix}{mod}")
    return found


def test_lower_layers_do_not_depend_on_qqmusic_sdk_wrapper() -> None:
    """`domain.py`, `sorting/`, and `storage/` must stay decoupled from `qqmusic/` and `qqmusic_api`."""
    domain_imports = _imported_module_names(SRC_ROOT / "domain.py")
    for forbidden in ("qqmusic_api", "fastapi", "sqlite3", "httpx"):
        assert not any(forbidden in imp for imp in domain_imports), (
            f"domain.py must remain pure, found forbidden import: {domain_imports}"
        )

    for subpkg in ("sorting", "storage"):
        for py_file in sorted((SRC_ROOT / subpkg).glob("*.py")):
            imports = _imported_module_names(py_file)
            bad = [
                imp
                for imp in imports
                if "qqmusic_api" in imp or imp.endswith("qqmusic") or ".qqmusic" in imp
            ]
            assert not bad, f"{py_file.name} should depend on domain.py, not qqmusic/: {bad}"


def test_domain_reexports_preserve_backward_compatibility() -> None:
    """Re-exports on `qqmusic` must reference the exact same objects as `domain`."""
    assert qqmusic.PlaylistSafetyError is domain.PlaylistSafetyError
    assert qqmusic.detect_song_version is domain.detect_song_version
    assert qqmusic.clean_official_labels is domain.clean_official_labels
    assert qqmusic.extract_lyric_snippet is domain.extract_lyric_snippet
    assert qqmusic.VERSION_LABELS is domain.VERSION_LABELS
    assert qqmusic.FAVORITES_DIRID == domain.FAVORITES_DIRID == 201


def _sample_tracks_and_features() -> tuple[
    list[TrackMeta], list[SongNativeFeatures], list[SongMusicProfile]
]:
    tracks = [
        TrackMeta(
            song_id=101,
            song_type=0,
            song_mid="m101",
            title="慢歌一号",
            singers=("歌手甲",),
            album="冬日集",
            cover_url="https://example.com/101.jpg",
        ),
        TrackMeta(
            song_id=102,
            song_type=0,
            song_mid="m102",
            title="摇滚二号",
            singers=("歌手乙",),
            album="炽热",
            cover_url="https://example.com/102.jpg",
        ),
        TrackMeta(
            song_id=103,
            song_type=0,
            song_mid="m103",
            title="慢歌三号",
            singers=("歌手丙",),
            album="夜曲",
            cover_url="https://example.com/103.jpg",
        ),
    ]
    natives = [
        SongNativeFeatures(
            song_id=101,
            title="慢歌一号",
            singers=["歌手甲"],
            album="冬日集",
            bpm=72,
            language="国语",
            cover_url="",
        ),
        SongNativeFeatures(
            song_id=102,
            title="摇滚二号",
            singers=["歌手乙"],
            album="炽热",
            bpm=140,
            language="英语",
            cover_url="https://example.com/102.jpg",
        ),
        SongNativeFeatures(
            song_id=103,
            title="慢歌三号",
            singers=["歌手丙"],
            album="夜曲",
            bpm=75,
            language="国语",
            cover_url="",
        ),
    ]
    profiles = [
        SongMusicProfile(
            song_id=101, primary_genre="抒情", energy=2.5, valence=4.0, embedding=[1.0, 0.0, 0.0]
        ),
        SongMusicProfile(
            song_id=102, primary_genre="摇滚", energy=8.8, valence=7.2, embedding=[0.0, 1.0, 0.0]
        ),
        SongMusicProfile(
            song_id=103, primary_genre="抒情", energy=3.0, valence=4.5, embedding=[0.96, 0.04, 0.0]
        ),
    ]
    return tracks, natives, profiles


def test_playlist_loader_service_helpers_and_validations(tmp_path: Path) -> None:
    tracks, natives, profiles = _sample_tracks_and_features()
    db_path = tmp_path / "loader.db"

    with SongCacheDB(db_path) as db:
        db.upsert_native(natives)
        updated_natives = backfill_missing_covers(tracks, list(natives), db)
        assert updated_natives[0].cover_url == "https://example.com/101.jpg"
        assert updated_natives[2].cover_url == "https://example.com/103.jpg"
        stored = db.get_native_map([101, 103])
        assert stored[101].cover_url == "https://example.com/101.jpg"
        assert stored[103].cover_url == "https://example.com/103.jpg"

        saved_state = PlaylistStateRecord(
            dirid=10,
            tid=999,
            title="测试单",
            song_ids=[101, 102],
            song_pairs=[(101, 0), (102, 0)],
            updated_at="2026-12-25T00:00:00+00:00",
        )
        ctx = build_loaded_playlist_context(
            dirid=10,
            tid=999,
            title="测试单",
            declared_total=3,
            tracks=tracks,
            ordered_natives=updated_natives,
            ordered_profiles=profiles,
            provider_key="native_only",
            native_cache_hits=3,
            ai_cache_hits=3,
            saved_state=saved_state,
        )
        assert ctx.added_since_baseline == 1
        assert default_sort_mode_for_context(ctx) == SortMode.INCREMENTAL_INSERT

        # Custom order scoring and error validation
        custom_res = evaluate_custom_order_result(
            ctx,
            [0, 2, 1],
            base_mode=SortMode.SMOOTH_FLOW,
            locked_positions={0: 0},
            loop_closure=False,
        )
        assert custom_res.ordered_indices == [0, 2, 1]
        assert custom_res.locked_positions == {0: 0}
        assert custom_res.inserted_indices == [2]

        with pytest.raises(ValueError, match="合法全排列"):
            evaluate_custom_order_result(ctx, [0, 0, 1], base_mode=SortMode.SMOOTH_FLOW)
        with pytest.raises(ValueError, match="锁定位置超出"):
            evaluate_custom_order_result(
                ctx, [0, 2, 1], base_mode=SortMode.SMOOTH_FLOW, locked_positions={0: 9}
            )

        # Six-mode comparison summary
        comparisons = compare_playlist_modes(ctx, shuffle_seed=42)
        assert len(comparisons) == 6
        assert all("score_before" in c and "head_title" in c for c in comparisons)

        # Refresh context after apply aligns tracks, natives, profiles, and clears diff counts
        reordered_live = [tracks[0], tracks[2], tracks[1]]
        refresh_context_after_apply(ctx, reordered_live, [0, 2, 1])
        assert [t.song_id for t in ctx.tracks] == [101, 103, 102]
        assert [n.song_id for n in ctx.natives] == [101, 103, 102]
        assert [p.song_id for p in ctx.profiles] == [101, 103, 102]
        assert ctx.added_since_baseline == 0
        assert default_sort_mode_for_context(ctx) == SortMode.SMOOTH_FLOW

        # Baseline update helper
        update_context_baseline(ctx, saved_state)
        assert ctx.added_since_baseline == 1

        # Demo patrol helper
        db.save_playlist_catalog([(10, 999, "测试单", 3, 12345)])
        db.save_playlist_tracks_cache(
            dirid=10,
            tid=999,
            title="测试单",
            declared_total=3,
            tracks=[t.to_dict() for t in tracks],
            cloud_update_time=12345,
        )
        db.save_playlist_state(
            dirid=10,
            tid=999,
            title="测试单",
            song_ids=[101, 102],
            song_pairs=[(101, 0), (102, 0)],
        )
        catalog, tracked_map, diffs = patrol_demo_playlists_diff(db)
        assert len(catalog) == 1
        assert 10 in tracked_map
        assert len(diffs) == 1 and diffs[0].added_count == 1


def test_cli_views_render_pure_tables_without_network() -> None:
    tracks, natives, profiles = _sample_tracks_and_features()
    assert len(energy_sparkline(profiles)) == 3

    buf = StringIO()
    console = Console(file=buf, width=120, force_terminal=False)

    snap = PlaylistSnapshot(
        snapshot_id="snap-test-1",
        version=2,
        owner=12345,
        dirid=10,
        tid=999,
        playlist_title="测试单",
        mode="smooth_flow",
        provider_key="native_only",
        score_before=0.4,
        score_after=0.7,
        before_songs=[],
        after_songs=[],
        created_at="2026-12-25T00:00:00+00:00",
    )
    render_snapshots_table([snap], owner_id=12345, console=console)

    patrol = DiffPatrolResult(
        saved_catalog=[],
        diffs=[
            PlaylistDiffItem(
                dirid=10,
                tid=999,
                title="测试单",
                total=3,
                added_count=1,
                added_titles=["慢歌三号"],
                removed_count=0,
                order_drifted=False,
            )
        ],
        changed_dirids=set(),
        invalidated_dirids=set(),
        fetched_count=1,
        skipped_count=0,
        active_changed=False,
    )
    rows = render_diff_table(patrol, {}, show_all=False, console=console)
    assert len(rows) == 1 and rows[0]["added"] == 1

    ctx = build_loaded_playlist_context(
        dirid=10,
        tid=999,
        title="测试单",
        declared_total=3,
        tracks=tracks,
        ordered_natives=natives,
        ordered_profiles=profiles,
        provider_key="native_only",
        native_cache_hits=3,
        ai_cache_hits=3,
        saved_state=None,
    )
    report = build_sort_proof_report(
        dirid=10,
        title="测试单",
        mode_value=SortMode.SMOOTH_FLOW.value,
        mode_label="丝滑渐变流",
        tracks=tracks,
        natives=natives,
        profiles=profiles,
        sim=ctx.sim,
        ordered_indices=[0, 2, 1],
        loop_closure=False,
    )
    render_proof_report(report, console=console)

    rendered = buf.getvalue()
    assert "snap-test-1" in rendered
    assert "+1 新歌" in rendered
    assert "排序实证对比" in rendered


def test_split_frontend_es_modules_are_served_cleanly() -> None:
    app = create_demo_web_app()
    with TestClient(app) as client:
        for path in (
            "/static/js/app.js",
            "/static/js/modals.js",
            "/static/js/proof_modal.js",
            "/static/js/queue_bar.js",
            "/static/js/track_table.js",
        ):
            resp = client.get(path)
            assert resp.status_code == 200, f"Expected 200 for {path}"
            assert "export " in resp.text or "import " in resp.text
