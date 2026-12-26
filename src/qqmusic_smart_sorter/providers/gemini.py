"""Google GenAI provider (`google-genai` SDK) supporting AI Studio & Vertex AI dual modes."""

from __future__ import annotations

from collections.abc import Sequence

from google import genai
from google.genai import types

from .base import FeatureProvider, SongMusicProfile, SongNativeFeatures
from .keys import gemini_cache_key
from .native import build_native_profile
from .prompts import (
    SYSTEM_INSTRUCTION,
    BatchSongProfilesSchema,
    serialize_songs_for_prompt,
    to_music_profile,
)
from .retry import async_retry_with_backoff
from .send_policy import OutboundCancelled, check_outbound, outbound_songs

_NO_SDK_RETRY = types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1))


def _guarded(send):
    """Re-check the outbound policy, then start the send (used for lyric-free requests)."""
    check_outbound()
    return send()


class GeminiProvider(FeatureProvider):
    """Default flagship BYOK provider using Gemini 4 Neon + Gemini Embedding 2."""

    name = "gemini"

    def __init__(
        self,
        *,
        mode: str = "gemini_ai_studio",
        api_key: str | None = None,
        project: str | None = None,
        location: str = "us-central1",
        model: str = "gemini-4-neon",
        embedding_model: str = "gemini-embedding-2",
        thinking_level: str = "LOW",
        embedding_dim: int = 768,
        batch_size: int = 16,
        max_retries: int = 3,
        retry_base_delay: float = 1.0,
    ) -> None:
        self._mode = mode
        self._model = model
        self._embedding_model = embedding_model
        self._thinking_level = (thinking_level or "").strip().upper()
        self._embedding_dim = embedding_dim
        self._batch_size = max(1, batch_size)
        self._max_retries = max(0, max_retries)
        self._retry_base_delay = max(0.0, retry_base_delay)

        if mode == "gemini_vertex":
            if not project:
                raise ValueError(
                    "GOOGLE_CLOUD_PROJECT must be set in `.env` when using `gemini_vertex` mode."
                )
            self._client = genai.Client(
                vertexai=True, project=project, location=location, http_options=_NO_SDK_RETRY
            )
        else:
            if not api_key:
                raise ValueError(
                    "GEMINI_API_KEY must be set in `.env` when using `gemini_ai_studio` mode "
                    "(or pass `--provider native_only` for zero-API-key mode)."
                )
            self._client = genai.Client(api_key=api_key, http_options=_NO_SDK_RETRY)

    @property
    def cache_key(self) -> str:
        return gemini_cache_key(self._mode, self._model, self._embedding_model, self._embedding_dim)

    @property
    def embedding_model_name(self) -> str:
        return self._embedding_model

    async def aclose(self) -> None:
        if getattr(self, "_closed", False):
            return
        self._closed = True
        try:
            await self._client.aio.aclose()
        finally:
            self._client.close()

    async def analyze_songs(
        self,
        songs: Sequence[SongNativeFeatures],
    ) -> list[SongMusicProfile]:
        if not songs:
            return []

        results_by_id: dict[int, SongMusicProfile] = {}

        for start in range(0, len(songs), self._batch_size):
            batch = songs[start : start + self._batch_size]

            def _prompt(b=batch) -> str:
                return (
                    "请分析以下歌曲列表，按 JSON Schema 返回每首歌的音乐风格画像（每首 input song_id 都必须输出一条）：\n"
                    f"{serialize_songs_for_prompt(outbound_songs(b))}"
                )

            response = await self._generate_batch(_prompt)
            parsed = self._parse_batch_response(response)
            for item in parsed.profiles:
                results_by_id[item.song_id] = to_music_profile(item, provider_tag=self.cache_key)

        # Guarantee 1:1 ordering & fallback if any song was omitted
        ordered: list[SongMusicProfile] = []
        for song in songs:
            profile = results_by_id.get(song.song_id)
            if profile is None:
                profile = build_native_profile(song).model_copy(
                    update={"provider_tag": f"{self.cache_key}:fallback"}
                )
            ordered.append(profile)
        return ordered

    def _build_thinking_config(self) -> types.ThinkingConfig | None:
        if not self._thinking_level:
            return None
        level_enum = getattr(types, "ThinkingLevel", None)
        if level_enum is None or not hasattr(level_enum, self._thinking_level):
            return None
        return types.ThinkingConfig(thinking_level=getattr(level_enum, self._thinking_level))

    async def _generate_batch(self, build_prompt) -> types.GenerateContentResponse:
        def prompt() -> str:
            # Rebuilt for every single send so a lyric switch-off applies to retries too.
            return build_prompt() if callable(build_prompt) else str(build_prompt)

        thinking_cfg = self._build_thinking_config()
        base_kwargs = {
            "system_instruction": SYSTEM_INSTRUCTION,
            "response_mime_type": "application/json",
            "response_schema": BatchSongProfilesSchema,
            "temperature": 0.2,
        }
        if thinking_cfg is not None:
            try:
                return await async_retry_with_backoff(
                    lambda: self._client.aio.models.generate_content(
                        model=self._model,
                        contents=prompt(),
                        config=types.GenerateContentConfig(**base_kwargs, thinking_config=thinking_cfg),
                    ),
                    max_retries=self._max_retries,
                    base_delay=self._retry_base_delay,
                    op_name=f"gemini.generate_content({self._model})",
                )
            except OutboundCancelled:
                raise
            except Exception as exc:
                # Gracefully fall back if a user switches .env to a non-thinking model
                if "thinking" not in str(exc).lower():
                    raise
        return await async_retry_with_backoff(
            lambda: self._client.aio.models.generate_content(
                model=self._model,
                contents=prompt(),
                config=types.GenerateContentConfig(**base_kwargs),
            ),
            max_retries=self._max_retries,
            base_delay=self._retry_base_delay,
            op_name=f"gemini.generate_content({self._model})",
        )

    @staticmethod
    def _parse_batch_response(response: types.GenerateContentResponse) -> BatchSongProfilesSchema:
        parsed_attr = getattr(response, "parsed", None)
        if isinstance(parsed_attr, BatchSongProfilesSchema):
            return parsed_attr
        text = (response.text or "").strip()
        if not text:
            return BatchSongProfilesSchema(profiles=[])
        return BatchSongProfilesSchema.model_validate_json(text)

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts or not self._embedding_model:
            return [[] for _ in texts]

        vectors: list[list[float]] = []
        chunk_size = 64
        embed_cfg = types.EmbedContentConfig(
            task_type="SEMANTIC_SIMILARITY",
            output_dimensionality=self._embedding_dim,
        )
        for start in range(0, len(texts), chunk_size):
            batch_texts = list(texts[start : start + chunk_size])
            # Wrap each string as an explicit `types.Content` so multimodal models like
            # `gemini-embedding-2` return 1 embedding per track instead of collapsing `list[str]`
            # into a single multi-part content.
            batch_contents = [
                types.Content(parts=[types.Part.from_text(text=t)]) for t in batch_texts
            ]
            resp = await async_retry_with_backoff(
                lambda bc=batch_contents: _guarded(lambda: self._client.aio.models.embed_content(
                    model=self._embedding_model,
                    contents=bc,
                    config=embed_cfg,
                )),
                max_retries=self._max_retries,
                base_delay=self._retry_base_delay,
                op_name=f"gemini.embed_content({self._embedding_model})",
            )
            batch_vecs = [list(emb.values or []) for emb in (resp.embeddings or [])]
            if (
                len(batch_vecs) == len(batch_texts)
                and all(bool(v) for v in batch_vecs)
                and len({len(v) for v in batch_vecs}) == 1
            ):
                vectors.extend(batch_vecs)
                continue

            # Defensive per-item fallback if an endpoint collapses batch responses
            fallback_dim: int | None = None
            for single_text in batch_texts:
                single_resp = await async_retry_with_backoff(
                    lambda st=single_text: _guarded(lambda: self._client.aio.models.embed_content(
                        model=self._embedding_model,
                        contents=st,
                        config=embed_cfg,
                    )),
                    max_retries=self._max_retries,
                    base_delay=self._retry_base_delay,
                    op_name=f"gemini.embed_content.single({self._embedding_model})",
                )
                single_embeddings = list(single_resp.embeddings or [])
                if len(single_embeddings) != 1:
                    raise RuntimeError(
                        f"Gemini 单条向量响应数量异常（期望 1 条，实际 {len(single_embeddings)} 条）。"
                    )
                vec = list(single_embeddings[0].values or [])
                if not vec:
                    raise RuntimeError("Gemini 单条向量响应为空，已中止以避免静默写入空向量。")
                if fallback_dim is None:
                    fallback_dim = len(vec)
                elif len(vec) != fallback_dim:
                    raise RuntimeError(
                        f"Gemini 单条向量维度不一致（期望 {fallback_dim}，实际 {len(vec)}）。"
                    )
                vectors.append(vec)

        return vectors
