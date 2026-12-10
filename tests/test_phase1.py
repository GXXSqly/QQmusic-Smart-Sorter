"""Unit tests for Phase 1 storage, providers, similarity matrix, and all 7 sorting modes."""

from __future__ import annotations

from pathlib import Path

import pytest

from qqmusic_smart_sorter.config import SortMode
from qqmusic_smart_sorter.providers import NativeOnlyProvider, SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.qqmusic.client import clean_official_labels, extract_lyric_snippet
from qqmusic_smart_sorter.sorting import compute_fusion_similarity_matrix, sort_playlist
from qqmusic_smart_sorter.storage import SnapshotManager, SnapshotSongEntry, SongCacheDB


def _make_sample_dataset() -> tuple[list[SongNativeFeatures], list[SongMusicProfile]]:
    """Build a synthetic 12-track playlist mixing 3 clearly distinct musical styles."""
    natives = [
        # Soft acoustic ballads / piano (low energy)
        SongNativeFeatures(
            song_id=1, title="静夜钢琴", singers=["久石让"], bpm=72, genre="Soundtrack",
            language="纯音乐", pub_time="2002-01-01", official_labels=["治愈", "纯音乐"],
            similar_song_ids=[2, 3],
        ),
        # High-energy EDM / rock (interleaved to start jagged!)
        SongNativeFeatures(
            song_id=2, title="硬核电音", singers=["Daft Punk"], bpm=132, genre="Electronic",
            language="英语", pub_time="2015-05-01", official_labels=["电音", "燃"],
            similar_song_ids=[6, 10],
        ),
        # Mid-tempo Mandarin R&B
        SongNativeFeatures(
            song_id=3, title="深夜蓝调", singers=["方大同"], bpm=88, genre="R&B",
            language="国语", pub_time="2014-04-01", official_labels=["R&B", "微醺"],
            similar_song_ids=[7, 11],
        ),
        # Soft ballad
        SongNativeFeatures(
            song_id=4, title="雨后民谣", singers=["朴树"], bpm=76, genre="Folk",
            language="国语", pub_time="2003-06-01", official_labels=["民谣", "治愈"],
            similar_song_ids=[1, 8],
        ),
        # Heavy Rock
        SongNativeFeatures(
            song_id=5, title="噪点吉他", singers=["草东没有派对"], bpm=138, genre="Rock",
            language="国语", pub_time="2016-02-01", official_labels=["摇滚", "热血"],
            similar_song_ids=[9, 12],
        ),
        # High-energy Dance
        SongNativeFeatures(
            song_id=6, title="午夜舞池", singers=["Calvin Harris"], bpm=128, genre="Dance",
            language="英语", pub_time="2016-08-01", official_labels=["电音", "动感"],
            similar_song_ids=[2, 10],
        ),
        # Mid-tempo Mandarin R&B
        SongNativeFeatures(
            song_id=7, title="都市晚风", singers=["陶喆"], bpm=92, genre="R&B",
            language="国语", pub_time="2005-01-01", official_labels=["R&B", "复古"],
            similar_song_ids=[3, 11],
        ),
        # Soft piano soundtrack
        SongNativeFeatures(
            song_id=8, title="冬日轻音", singers=["坂本龙一"], bpm=68, genre="Classical",
            language="纯音乐", pub_time="2000-10-01", official_labels=["纯音乐", "安静"],
            similar_song_ids=[1, 4],
        ),
        # Energetic Alt Rock
        SongNativeFeatures(
            song_id=9, title="高速公路", singers=["Coldplay"], bpm=135, genre="Rock",
            language="英语", pub_time="2012-03-01", official_labels=["摇滚", "燃"],
            similar_song_ids=[5, 12],
        ),
        # High-energy Electronic
        SongNativeFeatures(
            song_id=10, title="霓虹脉冲", singers=["Daft Punk"], bpm=126, genre="Electronic",
            language="英语", pub_time="2013-05-01", official_labels=["电音", "复古"],
            similar_song_ids=[2, 6],
        ),
        # Mid-tempo Mandarin Pop/R&B
        SongNativeFeatures(
            song_id=11, title="微醺爵士", singers=["方大同"], bpm=90, genre="R&B",
            language="国语", pub_time="2013-09-01", official_labels=["R&B", "深夜"],
            similar_song_ids=[3, 7],
        ),
        # Punk/Rock
        SongNativeFeatures(
            song_id=12, title="风暴现场", singers=["五月天"], bpm=144, genre="Rock",
            language="国语", pub_time="2011-12-01", official_labels=["摇滚", "高能"],
            similar_song_ids=[5, 9],
        ),
    ]

    # Distinct synthetic 4-dim semantic embeddings aligned with the 3 clusters
    emb_calm = [1.0, 0.0, 0.0, 0.1]
    emb_rnb = [0.1, 1.0, 0.0, 0.2]
    emb_rock = [0.0, 0.0, 1.0, 0.2]
    emb_edm = [0.0, 0.1, 0.85, 0.9]

    profiles = [
        SongMusicProfile(song_id=1, primary_genre="纯音乐", sub_genre="钢琴配乐", energy=2.0, valence=5.0, tempo_feel=2.5, acousticness=9.5, vibe_summary="温柔安静钢琴独奏", embedding=emb_calm),
        SongMusicProfile(song_id=2, primary_genre="电子舞曲", sub_genre="法国电音", energy=9.0, valence=7.5, tempo_feel=8.8, acousticness=0.8, vibe_summary="动感高能合成器电音", embedding=emb_edm),
        SongMusicProfile(song_id=3, primary_genre="华语R&B", sub_genre="都市灵魂乐", energy=5.0, valence=5.5, tempo_feel=4.8, acousticness=4.5, vibe_summary="深夜都市微醺R&B律动", embedding=emb_rnb),
        SongMusicProfile(song_id=4, primary_genre="民谣", sub_genre="木吉他抒情", energy=2.8, valence=4.5, tempo_feel=3.0, acousticness=9.0, vibe_summary="舒缓木吉他治愈民谣", embedding=emb_calm),
        SongMusicProfile(song_id=5, primary_genre="独立摇滚", sub_genre="另类噪点摇滚", energy=8.6, valence=3.2, tempo_feel=8.0, acousticness=2.5, vibe_summary="宣泄失真电吉他摇滚", embedding=emb_rock),
        SongMusicProfile(song_id=6, primary_genre="电子舞曲", sub_genre="夜店浩室", energy=9.2, valence=8.0, tempo_feel=8.5, acousticness=0.6, vibe_summary="强劲四四拍电子舞曲", embedding=emb_edm),
        SongMusicProfile(song_id=7, primary_genre="华语R&B", sub_genre="节奏蓝调", energy=5.3, valence=6.0, tempo_feel=5.2, acousticness=4.0, vibe_summary="丝滑转音华语R&B", embedding=emb_rnb),
        SongMusicProfile(song_id=8, primary_genre="纯音乐", sub_genre="现代古典钢琴", energy=1.6, valence=4.8, tempo_feel=2.0, acousticness=9.8, vibe_summary="极简安静纯钢琴冥想", embedding=emb_calm),
        SongMusicProfile(song_id=9, primary_genre="摇滚", sub_genre="体育场摇滚", energy=8.4, valence=6.0, tempo_feel=8.2, acousticness=2.8, vibe_summary="宏大开阔流行摇滚", embedding=emb_rock),
        SongMusicProfile(song_id=10, primary_genre="电子舞曲", sub_genre="复古迪斯科电音", energy=8.8, valence=7.8, tempo_feel=8.3, acousticness=1.2, vibe_summary="复古放克合成器节拍", embedding=emb_edm),
        SongMusicProfile(song_id=11, primary_genre="华语R&B", sub_genre="爵士R&B", energy=4.8, valence=5.2, tempo_feel=4.6, acousticness=5.2, vibe_summary="慵懒爵士钢琴R&B", embedding=emb_rnb),
        SongMusicProfile(song_id=12, primary_genre="摇滚", sub_genre="热血流行摇滚", energy=9.0, valence=7.2, tempo_feel=9.0, acousticness=2.2, vibe_summary="高燃现场乐队摇滚", embedding=emb_rock),
    ]
    return natives, profiles


