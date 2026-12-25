"""OpenAI-compatible endpoint provider (DeepSeek / OpenAI / Qwen / Ollama / local Strata)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from .base import FeatureProvider, SongMusicProfile, SongNativeFeatures
from .native import build_native_profile
from .prompts import (
    SYSTEM_INSTRUCTION,
    BatchSongProfilesSchema,
    serialize_songs_for_prompt,
    to_music_profile,
)
from .retry import async_retry_with_backoff, is_retryable_api_error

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
        max_retries: int = 3,
        retry_base_delay: float = 1.0,
    ) -> None:
        if not base_url:
            raise ValueError("QMSS_OPENAI_BASE_URL must be configured for `openai_compatible` mode.")
        if not model:
            raise ValueError("QMSS_OPENAI_MODEL must be configured for `openai_compatible` mode.")

        self._base_url = base_url
        self._model = model
        self._embedding_model = (embedding_model or "").strip()
        self._batch_size = max(1, batch_size)
        self._max_retries = max(0, max_retries)
        self._retry_base_delay = max(0.0, retry_base_delay)
        # Local servers (Strata / Ollama) often accept a dummy key when auth is disabled
        self._client = AsyncOpenAI(
            base_url=base_url,
            http_client=DefaultAsyncHttpxClient(follow_redirects=False),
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
            '"sub_genre":"...","instrumentation":"...","detected_version":"original",'
            '"energy":5.5,"valence":6.0,"tempo_feel":5.0,"acousticness":4.5,"vibe_summary":"..."}]}，'
            "其中 detected_version 仅限 original|live_original|live_cover|live_collab|cover|remix|acoustic|instrumental，"
            "不要输出多余说明文字。"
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
            resp = await async_retry_with_backoff(
                lambda: self._client.chat.completions.create(
                    model=self._model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=0.2,
                    response_format={"type": "json_object"},
                ),
                max_retries=self._max_retries,
                base_delay=self._retry_base_delay,
                op_name=f"openai.chat.completions({self._model})",
            )
        except Exception as exc:
            # Only fall back when the server rejects `response_format` (e.g. local Ollama/Strata 400/422),
            # never on auth errors (401/403) or exhausted transient errors (429/5xx).
            status = getattr(exc, "status_code", None)
            msg = str(exc).lower()
            is_format_unsupported = (
                not is_retryable_api_error(exc)
                and status not in {401, 403, 404}
                and (
                    status in {400, 422}
                    or "response_format" in msg
                    or "json_object" in msg
                    or "unsupported" in msg
                )
            )
            if not is_format_unsupported:
                raise
            resp = await async_retry_with_backoff(
                lambda: self._client.chat.completions.create(
                    model=self._model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=0.2,
                ),
                max_retries=self._max_retries,
                base_delay=self._retry_base_delay,
                op_name=f"openai.chat.completions.fallback({self._model})",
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
            resp = await async_retry_with_backoff(
                lambda bt=batch_texts: self._client.embeddings.create(
                    model=self._embedding_model,
                    input=bt,
                ),
                max_retries=self._max_retries,
                base_delay=self._retry_base_delay,
                op_name=f"openai.embeddings({self._embedding_model})",
            )
            for item in sorted(resp.data, key=lambda d: d.index):
                vectors.append(list(item.embedding))
        return vectors
