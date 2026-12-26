"""Integration tests for UX proof verdicts, unified compare, CLI views, cache pagination, and schema upgrades."""

from __future__ import annotations

import sqlite3
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from rich.console import Console
from rich.text import Text
from typer.testing import CliRunner

from qqmusic_smart_sorter.cli import app as cli_app
from qqmusic_smart_sorter.cli_views import render_compare_table, render_proof_report
from qqmusic_smart_sorter.config import SortMode
from qqmusic_smart_sorter.providers.base import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.services import (
    TrackMeta,
    build_loaded_playlist_context,
    build_sort_proof_report,
    get_or_compute_sort,
)
from qqmusic_smart_sorter.sorting import compute_fusion_similarity_matrix, sort_playlist
from qqmusic_smart_sorter.storage import PlaylistStateRecord, SongCacheDB
from qqmusic_smart_sorter.storage.schema import SCHEMA_VERSION
from qqmusic_smart_sorter.web import create_demo_web_app
from qqmusic_smart_sorter.web.serializers import serialize_preview


def _make_tracks(
    specs: list[tuple[int, float, str, int]],
) -> tuple[list[TrackMeta], list[SongNativeFeatures], list[SongMusicProfile]]:
    tracks: list[TrackMeta] = []
    natives: list[SongNativeFeatures] = []
    profiles: list[SongMusicProfile] = []
    for sid, energy, lang, bpm in specs:
        tracks.append(
            TrackMeta(
                song_id=sid,
                song_type=0,
                song_mid=f"m{sid}",
                title=f"曲目{sid}",
                singers=(f"歌手{sid}",),
                album=f"专辑{sid}",
                cover_url="",
            )
        )
        natives.append(
            SongNativeFeatures(
                song_id=sid,
                song_mid=f"m{sid}",
                title=f"曲目{sid}",
                singers=[f"歌手{sid}"],
                album=f"专辑{sid}",
                bpm=bpm,
                language=lang,
                pub_time="2020-01-01",
            )
        )
        profiles.append(
            SongMusicProfile(
                song_id=sid,
                primary_genre="摇滚" if energy >= 6.0 else "抒情",
                sub_genre="热歌" if energy >= 6.0 else "慢歌",
                energy=energy,
                valence=5.0,
                vibe_summary="测试",
                embedding=[energy / 10.0, 1.0 - energy / 10.0, 0.2],
            )
        )
    return tracks, natives, profiles