def test_label_cleaner_strips_phase0_noise() -> None:
    raw = [
        "3001",
        "579人在听",
        "MTV音乐录影带大奖",
        "年度最受欢迎男歌手",
        "第四届全球华语歌曲排行榜",
        "Rock",
        "深夜R&B",
        "Rock",  # duplicate
    ]
    assert clean_official_labels(raw) == ["Rock", "深夜R&B"]


def test_lyric_snippet_cleaner() -> None:
    lrc = """[ti:晴天]
[00:00.00]晴天 - 周杰伦
[00:01.00]词：周杰伦
[00:02.00]曲：周杰伦
[00:28.00]故事的小黄花
[00:32.00]从出生那年就飘着
[00:36.00]童年的荡秋千
"""
    snippet = extract_lyric_snippet(lrc, max_lines=3)
    assert "词：" not in snippet
    assert "故事的小黄花" in snippet
    assert "童年的荡秋千" in snippet


def test_sqlite_cache_and_snapshot_roundtrip(tmp_path: Path) -> None:
    natives, profiles = _make_sample_dataset()
    db_path = tmp_path / "songs_profile.db"
    with SongCacheDB(db_path) as db:
        db.upsert_native(natives[:3])
        loaded_native = db.get_native_map([1, 2, 3, 999])
        assert set(loaded_native.keys()) == {1, 2, 3}
        assert loaded_native[2].bpm == 132

        provider_key = "gemini_ai_studio:gemini-4-neon+gemini-embedding-2@768"
        db.upsert_profiles(profiles[:3], provider_key)
        loaded_prof = db.get_profile_map([1, 2, 3], provider_key)
        assert loaded_prof[1].energy == 2.0
        assert loaded_prof[1].embedding == profiles[0].embedding
        # Different provider key stays isolated
        assert db.get_profile_map([1, 2, 3], "native_only") == {}

        db.save_playlist_state(dirid=12, tid=999, title="通勤", song_ids=[1, 2, 3])
        state = db.get_playlist_state(12)
        assert state is not None
        assert state.song_ids == [1, 2, 3]

    snap_mgr = SnapshotManager(tmp_path / "snapshots")
    entries = [SnapshotSongEntry(song_id=n.song_id, song_type=1, title=n.title) for n in natives[:3]]
    snap, snap_path = snap_mgr.create_snapshot(
        dirid=12,
        tid=999,
        playlist_title="通勤",
        mode="smooth_flow",
        provider_key="gemini",
        before_songs=entries,
        after_songs=list(reversed(entries)),
        score_before=0.4,
        score_after=0.8,
    )
    assert snap_path.exists()
    reloaded = snap_mgr.load_snapshot(snap.snapshot_id)
    assert [e.song_id for e in reloaded.before_songs] == [1, 2, 3]
    assert len(snap_mgr.list_snapshots(dirid=12)) == 1


