"""Safe settings view, atomic `.env` persistence, and AI connectivity probe.

Security invariants:
- NEVER returns raw API keys to callers or HTTP clients (masked display only).
- Validates inputs against newline/control-char injection before touching `.env`.
- Preserves existing comments, unrelated keys, and untouched secrets when updating `.env`.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from dotenv.parser import parse_stream

from ..config import AIProviderMode, Settings, endpoint_identity
from ..config import env_fingerprint as env_fingerprint
from ..providers import SongNativeFeatures, close_provider_quietly, create_provider

VALID_THINKING_LEVELS: tuple[str, ...] = ("MINIMAL", "LOW", "MEDIUM", "HIGH")

PROVIDER_LABELS: dict[AIProviderMode, str] = {
    AIProviderMode.GEMINI_AI_STUDIO: "Google AI Studio (Gemini)",
    AIProviderMode.GEMINI_VERTEX: "Google Cloud Vertex AI",
    AIProviderMode.OPENAI_COMPATIBLE: "OpenAI 兼容端点 / 本地模型",
    AIProviderMode.NATIVE_ONLY: "无 API Key 原生模式",
}

_NEEDS_QUOTE_RE = re.compile(r'[\s#"\'`$]')


def mask_secret(value: str | None) -> str:
    """Return a masked representation of an API key (NEVER the raw secret)."""
    raw = (value or "").strip()
    if not raw:
        return ""
    if len(raw) >= 10:
        return f"{raw[:4]}••••{raw[-4:]}"
    if len(raw) >= 5:
        return f"{raw[:2]}••••{raw[-2:]}"
    return "••••"


def format_provider_chip_text(settings: Settings) -> str:
    """Return a concise, accurate header chip label for the active AI engine."""
    mode = settings.ai_provider
    if mode == AIProviderMode.NATIVE_ONLY:
        return "无 Key 原生模式"
    if mode == AIProviderMode.OPENAI_COMPATIBLE:
        model = (settings.openai_model or "未配置模型").strip()
        return f"OpenAI 兼容 · {model}"
    if mode == AIProviderMode.GEMINI_VERTEX:
        return f"Vertex · {settings.gemini_model}"
    return f"{settings.gemini_model} + {settings.gemini_embedding_model}"


def sanitize_env_value(value: str | None) -> str:
    """Validate and clean a single `.env` value against control-char / newline injection."""
    text = (value or "").strip()
    if any(ch in text for ch in ("\r", "\n", "\x00")):
        raise ValueError("配置值不能包含换行符或非法控制字符。")
    return text


def _format_env_assignment(key: str, value: str) -> str:
    cleaned = sanitize_env_value(value)
    if not cleaned:
        return f"{key}="
    if _NEEDS_QUOTE_RE.search(cleaned):
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        return f'{key}="{escaped}"'
    return f"{key}={cleaned}"


class ConfigConflictError(RuntimeError):
    """The `.env` file changed since this process read it (another window or instance saved)."""

    def __init__(self) -> None:
        super().__init__("配置已被其他窗口或实例修改，未保存。已载入最新配置，请检查后重新保存。")


@contextmanager
def env_file_lock(env_path: Path, *, timeout: float = 5.0) -> Iterator[None]:
    """Keep the inode stable. Closing the file releases the lock even after a crash."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with env_path.with_name(env_path.name + ".lock").open("a+b") as stream:
        stream.seek(0)
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ConfigConflictError() from None
                time.sleep(0.05)
        yield


def update_env_file(
    env_path: Path,
    updates: dict[str, str],
    *,
    expected_fingerprint: str | None = None,
    privacy_db: Path | None = None,
) -> str:
    """Atomically update selected keys in `.env` while preserving comments and other keys.

    Runs under `env_file_lock`. With `expected_fingerprint`, refuses (ConfigConflictError)
    when the file changed since it was read, so values from different versions (e.g. an
    old address with a newer key) can never be stitched together. Returns the new version.
    """
    with env_file_lock(env_path):
        if expected_fingerprint is not None and env_fingerprint(env_path) != expected_fingerprint:
            raise ConfigConflictError()
        # Serialize the shared policy and file update. If either write fails, err
        # on the side of keeping lyrics disabled.
        from .privacy import set_lyric_privacy

        choice = updates.get("QMSS_INCLUDE_LYRIC")
        if privacy_db and choice == "false":
            set_lyric_privacy(privacy_db, False)
        if updates:
            previous = dotenv_values(env_path, encoding="utf-8-sig") if env_path.exists() else {}
            saved = next((v for k, v in reversed(previous.items()) if k.upper() == "QMSS_SAVED_FIELDS"), "")
            fields = set((saved or "").split(",")) | {k.upper() for k in updates}
            known = {f.alias for f in Settings.model_fields.values() if f.alias}
            _write_env_updates(env_path, {**updates, "QMSS_SAVED_FIELDS": ",".join(sorted(known & fields))})
        if privacy_db and choice == "true":
            set_lyric_privacy(privacy_db, True)
        return env_fingerprint(env_path)