def test_sort_proof_five_tier_verdicts_and_engine_honesty() -> None:
    # 1) Regressed: 1 -> 7 energy hard jumps must NEVER be called smoother
    tracks, natives, profiles = _make_tracks(
        [
            (1, 2.0, "国语", 80),
            (2, 2.2, "国语", 82),
            (3, 2.4, "国语", 84),
            (4, 2.6, "国语", 86),
            (5, 8.5, "国语", 140),
            (6, 8.7, "国语", 142),
            (7, 8.9, "国语", 144),
            (8, 9.1, "国语", 146),
        ]
    )
    sim = compute_fusion_similarity_matrix(natives, profiles)
    bad_order = [0, 4, 1, 5, 2, 6, 3, 7]  # 7 hard energy jumps!
    regressed = build_sort_proof_report(
        dirid=1,
        title="退步验证单",
        mode_value="smooth_flow",
        mode_label="丝滑渐变流",
        tracks=tracks,
        natives=natives,
        profiles=profiles,
        sim=sim,
        ordered_indices=bad_order,
        loop_closure=False,
        provider_key="native_only",
    )
    assert regressed["metrics"]["energy_hard_jumps"]["before"] == 1
    assert regressed["metrics"]["energy_hard_jumps"]["after"] == 7
    assert regressed["verdict"] == "regressed"
    assert regressed["verdict_label"] == "退步"
    assert "更顺滑" not in regressed["headline"]
    assert regressed["regressions"]
    assert regressed["is_native_estimate"] is True
    assert regressed["provider_key"] == "native_only"
    assert regressed["coverage"]["bpm_tracks"] == 8

    # 2) Unchanged order
    unchanged = build_sort_proof_report(
        dirid=1,
        title="未变动单",
        mode_value="smooth_flow",
        mode_label="丝滑渐变流",
        tracks=tracks,
        natives=natives,
        profiles=profiles,
        sim=sim,
        ordered_indices=list(range(8)),
        loop_closure=False,
    )
    assert unchanged["verdict"] == "unchanged"
    assert unchanged["order_changed"] is False
    assert unchanged["improvements"] == []

    # 3) Improved: alternating -> grouped
    alt_tracks = [tracks[i] for i in bad_order]
    alt_natives = [natives[i] for i in bad_order]
    alt_profiles = [profiles[i] for i in bad_order]
    alt_sim = compute_fusion_similarity_matrix(alt_natives, alt_profiles)
    improved = build_sort_proof_report(
        dirid=1,
        title="改善验证单",
        mode_value="smooth_flow",
        mode_label="丝滑渐变流",
        tracks=alt_tracks,
        natives=alt_natives,
        profiles=alt_profiles,
        sim=alt_sim,
        ordered_indices=[0, 2, 4, 6, 1, 3, 5, 7],
        loop_closure=False,
        provider_key="gemini_ai_studio:gemini-4-neon",
    )
    assert improved["verdict"] == "improved"
    assert improved["improvements"]
    assert improved["regressions"] == []
    assert improved["is_native_estimate"] is False

    # 4) Mixed: energy improves while language switches regress
    mix_tracks, mix_natives, mix_profiles = _make_tracks(
        [
            (11, 2.0, "国语", 90),
            (12, 8.5, "国语", 90),
            (13, 2.2, "英语", 90),
            (14, 8.7, "英语", 90),
        ]
    )
    mix_sim = compute_fusion_similarity_matrix(mix_natives, mix_profiles)
    # Before: energy jumps=3, lang switches=1; After [0,2,1,3]: energy jumps=1, lang switches=3
    mixed = build_sort_proof_report(
        dirid=2,
        title="得失并存单",
        mode_value="smooth_flow",
        mode_label="丝滑渐变流",
        tracks=mix_tracks,
        natives=mix_natives,
        profiles=mix_profiles,
        sim=mix_sim,
        ordered_indices=[0, 2, 1, 3],
        loop_closure=False,
    )
    assert mixed["verdict"] == "mixed"
    assert mixed["improvements"] and mixed["regressions"]

    # 5) Insufficient data (1 track)
    one_t, one_n, one_p = _make_tracks([(99, 5.0, "国语", 100)])
    one_sim = compute_fusion_similarity_matrix(one_n, one_p)
    insuff = build_sort_proof_report(
        dirid=3,
        title="单曲单",
        mode_value="smooth_flow",
        mode_label="丝滑渐变流",
        tracks=one_t,
        natives=one_n,
        profiles=one_p,
        sim=one_sim,
        ordered_indices=[0],
        loop_closure=False,
    )
    assert insuff["verdict"] == "insufficient_data"
    assert insuff["verdict_label"] == "数据不足"


def test_serialize_preview_preserves_baseline_new_markers_across_modes() -> None:
    tracks, natives, profiles = _make_tracks(
        [
            (1, 2.0, "国语", 75),
            (2, 8.5, "英语", 138),
            (3, 2.3, "国语", 78),
            (4, 8.2, "英语", 136),
        ]
    )
    saved = PlaylistStateRecord(
        dirid=50,
        tid=500,
        title="跨模式新歌测试",
        song_ids=[1, 2, 3],
        song_pairs=[(1, 0), (2, 0), (3, 0)],
        updated_at="2026-12-26T00:00:00+00:00",
    )
    ctx = build_loaded_playlist_context(
        dirid=50,
        tid=500,
        title="跨模式新歌测试",
        declared_total=4,
        tracks=tracks,
        ordered_natives=natives,
        ordered_profiles=profiles,
        provider_key="native_only",
        native_cache_hits=4,
        ai_cache_hits=4,
        saved_state=saved,
    )

    # Preview in smooth_flow (non-incremental mode): track 4 must still keep `is_new_since_baseline`
    res = get_or_compute_sort(ctx, mode=SortMode.SMOOTH_FLOW)
    payload = serialize_preview(ctx, res, load_source="memory")
    assert payload["is_native_engine"] is True
    by_id = {t["song_id"]: t for t in payload["tracks"]}
    assert by_id[4]["is_new_since_baseline"] is True
    assert by_id[1]["is_new_since_baseline"] is False
    cs = payload["change_summary"]
    assert cs["new_count"] == 1
    assert len(cs["new_positions"]) == 1
    assert cs["old_tracks_count"] == 3


