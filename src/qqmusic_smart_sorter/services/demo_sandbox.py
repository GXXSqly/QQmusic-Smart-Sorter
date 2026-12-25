"""Zero-account, zero-API-key isolated interactive demo sandbox (`qmss ui --demo`).

Design principles:
1. 100% offline & zero privacy: uses only public catalog songs, bespoke inline SVG album covers,
   and isolated temporary SQLite / snapshots directories (never touches real `data/`, `snapshots/`,
   `.env`, or OS keyring).
2. 100% real data & real production math for the hero OST showcase: the flagship playlist
   ("国语爆剧金曲 · 经典 OST 混搭") loads genuine public QQ Music official catalog signals
   (BPM, genre, language, official labels, similar-song graph, public playlist co-occurrence)
   paired with real `Gemini 4 Neon` profiles and real 768-dim `Gemini Embedding 2` vectors
   from `demo_ost_real_data.json` (lyric snippets stripped).
3. All 12 hero OST tracks are 100% Mandarin across 4 recent mega-hit dramas (《庆余年》《难哄》
   《去有风的地方》《长相思》, 3 tracks each, completely interleaved before sorting). Without
   any drama-grouping rule or cross-language shortcut, `smooth_flow` emergently gathers all 4
   dramas into 3+3+3+3 intact arcs.
"""

from __future__ import annotations

import base64
import json
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..config import AIProviderMode, Settings
from ..providers import NativeOnlyProvider, SongMusicProfile, SongNativeFeatures
from ..providers.native import build_native_profile
from ..qqmusic import FAVORITES_DIRID
from ..runtime_paths import get_demo_ost_data_path
from ..storage import PlaylistSnapshot, SnapshotManager, SnapshotSongEntry, SongCacheDB
from .models import TrackMeta

DEMO_PROVIDER_KEY = "gemini_ai_studio:gemini-4-neon+gemini-embedding-2@768"
DEMO_HERO_DIRID = 9001
DEMO_MIX_DIRID = 9002
DEMO_NEW_SONGS_DIRID = 9003
DEMO_FAVORITES_DIRID = FAVORITES_DIRID
DEMO_OST_DATA_PATH = get_demo_ost_data_path()


@dataclass(frozen=True)
class DemoSandboxWorkspace:
    """Ephemeral isolated filesystem workspace backing `qmss ui --demo`."""

    temp_dir: tempfile.TemporaryDirectory[str]
    root: Path
    settings: Settings
    db_path: Path
    snapshot_dir: Path
    env_path: Path

    def cleanup(self) -> None:
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass


def make_svg_cover(
    monogram: str,
    subtitle: str,
    *,
    bg_start: str,
    bg_end: str,
    accent: str,
    ring_style: str = "vinyl",
) -> str:
    """Create a crisp, offline editorial mini-album SVG data URI."""
    decor = (
        f'<circle cx="72" cy="70" r="34" fill="none" stroke="{accent}" stroke-opacity="0.22" stroke-width="2"/>'
        f'<circle cx="72" cy="70" r="22" fill="none" stroke="{accent}" stroke-opacity="0.30" stroke-width="1.4"/>'
        if ring_style == "vinyl"
        else f'<path d="M12 76 Q36 52 56 66 T96 44" fill="none" stroke="{accent}" stroke-opacity="0.34" stroke-width="2.6" stroke-linecap="round"/>'
    )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        "<defs>"
        f'<linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0%" stop-color="{bg_start}"/>'
        f'<stop offset="100%" stop-color="{bg_end}"/>'
        "</linearGradient>"
        "</defs>"
        '<rect width="96" height="96" rx="16" fill="url(#g)"/>'
        f"{decor}"
        f'<rect x="9" y="9" width="78" height="78" rx="11" fill="none" stroke="{accent}" stroke-opacity="0.25" stroke-width="1.2"/>'
        f'<text x="48" y="53" text-anchor="middle" fill="#fbf7ee" font-family="PingFang SC, Microsoft YaHei, sans-serif" '
        f'font-size="27" font-weight="800" letter-spacing="1">{monogram}</text>'
        f'<text x="48" y="75" text-anchor="middle" fill="{accent}" font-family="Segoe UI, PingFang SC, sans-serif" '
        f'font-size="11" font-weight="700" letter-spacing="1.2">{subtitle}</text>'
        "</svg>"
    )
    return "data:image/svg+xml;utf8," + quote(svg, safe="")


