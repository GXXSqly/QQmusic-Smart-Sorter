"""Pure cache-key helpers: computing a cache key never constructs an SDK client."""

from __future__ import annotations

GEMINI_EMBEDDING_DIM = 768


def gemini_cache_key(mode: str, model: str, embedding_model: str, embedding_dim: int = GEMINI_EMBEDDING_DIM) -> str:
    emb_part = f"+{embedding_model}@{embedding_dim}" if embedding_model else ""
    return f"{mode}:{model}{emb_part}"


def openai_cache_key(model: str, embedding_model: str | None) -> str:
    emb = (embedding_model or "").strip()
    emb_part = f"+{emb}" if emb else ""
    return f"openai_compatible:{model}{emb_part}"
