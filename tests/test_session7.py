"""Session 7 tests: Zero-account interactive demo sandbox (`qmss ui --demo`),
100% real pure-Mandarin 4-drama OST emergent clustering, `gemini-embedding-2` batch
Content wrapping regression guard, and strict filesystem/keyring isolation.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from qqmusic_smart_sorter.cli import app as cli_app
from qqmusic_smart_sorter.config import SortMode
from qqmusic_smart_sorter.providers.gemini import GeminiProvider
from qqmusic_smart_sorter.services import (
    DEMO_FAVORITES_DIRID,
    DEMO_HERO_DIRID,
    DEMO_MIX_DIRID,
    DEMO_NEW_SONGS_DIRID,
)
from qqmusic_smart_sorter.services.demo_sandbox import DEMO_OST_DATA_PATH
from qqmusic_smart_sorter.web import create_demo_web_app


def _drama_by_song_id() -> dict[int, str]:
    payload = json.loads(DEMO_OST_DATA_PATH.read_text(encoding="utf-8"))
    return {int(item["native"]["song_id"]): str(item["drama"]) for item in payload["tracks"]}


def _count_contiguous_drama_runs(tracks: list[dict], drama_map: dict[int, str]) -> int:
    runs = 0
    prev = None
    for t in tracks:
        d = drama_map[int(t["song_id"])]
        if d != prev:
            runs += 1
            prev = d
    return runs


def test_demo_sandbox_real_pure_mandarin_ost_clustering_and_isolation(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify `create_demo_web_app()` uses 100% real pure-Mandarin 768-dim OST data,
    emergently clusters all 4 recent hit dramas 3+3+3+3 intact without drama-grouping rules,
    and never touches real `.env`, `data/`, `snapshots/`, or OS keyring.
    """
    monkeypatch.chdir(tmp_path)

    # Confirm shipped JSON has 12 pure-Mandarin tracks with genuine 768-dim embeddings & stripped lyrics
    raw_json = json.loads(DEMO_OST_DATA_PATH.read_text(encoding="utf-8"))
    assert len(raw_json["tracks"]) == 12
    for item in raw_json["tracks"]:
        assert item["native"]["language"] == "国语"
        assert item["native"]["lyric_snippet"] == ""
        assert len(item["profile"]["embedding"]) == 768

    drama_map = _drama_by_song_id()
    app = create_demo_web_app()
    sandbox_root = app.state.studio.db_path.parent.parent
    assert sandbox_root.exists()

    with TestClient(app) as client:
        # 1) Status advertises demo_mode & default hero OST playlist
        st = client.get("/api/status").json()
        assert st["demo_mode"] is True
        assert st["demo_default_dirid"] == DEMO_HERO_DIRID
        assert st["auth"]["logged_in"] is True
        assert st["auth"]["demo_mode"] is True

        # 2) Catalog contains all 4 curated zero-privacy demo playlists
        pls = client.get("/api/playlists").json()
        dirids = [p["dirid"] for p in pls["playlists"]]
        assert dirids == [
            DEMO_HERO_DIRID,
            DEMO_MIX_DIRID,
            DEMO_NEW_SONGS_DIRID,
            DEMO_FAVORITES_DIRID,
        ]

        # 3) Hero pure-Mandarin OST playlist: 12 interleaved songs -> 4 intact 3-song drama arcs!
        hero = client.post(f"/api/playlists/{DEMO_HERO_DIRID}/load", json={}).json()
        assert hero["count"] == 12
        assert hero["mode"] == SortMode.SMOOTH_FLOW.value
        assert hero["loop_closure"] is True
        assert hero["score_after"] > hero["score_before"] + 0.08
        assert _count_contiguous_drama_runs(hero["tracks"], drama_map) == 4

        # Switching to native_only inside demo sandbox also works completely offline
        hero_native = client.post(
            f"/api/playlists/{DEMO_HERO_DIRID}/load",
            json={"provider": "native_only"},
        ).json()
        assert hero_native["count"] == 12
        assert hero_native["provider_key"].startswith("native_only")

        # Reload real Gemini 768-dim profile for proof + apply + undo tests
        hero = client.post(
            f"/api/playlists/{DEMO_HERO_DIRID}/load",
            json={"provider": "gemini_ai_studio"},
        ).json()

        # 4) Independent empirical sort proof confirms real-data improvement (0 language tricks!)
        proof = client.post(
            f"/api/playlists/{DEMO_HERO_DIRID}/proof",
            json={
                "mode": hero["mode"],
                "ordered_indices": hero["ordered_indices"],
                "loop_closure": hero["loop_closure"],
            },
        ).json()
        m = proof["metrics"]
        assert m["language_switches"]["single_language"] is True
        assert m["energy_hard_jumps"]["before"] == 2
        assert m["energy_hard_jumps"]["after"] == 0
        assert m["official_bpm_span"]["after_avg"] < m["official_bpm_span"]["before_avg"]
        assert m["official_graph_hits"]["after"] > m["official_graph_hits"]["before"]
        assert all(c["resolution_status"] == "separated" for c in proof["jarring_cases"])

        # 5) Compare all 6 modes works cleanly
        cmp = client.post(f"/api/playlists/{DEMO_HERO_DIRID}/compare", json={}).json()
        assert len(cmp["comparisons"]) == 6

        # 6) Diff patrol detects the +2 new songs waiting on 「周末微醺 · 华语精选」
        diff_resp = client.post("/api/diff", json={"active_dirid": DEMO_HERO_DIRID}).json()
        new_song_diffs = [d for d in diff_resp["diffs"] if d["dirid"] == DEMO_NEW_SONGS_DIRID]
        assert len(new_song_diffs) == 1
        assert new_song_diffs[0]["added_count"] == 2

        # 7) Sandboxed Apply creates a real snapshot in temp dir -> Undo restores exact original order
        orig_first_id = [t["song_id"] for t in sorted(hero["tracks"], key=lambda x: x["orig_pos"])][0]
        apply_res = client.post(
            f"/api/playlists/{DEMO_HERO_DIRID}/apply",
            json={
                "mode": hero["mode"],
                "ordered_indices": hero["ordered_indices"],
                "operation_id": hero["operation_id"],
                "score_before": hero["score_before"],
                "score_after": hero["score_after"],
            },
        ).json()
        assert apply_res["ok"] is True
        assert apply_res["changed"] is True
        snap_id = apply_res["snapshot_id"]

        snaps = client.get("/api/snapshots").json()["snapshots"]
        assert any(s["snapshot_id"] == snap_id for s in snaps)

        preview = client.post(f"/api/snapshots/{snap_id}/preview", json={}).json()
        undo_res = client.post(f"/api/snapshots/{snap_id}/undo", json={"operation_id":preview["operation_id"]}).json()
        assert undo_res["ok"] is True

        reloaded = client.post(f"/api/playlists/{DEMO_HERO_DIRID}/load", json={}).json()
        restored_orig_order = [
            t["song_id"] for t in sorted(reloaded["tracks"], key=lambda x: x["orig_pos"])
        ]
        assert restored_orig_order[0] == orig_first_id

        # 8) Offline QR preview modal & sandboxed Settings modal never leak or write real `.env`
        qr_start = client.post("/api/auth/qr/start", json={"method": "wx"}).json()
        assert qr_start["qr_data_url"].startswith("data:image/svg+xml;base64,")
        qr_poll = client.get(f"/api/auth/qr/{qr_start['session_id']}").json()
        assert qr_poll["status"] == "scan"
        assert client.post(f"/api/auth/qr/{qr_start['session_id']}/cancel").json()["ok"] is True

        settings_view = client.get("/api/settings").json()
        assert settings_view["demo_mode"] is True
        assert settings_view["has_gemini_api_key"] is False

        put_res = client.put("/api/settings", json={"ai_provider": "native_only"}).json()
        assert put_res["ok"] is True
        assert not (tmp_path / ".env").exists()

        test_ai = client.post("/api/settings/test_ai", json={"ai_provider": "gemini_ai_studio"}).json()
        assert test_ai["ok"] is True

        # 9) Cache library endpoint works offline (12 real OST + 12 mixed + 8 weekend = 32 tracks)
        cache_resp = client.get("/api/cache/songs").json()
        assert cache_resp["total_native_count"] == 32

    assert not sandbox_root.exists()
    assert not (tmp_path / "data").exists()
    assert not (tmp_path / "snapshots").exists()
    assert not (tmp_path / ".env").exists()