def make_demo_qr_data_url(method: str) -> str:
    """Generate a crisp zero-network preview QR SVG for the demo auth modal."""
    channel_meta = {
        "wx": ("微信扫码通道", "#0e5a44", "#e6f6ef"),
        "qq": ("QQ 扫码通道", "#0369a1", "#e8f5fd"),
        "mobile": ("QQ 音乐 App 扫码", "#92400e", "#fef3c7"),
    }
    label, ink, soft = channel_meta.get(method, channel_meta["wx"])

    modules: list[str] = []
    pattern = [
        "111111101010101111111",
        "100000100101001000001",
        "101110101100101011101",
        "101110100011001011101",
        "101110101010101011101",
        "100000100110001000001",
        "111111101010101111111",
        "000000001101000000000",
        "101101110010110110101",
        "010010011101001001010",
        "110101100000011011001",
        "001011000000000100110",
        "101100100000010110011",
        "000000001011010010100",
        "111111100100101101011",
        "100000101011010010100",
        "101110101100101110011",
        "101110100011010001101",
        "101110101001101101010",
        "100000100110010010001",
        "111111101010101101111",
    ]
    cell = 8
    offset = 16
    for r, row in enumerate(pattern):
        for c, bit in enumerate(row):
            if bit == "1":
                if 8 <= r <= 12 and 7 <= c <= 13:
                    continue
                x = offset + c * cell
                y = offset + r * cell
                modules.append(f'<rect x="{x}" y="{y}" width="{cell - 1}" height="{cell - 1}" rx="1.5" fill="{ink}"/>')

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
        '<rect width="200" height="200" rx="14" fill="#ffffff"/>'
        + "".join(modules)
        + f'<rect x="58" y="76" width="84" height="48" rx="10" fill="{soft}" stroke="{ink}" stroke-width="1.6"/>'
        + f'<text x="100" y="98" text-anchor="middle" fill="{ink}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="13" font-weight="800">沙盒预览码</text>'
        + f'<text x="100" y="114" text-anchor="middle" fill="{ink}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="9.5" font-weight="700">{label}</text>'
        + "</svg>"
    )
    encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


@dataclass(frozen=True)
class _DemoSongEntry:
    track: TrackMeta
    native: SongNativeFeatures
    profile: SongMusicProfile
    drama: str = ""


def _load_real_ost_entries() -> tuple[list[int], dict[int, _DemoSongEntry]]:
    """Load the 100% real pure-Mandarin 4-drama OST tracks from `demo_ost_real_data.json`."""
    payload = json.loads(DEMO_OST_DATA_PATH.read_text(encoding="utf-8"))
    drama_covers = {
        "庆余年": make_svg_cover("庆", "庆余年", bg_start="#114b4f", bg_end="#092629", accent="#f3d082", ring_style="wave"),
        "难哄": make_svg_cover("哄", "难哄", bg_start="#8c2f47", bg_end="#421423", accent="#f8c6d0", ring_style="vinyl"),
        "去有风的地方": make_svg_cover("风", "去有风", bg_start="#2c6345", bg_end="#143222", accent="#cdecd6", ring_style="wave"),
        "长相思": make_svg_cover("思", "长相思", bg_start="#832325", bg_end="#3f0e11", accent="#f5cb86", ring_style="vinyl"),
    }
    ordered_ids: list[int] = []
    entries: dict[int, _DemoSongEntry] = {}
    for item in payload["tracks"]:
        drama = str(item["drama"])
        cover = drama_covers.get(drama, drama_covers["庆余年"])
        nat = SongNativeFeatures.model_validate(item["native"]).model_copy(
            update={"cover_url": cover}
        )
        prof = SongMusicProfile.model_validate(item["profile"])
        track = TrackMeta(
            song_id=nat.song_id,
            song_type=0,
            song_mid=nat.song_mid,
            title=nat.title,
            subtitle=nat.subtitle,
            singers=tuple(nat.singers),
            album=nat.album,
            cover_url=cover,
            ov=1 if (prof.detected_version or "original") == "original" else 0,
        )
        ordered_ids.append(nat.song_id)
        entries[nat.song_id] = _DemoSongEntry(
            track=track,
            native=nat,
            profile=prof,
            drama=drama,
        )
    return ordered_ids, entries


def _make_secondary_entry(
    *,
    song_id: int,
    title: str,
    singers: tuple[str, ...],
    album: str,
    bpm: int,
    language: str,
    pub_time: str,
    genre: str,
    official_labels: tuple[str, ...],
    similar_song_ids: tuple[int, ...],
    related_playlist_titles: tuple[str, ...],
    primary_genre: str,
    sub_genre: str,
    instrumentation: str,
    energy: float,
    valence: float,
    tempo_feel: float,
    acousticness: float,
    vibe_summary: str,
    embedding: tuple[float, ...],
    cover_url: str,
    detected_version: str = "original",
    subtitle: str = "",
) -> _DemoSongEntry:
    track = TrackMeta(
        song_id=song_id,
        song_type=0,
        song_mid=f"demo_mid_{song_id}",
        title=title,
        subtitle=subtitle,
        singers=singers,
        album=album,
        cover_url=cover_url,
        ov=1 if detected_version == "original" else 0,
    )
    nat = SongNativeFeatures(
        song_id=song_id,
        song_mid=f"demo_mid_{song_id}",
        title=title,
        subtitle=subtitle,
        singers=list(singers),
        album=album,
        cover_url=cover_url,
        genre=genre,
        language=language,
        pub_time=pub_time,
        bpm=bpm,
        official_labels=list(official_labels),
        similar_song_ids=list(similar_song_ids),
        related_playlist_titles=list(related_playlist_titles),
        is_original=detected_version == "original",
        version_type=detected_version,
    )
    prof = SongMusicProfile(
        song_id=song_id,
        primary_genre=primary_genre,
        sub_genre=sub_genre,
        instrumentation=instrumentation,
        energy=energy,
        valence=valence,
        tempo_feel=tempo_feel,
        acousticness=acousticness,
        detected_version=detected_version,
        vibe_summary=vibe_summary,
        embedding=list(embedding),
    )
    return _DemoSongEntry(track=track, native=nat, profile=prof)


