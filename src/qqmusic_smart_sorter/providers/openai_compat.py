"""OpenAI-compatible endpoint provider (DeepSeek / OpenAI / Qwen / Ollama / local Strata)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from openai import AsyncOpenAI

from .base import FeatureProvider, SongMusicProfile, SongNativeFeatures
from .native import build_native_profile
from .prompts import (
    SYSTEM_INSTRUCTION,
    BatchSongProfilesSchema,
    serialize_songs_for_prompt,
    to_music_profile,
)

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


class OpenAICompatibleProvider(FeatureProvider):
    """Unified adapter for any OpenAI-compatible API server (cloud or local Strata/Ollama)."""

    name = "openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        model: str,
        embedding_model: str | None = None,
        batch_size: int = 12,
    ) -> None:
        if not base_url:
            raise ValueError("QMSS_OPENAI_BASE_URL must be configured for `openai_compatible` mode.")
        if not model:
            raise ValueError("QMSS_OPENAI_MODEL must be configured for `openai_compatible` mode.")

        self._base_url = base_url
        self._model = model
        self._embedding_model = (embedding_model or "").strip()
        self._batch_size = max(1, batch_size)
        # Local servers (Strata / Ollama) often accept a dummy key when auth is disabled
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key or "local-no-key-required",
        )

    @property
    def cache_key(self) -> str:
        emb_part = f"+{self._embedding_model}" if self._embedding_model else ""
        return f"openai_compatible:{self._model}{emb_part}"

    @property
    def embedding_model_name(self) -> str:
        return self._embedding_model

    async def analyze_songs(
        self,
        songs: Sequence[SongNativeFeatures],
    ) -> list[SongMusicProfile]:
        if not songs:
            return []

        results_by_id: dict[int, SongMusicProfile] = {}

        schema_hint = (
            '输出严格 JSON 对象，格式为：{"profiles":[{"song_id":123,"primary_genre":"...",'
            '"sub_genre":"...","instrumentation":"...","energy":5.5,"valence":6.0,'
            '"tempo_feel":5.0,"acousticness":4.5,"vibe_summary":"..."}]}，不要输出多余说明文字。'
        )

        for start in range(0, len(songs), self._batch_size):
            batch = songs[start : start + self._batch_size]
            payload_json = serialize_songs_for_prompt(batch)
            user_prompt = f"{schema_hint}\n\n歌曲列表：\n{payload_json}"

            content = await self._call_chat_json(user_prompt)
            parsed = self._parse_json_output(content)
            for item in parsed.profiles:
                results_by_id[item.song_id] = to_music_profile(item, provider_tag=self.cache_key)

        ordered: list[SongMusicProfile] = []
        for song in songs:
            profile = results_by_id.get(song.song_id)
            if profile is None:
                profile = build_native_profile(song).model_copy(
                    update={"provider_tag": f"{self.cache_key}:fallback"}
                )
            ordered.append(profile)
        return ordered

    async def _call_chat_json(self, user_prompt: str) -> str:
        messages = [
            {"role": "system", "content": SYSTEM_INSTRUCTION},
            {"role": "user", "content": user_prompt},
        ]
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0.2,
                response_format={"type": "json_object"},
            )
        except Exception:
            # Fallback for local endpoints that reject `response_format`
            resp = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0.2,
            )
        return (resp.choices[0].message.content or "").strip()

    @staticmethod
    def _parse_json_output(raw_text: str) -> BatchSongProfilesSchema:
        if not raw_text:
            return BatchSongProfilesSchema(profiles=[])
        cleaned = raw_text.strip()
        fence_match = _JSON_FENCE_RE.search(cleaned)
        if fence_match:
            cleaned = fence_match.group(1)
        data = json.loads(cleaned)
        if isinstance(data, list):
            data = {"profiles": data}
        return BatchSongProfilesSchema.model_validate(data)

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts or not self._embedding_model:
            return [[] for _ in texts]

        vectors: list[list[float]] = []
        chunk_size = 32
        for start in range(0, len(texts), chunk_size):
            batch_texts = list(texts[start : start + chunk_size])
            resp = await self._client.embeddings.create(
                model=self._embedding_model,
                input=batch_texts,
            )
            for item in sorted(resp.data, key=lambda d: d.index):
                vectors.append(list(item.embedding))
        return vectors
