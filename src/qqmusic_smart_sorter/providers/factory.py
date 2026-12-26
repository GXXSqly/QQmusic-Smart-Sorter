"""Factory for instantiating the configured AI / Native feature provider."""

from __future__ import annotations

from ..config import AIProviderMode, Settings, endpoint_identity
from .base import FeatureProvider
from .keys import gemini_cache_key, openai_cache_key
from .native import NativeOnlyProvider


def provider_cache_key(settings: Settings, *, override_mode: AIProviderMode | None = None) -> str:
    """Cache key of the provider `create_provider` would build, WITHOUT creating any SDK client."""
    mode = override_mode or settings.ai_provider
    if mode == AIProviderMode.NATIVE_ONLY:
        return NativeOnlyProvider.name
    if mode in {AIProviderMode.GEMINI_AI_STUDIO, AIProviderMode.GEMINI_VERTEX}:
        return gemini_cache_key(mode.value, settings.gemini_model, settings.gemini_embedding_model)
    if mode == AIProviderMode.OPENAI_COMPATIBLE:
        return openai_cache_key(settings.openai_model or "", settings.openai_embedding_model)
    raise ValueError(f"Unsupported AI provider mode: {mode}")


async def close_provider_quietly(provider: FeatureProvider | None) -> None:
    """Best-effort release of SDK resources; never raises."""
    if provider is None:
        return
    try:
        await provider.aclose()
    except Exception:
        pass


def create_provider(
    settings: Settings,
    *,
    override_mode: AIProviderMode | None = None,
) -> FeatureProvider:
    """Create the appropriate `FeatureProvider` from `Settings` (or CLI override)."""
    mode = override_mode or settings.ai_provider

    if mode == AIProviderMode.NATIVE_ONLY:
        return NativeOnlyProvider()

    if mode in {AIProviderMode.GEMINI_AI_STUDIO, AIProviderMode.GEMINI_VERTEX}:
        from .gemini import GeminiProvider

        return GeminiProvider(
            mode=mode.value,
            api_key=settings.gemini_api_key,
            project=settings.google_cloud_project,
            location=settings.google_cloud_location,
            model=settings.gemini_model,
            embedding_model=settings.gemini_embedding_model,
            thinking_level=settings.gemini_thinking_level,
        )

    if mode == AIProviderMode.OPENAI_COMPATIBLE:
        from .openai_compat import OpenAICompatibleProvider

        return OpenAICompatibleProvider(
            base_url=settings.openai_base_url or "",
            api_key=(settings.openai_api_key if settings.openai_key_endpoint ==
                     endpoint_identity(settings.openai_base_url) else None),
            model=settings.openai_model or "",
            embedding_model=settings.openai_embedding_model,
        )

    raise ValueError(f"Unsupported AI provider mode: {mode}")