def _build_secondary_entries() -> dict[int, _DemoSongEntry]:
    """Secondary demo playlists showcasing multi-version badges & incremental new-song insertion."""
    c_cn_soft = make_svg_cover("夜", "华语经典", bg_start="#4a223b", bg_end="#23101d", accent="#f2b8c6", ring_style="vinyl")
    c_cn_live = make_svg_cover("燃", "经典现场", bg_start="#164e63", bg_end="#0b2833", accent="#9ad8eb", ring_style="wave")
    c_west_funk = make_svg_cover("FK", "复古放克", bg_start="#9a4b13", bg_end="#482107", accent="#fed7aa", ring_style="vinyl")
    c_west_syn = make_svg_cover("SY", "霓虹合成", bg_start="#312e81", bg_end="#181644", accent="#c7d2fe", ring_style="wave")
    c_indie = make_svg_cover("茶", "微醺民谣", bg_start="#3b5e47", bg_end="#1c2f23", accent="#d4ebd9", ring_style="wave")

    items = [
        # Playlist 2: 「深夜自驾 · 华语欧美混搭」 (12 tracks · 多版本徽章 + 跨语种)
        _make_secondary_entry(
            song_id=9501, title="红豆", singers=("王菲",), album="唱游",
            bpm=66, language="国语", pub_time="1998-10-02", genre="流行",
            official_labels=("华语经典", "抒情", "深夜"),
            similar_song_ids=(9502, 9503), related_playlist_titles=("深夜华语慢情歌", "华语经典治愈合集"),
            primary_genre="华语抒情", sub_genre="空灵钢琴慢抒情", instrumentation="钢琴、弦乐与空灵人声",
            energy=3.1, valence=3.6, tempo_feel=2.9, acousticness=8.6,
            vibe_summary="细腻克制的钢琴伴奏与空灵嗓音，温柔绵长，适合静夜细品。",
            embedding=(0.15, 0.40, 0.65, 0.62, 0.08, 0.02, 0.95, 0.03, 0.05, 0.05, 0.80, 0.16),
            cover_url=c_cn_soft,
        ),
        _make_secondary_entry(
            song_id=9502, title="夜曲", singers=("周杰伦",), album="十一月的萧邦",
            bpm=88, language="国语", pub_time="2005-11-01", genre="R&B",
            official_labels=("华语经典", "钢琴", "说唱抒情"),
            similar_song_ids=(9501, 9503, 9504), related_playlist_titles=("深夜华语慢情歌", "华语经典治愈合集"),
            primary_genre="华语流行", sub_genre="古典钢琴 R&B", instrumentation="古典木吉他、肖邦感钢琴与轻缓节奏",
            energy=4.4, valence=3.2, tempo_feel=4.5, acousticness=7.4,
            vibe_summary="忧郁优雅的吉他钢琴前奏配丝滑律动，极具电影感的秋夜叙事。",
            embedding=(0.20, 0.48, 0.52, 0.56, 0.14, 0.04, 0.93, 0.08, 0.14, 0.06, 0.82, 0.14),
            cover_url=c_cn_soft,
        ),
        _make_secondary_entry(
            song_id=9503, title="富士山下", singers=("陈奕迅",), album="What's Going On...?",
            bpm=70, language="粤语", pub_time="2006-11-23", genre="流行",
            official_labels=("粤语经典", "钢琴抒情", "深夜"),
            similar_song_ids=(9501, 9502, 9504), related_playlist_titles=("深夜华语慢情歌", "粤语经典必听"),
            primary_genre="粤语抒情", sub_genre="叙事钢琴弦乐", instrumentation="钢琴主奏、大提琴与宽广弦乐",
            energy=3.8, valence=3.1, tempo_feel=3.5, acousticness=8.2,
            vibe_summary="温柔而克制的钢琴层层铺开，醇厚粤语演绎深冬释怀与温柔遗憾。",
            embedding=(0.14, 0.52, 0.58, 0.58, 0.10, 0.03, 0.94, 0.02, 0.06, 0.06, 0.86, 0.12),
            cover_url=c_cn_soft,
        ),
        _make_secondary_entry(
            song_id=9504, title="光年之外 (不插电版)", subtitle="Acoustic",
            singers=("G.E.M. 邓紫棋",), album="光年之外 Acoustic Session",
            bpm=84, language="国语", pub_time="2017-03-10", genre="流行",
            official_labels=("华语流行", "不插电", "原声"),
            similar_song_ids=(9502, 9503), related_playlist_titles=("深夜华语慢情歌", "华语原声不插电"),
            primary_genre="华语抒情", sub_genre="原声钢琴不插电", instrumentation="纯净三角钢琴与爆发力人声",
            energy=4.9, valence=4.2, tempo_feel=4.6, acousticness=8.0,
            vibe_summary="剥离电子配器后的纯粹钢琴人声版，情感递进细腻真挚、张力十足。",
            embedding=(0.12, 0.50, 0.68, 0.50, 0.20, 0.04, 0.88, 0.04, 0.08, 0.22, 0.72, 0.26),
            cover_url=c_cn_soft, detected_version="acoustic",
        ),
        _make_secondary_entry(
            song_id=9505, title="海阔天空 (1993 马来西亚 Live)", subtitle="Live",
            singers=("Beyond",), album="Beyond Live 1993",
            bpm=112, language="粤语", pub_time="1993-05-28", genre="摇滚",
            official_labels=("粤语摇滚", "经典现场", "合唱"),
            similar_song_ids=(9506, 9507), related_playlist_titles=("粤语经典必听", "华语震撼演唱会现场"),
            primary_genre="华语摇滚", sub_genre="经典殿堂摇滚现场", instrumentation="现场电吉他、钢琴与万人合唱",
            energy=6.9, valence=5.8, tempo_feel=6.4, acousticness=4.6,
            vibe_summary="极具穿透力的现场声场与电吉他尾奏，万人合唱把理想与自由推至高点。",
            embedding=(0.10, 0.44, 0.26, 0.60, 0.80, 0.16, 0.66, 0.06, 0.12, 0.94, 0.46, 0.56),
            cover_url=c_cn_live, detected_version="live_original",
        ),
        _make_secondary_entry(
            song_id=9506, title="千千阙歌 (合唱 Live)", subtitle="Live",
            singers=("陈慧娴", "李克勤"), album="宝丽金经典演唱会 Live",
            bpm=92, language="粤语", pub_time="2003-08-15", genre="流行",
            official_labels=("粤语经典", "合唱现场", "怀旧"),
            similar_song_ids=(9503, 9505), related_playlist_titles=("粤语经典必听", "华语震撼演唱会现场"),
            primary_genre="粤语经典", sub_genre="男女对唱金曲现场", instrumentation="现场乐队、弦乐与男女声部交织",
            energy=5.6, valence=5.0, tempo_feel=5.3, acousticness=6.0,
            vibe_summary="温暖醇厚的双人现场和声配合管弦乐队，氛围感十足且情怀满溢。",
            embedding=(0.12, 0.46, 0.40, 0.72, 0.34, 0.06, 0.80, 0.06, 0.10, 0.92, 0.54, 0.44),
            cover_url=c_cn_live, detected_version="live_collab",
        ),
        _make_secondary_entry(
            song_id=9507, title="晴天 (地表最强演唱会 Live)", subtitle="Live",
            singers=("周杰伦",), album="地表最强世界巡回演唱会",
            bpm=136, language="国语", pub_time="2019-11-01", genre="流行",
            official_labels=("华语流行", "演唱会", "青春"),
            similar_song_ids=(9502, 9505, 9506), related_playlist_titles=("华语经典治愈合集", "华语震撼演唱会现场"),
            primary_genre="华语流行", sub_genre="青春摇滚现场", instrumentation="木吉他前奏、乐队鼓组与大合唱",
            energy=6.2, valence=5.6, tempo_feel=6.0, acousticness=5.4,
            vibe_summary="经典扫弦引发全场沸腾，现场乐队编排让熟悉的校园青春更具生命力。",
            embedding=(0.10, 0.34, 0.46, 0.78, 0.56, 0.10, 0.76, 0.08, 0.12, 0.90, 0.40, 0.58),
            cover_url=c_cn_live, detected_version="live_original",
        ),
        _make_secondary_entry(
            song_id=9508, title="Get Lucky", singers=("Daft Punk", "Pharrell Williams"),
            album="Random Access Memories", bpm=116, language="英语", pub_time="2013-04-19",
            genre="电子", official_labels=("欧美Funk", "复古舞曲", "夜驾"),
            similar_song_ids=(9509, 9510, 9511), related_playlist_titles=("欧美公路夜驾律动", "复古放克舞曲精选"),
            primary_genre="欧美放克电子", sub_genre="Disco-Funk 律动电子", instrumentation="清脆放克吉他切分、合成器贝斯与鼓点",
            energy=8.2, valence=8.6, tempo_feel=8.1, acousticness=3.0,
            vibe_summary="丝滑迷人的放克吉他切分与轻快电子鼓点，优雅复古且极具摇摆律动。",
            embedding=(0.02, 0.16, 0.10, 0.30, 0.34, 0.08, 0.06, 0.96, 0.76, 0.10, 0.08, 0.90),
            cover_url=c_west_funk,
        ),
        _make_secondary_entry(
            song_id=9509, title="Uptown Funk", singers=("Mark Ronson", "Bruno Mars"),
            album="Uptown Special", bpm=115, language="英语", pub_time="2014-11-10",
            genre="放克", official_labels=("欧美Funk", "复古舞曲", "高能"),
            similar_song_ids=(9508, 9510), related_playlist_titles=("欧美公路夜驾律动", "复古放克舞曲精选"),
            primary_genre="欧美放克流行", sub_genre="复古 Funk 铜管舞曲", instrumentation="爆发力铜管组、弹性贝斯与放克吉他",
            energy=9.2, valence=9.1, tempo_feel=8.8, acousticness=2.4,
            vibe_summary="铜管与放克吉他炸裂开场，律动极具爆发力与街头自信，全程高燃。",
            embedding=(0.02, 0.18, 0.08, 0.24, 0.40, 0.08, 0.05, 0.98, 0.64, 0.14, 0.05, 0.95),
            cover_url=c_west_funk,
        ),
        _make_secondary_entry(
            song_id=9510, title="Blinding Lights", singers=("The Weeknd",),
            album="After Hours", bpm=171, language="英语", pub_time="2019-11-29",
            genre="合成波", official_labels=("欧美电音", "80s复古", "夜驾"),
            similar_song_ids=(9508, 9509, 9511), related_playlist_titles=("欧美公路夜驾律动", "霓虹午夜合成波"),
            primary_genre="欧美合成波", sub_genre="80s 霓虹 Synthwave", instrumentation="复古模拟合成器、高速鼓机与迷幻人声",
            energy=8.7, valence=6.5, tempo_feel=9.0, acousticness=1.4,
            vibe_summary="标志性 80 年代复古合成器主旋律一路狂飙，午夜高架霓虹既视感拉满。",
            embedding=(0.02, 0.18, 0.05, 0.26, 0.36, 0.12, 0.06, 0.72, 0.97, 0.08, 0.22, 0.72),
            cover_url=c_west_syn,
        ),
        _make_secondary_entry(
            song_id=9511, title="Viva La Vida", singers=("Coldplay",),
            album="Viva La Vida or Death and All His Friends", bpm=138, language="英语", pub_time="2008-05-25",
            genre="摇滚", official_labels=("欧美流行摇滚", "弦乐", "史诗感"),
            similar_song_ids=(9508, 9510, 9512), related_playlist_titles=("欧美公路夜驾律动", "欧美殿堂级流行摇滚"),
            primary_genre="欧美另类摇滚", sub_genre="巴洛克弦乐摇滚", instrumentation="跳弓弦乐组、定音鼓与教堂钟声",
            energy=8.0, valence=7.2, tempo_feel=7.9, acousticness=3.8,
            vibe_summary="极富律动感的宏大弦乐齐奏配定音鼓推进，史诗苍凉又充满奔跑力量。",
            embedding=(0.04, 0.56, 0.18, 0.34, 0.64, 0.12, 0.08, 0.62, 0.78, 0.18, 0.28, 0.74),
            cover_url=c_west_syn,
        ),
        _make_secondary_entry(
            song_id=9512, title="Something Just Like This (Alesso Remix)", subtitle="Remix",
            singers=("The Chainsmokers", "Coldplay"), album="Memories...Do Not Open",
            bpm=126, language="英语", pub_time="2017-04-28", genre="电子",
            official_labels=("欧美电音", "Remix", "电子舞曲"),
            similar_song_ids=(9510, 9511), related_playlist_titles=("欧美公路夜驾律动", "霓虹午夜合成波"),
            primary_genre="欧美电音", sub_genre="Progressive House 混音", instrumentation="强脉冲电音 Drop、合成器铺底与副歌人声",
            energy=9.0, valence=7.9, tempo_feel=8.8, acousticness=1.2,
            vibe_summary="电音节级 Progressive House 编排层层抬升，释放感强烈的霓虹舞曲。",
            embedding=(0.02, 0.22, 0.04, 0.20, 0.38, 0.10, 0.05, 0.76, 0.96, 0.14, 0.14, 0.84),
            cover_url=c_west_syn, detected_version="remix",
        ),
        # Playlist 3: 「周末微醺 · 华语精选」 (8 tracks = 6 baseline + 2 NEW songs)
        _make_secondary_entry(
            song_id=9601, title="南方姑娘", singers=("赵雷",), album="赵小雷",
            bpm=78, language="国语", pub_time="2011-08-07", genre="民谣",
            official_labels=("治愈", "民谣", "木吉他"),
            similar_song_ids=(9602, 9603, 9607), related_playlist_titles=("周末午后微醺歌单", "华语治愈小调"),
            primary_genre="华语民谣", sub_genre="温暖城市民谣", instrumentation="木吉他、口琴与克制小鼓",
            energy=3.6, valence=6.0, tempo_feel=3.8, acousticness=8.9,
            vibe_summary="清澈木吉他与质朴吟唱，娓娓道来北方秋夜里思念南方的温柔画面。",
            embedding=(0.14, 0.24, 0.92, 0.88, 0.08, 0.03, 0.68, 0.10, 0.08, 0.05, 0.26, 0.64),
            cover_url=c_indie,
        ),
        _make_secondary_entry(
            song_id=9602, title="安和桥", singers=("宋冬野",), album="安和桥北",
            bpm=74, language="国语", pub_time="2013-08-26", genre="民谣",
            official_labels=("民谣", "马头琴", "怀旧"),
            similar_song_ids=(9601, 9603, 9607), related_playlist_titles=("周末午后微醺歌单", "华语治愈小调"),
            primary_genre="华语民谣", sub_genre="叙事都市民谣", instrumentation="低沉木吉他、手鼓与悠远马头琴",
            energy=3.4, valence=4.2, tempo_feel=3.3, acousticness=9.1,
            vibe_summary="克制沉稳的民谣弹唱，间奏一缕马头琴悠长动人，极具故事画面感。",
            embedding=(0.24, 0.28, 0.95, 0.86, 0.10, 0.02, 0.70, 0.04, 0.04, 0.06, 0.56, 0.30),
            cover_url=c_indie,
        ),
        _make_secondary_entry(
            song_id=9603, title="稻香", singers=("周杰伦",), album="魔杰座",
            bpm=86, language="国语", pub_time="2008-10-15", genre="流行",
            official_labels=("治愈", "民谣流行", "阳光"),
            similar_song_ids=(9601, 9604, 9608), related_playlist_titles=("周末午后微醺歌单", "华语经典治愈合集"),
            primary_genre="华语轻流行", sub_genre="田园民谣说唱", instrumentation="虫鸣采样、轻快木吉他与节奏鼓点",
            energy=5.6, valence=8.4, tempo_feel=5.8, acousticness=7.2,
            vibe_summary="夏夜稻田虫鸣与明朗吉他扫弦交织，轻快松弛又充满回家的暖意。",
            embedding=(0.14, 0.22, 0.80, 0.86, 0.16, 0.05, 0.72, 0.20, 0.14, 0.06, 0.12, 0.88),
            cover_url=c_indie,
        ),
        _make_secondary_entry(
            song_id=9604, title="Mojito", singers=("周杰伦",), album="Mojito",
            bpm=104, language="国语", pub_time="2020-06-12", genre="拉丁流行",
            official_labels=("轻快", "微醺", "拉丁节奏"),
            similar_song_ids=(9603, 9605, 9608), related_playlist_titles=("周末午后微醺歌单", "夏日微醺小调"),
            primary_genre="华语轻流行", sub_genre="古巴拉丁微醺流行", instrumentation="尼龙弦吉他、手风琴与轻快拉丁打击乐",
            energy=6.7, valence=8.9, tempo_feel=6.9, acousticness=6.2,
            vibe_summary="俏皮拉丁节拍配手风琴摇曳律动，阳光海岸般的甜蜜微醺气息。",
            embedding=(0.06, 0.20, 0.56, 0.62, 0.18, 0.06, 0.62, 0.52, 0.24, 0.08, 0.06, 0.94),
            cover_url=c_indie,
        ),
        _make_secondary_entry(
            song_id=9605, title="有点甜", singers=("汪苏泷", "By2"), album="万有引力",
            bpm=100, language="国语", pub_time="2012-06-28", genre="流行",
            official_labels=("甜蜜", "轻快", "对唱"),
            similar_song_ids=(9604, 9606, 9608), related_playlist_titles=("周末午后微醺歌单", "夏日微醺小调"),
            primary_genre="华语轻流行", sub_genre="清甜男女对唱", instrumentation="清脆木吉他、口风琴与欢快小鼓",
            energy=6.2, valence=9.0, tempo_feel=6.4, acousticness=6.4,
            vibe_summary="清新跳跃的木吉他与默契男女对唱，轻盈明媚如午后气泡水。",
            embedding=(0.08, 0.18, 0.62, 0.68, 0.16, 0.06, 0.68, 0.36, 0.20, 0.06, 0.06, 0.94),
            cover_url=c_indie,
        ),
        _make_secondary_entry(
            song_id=9606, title="告白气球", singers=("周杰伦",), album="周杰伦的床边故事",
            bpm=90, language="国语", pub_time="2016-06-24", genre="R&B",
            official_labels=("浪漫", "甜蜜", "轻快"),
            similar_song_ids=(9603, 9604, 9605), related_playlist_titles=("周末午后微醺歌单", "夏日微醺小调"),
            primary_genre="华语轻流行", sub_genre="法式浪漫 R&B", instrumentation="俏皮电钢琴、轻缓 R&B 鼓点与吉他",
            energy=5.8, valence=8.7, tempo_feel=5.9, acousticness=6.6,
            vibe_summary="塞纳河畔的浪漫节奏与丝滑转音，慵懒微甜又不失惬意格调。",
            embedding=(0.08, 0.20, 0.64, 0.72, 0.14, 0.05, 0.74, 0.34, 0.20, 0.06, 0.08, 0.92),
            cover_url=c_indie,
        ),
        _make_secondary_entry(
            song_id=9607, title="理想三旬", singers=("陈鸿宇",), album="浓烟下的诗歌电台",
            bpm=76, language="国语", pub_time="2015-07-06", genre="民谣",
            official_labels=("民谣", "治愈", "木吉他"),
            similar_song_ids=(9601, 9602), related_playlist_titles=("周末午后微醺歌单", "华语治愈小调"),
            primary_genre="华语民谣", sub_genre="低沉磁性木吉他民谣", instrumentation="温暖低音木吉他、手风琴与轻鼓",
            energy=3.5, valence=5.0, tempo_feel=3.6, acousticness=9.0,
            vibe_summary="低沉醇厚的磁性声线娓娓道来，适合插在舒缓民谣段衔接微风氛围。",
            embedding=(0.16, 0.24, 0.94, 0.89, 0.10, 0.02, 0.70, 0.06, 0.05, 0.06, 0.44, 0.42),
            cover_url=c_indie,
        ),
        _make_secondary_entry(
            song_id=9608, title="私奔到月球", singers=("五月天", "陈绮贞"), album="离开地球表面 Jump!",
            bpm=102, language="国语", pub_time="2007-07-20", genre="流行摇滚",
            official_labels=("甜蜜", "对唱", "轻快"),
            similar_song_ids=(9604, 9605, 9606), related_playlist_titles=("周末午后微醺歌单", "夏日微醺小调"),
            primary_genre="华语轻流行", sub_genre="浪漫轻摇滚对唱", instrumentation="清亮吉他、俏皮键盘与轻快鼓点",
            energy=6.5, valence=8.8, tempo_feel=6.6, acousticness=6.0,
            vibe_summary="俏皮跃动的双人对唱与明亮节奏，天然契合轻快甜蜜微醺区段。",
            embedding=(0.06, 0.20, 0.62, 0.70, 0.26, 0.08, 0.68, 0.40, 0.22, 0.08, 0.08, 0.93),
            cover_url=c_indie,
        ),
    ]
    return {e.track.song_id: e for e in items}