def test_demo_web_proof_compare_and_cache_pagination_integration() -> None:
    app = create_demo_web_app()
    with TestClient(app) as client:
        load_resp = client.post("/api/playlists/9001/load", json={})
        assert load_resp.status_code == 200
        preview = load_resp.json()
        assert preview["change_summary"]["moved_count"] >= 0

        # /proof directly carries backend provider_key & verdict fields
        proof_resp = client.post(
            "/api/playlists/9001/proof",
            json={
                "mode": preview["mode"],
                "ordered_indices": preview["ordered_indices"],
                "loop_closure": preview["loop_closure"],
            },
        )
        assert proof_resp.status_code == 200
        proof = proof_resp.json()
        assert proof["provider_key"] == preview["provider_key"]
        assert proof["is_native_estimate"] is False
        assert proof["verdict"] in {"improved", "unchanged", "regressed", "mixed"}
        assert proof["coverage"]["total_tracks"] == preview["count"]

        # Switch to native_only and confirm /proof marks is_native_estimate=True
        native_load = client.post("/api/playlists/9001/load", json={"provider": "native_only"})
        assert native_load.status_code == 200
        native_preview = native_load.json()
        assert native_preview["is_native_engine"] is True
        native_proof = client.post(
            "/api/playlists/9001/proof",
            json={
                "mode": native_preview["mode"],
                "ordered_indices": native_preview["ordered_indices"],
                "loop_closure": native_preview["loop_closure"],
            },
        ).json()
        assert native_proof["provider_key"] == "native_only"
        assert native_proof["is_native_estimate"] is True

        # /compare under unified loop_closure=True and False yields 100% consistent score_before
        for use_loop in (True, False):
            cmp_resp = client.post(
                "/api/playlists/9001/compare",
                json={"shuffle_seed": 42, "loop_closure": use_loop},
            )
            assert cmp_resp.status_code == 200
            rows = cmp_resp.json()["comparisons"]
            assert len(rows) == 6
            assert all(r["loop_closure"] is use_loop for r in rows)
            assert len({r["score_before"] for r in rows}) == 1

        # /api/cache/songs real pagination returns disjoint pages & stable total_matched
        p1 = client.get("/api/cache/songs?limit=5&offset=0").json()
        p2 = client.get("/api/cache/songs?limit=5&offset=5").json()
        assert p1["offset"] == 0 and p2["offset"] == 5
        assert p1["total_matched"] == p2["total_matched"] >= 12
        assert len(p1["songs"]) == 5 and len(p2["songs"]) == 5
        ids1 = {s["song_id"] for s in p1["songs"]}
        ids2 = {s["song_id"] for s in p2["songs"]}
        assert ids1.isdisjoint(ids2)


def test_cli_views_and_compare_loop_option() -> None:
    runner = CliRunner()
    help_res = runner.invoke(cli_app, ["compare", "--help"])
    assert help_res.exit_code == 0
    help_text = Text.from_ansi(help_res.output).plain
    assert "--loop" in help_text and "--no-loop" in help_text

    tracks, natives, profiles = _make_tracks(
        [
            (1, 2.0, "国语", 80),
            (2, 2.1, "国语", 82),
            (3, 8.6, "英语", 140),
            (4, 8.8, "英语", 142),
        ]
    )
    sim = compute_fusion_similarity_matrix(natives, profiles)
    report = build_sort_proof_report(
        dirid=7,
        title="终端实证单",
        mode_value="smooth_flow",
        mode_label="丝滑渐变流",
        tracks=tracks,
        natives=natives,
        profiles=profiles,
        sim=sim,
        ordered_indices=[0, 2, 1, 3],
        loop_closure=False,
        provider_key="native_only",
    )

    buf = StringIO()
    console = Console(file=buf, width=140, force_terminal=False)
    render_proof_report(report, console=console)
    proof_out = buf.getvalue()
    assert "退步" in proof_out
    assert "无 Key 原生模式" in proof_out
    assert "BPM 覆盖 4/4" in proof_out

    results = {
        mode: sort_playlist(
            natives,
            profiles,
            mode=mode,
            shuffle_seed=42 if mode == SortMode.SMART_SHUFFLE else None,
            precomputed_sim=sim,
            loop_closure=True,
        )
        for mode in (
            SortMode.SMOOTH_FLOW,
            SortMode.STYLE_BLOCKS,
            SortMode.MOOD_ARC,
            SortMode.ACTIVE_TO_CALM,
            SortMode.CALM_TO_ACTIVE,
            SortMode.SMART_SHUFFLE,
        )
    }
    fake_songs = [type("FakeSong", (), {"name": t.title})() for t in tracks]
    buf2 = StringIO()
    console2 = Console(file=buf2, width=140, force_terminal=False)
    render_compare_table(
        playlist_title="终端对比单",
        dirid=7,
        songs=fake_songs,  # type: ignore[arg-type]
        ordered_profiles=profiles,
        results=results,
        loop_closure=True,
        console=console2,
    )
    cmp_out = buf2.getvalue()
    assert "统一闭环口径" in cmp_out
    assert "尾→首循环" in cmp_out


