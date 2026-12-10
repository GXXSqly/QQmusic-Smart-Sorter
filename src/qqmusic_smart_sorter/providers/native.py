"""Zero-API-Key baseline feature provider powered purely by QQ Music native signals."""

from __future__ import annotations

from collections.abc import Sequence

from .base import FeatureProvider, SongMusicProfile, SongNativeFeatures

# Heuristic priors: (energy, valence, tempo_feel, acousticness, instrumentation)
_GENRE_PRIORS: dict[str, tuple[float, float, float, float, str]] = {
    "electronic": (8.0, 6.2, 8.2, 1.0, "电子合成器 / 鼓机"),
    "dance": (8.2, 7.2, 8.3, 1.2, "电子舞曲 / 合成贝斯"),
    "edm": (8.8, 6.8, 8.8, 0.8, "电子合成器 / 重低音"),
    "rock": (7.8, 5.2, 7.2, 2.8, "电吉他 / 贝斯 / 鼓组"),
    "metal": (9.2, 3.8, 8.2, 1.5, "失真电吉他 / 双踩鼓"),
    "alternative": (6.4, 4.6, 6.0, 4.2, "独立乐队 / 吉他"),
    "indie": (5.6, 5.0, 5.4, 5.5, "独立乐队 / 吉他与合成器"),
    "hip-hop": (7.2, 5.5, 6.6, 2.0, "嘻哈鼓点 / 808 贝斯"),
    "rap": (7.4, 5.4, 6.8, 1.8, "说唱节奏 / 电子鼓"),
    "r&b": (5.0, 5.2, 5.0, 4.2, "电钢琴 / 律动贝斯 / R&B 鼓组"),
    "soul": (5.2, 5.4, 4.8, 5.5, "灵魂乐人声 / 铜管与电钢"),
    "jazz": (4.4, 5.6, 4.8, 7.5, "爵士钢琴 / 萨克斯 / 贝斯"),
    "blues": (4.6, 4.0, 4.6, 6.8, "蓝调吉他 / 钢琴"),
    "folk": (3.8, 4.8, 4.0, 8.5, "木吉他 / 民谣人声"),
    "country": (5.2, 6.2, 5.5, 7.5, "原声吉他 / 乡村乐器"),
    "classical": (3.2, 5.2, 3.6, 9.5, "交响乐 / 钢琴 / 弦乐"),
    "soundtrack": (4.2, 5.2, 4.2, 7.5, "原声配乐 / 钢琴与弦乐"),
    "ost": (4.8, 5.0, 4.6, 6.8, "影视原声 / 管弦乐"),
    "acg": (6.8, 6.4, 7.0, 3.5, "动漫流行 / 乐队与合成器"),
    "ballad": (3.6, 4.0, 3.6, 7.2, "钢琴 / 弦乐抒情"),
    "pop": (5.5, 5.4, 5.5, 4.8, "流行编曲 / 人声"),
}


def _clamp_score(value: float) -> float:
    return round(max(0.0, min(10.0, value)), 2)


def build_native_profile(song: SongNativeFeatures) -> SongMusicProfile:
    """Deterministically estimate a `SongMusicProfile` from QQ Music native metadata."""
    raw_genre = (song.genre or "Pop").strip()
    genre_key = raw_genre.lower()

    energy, valence, tempo_feel, acousticness, instrumentation = (
        5.5,
        5.2,
        5.5,
        5.0,
        "流行综合编曲",
    )
    for token, prior in _GENRE_PRIORS.items():
        if token in genre_key:
            energy, valence, tempo_feel, acousticness, instrumentation = prior
            break

    # Adjust using native BPM if available (free field from Song.bpm)
    if song.bpm and 40 <= song.bpm <= 220:
        bpm_tempo = ((song.bpm - 55.0) / 105.0) * 10.0
        bpm_tempo = max(0.5, min(9.8, bpm_tempo))
        tempo_feel = 0.65 * bpm_tempo + 0.35 * tempo_feel
        energy = 0.70 * energy + 0.30 * bpm_tempo

    # Fine-tune using language, cleaned labels, and related playlist mood clues
    corpus = " ".join(
        [
            song.language,
            raw_genre,
            *song.official_labels,
            *song.related_playlist_titles[:5],
        ]
    ).lower()

    if "纯音乐" in corpus or "轻音乐" in corpus or "钢琴" in corpus:
        acousticness = min(10.0, acousticness + 2.0)
        energy = max(1.0, energy - 1.2)
    if any(k in corpus for k in ("深夜", "emo", "伤感", "治愈", "温柔", "安静", "睡眠", "失眠", "抒情")):
        energy = max(1.0, energy - 1.3)
        valence = max(1.0, valence - 1.2)
    if any(k in corpus for k in ("燃", "运动", "健身", "蹦迪", "嗨", "热血", "高能", "节奏感", "动感")):
        energy = min(10.0, energy + 1.8)
        tempo_feel = min(10.0, tempo_feel + 1.0)
    if any(k in corpus for k in ("快乐", "开心", "甜蜜", "夏日", "元气", "轻快", "阳光")):
        valence = min(10.0, valence + 1.6)
    if any(k in corpus for k in ("电音", "电子", "synth", "funk", "disco")):
        acousticness = max(0.5, acousticness - 2.2)

    sub_tags = [t for t in song.official_labels[:3] if t]
    sub_genre = " / ".join(sub_tags) if sub_tags else raw_genre
    vibe_parts = [
        song.language or "",
        raw_genre,
        f"BPM {song.bpm}" if song.bpm > 0 else "",
        "、".join(song.official_labels[:4]) if song.official_labels else "",
    ]
    vibe_summary = " · ".join(p for p in vibe_parts if p) or "QQ 音乐原生曲库元数据画像"

    return SongMusicProfile(
        song_id=song.song_id,
        primary_genre=raw_genre,
        sub_genre=sub_genre,
        instrumentation=instrumentation,
        energy=_clamp_score(energy),
        valence=_clamp_score(valence),
        tempo_feel=_clamp_score(tempo_feel),
        acousticness=_clamp_score(acousticness),
        vibe_summary=vibe_summary,
        provider_tag="native_only",
    )


class NativeOnlyProvider(FeatureProvider):
    """Zero-API-Key feature provider relying purely on QQ Music's native metadata."""

    name = "native_only"

    async def analyze_songs(
        self,
        songs: Sequence[SongNativeFeatures],
    ) -> list[SongMusicProfile]:
        return [build_native_profile(song) for song in songs]

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        # Dense neural embeddings are not used in native_only mode;
        # the similarity matrix automatically applies lightweight token cosine similarity.
        return [[] for _ in texts]
