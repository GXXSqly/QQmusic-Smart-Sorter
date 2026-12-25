"""Application configuration loaded from environment variables and local `.env`."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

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
    return f"{url.scheme}://{url.hostname}:{port}{url.path.removesuffix('/')}"


class Settings(BaseSettings):
    """Runtime settings for qqmusic_smart_sorter."""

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

    @model_validator(mode="after")
    def _validate_delay_range(self) -> Settings:
        identity = endpoint_identity(self.openai_base_url)
        if self.openai_key_endpoint is None:
            self.openai_key_endpoint = identity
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
