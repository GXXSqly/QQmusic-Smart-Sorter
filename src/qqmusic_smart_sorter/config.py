"""Application configuration loaded from environment variables and local `.env`."""

from __future__ import annotations

import hashlib
from contextvars import ContextVar
from enum import StrEnum
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import Field, PrivateAttr, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from .runtime_paths import default_data_dir, default_snapshot_dir, get_env_file_path


class AIProviderMode(StrEnum):
    """Supported feature-extraction backends."""

    GEMINI_AI_STUDIO = "gemini_ai_studio"
    GEMINI_VERTEX = "gemini_vertex"
    OPENAI_COMPATIBLE = "openai_compatible"
    NATIVE_ONLY = "native_only"


class SortMode(StrEnum):
    """Supported listening-style playlist sorting modes."""

    SMOOTH_FLOW = "smooth_flow"
    STYLE_BLOCKS = "style_blocks"
    MOOD_ARC = "mood_arc"
    ACTIVE_TO_CALM = "active_to_calm"
    CALM_TO_ACTIVE = "calm_to_active"
    SMART_SHUFFLE = "smart_shuffle"
    INCREMENTAL_INSERT = "incremental_insert"


def endpoint_identity(value: str | None) -> str:
    """Keep the service path case-sensitive. Never accept embedded credentials."""
    if not value:
        return ""
    if any(c.isspace() or ord(c) < 32 or c in "\\?#$" for c in value):
        raise ValueError("接口地址包含不支持的字符。")
    url = urlsplit(value)
    if url.scheme not in ("https", "http") or not url.hostname or url.username is not None:
        raise ValueError("请填写不含账号、密钥和参数的 HTTP(S) 地址。")
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
    return f"{url.scheme}://{host}:{port}{url.path.removesuffix('/')}"


_KEY_ALIAS = "QMSS_OPENAI_API_KEY"
_BIND_ALIAS = "QMSS_OPENAI_KEY_ENDPOINT"


class _BoundKeySource(PydanticBaseSettingsSource):
    """Merge sources by priority, but read the OpenAI key and its binding as one unit.

    The key and the endpoint it is bound to always come from the same source, so an old
    key left in the process environment can never be paired with a newer endpoint written
    to `.env`. A key without an explicit binding (`QMSS_OPENAI_KEY_ENDPOINT`) is never
    auto-bound to whatever address happens to be configured: it is dropped and the user
    must bind it again (save it in the settings page, or write the binding by hand).
    """

    def __init__(self, settings_cls, sources) -> None:
        super().__init__(settings_cls)
        self._sources = tuple(sources)

    def get_field_value(self, field, field_name):  # pragma: no cover - unused by __call__
        return None, field_name, False

    def __call__(self) -> dict:
        layers = [dict(source()) for source in self._sources]  # highest priority first
        # Explicit UI choices survive restart, even when the parent process
        # still exports an older value. Never import the process key to disk.
        for alias in saved_fields():
            layers[1].pop(alias, None)
        # A caller constructing a pair in one call supplies a new binding. Persistent
        # sources, including process environment variables, require the explicit marker.
        init = layers[0]
        if init.get(_KEY_ALIAS) and init.get("QMSS_OPENAI_BASE_URL"):
            init.setdefault(_BIND_ALIAS, init["QMSS_OPENAI_BASE_URL"])
        merged: dict = {}
        for layer in reversed(layers):
            merged.update(layer)
        merged.pop(_KEY_ALIAS, None)
        merged.pop(_BIND_ALIAS, None)
        # An explicit binding outranks an unbound key from a higher-priority layer.
        owner = next((x for x in layers if _BIND_ALIAS in x), None) or next(
            (x for x in layers if _KEY_ALIAS in x), None
        )
        if owner is None:
            return merged
        key = owner.get(_KEY_ALIAS) or None
        try:
            bound = endpoint_identity(owner.get(_BIND_ALIAS) or "")
        except ValueError:
            bound = ""
        if not bound:
            key = None
        merged[_KEY_ALIAS] = key
        merged[_BIND_ALIAS] = bound
        return merged