def _write_env_updates(env_path: Path, updates: dict[str, str]) -> None:
    clean_updates = {k.upper(): sanitize_env_value(v) for k, v in updates.items()}
    env_path.parent.mkdir(parents=True, exist_ok=True)
    # Use the same dotenv grammar as the reader (quoted names, export, multiline).
    # Replace every spelling of each changed key, leaving unrelated lines intact.
    output: list[str] = []
    if env_path.exists():
        with env_path.open(encoding="utf-8-sig") as source:
            for binding in parse_stream(source):
                if binding.error:
                    raise ValueError("配置文件含无法解析的行，请检查后重试。")
                if binding.key and binding.key.upper() in clean_updates:
                    continue
                output.append(binding.original.string)
    content = "".join(output)
    if content and not content.endswith("\n"):
        content += "\n"
    content += "".join(_format_env_assignment(k, v) + "\n" for k, v in clean_updates.items())
    fd, name = tempfile.mkstemp(dir=env_path.parent, prefix=".env.tmp.")
    tmp_path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            target.write(content)
        effective = {k.lower(): v for k, v in dotenv_values(tmp_path).items()}
        if any(effective.get(k.lower()) != v for k, v in clean_updates.items()):
            raise ValueError("配置回读不一致，未替换原文件。")
        # Validate the candidate with startup precedence before publishing it.
        Settings(_env_file=tmp_path)
        os.replace(tmp_path, env_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def build_settings_view(settings: Settings, *, env_path: Path) -> dict[str, Any]:
    """Build a browser-safe settings snapshot (all secrets strictly masked)."""
    return {
        "include_lyric": settings.include_lyric,
        "ai_provider": settings.ai_provider.value,
        "provider_label": PROVIDER_LABELS.get(settings.ai_provider, settings.ai_provider.value),
        "provider_chip": format_provider_chip_text(settings),
        "gemini_model": settings.gemini_model,
        "gemini_embedding_model": settings.gemini_embedding_model,
        "gemini_thinking_level": (settings.gemini_thinking_level or "LOW").upper(),
        "has_gemini_api_key": bool(settings.gemini_api_key),
        "gemini_api_key_masked": mask_secret(settings.gemini_api_key),
        "google_cloud_project": settings.google_cloud_project or "",
        "google_cloud_location": settings.google_cloud_location,
        "openai_base_url": settings.openai_base_url or "",
        "openai_model": settings.openai_model or "",
        "openai_embedding_model": settings.openai_embedding_model or "",
        "has_openai_api_key": bool(settings.openai_api_key),
        "openai_api_key_masked": mask_secret(settings.openai_api_key),
        "request_delay_min": settings.request_delay_min,
        "request_delay_max": settings.request_delay_max,
        "environment_fields": list(settings._environment_fields),
        "env_path": str(env_path.resolve()),
        "env_exists": env_path.exists(),
        "thinking_levels": list(VALID_THINKING_LEVELS),
    }


def merge_settings_patch(
    current: Settings,
    *,
    include_lyric: bool | None = None,
    ai_provider: AIProviderMode | None = None,
    gemini_api_key: str | None = None,
    clear_gemini_api_key: bool = False,
    gemini_model: str | None = None,
    gemini_embedding_model: str | None = None,
    gemini_thinking_level: str | None = None,
    google_cloud_project: str | None = None,
    google_cloud_location: str | None = None,
    openai_base_url: str | None = None,
    openai_api_key: str | None = None,
    clear_openai_api_key: bool = False,
    openai_model: str | None = None,
    openai_embedding_model: str | None = None,
) -> tuple[Settings, dict[str, str]]:
    """Validate and merge a settings update patch into a new `Settings` + `.env` diff map.

    An empty key is retained only for the same endpoint unless `clear_*_api_key=True`.
    """
    updates_model: dict[str, Any] = {}
    env_updates: dict[str, str] = {}

    if include_lyric is not None:
        updates_model["include_lyric"] = include_lyric
        env_updates["QMSS_INCLUDE_LYRIC"] = str(include_lyric).lower()

    if ai_provider is not None:
        updates_model["ai_provider"] = ai_provider
        env_updates["QMSS_AI_PROVIDER"] = ai_provider.value

    if clear_gemini_api_key:
        updates_model["gemini_api_key"] = None
        env_updates["GEMINI_API_KEY"] = ""
    elif gemini_api_key is not None and gemini_api_key.strip() != "":
        cleaned = sanitize_env_value(gemini_api_key)
        updates_model["gemini_api_key"] = cleaned
        env_updates["GEMINI_API_KEY"] = cleaned

    if gemini_model is not None:
        cleaned = sanitize_env_value(gemini_model)
        if not cleaned:
            raise ValueError("Gemini 模型名称不能为空（推荐 `gemini-4-neon`）。")
        updates_model["gemini_model"] = cleaned
        env_updates["QMSS_GEMINI_MODEL"] = cleaned

    if gemini_embedding_model is not None:
        cleaned = sanitize_env_value(gemini_embedding_model)
        if not cleaned:
            raise ValueError("Gemini 向量模型名称不能为空（推荐 `gemini-embedding-2`）。")
        updates_model["gemini_embedding_model"] = cleaned
        env_updates["QMSS_GEMINI_EMBEDDING_MODEL"] = cleaned

    if gemini_thinking_level is not None:
        level = sanitize_env_value(gemini_thinking_level).upper()
        if level not in VALID_THINKING_LEVELS:
            raise ValueError(
                f"思考深度必须是 {' / '.join(VALID_THINKING_LEVELS)} 之一，收到：{level!r}"
            )
        updates_model["gemini_thinking_level"] = level
        env_updates["QMSS_GEMINI_THINKING_LEVEL"] = level

    if google_cloud_project is not None:
        cleaned = sanitize_env_value(google_cloud_project)
        updates_model["google_cloud_project"] = cleaned or None
        env_updates["GOOGLE_CLOUD_PROJECT"] = cleaned

    if google_cloud_location is not None:
        cleaned = sanitize_env_value(google_cloud_location) or "us-central1"
        updates_model["google_cloud_location"] = cleaned
        env_updates["GOOGLE_CLOUD_LOCATION"] = cleaned

    if openai_base_url is not None:
        cleaned = sanitize_env_value(openai_base_url)
        if cleaned and not (cleaned.startswith("http://") or cleaned.startswith("https://")):
            raise ValueError("OpenAI 兼容接口地址必须以 http:// 或 https:// 开头。")
        updates_model["openai_base_url"] = cleaned or None


    endpoint = endpoint_identity(updates_model.get("openai_base_url", current.openai_base_url))
    new_key = (openai_api_key or "").strip()
    # Leave the entire group untouched on an unrelated save. Never copy a secret
    # from the process environment into the file or rebind a key already on disk.
    if (openai_base_url is not None and endpoint != endpoint_identity(current.openai_base_url)
            or new_key or clear_openai_api_key):
        if new_key and not clear_openai_api_key and not endpoint:
            raise ValueError("保存密钥前请先指定服务地址。")
        key = "" if clear_openai_api_key else sanitize_env_value(new_key)
        updates_model.update(openai_key_endpoint=endpoint, openai_api_key=key or None)
        env_updates.update(
            QMSS_OPENAI_BASE_URL=updates_model.get("openai_base_url", current.openai_base_url) or "",
            QMSS_OPENAI_KEY_ENDPOINT=endpoint,
            QMSS_OPENAI_API_KEY=key,
        )

    if openai_model is not None:
        cleaned = sanitize_env_value(openai_model)
        updates_model["openai_model"] = cleaned or None
        env_updates["QMSS_OPENAI_MODEL"] = cleaned

    if openai_embedding_model is not None:
        cleaned = sanitize_env_value(openai_embedding_model)
        updates_model["openai_embedding_model"] = cleaned or None
        env_updates["QMSS_OPENAI_EMBEDDING_MODEL"] = cleaned

    merged = current.model_copy(update=updates_model)
    return merged, env_updates


def build_connectivity_sample_track() -> SongNativeFeatures:
    """Return the standard sanitized sample track used for 1-song AI connectivity checks."""
    return SongNativeFeatures(
        song_id=97773,
        song_mid="0039MnYb0qxYhV",
        song_type=1,
        title="晴天",
        singers=["周杰伦"],
        album="叶惠美",
        bpm=0,
        genre="Pop",
        language="国语",
        pub_time="2003-07-31",
        official_labels=["华语流行", "校园怀旧"],
    )


async def test_ai_provider_connectivity(
    settings: Settings,
    *,
    override_mode: AIProviderMode | None = None,
) -> dict[str, Any]:
    """Run a 1-song sanitized connectivity probe against the configured (or draft) AI provider."""
    t0 = time.perf_counter()
    provider = create_provider(settings, override_mode=override_mode)
    try:
        sample = build_connectivity_sample_track()
        enriched = await provider.enrich_profiles([sample])
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        prof = enriched[0]
        provider_key = provider.cache_key
    finally:
        await close_provider_quietly(provider)
    return {
        "ok": True,
        "elapsed_ms": elapsed_ms,
        "provider_key": provider_key,
        "sample_title": f"{sample.title} - {'/'.join(sample.singers)}",
        "primary_genre": prof.primary_genre,
        "sub_genre": prof.sub_genre,
        "instrumentation": prof.instrumentation,
        "detected_version": prof.detected_version or "original",
        "energy": prof.energy,
        "valence": prof.valence,
        "tempo_feel": prof.tempo_feel,
        "acousticness": prof.acousticness,
        "vibe_summary": prof.vibe_summary,
        "embedding_dim": len(prof.embedding),
        "embedding_model": prof.embedding_model,
        "message": (
            f"连通性测试通过（{elapsed_ms} ms）！引擎 {provider_key} 已成功解析《{sample.title}》。"
        ),
    }