def test_sqlite_schema_version_indexes_and_legacy_upgrade_backup(tmp_path: Path) -> None:
    # 1) Fresh DB gets both additive indexes and SCHEMA_VERSION
    fresh_db = tmp_path / "fresh.db"
    with SongCacheDB(fresh_db):
        pass

    with sqlite3.connect(fresh_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        indexes = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_songs_native_updated_at" in indexes
        assert "idx_songs_profile_provider" in indexes

    # Re-opening does not create spurious backups
    with SongCacheDB(fresh_db):
        pass
    assert list(tmp_path.glob("fresh.db.before-operations-*.bak")) == []

    # 2) Legacy v0.1.0 DB (user_version=0, no playlist_operations) still creates a verified backup
    legacy_db = tmp_path / "legacy.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.executescript(
            """
            CREATE TABLE songs_native (
                song_id INTEGER PRIMARY KEY,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO songs_native VALUES (1, '{}', '2026-01-01T00:00:00+00:00');
            """
        )

    with SongCacheDB(legacy_db):
        pass

    backups = list(tmp_path.glob("legacy.db.before-operations-*.bak"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as bak_conn:
        assert bak_conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
    with sqlite3.connect(legacy_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        indexes = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_songs_native_updated_at" in indexes
        assert "idx_songs_profile_provider" in indexes


@pytest.mark.asyncio
async def test_connectivity_probe_closes_provider_on_success_and_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qqmusic_smart_sorter.config import AIProviderMode, Settings
    from qqmusic_smart_sorter.services import settings_service

    closed: list[str] = []

    class _FakeProvider:
        cache_key = "fake_probe_provider"

        def __init__(self, *, fail: bool) -> None:
            self._fail = fail

        async def enrich_profiles(self, songs):
            if self._fail:
                raise RuntimeError("boom")
            return [
                SongMusicProfile(
                    song_id=songs[0].song_id,
                    primary_genre="Pop",
                    sub_genre="Ballad",
                    energy=5.0,
                    valence=5.0,
                    vibe_summary="ok",
                )
            ]

        async def aclose(self) -> None:
            closed.append("fail" if self._fail else "ok")

    cfg = Settings(QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY)

    monkeypatch.setattr(settings_service, "create_provider", lambda *_a, **_k: _FakeProvider(fail=False))
    res = await settings_service.test_ai_provider_connectivity(cfg)
    assert res["ok"] is True
    assert closed == ["ok"]

    monkeypatch.setattr(settings_service, "create_provider", lambda *_a, **_k: _FakeProvider(fail=True))
    with pytest.raises(RuntimeError, match="boom"):
        await settings_service.test_ai_provider_connectivity(cfg)
    assert closed == ["ok", "fail"]


@pytest.mark.asyncio
async def test_enrich_playlist_tracks_lazy_provider_factory_skips_sdk_on_cache_hit(
    tmp_path: Path,
) -> None:
    from qqmusic_smart_sorter.services.playlist_service import enrich_playlist_tracks

    song = SimpleNamespace(
        id=701,
        mid="m701",
        type=0,
        name="懒加载测试",
        subtitle="",
        singer=[SimpleNamespace(name="歌手A")],
        album=SimpleNamespace(name="专辑A"),
        ov=0,
        bpm=90,
        interval=200,
        time_public="2024-01-01",
        cover_url=lambda size=150: "",
    )
    track = TrackMeta.from_song(song)
    nat = SongNativeFeatures(song_id=701, song_mid="m701", title="懒加载测试", singers=["歌手A"])
    prof = SongMusicProfile(song_id=701, primary_genre="Pop", energy=5.0, valence=5.0)

    created = 0
    closed = 0

    class _CountingProvider:
        cache_key = "lazy_test_provider"

        async def enrich_profiles(self, songs):
            return [prof]

        async def aclose(self) -> None:
            nonlocal closed
            closed += 1

    def _factory():
        nonlocal created
        created += 1
        return _CountingProvider()

    db_path = tmp_path / "lazy.db"
    with SongCacheDB(db_path) as db:
        db.upsert_native([nat])
        # 1) Cache miss: creates provider once and closes it once
        _, profiles, _, ai_hits, _ = await enrich_playlist_tracks(
            songs=[song],  # type: ignore[list-item]
            tracks=[track],
            db=db,
            provider_key="lazy_test_provider",
            provider_factory=_factory,
            close_provider=True,
            fetch_native_fn=lambda _s: nat,
        )
        assert ai_hits == 0 and len(profiles) == 1
        assert created == 1 and closed == 1

        # 2) Cache hit: creates ZERO providers
        _, profiles2, _, ai_hits2, _ = await enrich_playlist_tracks(
            songs=[song],  # type: ignore[list-item]
            tracks=[track],
            db=db,
            provider_key="lazy_test_provider",
            provider_factory=_factory,
            close_provider=True,
            fetch_native_fn=lambda _s: nat,
        )
        assert ai_hits2 == 1 and len(profiles2) == 1
        assert created == 1 and closed == 1