def create_demo_sandbox_workspace() -> DemoSandboxWorkspace:
    """Provision a completely isolated temporary directory seeded with demo playlists & snapshots."""
    temp_dir = tempfile.TemporaryDirectory(prefix="qmss-demo-")
    root = Path(temp_dir.name)
    data_dir = root / "data"
    snapshot_dir = root / "snapshots"
    env_path = root / ".env.demo"
    data_dir.mkdir(parents=True, exist_ok=True)
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    settings = Settings(
        _env_file=None,
        QMSS_AI_PROVIDER=AIProviderMode.GEMINI_AI_STUDIO,
        GEMINI_API_KEY=None,
        QMSS_GEMINI_MODEL="gemini-4-neon",
        QMSS_GEMINI_EMBEDDING_MODEL="gemini-embedding-2",
        QMSS_GEMINI_THINKING_LEVEL="LOW",
        QMSS_OPENAI_API_KEY=None,
        QMSS_DATA_DIR=data_dir,
        QMSS_SNAPSHOT_DIR=snapshot_dir,
    )
    db_path = data_dir / "songs_profile.db"

    ost_ordered_ids, ost_entries = _load_real_ost_entries()
    secondary_entries = _build_secondary_entries()
    catalog: dict[int, _DemoSongEntry] = {**ost_entries, **secondary_entries}

    playlists: list[dict[str, Any]] = [
        {
            "dirid": DEMO_HERO_DIRID,
            "tid": 880009001,
            "title": "国语爆剧金曲 · 经典 OST 混搭",
            "song_ids": ost_ordered_ids,
            "baseline_song_ids": None,
            "cloud_update_time": 1765420800,
        },
        {
            "dirid": DEMO_MIX_DIRID,
            "tid": 880009002,
            "title": "深夜自驾 · 华语欧美混搭",
            "song_ids": [
                9501, 9509, 9505, 9510,
                9503, 9508, 9504, 9512,
                9506, 9511, 9502, 9507,
            ],
            "baseline_song_ids": None,
            "cloud_update_time": 1765417200,
        },
        {
            "dirid": DEMO_NEW_SONGS_DIRID,
            "tid": 880009003,
            "title": "周末微醺 · 华语精选",
            "song_ids": [9607, 9608, 9602, 9601, 9603, 9606, 9605, 9604],
            "baseline_song_ids": [9602, 9601, 9603, 9606, 9605, 9604],
            "cloud_update_time": 1765424400,
        },
        {
            "dirid": DEMO_FAVORITES_DIRID,
            "tid": 880000201,
            "title": "我喜欢",
            "song_ids": [9501, 9508, 9601, 9505, 9502, 9509, 9603, 9511],
            "baseline_song_ids": None,
            "cloud_update_time": 1765413600,
        },
    ]

    native_provider = NativeOnlyProvider()
    with SongCacheDB(db_path) as db:
        natives = [entry.native for entry in catalog.values()]
        ai_profiles = [entry.profile for entry in catalog.values()]
        native_profiles = [build_native_profile(nat) for nat in natives]

        db.upsert_native(natives)
        db.upsert_profiles(ai_profiles, DEMO_PROVIDER_KEY)
        db.upsert_profiles(native_profiles, native_provider.cache_key)

        db.save_playlist_catalog(
            [
                (
                    pl["dirid"],
                    pl["tid"],
                    pl["title"],
                    len(pl["song_ids"]),
                    pl["cloud_update_time"],
                )
                for pl in playlists
            ]
        )
        for pl in playlists:
            tracks = [catalog[sid].track.to_dict() for sid in pl["song_ids"]]
            db.save_playlist_tracks_cache(
                dirid=pl["dirid"],
                tid=pl["tid"],
                title=pl["title"],
                declared_total=len(pl["song_ids"]),
                tracks=tracks,
                cloud_update_time=pl["cloud_update_time"],
            )
            if pl["baseline_song_ids"] is not None:
                db.save_playlist_state(
                    dirid=pl["dirid"],
                    tid=pl["tid"],
                    title=pl["title"],
                    song_ids=pl["baseline_song_ids"],
                    song_pairs=[(sid, catalog[sid].track.song_type) for sid in pl["baseline_song_ids"]],
                )

    mgr = SnapshotManager(snapshot_dir)
    _seed_demo_snapshots(mgr, catalog)

    return DemoSandboxWorkspace(
        temp_dir=temp_dir,
        root=root,
        settings=settings,
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        env_path=env_path,
    )