@pytest.mark.asyncio
async def test_gemini_embed_texts_wraps_content_items_and_falls_back_if_collapsed() -> None:
    """Regression guard: multimodal `gemini-embedding-2` collapses bare `list[str]` into 1 vector;
    ensure `embed_texts` sends explicit `types.Content` objects and falls back per-item if collapsed.
    """
    seen_contents: list[object] = []

    class _FakeModels:
        async def embed_content(self, *, model, contents, config):
            seen_contents.append(contents)
            if isinstance(contents, list):
                # Verify each item is an explicit Content object (not bare str!)
                assert all(not isinstance(item, str) for item in contents)
                return SimpleNamespace(
                    embeddings=[SimpleNamespace(values=[0.1 * (i + 1), 0.2]) for i in range(len(contents))]
                )
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.9, 0.8])])

    provider = GeminiProvider.__new__(GeminiProvider)
    provider._embedding_model = "gemini-embedding-2"
    provider._embedding_dim = 2
    provider._max_retries = 0
    provider._retry_base_delay = 0.0
    provider._client = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))

    vecs = await provider.embed_texts(["歌曲A", "歌曲B", "歌曲C"])
    assert len(vecs) == 3
    assert vecs[0] == [0.1, 0.2]
    assert vecs[2] == [0.30000000000000004, 0.2]

    # Also test defensive fallback if an endpoint still collapses a batch into 1 vector
    class _CollapsingModels:
        async def embed_content(self, *, model, contents, config):
            if isinstance(contents, list):
                return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.5, 0.5])])
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[float(len(contents)), 1.0])])

    provider._client = SimpleNamespace(aio=SimpleNamespace(models=_CollapsingModels()))
    fallback_vecs = await provider.embed_texts(["短", "长一点"])
    assert fallback_vecs == [[1.0, 1.0], [3.0, 1.0]]

    # R09 guard: single-item fallback must reject empty or multi-vector anomalous responses
    class _BadSingleModels:
        async def embed_content(self, *, model, contents, config):
            if isinstance(contents, list):
                return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.5, 0.5])])
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0, 2.0]), SimpleNamespace(values=[3.0, 4.0])])

    provider._client = SimpleNamespace(aio=SimpleNamespace(models=_BadSingleModels()))
    with pytest.raises(RuntimeError, match="单条向量响应数量异常"):
        await provider.embed_texts(["甲", "乙"])


def test_cli_ui_help_exposes_demo_flag() -> None:
    ansi_re = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
    runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "140"})
    res = runner.invoke(cli_app, ["ui", "--help"])
    assert res.exit_code == 0
    clean_output = ansi_re.sub("", res.output)
    assert "--demo" in clean_output
