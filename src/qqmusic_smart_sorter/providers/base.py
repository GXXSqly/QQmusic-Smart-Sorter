"""Unified LLM & Embedding Provider abstraction (BYOK + Native-Only fallback).

Concrete adapters:
- `GeminiProvider` (`google-genai` SDK: Google AI Studio & Vertex AI dual modes)
- `OpenAICompatibleProvider` (`openai` SDK: OpenAI / DeepSeek / Qwen / local Strata / Ollama)
- `NativeOnlyProvider` (Zero API Key mode using QQ Music official genre/tags/similar-song/BPM)
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Sequence

from pydantic import BaseModel, Field

CURRENT_PROFILE_SCHEMA_VERSION = 2


def _sanitize_embedding(vec: Sequence[float] | None) -> list[float]:
    """Return a clean list of finite floats, or [] if the vector contains NaN/Inf."""
    if not vec:
        return []
    out: list[float] = []
    for val in vec:
        fval = float(val)
        if not math.isfinite(fval):
            return []
        out.append(fval)
    return out


class SongNativeFeatures(BaseModel):
    """Sanitized song metadata & QQ Music native signals (NEVER includes account cookies)."""

    song_id: int
    song_mid: str = ""
    song_type: int = 0
    title: str
    subtitle: str = ""
    singers: list[str] = Field(default_factory=list)
    album: str = ""
    cover_url: str = ""
    is_original: int | None = None
    version_type: str = ""
    bpm: int = 0
    interval_sec: int = 0
    genre: str = ""
    language: str = ""
    pub_time: str = ""
    official_labels: list[str] = Field(default_factory=list)
    similar_song_ids: list[int] = Field(default_factory=list)
    related_playlist_titles: list[str] = Field(default_factory=list)
    lyric_snippet: str = ""
    fetch_degraded: bool = False
    fetch_errors: list[str] = Field(default_factory=list)

    @property
    def release_year(self) -> int | None:
        if len(self.pub_time) >= 4 and self.pub_time[:4].isdigit():
            return int(self.pub_time[:4])
        return None


class SongMusicProfile(BaseModel):
    """Structured musical profile & semantic embedding produced by an LLM or native fallback."""

    song_id: int
    primary_genre: str = ""
    sub_genre: str = ""
    instrumentation: str = ""
    detected_version: str = ""
    energy: float = Field(default=5.0, ge=0.0, le=10.0)
    valence: float = Field(default=5.0, ge=0.0, le=10.0)
    tempo_feel: float = Field(default=5.0, ge=0.0, le=10.0)
    acousticness: float = Field(default=5.0, ge=0.0, le=10.0)
    vibe_summary: str = ""
    provider_tag: str = ""
    profile_schema_version: int = 1
    embedding: list[float] = Field(default_factory=list)
    embedding_model: str = ""

    @property
    def needs_version_backfill(self) -> bool:
        """True if this AI profile lacks a populated `detected_version`."""
        if self.provider_tag.startswith("native_only"):
            return False
        return not (self.detected_version or "").strip()

    def embedding_input_text(self, native: SongNativeFeatures | None = None) -> str:
        """Build a concise, rich musical description string for semantic embedding."""
        parts = [
            f"Genre: {self.primary_genre}" if self.primary_genre else "",
            f"Sub-genre: {self.sub_genre}" if self.sub_genre else "",
            f"Instrumentation: {self.instrumentation}" if self.instrumentation else "",
            f"Vibe: {self.vibe_summary}" if self.vibe_summary else "",
            (
                f"Energy:{self.energy:.1f}/10 Valence:{self.valence:.1f}/10 "
                f"TempoFeel:{self.tempo_feel:.1f}/10 Acoustic:{self.acousticness:.1f}/10"
            ),
        ]
        if native is not None:
            if native.language:
                parts.append(f"Language: {native.language}")
            if native.official_labels:
                parts.append("Tags: " + ", ".join(native.official_labels[:6]))
            if native.bpm > 0:
                parts.append(f"BPM: {native.bpm}")
        return " | ".join(p for p in parts if p)


class FeatureProvider(ABC):
    """Abstract base class for music feature tagging and semantic embeddings."""

    name: str = "base"

    @property
    def cache_key(self) -> str:
        """Unique key separating cached profiles across distinct providers/models."""
        return self.name

    @property
    def embedding_model_name(self) -> str:
        return ""

    async def aclose(self) -> None:
        """Release network resources held by the provider (no-op by default)."""
        return None

    @abstractmethod
    async def analyze_songs(
        self,
        songs: Sequence[SongNativeFeatures],
    ) -> list[SongMusicProfile]:
        """Produce structured music profiles from sanitized song metadata."""

    @abstractmethod
    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Compute semantic embedding vectors for text descriptions (may return empty vectors)."""

    async def enrich_profiles(
        self,
        songs: Sequence[SongNativeFeatures],
    ) -> list[SongMusicProfile]:
        """Run structured analysis + semantic embedding and return complete profiles."""
        if not songs:
            return []

        profiles = await self.analyze_songs(songs)
        native_by_id = {s.song_id: s for s in songs}
        texts = [p.embedding_input_text(native_by_id.get(p.song_id)) for p in profiles]

        vectors = await self.embed_texts(texts)
        if len(vectors) != len(profiles):
            vectors = [[] for _ in profiles]

        enriched: list[SongMusicProfile] = []
        for profile, vec in zip(profiles, vectors, strict=True):
            clean_vec = _sanitize_embedding(vec)
            enriched.append(
                profile.model_copy(
                    update={
                        "provider_tag": profile.provider_tag or self.cache_key,
                        "embedding": clean_vec,
                        "embedding_model": self.embedding_model_name if clean_vec else "",
                    }
                )
            )
        return enriched