def _seed_demo_snapshots(
    mgr: SnapshotManager,
    catalog: dict[int, _DemoSongEntry],
) -> None:
    """Write 2 pre-populated sample snapshots into the isolated demo snapshot directory."""
    now = datetime.now()

    def _entries(ids: list[int]) -> list[SnapshotSongEntry]:
        return [
            SnapshotSongEntry(
                song_id=sid,
                song_type=0,
                song_mid=catalog[sid].track.song_mid,
                title=catalog[sid].track.title,
                singers=list(catalog[sid].track.singers),
            )
            for sid in ids
        ]

    demo_snaps = [
        PlaylistSnapshot(
            owner=0,
            snapshot_id=f"{DEMO_NEW_SONGS_DIRID}_{(now - timedelta(days=2)).strftime('%Y%m%d-%H%M%S')}_smooth_flow",
            dirid=DEMO_NEW_SONGS_DIRID,
            tid=880009003,
            playlist_title="周末微醺 · 华语精选",
            mode="smooth_flow",
            provider_key=DEMO_PROVIDER_KEY,
            created_at=(now - timedelta(days=2)).isoformat(timespec="seconds"),
            score_before=0.512,
            score_after=0.818,
            before_songs=_entries([9604, 9602, 9605, 9601, 9606, 9603]),
            after_songs=_entries([9602, 9601, 9603, 9606, 9605, 9604]),
        ),
        PlaylistSnapshot(
            owner=0,
            snapshot_id=f"{DEMO_MIX_DIRID}_{(now - timedelta(days=5)).strftime('%Y%m%d-%H%M%S')}_style_blocks",
            dirid=DEMO_MIX_DIRID,
            tid=880009002,
            playlist_title="深夜自驾 · 华语欧美混搭",
            mode="style_blocks",
            provider_key=DEMO_PROVIDER_KEY,
            created_at=(now - timedelta(days=5)).isoformat(timespec="seconds"),
            score_before=0.318,
            score_after=0.796,
            before_songs=_entries([9501, 9509, 9505, 9510, 9503, 9508, 9504, 9512, 9506, 9511, 9502, 9507]),
            after_songs=_entries([9501, 9503, 9502, 9504, 9506, 9507, 9505, 9511, 9508, 9509, 9510, 9512]),
        ),
    ]
    for snap in demo_snaps:
        path = mgr.snapshot_dir / f"{snap.snapshot_id}.json"
        path.write_text(snap.model_dump_json(indent=2), encoding="utf-8")
