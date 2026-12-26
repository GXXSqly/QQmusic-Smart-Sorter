"""Comprehensive Phase 2.6 tests: provider retry/parsing, cache protection, fingerprint latch, and apply/undo safety."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fixtures_offline import StudioClient as TestClient
from qqmusic_api import Credential, CredentialExpiredError, NetworkError

from qqmusic_smart_sorter.auth.qr_login import _open_image_viewer
from qqmusic_smart_sorter.config import AIProviderMode, Settings
from qqmusic_smart_sorter.providers.base import (
    CURRENT_PROFILE_SCHEMA_VERSION,
    SongMusicProfile,
    SongNativeFeatures,
)
from qqmusic_smart_sorter.providers.gemini import GeminiProvider
from qqmusic_smart_sorter.providers.openai_compat import OpenAICompatibleProvider
from qqmusic_smart_sorter.providers.prompts import BatchSongProfilesSchema, SongProfileItemSchema
from qqmusic_smart_sorter.qqmusic.client import SafeQQMusicClient
from qqmusic_smart_sorter.storage import SnapshotManager, SongCacheDB
from qqmusic_smart_sorter.web import create_web_app


class _FakeAPIError(Exception):
    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def _make_fake_song(
    song_id: int,
    title: str,
    *,
    singer: str = "周杰伦",
    album: str = "叶惠美",
    song_type: int = 0,
    bpm: int = 76,
    ov: int = 0,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=song_id,
        mid=f"mid{song_id}",
        type=song_type,
        name=title,
        subtitle="",
        singer=[SimpleNamespace(name=singer)],
        album=SimpleNamespace(name=album),
        ov=ov,
        bpm=bpm,
        interval=240,
        time_public="2003-07-31",
        cover_url=lambda size=150: f"https://example.test/{song_id}_{size}.jpg",
    )


def _make_sample_natives() -> list[SongNativeFeatures]:
    return [
        SongNativeFeatures(
            song_id=1001,
            song_mid="mid1001",
            title="晴天",
            singers=["周杰伦"],
            album="叶惠美",
            bpm=68,
            genre="Pop",
            language="国语",
            pub_time="2003-07-31",
        ),
        SongNativeFeatures(
            song_id=1002,
            song_mid="mid1002",
            title="搁浅 (Live)",
            singers=["周杰伦"],
            album="2004 无与伦比 演唱会 Live CD",
            bpm=72,
            genre="Pop",
            language="国语",
            pub_time="2005-01-21",
        ),
    ]


# ---------------------------------------------------------------------------
# 1. GeminiProvider & OpenAICompatibleProvider tests (parsing, retry, fallback)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gemini_provider_retry_parsing_and_fallback() -> None:
    provider = GeminiProvider(
        api_key="dummy-key",
        model="gemini-4-neon",
        embedding_model="gemini-embedding-2",
        max_retries=2,
        retry_base_delay=0.0,
    )

    parsed_batch = BatchSongProfilesSchema(
        profiles=[
            SongProfileItemSchema(
                song_id=1001,
                primary_genre="华语流行",
                sub_genre="校园民谣流行",
                instrumentation="木吉他+鼓组",
                detected_version="original",
                energy=4.4,
                valence=4.8,
                tempo_feel=4.2,
                acousticness=7.2,
                vibe_summary="经典校园回忆杀，温柔微酸",
            )
            # Intentionally omit song_id=1002 to verify native fallback!
        ]
    )

    gen_calls = 0

    async def fake_generate_content(**_kwargs):
        nonlocal gen_calls
        gen_calls += 1
        if gen_calls == 1:
            raise _FakeAPIError("429 RESOURCE_EXHAUSTED", 429)
        return SimpleNamespace(parsed=parsed_batch, text="")

    emb_calls = 0

    async def fake_embed_content(**_kwargs):
        nonlocal emb_calls
        emb_calls += 1
        if emb_calls == 1:
            raise _FakeAPIError("503 Service Unavailable", 503)
        return SimpleNamespace(
            embeddings=[
                SimpleNamespace(values=[0.1, 0.2, 0.3]),
                SimpleNamespace(values=[0.4, 0.5, 0.6]),
            ]
        )

    provider._client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(
                generate_content=fake_generate_content,
                embed_content=fake_embed_content,
            )
        )
    )

    natives = _make_sample_natives()
    enriched = await provider.enrich_profiles(natives)
    assert gen_calls == 2
    assert emb_calls == 2
    assert len(enriched) == 2

    # First track parsed from Gemini with detected_version & schema v2
    assert enriched[0].song_id == 1001
    assert enriched[0].detected_version == "original"
    assert enriched[0].profile_schema_version == CURRENT_PROFILE_SCHEMA_VERSION
    assert enriched[0].embedding == [0.1, 0.2, 0.3]

    # Second track fell back gracefully without crashing or dropping
    assert enriched[1].song_id == 1002
    assert enriched[1].provider_tag.endswith(":fallback")
    assert enriched[1].embedding == [0.4, 0.5, 0.6]


@pytest.mark.asyncio
async def test_gemini_provider_does_not_retry_auth_error() -> None:
    provider = GeminiProvider(
        api_key="bad-key",
        max_retries=3,
        retry_base_delay=0.0,
    )
    calls = 0

    async def fake_generate_content(**_kwargs):
        nonlocal calls
        calls += 1
        raise _FakeAPIError("API key invalid", 401)

    provider._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=fake_generate_content))
    )

    with pytest.raises(_FakeAPIError, match="API key invalid"):
        await provider.analyze_songs(_make_sample_natives()[:1])
    assert calls == 1


@pytest.mark.asyncio
async def test_openai_compat_schema_hint_retry_and_response_format_fallback() -> None:
    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:9999/v1",
        api_key="dummy",
        model="local-test-model",
        embedding_model="local-embed",
        max_retries=2,
        retry_base_delay=0.0,
    )

    seen_prompts: list[str] = []
    chat_calls = 0

    async def fake_chat_create(**kwargs):
        nonlocal chat_calls
        chat_calls += 1
        seen_prompts.append(kwargs["messages"][1]["content"])
        if chat_calls == 1:
            # First call fails with transient 429 — MUST retry WITH response_format!
            assert "response_format" in kwargs
            raise _FakeAPIError("Rate limit reached", 429)
        if chat_calls == 2:
            # Second call rejects response_format with 400 — MUST fall back without response_format
            assert "response_format" in kwargs
            raise _FakeAPIError("response_format json_object unsupported", 400)
        # Third call succeeds without response_format and returns fenced JSON
        assert "response_format" not in kwargs
        fenced = (
            "```json\n"
            '{"profiles": ['
            '{"song_id": 1001, "primary_genre": "华语流行", "sub_genre": "抒情", '
            '"instrumentation": "木吉他", "detected_version": "original", '
            '"energy": 4.2, "valence": 5.0, "tempo_feel": 4.0, "acousticness": 7.5, '
            '"vibe_summary": "温柔校园抒情"},'
            '{"song_id": 1002, "primary_genre": "华语流行", "sub_genre": "演唱会现场", '
            '"instrumentation": "钢琴+乐队", "detected_version": "invalid_garbage", '
            '"energy": 5.5, "valence": 4.0, "tempo_feel": 4.5, "acousticness": 6.0, '
            '"vibe_summary": "深情现场演绎"}'
            "]}\n```"
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=fenced))]
        )

    async def fake_embed_create(**_kwargs):
        return SimpleNamespace(
            data=[
                SimpleNamespace(index=1, embedding=[0.7, 0.8]),
                SimpleNamespace(index=0, embedding=[0.2, 0.3]),
            ]
        )

    provider._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_chat_create)),
        embeddings=SimpleNamespace(create=fake_embed_create),
    )

    enriched = await provider.enrich_profiles(_make_sample_natives())
    assert chat_calls == 3
    assert "detected_version" in seen_prompts[0]
    assert "live_collab" in seen_prompts[0]
    assert enriched[0].detected_version == "original"
    assert enriched[0].profile_schema_version == CURRENT_PROFILE_SCHEMA_VERSION
    assert enriched[0].embedding == [0.2, 0.3]
    # Invalid detected_version is safely normalized to "" (so metadata rules can take over)
    assert enriched[1].detected_version == ""
    assert enriched[1].embedding == [0.7, 0.8]


# ---------------------------------------------------------------------------
# 2. Native fetch error classification & SQLite cache poisoning prevention
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_native_features_protects_cache_from_transient_errors(tmp_path: Path) -> None:
    cred = Credential(musicid=12345, musickey="Q_H_L_dummy")
    safe_client = SafeQQMusicClient(cred, delay_min=0.0, delay_max=0.0)
    song = _make_fake_song(2001, "晴天")

    # Case A: All endpoints succeed cleanly (even if lyric is empty) -> NOT degraded -> cached
    safe_client._client = SimpleNamespace(
        song=SimpleNamespace(
            get_detail=AsyncMock(
                return_value=SimpleNamespace(
                    genre=[SimpleNamespace(value="Pop")],
                    lan=[SimpleNamespace(value="国语")],
                    pub_time=[SimpleNamespace(value="2003-07-31")],
                )
            ),
            get_labels=AsyncMock(return_value=SimpleNamespace(labels=[])),
            get_similar_song=AsyncMock(return_value=SimpleNamespace(song=[], tag=[])),
            get_related_songlist=AsyncMock(return_value=SimpleNamespace(songlist=[])),
        ),
        lyric=SimpleNamespace(get_lyric=AsyncMock(return_value=SimpleNamespace(lyric=""))),
    )
    ok_feat = await safe_client.fetch_song_native_features(song, max_retries=1, retry_delay=0.0)
    assert ok_feat.fetch_degraded is False
    assert ok_feat.fetch_errors == []

    # Case B: Only get_lyric raises non-transient "no lyric" error -> core metadata intact -> NOT degraded
    safe_client._client.lyric.get_lyric = AsyncMock(side_effect=RuntimeError("no lyric for instrumental"))
    no_lrc_feat = await safe_client.fetch_song_native_features(song, max_retries=0, retry_delay=0.0)
    assert no_lrc_feat.fetch_degraded is False
    assert len(no_lrc_feat.fetch_errors) == 1

    # Case C: Core endpoint fails with NetworkError after retry -> fetch_degraded=True -> SKIPPED by upsert_native!
    detail_mock = AsyncMock(side_effect=NetworkError("connection reset"))
    safe_client._client.song.get_detail = detail_mock
    degraded_feat = await safe_client.fetch_song_native_features(song, max_retries=1, retry_delay=0.0)
    assert detail_mock.await_count == 2  # initial + 1 retry
    assert degraded_feat.fetch_degraded is True
    assert any("get_detail" in e for e in degraded_feat.fetch_errors)

    with SongCacheDB(tmp_path / "cache.db") as db:
        saved_bad = db.upsert_native([degraded_feat])
        assert saved_bad == 0
        assert db.get_native_map([2001]) == {}

        saved_good = db.upsert_native([ok_feat])
        assert saved_good == 1
        assert 2001 in db.get_native_map([2001])

    # Case D: CredentialExpiredError MUST NEVER be swallowed
    safe_client._client.song.get_detail = AsyncMock(
        side_effect=CredentialExpiredError("expired", code=1000)
    )
    with pytest.raises(CredentialExpiredError):
        await safe_client.fetch_song_native_features(song, max_retries=1, retry_delay=0.0)


# ---------------------------------------------------------------------------
# 3. Legacy cache missing `detected_version` detection & incremental backfill
# ---------------------------------------------------------------------------


def test_legacy_cache_version_backfill_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.GEMINI_AI_STUDIO,
        GEMINI_API_KEY="dummy-test-key",
    )
    settings.ensure_local_dirs()
    pkey = "gemini_ai_studio:gemini-4-neon+gemini-embedding-2@768"
    natives = _make_sample_natives()

    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.upsert_native(natives)
        # Song 1001 already has detected_version + schema v2; song 1002 is legacy (empty detected_version, v1)
        db.upsert_profiles(
            [
                SongMusicProfile(
                    song_id=1001,
                    primary_genre="华语流行",
                    detected_version="original",
                    provider_tag=pkey,
                    profile_schema_version=CURRENT_PROFILE_SCHEMA_VERSION,
                ),
                SongMusicProfile(
                    song_id=1002,
                    primary_genre="华语流行",
                    detected_version="",
                    provider_tag=pkey,
                    profile_schema_version=1,
                ),
            ],
            pkey,
        )
        assert db.count_profiles_missing_version(pkey) == 1
        assert [n.song_id for n in db.list_natives_missing_version(pkey)] == [1002]

    called_ids: list[int] = []

    class _FakeBackfillProvider:
        cache_key = pkey

        async def enrich_profiles(self, songs):
            called_ids.extend(s.song_id for s in songs)
            return [
                SongMusicProfile(
                    song_id=s.song_id,
                    primary_genre="华语流行",
                    detected_version="live_cover",
                    provider_tag=pkey,
                    profile_schema_version=CURRENT_PROFILE_SCHEMA_VERSION,
                    embedding=[0.5, 0.5],
                )
                for s in songs
            ]

    monkeypatch.setattr(
        "qqmusic_smart_sorter.services.playlist_service.create_provider",
        lambda _cfg, override_mode=None: _FakeBackfillProvider(),
    )
    # The library listing derives the cache key purely (no SDK client is ever created there).
    from qqmusic_smart_sorter.providers import provider_cache_key

    assert provider_cache_key(settings) == pkey

    app = create_web_app(settings)
    with TestClient(app) as client:
        r_before = client.get("/api/cache/songs")
        assert r_before.status_code == 200
        assert r_before.json()["missing_version_count"] == 1

        r_prog_idle = client.get("/api/cache/refresh_versions/progress")
        assert r_prog_idle.status_code == 200
        assert r_prog_idle.json()["running"] is False

        r_refresh = client.post("/api/cache/refresh_versions", json={
            "task_version": client.get("/api/cache/songs").json()["task_version"], "confirm_all": True
        })
        assert r_refresh.status_code == 200
        body = r_refresh.json()
        assert body["ok"] is True
        assert body["updated_count"] == 1
        assert body["remaining_missing"] == 0
        # Song 1002 transitioned from metadata-inferred live_original -> AI live_cover
        assert body["changed_count"] == 1
        assert body["changes"][0]["song_id"] == 1002
        assert body["changes"][0]["old_version_type"] == "live_original"
        assert body["changes"][0]["new_version_type"] == "live_cover"
        assert body["version_breakdown"] == {"翻唱 Live": 1}
        # Crucial: ONLY song 1002 was sent to AI, NOT already-upgraded song 1001!
        assert called_ids == [1002]

        r_prog_done = client.get("/api/cache/refresh_versions/progress")
        assert r_prog_done.status_code == 200
        assert r_prog_done.json()["stage"] == "done"
        assert r_prog_done.json()["percent"] == 100

        r_after = client.get("/api/cache/songs")
        assert r_after.json()["missing_version_count"] == 0


# ---------------------------------------------------------------------------
# 4. Web /api/diff fingerprint skip, /apply safety + cloud_update_time latch, /undo allow_diff
# ---------------------------------------------------------------------------


class _FakeCloudClient:
    """In-memory mock of SafeQQMusicClient for zero-network Web API safety testing."""

    def __init__(self, songs: list[SimpleNamespace], update_time: int = 1700001000) -> None:
        self.songs = list(songs)
        self.update_time = update_time
        self.dirid = 54
        self.tid = 9819998391
        self.title = "38"
        self.declared_total_override: int | None = None
        self.get_detail_calls = 0
        self.reorder_calls = 0

    async def open(self):
        return self

    async def close(self):
        return None

    async def check_expired(self) -> bool:
        return False

    async def list_created_playlists(self):
        return [
            SimpleNamespace(
                dirid=self.dirid,
                id=self.tid,
                title=self.title,
                songnum=len(self.songs),
                update_time=self.update_time,
                invalid=False,
            )
        ]

    async def get_playlist_all_songs(self, songlist_id: int, *, dirid: int = 0, page_size: int = 50):
        _ = (songlist_id, dirid, page_size)
        self.get_detail_calls += 1
        total = self.declared_total_override if self.declared_total_override is not None else len(self.songs)
        return SimpleNamespace(total=total), list(self.songs)

    async def fetch_song_native_features(self, song, **kwargs):
        return SongNativeFeatures(song_id=song.id, song_type=song.type, title=song.name)

    async def reorder_songs_safe(self, *, dirid: int, tid: int, current_songs, target_songs) -> bool:
        from qqmusic_smart_sorter.qqmusic.client import validate_reorder_permutation

        _ = (dirid, tid)
        validate_reorder_permutation(current_songs, target_songs)
        self.reorder_calls += 1
        by_pair: dict[tuple[int, int], list[SimpleNamespace]] = {}
        for s in self.songs:
            by_pair.setdefault((s.id, s.type), []).append(s)
        new_order: list[SimpleNamespace] = []
        for pair in target_songs:
            new_order.append(by_pair[pair].pop(0))
        self.songs = new_order
        self.update_time += 120
        return True


def _seed_playlist_db(
    db_path: Path,
    fake_client: _FakeCloudClient,
    *,
    with_baseline: bool = True,
) -> None:
    natives: list[SongNativeFeatures] = []
    profiles: list[SongMusicProfile] = []
    seen: set[int] = set()
    for idx, s in enumerate(fake_client.songs):
        if s.id in seen:
            continue
        seen.add(s.id)
        natives.append(
            SongNativeFeatures(
                song_id=s.id,
                song_mid=s.mid,
                song_type=s.type,
                title=s.name,
                singers=[sg.name for sg in s.singer],
                album=s.album.name,
                cover_url=s.cover_url(150),
                bpm=s.bpm,
                genre="Pop",
                language="国语",
            )
        )
        profiles.append(
            SongMusicProfile(
                song_id=s.id,
                primary_genre="华语流行",
                sub_genre="抒情",
                detected_version="original",
                energy=3.0 + idx * 1.5,
                valence=5.0,
                tempo_feel=4.0 + idx,
                acousticness=6.0,
                profile_schema_version=CURRENT_PROFILE_SCHEMA_VERSION,
                embedding=[1.0 - idx * 0.2, idx * 0.2, 0.1],
            )
        )

    with SongCacheDB(db_path) as db:
        db.activate(12345)
        db.save_playlist_catalog(
            [(fake_client.dirid, fake_client.tid, fake_client.title, len(fake_client.songs), fake_client.update_time)]
        )
        db.save_playlist_tracks_cache(
            dirid=fake_client.dirid,
            tid=fake_client.tid,
            title=fake_client.title,
            declared_total=len(fake_client.songs),
            tracks=[
                {
                    "song_id": s.id,
                    "song_type": s.type,
                    "song_mid": s.mid,
                    "title": s.name,
                    "subtitle": "",
                    "singers": [sg.name for sg in s.singer],
                    "album": s.album.name,
                    "cover_url": s.cover_url(150),
                    "ov": s.ov,
                }
                for s in fake_client.songs
            ],
            cloud_update_time=fake_client.update_time,
        )
        db.upsert_native(natives)
        db.upsert_profiles(profiles, "native_only")
        if with_baseline:
            db.save_playlist_state(
                dirid=fake_client.dirid,
                tid=fake_client.tid,
                title=fake_client.title,
                song_ids=[s.id for s in fake_client.songs],
            )


def test_web_diff_fingerprint_skip_apply_latch_and_undo_allow_diff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Avoid real 1.5s sleep during cloud read-back verification in unit test
    monkeypatch.setattr(asyncio, "sleep", AsyncMock(return_value=None))

    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    settings.ensure_local_dirs()

    # Include duplicate song_id=502 to test duplicate-track edge case too!
    songs = [
        _make_fake_song(501, "歌A"),
        _make_fake_song(502, "歌B"),
        _make_fake_song(502, "歌B"),
        _make_fake_song(503, "歌C"),
    ]
    fake_cloud = _FakeCloudClient(songs, update_time=1700001000)
    db_path = settings.data_dir / "songs_profile.db"
    _seed_playlist_db(db_path, fake_cloud, with_baseline=True)

    monkeypatch.setattr(
        "qqmusic_smart_sorter.web.state.SafeQQMusicClient",
        lambda *_args, **_kwargs: fake_cloud,
    )
    monkeypatch.setattr(
        "qqmusic_smart_sorter.web.state.KeyringCredentialStore.load",
        lambda _self: Credential(musicid=12345, musickey="Q_H_L_dummy"),
    )

    app = create_web_app(settings)
    with TestClient(app) as client:
        # 1) /api/diff with identical (songnum, update_time) -> 0 detail calls (fingerprint skip!)
        r_diff1 = client.post("/api/diff", json={"active_dirid": 54})
        assert r_diff1.status_code == 200
        d1 = r_diff1.json()
        assert d1["skipped_count"] == 1
        assert d1["fetched_count"] == 0
        assert fake_cloud.get_detail_calls == 0

        # 2) Load from local SQLite
        r_load = client.post("/api/playlists/54/load", json={"provider": "native_only"})
        assert r_load.status_code == 200
        assert r_load.json()["load_source"] == "sqlite"

        # 3) Safety lock: non-permutation rejected (400)
        r_bad_perm = client.post(
            "/api/playlists/54/apply",
            json={"mode": "smooth_flow", "ordered_indices": [0, 1, 1, 3]},
        )
        assert r_bad_perm.status_code == 400

        def confirmation(order):
            r = client.post("/api/playlists/54/evaluate_custom", json={"ordered_indices": order})
            assert r.is_success
            return r.json()["operation_id"]

        # 4) Safety lock: total mismatch / truncation rejected (409)
        fake_cloud.declared_total_override = 99
        r_trunc = client.post(
            "/api/playlists/54/apply",
            json={"mode": "smooth_flow", "ordered_indices": [3, 2, 1, 0], "operation_id": confirmation([3, 2, 1, 0])},
        )
        assert r_trunc.status_code == 409
        fake_cloud.declared_total_override = None

        # 5) Unchanged order apply preserves existing cloud_update_time (never resets to 0!)
        r_noop = client.post(
            "/api/playlists/54/apply",
            json={"mode": "smooth_flow", "ordered_indices": [0, 1, 2, 3], "operation_id": confirmation([0, 1, 2, 3])},
        )
        assert r_noop.status_code == 200
        assert r_noop.json()["changed"] is False
        assert r_noop.json()["cloud_update_time"] == 1700001000
        with SongCacheDB(db_path) as db:
            cached = db.load_playlist_tracks_cache(54)
            assert cached is not None and cached.cloud_update_time == 1700001000

        # Like the browser, reload after completing an operation, including a no-op.
        assert client.post("/api/playlists/54/load", json={}).is_success
        # 6) Real reorder apply succeeds, writes snapshot, latches NEW cloud_update_time!
        r_apply = client.post(
            "/api/playlists/54/apply",
            json={
                "mode": "smooth_flow",
                "ordered_indices": [3, 0, 1, 2],
                "operation_id": confirmation([3, 0, 1, 2]),
                "score_before": 0.4,
                "score_after": 0.7,
            },
        )
        assert r_apply.status_code == 200
        apply_body = r_apply.json()
        assert apply_body["ok"] is True
        assert apply_body["changed"] is True
        assert apply_body["cloud_update_time"] == 1700001120
        snap_id = apply_body["snapshot_id"]

        with SongCacheDB(db_path) as db:
            cached_after = db.load_playlist_tracks_cache(54)
            assert cached_after is not None
            assert cached_after.cloud_update_time == 1700001120
            assert [t["song_id"] for t in cached_after.tracks] == [503, 501, 502, 502]

        # 7) Immediately patrolling /api/diff after apply MUST hit fingerprint skip (0 detail calls)!
        before_calls = fake_cloud.get_detail_calls
        r_diff2 = client.post("/api/diff", json={"active_dirid": 54})
        assert r_diff2.status_code == 200
        assert r_diff2.json()["skipped_count"] == 1
        assert r_diff2.json()["fetched_count"] == 0
        assert fake_cloud.get_detail_calls == before_calls

        # 8) Simulate user adding a brand new song on QQ Music App (song_id=504)
        fake_cloud.songs.insert(0, _make_fake_song(504, "新歌D"))
        fake_cloud.update_time += 60

        # /api/diff detects drift and fetches once
        r_diff3 = client.post("/api/diff", json={"active_dirid": 54})
        assert r_diff3.status_code == 200
        d3 = r_diff3.json()
        assert d3["fetched_count"] == 1
        assert d3["diffs"][0]["added_count"] == 1
        assert d3["diffs"][0]["added_titles"] == ["新歌D"]

        # 9) Undo without allow_diff MUST be blocked (409) because song 504 was added
        r_undo_blocked = client.post(f"/api/snapshots/{snap_id}/preview", json={"allow_diff": False})
        assert r_undo_blocked.status_code == 409

        # 10) Undo WITH allow_diff=True keeps new song 504 at top, restores [501, 502, 502, 503], AND latches update_time!
        preview = client.post(f"/api/snapshots/{snap_id}/preview", json={"allow_diff": True}).json()
        r_undo_ok = client.post(f"/api/snapshots/{snap_id}/undo",
                                json={"allow_diff": True,"operation_id":preview["operation_id"]})
        assert r_undo_ok.status_code == 200
        undo_body = r_undo_ok.json()
        assert undo_body["ok"] is True
        assert undo_body["cloud_update_time"] == fake_cloud.update_time
        assert [s.id for s in fake_cloud.songs] == [504, 501, 502, 502, 503]

        with SongCacheDB(db_path) as db:
            cached_undo = db.load_playlist_tracks_cache(54)
            assert cached_undo is not None
            assert cached_undo.cloud_update_time == fake_cloud.update_time

        # Snapshot exists on disk cleanly
        snap = SnapshotManager(settings.snapshot_dir).load_snapshot(snap_id)
        assert [e.song_id for e in snap.before_songs] == [501, 502, 502, 503]


def test_open_image_viewer_cross_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = tmp_path / "qr.png"
    dummy.write_bytes(b"png")

    # macOS
    monkeypatch.setattr("qqmusic_smart_sorter.auth.qr_login.sys.platform", "darwin")
    popen_mac = MagicMock()
    monkeypatch.setattr("qqmusic_smart_sorter.auth.qr_login.subprocess.Popen", popen_mac)
    assert _open_image_viewer(dummy) is True
    assert popen_mac.call_args.args[0] == ["open", str(dummy)]

    # Linux with xdg-open
    monkeypatch.setattr("qqmusic_smart_sorter.auth.qr_login.sys.platform", "linux")
    monkeypatch.setattr("qqmusic_smart_sorter.auth.qr_login.shutil.which", lambda cmd: "/usr/bin/xdg-open")
    popen_linux = MagicMock()
    monkeypatch.setattr("qqmusic_smart_sorter.auth.qr_login.subprocess.Popen", popen_linux)
    assert _open_image_viewer(dummy) is True
    assert popen_linux.call_args.args[0] == ["/usr/bin/xdg-open", str(dummy)]

    # Linux without xdg-open
    monkeypatch.setattr("qqmusic_smart_sorter.auth.qr_login.shutil.which", lambda _cmd: None)
    assert _open_image_viewer(dummy) is False
