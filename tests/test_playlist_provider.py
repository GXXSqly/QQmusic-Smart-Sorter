"""Replay the browser's real playlist load bodies with a local SDK stub."""

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from test_p1_reliability_and_regression import BASE, _make_studio_env
from test_phase26 import _make_fake_song
from test_review_regressions import _openai_provider


@pytest.mark.skipif(not shutil.which("node"), reason="Browser integration requires Node.js")
def test_playlist_provider_scope(tmp_path, monkeypatch):
    songs = [_make_fake_song(i, f"Target-{i}") for i in (1, 2, 3)]
    cfg, _, app = _make_studio_env(tmp_path, monkeypatch, songs)
    cfg.openai_base_url = "http://localhost:9/v1"
    cfg.openai_model = "m"
    cfg.openai_embedding_model = None
    reply = SimpleNamespace(message=SimpleNamespace(content='{"profiles":[]}'))
    send = AsyncMock(return_value=SimpleNamespace(choices=[reply]))
    _openai_provider(monkeypatch, SimpleNamespace(create=send))
    with TestClient(app) as client:
        directory = client.get("/api/playlists").json()
        target = directory["playlists"][0]
        script = Path(__file__).with_name("playlist_provider.mjs")
        run = subprocess.run(
            ["node", str(script)],
            input=json.dumps({"engine": directory["engine"], "target": target}),
            capture_output=True, encoding="utf-8", timeout=20,
        )
        assert run.returncode == 0, run.stderr
        captured = json.loads(run.stdout)
        results = captured["results"]
        for path in ("manual", "skip", "next", "sameSettings"):
            event = results[path]
            response = client.post(BASE + "load", json=event["body"])
            assert response.is_success, response.text
            assert send.await_count == 0, path
            assert response.json()["is_native_engine"] and "provider" not in event["body"]
            assert event["selector"] == "native_only" and "原生模式" in event["note"]
        assert all("provider" not in body for body in captured["stale"])
        explicit = results["explicit"]
        assert explicit["selector"] == explicit["body"]["provider"] == "openai_compatible"
        response = client.post(BASE + "load", json=explicit["body"])
        assert response.is_success and not response.json()["is_native_engine"]
        send.assert_awaited_once()
        prompt = send.await_args.kwargs["messages"][-1]["content"]
        assert all(song.name in prompt for song in songs)