def env_fingerprint(env_path: Path) -> str:
    """Version of the `.env` file as read right now (content hash; `missing` if absent)."""
    try:
        return hashlib.sha256(env_path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return "missing"


_dotenv_snapshot: ContextVar[dict | None] = ContextVar("qmss_dotenv_snapshot", default=None)


def saved_fields() -> set[str]:
    raw = (_dotenv_snapshot.get() or {}).get("qmss_saved_fields") or ""
    return set(raw.split(","))


class Settings(BaseSettings):
    """Runtime settings for qqmusic_smart_sorter."""

    _environment_fields: tuple[str, ...] = PrivateAttr(default=())
    _env_snapshot: tuple[Path, str] | None = PrivateAttr(default=None)

    def __init__(self, **values):
        path = values.get("_env_file", ".env")
        if isinstance(path, (str, Path)):
            path = Path(path).resolve()
            # One read supplies both the settings and their version, even if
            # another process atomically replaces the file during validation.
            try:
                raw = path.read_bytes()
                version = hashlib.sha256(raw).hexdigest()
            except FileNotFoundError:
                raw, version = b"", "missing"
            parsed = dotenv_values(stream=StringIO(raw.decode("utf-8-sig")))
            token = _dotenv_snapshot.set({k.lower(): v for k, v in parsed.items()})
            try:
                values["_env_file"] = None
                super().__init__(**values)
                import os
                env_names = {key.upper() for key in os.environ}
                self._environment_fields = tuple(sorted(
                    f.alias for f in type(self).model_fields.values()
                    if f.alias and f.alias in env_names and f.alias not in saved_fields()
                    and f.alias not in values
                ))
            finally:
                _dotenv_snapshot.reset(token)
            self._env_snapshot = (path, version)
        else:
            super().__init__(**values)

    def config_current(self) -> bool:
        return self._env_snapshot is None or env_fingerprint(self._env_snapshot[0]) == self._env_snapshot[1]

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore", hide_input_in_errors=True,
    )

    # AI provider selection (BYOK)
    ai_provider: AIProviderMode = Field(
        default=AIProviderMode.GEMINI_AI_STUDIO,
        alias="QMSS_AI_PROVIDER",
    )

    # Google GenAI (AI Studio default + Vertex AI optional)
    gemini_api_key: str | None = Field(default=None, alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-4-neon", alias="QMSS_GEMINI_MODEL")
    gemini_embedding_model: str = Field(
        default="gemini-embedding-2",
        alias="QMSS_GEMINI_EMBEDDING_MODEL",
    )
    gemini_thinking_level: str = Field(default="LOW", alias="QMSS_GEMINI_THINKING_LEVEL")
    google_cloud_project: str | None = Field(default=None, alias="GOOGLE_CLOUD_PROJECT")
    google_cloud_location: str = Field(default="us-central1", alias="GOOGLE_CLOUD_LOCATION")

    # OpenAI-compatible endpoint (DeepSeek / OpenAI / Qwen / Ollama / local Strata)
    include_lyric: bool = Field(default=True, alias="QMSS_INCLUDE_LYRIC")
    openai_key_endpoint: str | None = Field(default=None, alias="QMSS_OPENAI_KEY_ENDPOINT")
    openai_base_url: str | None = Field(default=None, alias="QMSS_OPENAI_BASE_URL")
    openai_api_key: str | None = Field(default=None, alias="QMSS_OPENAI_API_KEY")
    openai_model: str | None = Field(default=None, alias="QMSS_OPENAI_MODEL")
    openai_embedding_model: str | None = Field(
        default=None,
        alias="QMSS_OPENAI_EMBEDDING_MODEL",
    )

    # QQ Music polite rate limiting (seconds between requests)
    request_delay_min: float = Field(default=0.35, ge=0.0, alias="QMSS_REQUEST_DELAY_MIN")
    request_delay_max: float = Field(default=0.80, ge=0.0, alias="QMSS_REQUEST_DELAY_MAX")

    # Local storage paths (gitignored; frozen-bundle aware)
    data_dir: Path = Field(default_factory=default_data_dir, alias="QMSS_DATA_DIR")
    snapshot_dir: Path = Field(default_factory=default_snapshot_dir, alias="QMSS_SNAPSHOT_DIR")

    # Keyring service identifiers
    keyring_service_name: str = "qqmusic-smart-sorter"
    keyring_account_name: str = "default-credential"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        snapshot = _dotenv_snapshot.get()
        if snapshot is not None:
            dotenv_settings.env_vars = snapshot
        return (
            _BoundKeySource(
                settings_cls, (init_settings, env_settings, dotenv_settings, file_secret_settings)
            ),
        )

    @model_validator(mode="after")
    def _validate_delay_range(self) -> Settings:
        self.gemini_api_key = self.gemini_api_key or None
        identity = endpoint_identity(self.openai_base_url)
        if self.openai_key_endpoint is None:
            # Only reachable when no source supplied a key; never claims a key for an endpoint.
            self.openai_key_endpoint = "" if self.openai_api_key else identity
        if not identity or self.openai_key_endpoint != identity:
            self.openai_api_key = None
        if self.request_delay_max < self.request_delay_min:
            self.request_delay_max = self.request_delay_min
        return self

    def ensure_local_dirs(self) -> None:
        """Create local cache and snapshot directories if they do not exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)

    @property
    def device_cache_path(self) -> str:
        """Absolute path for persisting QQ Music QIMEI & AndroidSession across runs."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return str((self.data_dir / "qqmusic_device.json").resolve())


def get_settings() -> Settings:
    """Load and return current settings (honoring frozen runtime `.env` path)."""
    return Settings(_env_file=get_env_file_path())
