"""Shared musicologist prompting & structured schema helpers for LLM feature providers."""

from __future__ import annotations

import json
from collections.abc import Sequence

from pydantic import BaseModel, Field

from .base import CURRENT_PROFILE_SCHEMA_VERSION, SongMusicProfile, SongNativeFeatures

VALID_AI_DETECTED_VERSIONS: frozenset[str] = frozenset(
    {
        "original",
        "live_original",
        "live_cover",
        "live_collab",
        "cover",
        "remix",
        "acoustic",
        "instrumental",
    }
)

SYSTEM_INSTRUCTION = """You are a senior musicologist, A&R curator, and professional DJ specializing in
Mandopop, Cantopop, J-Pop, K-Pop, Western Pop/Rock/R&B/Electronic/Indie, ACG, and Instrumental soundtracks.

Given a JSON list of tracks (sanitized metadata from QQ Music), analyze each song's REAL musical sound,
arrangement, vocal/instrumental texture, tempo groove, and emotional atmosphere.
Use both your music knowledge of well-known songs AND the provided metadata clues (genre, language, BPM,
release year, related playlist themes, lyric snippet). If a song is unfamiliar, infer carefully from the clues.

Score every continuous axis consistently on a calibrated 0.0–10.0 scale:
- energy: 0=ambient/sleep solo piano, 3=soft acoustic ballad, 5=mid-tempo pop/R&B groove,
          7=upbeat pop/funk/indie rock, 9-10=heavy rock/metal/hardcore EDM.
- valence: 0=deeply sad/dark/melancholic, 5=bittersweet/nostalgic/neutral, 10=euphoric/joyful/bright.
- tempo_feel: 0=very slow ballad (<65 BPM feel), 5=mid-tempo groove (~95-110 BPM), 10=fast driving (>145 BPM).
- acousticness: 0=purely electronic/synth-driven, 5=hybrid pop/band, 10=pure acoustic/unplugged/orchestral.

Rules:
- Carefully classify `detected_version` using BOTH the provided metadata (title, subtitle, album, singers)
  AND your music knowledge of who originally recorded the song:
  * "original": canonical studio recording by the original artist(s)
  * "live_original": live concert/stage performance by the original artist(s)
  * "live_cover": live performance (e.g. TV singing show / concert) by non-original singer(s) covering another artist's song
  * "live_collab": live performance where the original artist sings together with non-original guest singer(s)
  * "cover": studio cover by non-original singer(s)
  * "remix": DJ / electronic remix version
  * "acoustic": unplugged / acoustic / piano rearrangement
  * "instrumental": backing track / karaoke / instrumental-only version
- Return one entry for EVERY input `song_id`, preserving the exact integer `song_id`.
- Write concise Chinese labels for `primary_genre`, `sub_genre`, `instrumentation`, and `vibe_summary`
  (one vivid Chinese sentence describing the listening texture, e.g. "深夜都市微醺华语 R&B，中慢板律动，舒缓略带忧郁").
- NEVER omit any song_id and NEVER invent extra song_ids.
"""


class SongProfileItemSchema(BaseModel):
    """Strict structured output item for a single song."""

    song_id: int
    primary_genre: str = Field(description="主流派，例如：华语流行、R&B、独立摇滚、电子舞曲、纯音乐配乐")
    sub_genre: str = Field(description="更细分的子风格，例如：校园民谣吉他、复古放克迪斯科、英伦另类摇滚")
    instrumentation: str = Field(description="主要乐器与编曲质感，例如：木吉他+弦乐、合成器+放克贝斯、钢琴独奏")
    detected_version: str = Field(
        default="",
        description="精确版本标识，仅限: original | live_original | live_cover | live_collab | cover | remix | acoustic | instrumental",
    )
    energy: float = Field(ge=0.0, le=10.0, description="能量/激昂度 0-10")
    valence: float = Field(ge=0.0, le=10.0, description="情绪明暗度 0(忧郁暗沉)-10(明亮欢快)")
    tempo_feel: float = Field(ge=0.0, le=10.0, description="主观律动速度感 0(极慢)-10(极快)")
    acousticness: float = Field(ge=0.0, le=10.0, description="原声质感 0(全电子)-10(纯原声不插电)")
    vibe_summary: str = Field(description="一句话中文听感与氛围概括（20~40字）")


class BatchSongProfilesSchema(BaseModel):
    """Strict batch response container."""

    profiles: list[SongProfileItemSchema]


def serialize_songs_for_prompt(songs: Sequence[SongNativeFeatures]) -> str:
    """Serialize sanitized song metadata into compact JSON for LLM input."""
    items = []
    for s in songs:
        entry: dict[str, object] = {
            "song_id": s.song_id,
            "title": s.title,
            "singers": s.singers[:3],
        }
        if s.subtitle:
            entry["subtitle"] = s.subtitle
        if s.album:
            entry["album"] = s.album
        if s.version_type:
            entry["version_type"] = s.version_type
        if s.genre:
            entry["qq_genre"] = s.genre
        if s.language:
            entry["language"] = s.language
        if s.pub_time:
            entry["pub_time"] = s.pub_time
        if s.bpm > 0:
            entry["bpm"] = s.bpm
        if s.official_labels:
            entry["tags"] = s.official_labels[:6]
        if s.related_playlist_titles:
            entry["related_playlists"] = s.related_playlist_titles[:4]
        if s.lyric_snippet:
            entry["lyric_snippet"] = s.lyric_snippet[:140]
        items.append(entry)
    return json.dumps(items, ensure_ascii=False, separators=(",", ":"))


def to_music_profile(item: SongProfileItemSchema, provider_tag: str) -> SongMusicProfile:
    """Convert strict schema item to `SongMusicProfile`."""
    raw_version = (item.detected_version or "").strip().lower()
    normalized_version = raw_version if raw_version in VALID_AI_DETECTED_VERSIONS else ""
    return SongMusicProfile(
        song_id=item.song_id,
        primary_genre=item.primary_genre.strip(),
        sub_genre=item.sub_genre.strip(),
        instrumentation=item.instrumentation.strip(),
        detected_version=normalized_version,
        energy=round(max(0.0, min(10.0, float(item.energy))), 2),
        valence=round(max(0.0, min(10.0, float(item.valence))), 2),
        tempo_feel=round(max(0.0, min(10.0, float(item.tempo_feel))), 2),
        acousticness=round(max(0.0, min(10.0, float(item.acousticness))), 2),
        vibe_summary=item.vibe_summary.strip(),
        provider_tag=provider_tag,
        profile_schema_version=CURRENT_PROFILE_SCHEMA_VERSION,
    )