@pytest.mark.asyncio
async def test_native_only_provider_generates_profiles() -> None:
    natives, _ = _make_sample_dataset()
    provider = NativeOnlyProvider()
    profiles = await provider.enrich_profiles(natives[:4])
    assert len(profiles) == 4
    # Electronic (132 BPM) should have higher energy than Soundtrack (72 BPM)
    assert profiles[1].energy > profiles[0].energy
    # Works smoothly with TF-IDF fallback in fusion similarity matrix
    sim = compute_fusion_similarity_matrix(natives[:4], profiles)
    assert sim.shape == (4, 4)


def test_all_seven_sorting_modes_are_valid_and_effective() -> None:
    natives, profiles = _make_sample_dataset()
    n = len(natives)

    # 1) Smooth Flow MUST significantly improve smoothness over our deliberately jagged input
    res_flow = sort_playlist(natives, profiles, mode=SortMode.SMOOTH_FLOW)
    assert sorted(res_flow.ordered_indices) == list(range(n))
    assert res_flow.score_after > res_flow.score_before + 0.15

    # 2) Style Blocks returns coherent blocks and improves smoothness
    res_blocks = sort_playlist(natives, profiles, mode=SortMode.STYLE_BLOCKS)
    assert sorted(res_blocks.ordered_indices) == list(range(n))
    assert res_blocks.block_labels is not None
    assert len(res_blocks.block_labels) == n
    assert res_blocks.score_after > res_blocks.score_before

    # 3) Active to Calm: average energy of first third > average energy of last third
    res_a2c = sort_playlist(natives, profiles, mode=SortMode.ACTIVE_TO_CALM)
    e_a2c = [profiles[i].energy for i in res_a2c.ordered_indices]
    assert sum(e_a2c[:4]) / 4 > sum(e_a2c[-4:]) / 4 + 3.0

    # 4) Calm to Active: average energy of last third > average energy of first third
    res_c2a = sort_playlist(natives, profiles, mode=SortMode.CALM_TO_ACTIVE)
    e_c2a = [profiles[i].energy for i in res_c2a.ordered_indices]
    assert sum(e_c2a[-4:]) / 4 > sum(e_c2a[:4]) / 4 + 3.0

    # 5) Mood Arc: middle/climax energy > opening & closing energy
    res_arc = sort_playlist(natives, profiles, mode=SortMode.MOOD_ARC)
    e_arc = [profiles[i].energy for i in res_arc.ordered_indices]
    assert max(e_arc[4:9]) > e_arc[-1]

    # 6) Smart Shuffle: reproducible with seed and changes order cleanly
    res_shuf1 = sort_playlist(natives, profiles, mode=SortMode.SMART_SHUFFLE, shuffle_seed=42)
    res_shuf2 = sort_playlist(natives, profiles, mode=SortMode.SMART_SHUFFLE, shuffle_seed=42)
    assert res_shuf1.ordered_indices == res_shuf2.ordered_indices
    assert sorted(res_shuf1.ordered_indices) == list(range(n))
    assert res_shuf1.ordered_indices != list(range(n))

    # 7) Incremental Insert: preserves exact relative order of anchor tracks & inserts new tracks optimally
    # Suppose anchor order is calm(1,4,8) -> rnb(3,7) -> rock(5,9) -> edm(2,6)
    anchor_ids = [1, 4, 8, 3, 7, 5, 9, 2, 6]
    # New tracks: 10 (EDM), 11 (R&B), 12 (Rock)
    res_inc = sort_playlist(
        natives,
        profiles,
        mode=SortMode.INCREMENTAL_INSERT,
        anchor_song_ids=anchor_ids,
    )
    out_ids = [natives[i].song_id for i in res_inc.ordered_indices]
    # Strict invariant: relative order of all anchor songs is 100% preserved
    surviving_in_out = [sid for sid in out_ids if sid in set(anchor_ids)]
    assert surviving_in_out == anchor_ids
    assert len(res_inc.inserted_indices) == 3
    # New R&B song (11) should land adjacent to R&B tracks (3 or 7)
    pos_11 = out_ids.index(11)
    neighbors_11 = {
        out_ids[pos_11 - 1] if pos_11 > 0 else -1,
        out_ids[pos_11 + 1] if pos_11 + 1 < len(out_ids) else -1,
    }
    assert neighbors_11 & {3, 7}


def test_select_playlist_guards_numeric_name_vs_dirid_collision() -> None:
    from types import SimpleNamespace

    from qqmusic_smart_sorter.workflow import _select_playlist

    fake_playlists = [
        SimpleNamespace(dirid=54, id=9819998391, title="38"),
        SimpleNamespace(dirid=38, id=9644835468, title="2004-2005"),
    ]
    # Ambiguous bare "38" MUST raise instead of silently picking the wrong playlist
    with pytest.raises(ValueError, match="dir:54"):
        _select_playlist(fake_playlists, "38")  # type: ignore[arg-type]

    # Explicit dir: prefix resolves unambiguously
    assert _select_playlist(fake_playlists, "dir:54").title == "38"  # type: ignore[arg-type]
    assert _select_playlist(fake_playlists, "dir:38").title == "2004-2005"  # type: ignore[arg-type]
    assert _select_playlist(fake_playlists, "54").title == "38"  # type: ignore[arg-type]

