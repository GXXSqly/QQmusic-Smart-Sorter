"""Pydantic request schemas for the local Studio FastAPI endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ..config import AIProviderMode, SortMode


class StartQRLoginRequest(BaseModel):
    method: str = Field(default="wx", description="QR login channel: wx | qq | mobile")


class LoadPlaylistRequest(BaseModel):
    engine_version: str | None = None
    catalog_version: str | None = None
    provider: AIProviderMode | None = None
    force_cloud: bool = False
    refresh_native: bool = False
    refresh_ai: bool = False
    include_lyric: bool = True


class SourceRequest(BaseModel):
    source_version: str | None = None
    operation_id: str | None = None


class PreviewSortRequest(SourceRequest):
    mode: SortMode = SortMode.SMOOTH_FLOW
    locked_positions: dict[int, int] = Field(default_factory=dict)
    new_top_count: int = Field(default=0, ge=0)
    incremental_order_source: Literal["current", "history"] = "current"
    shuffle_seed: int | None = None
    loop_closure: bool | None = None


class CompareModesRequest(SourceRequest):
    locked_positions: dict[int, int] = Field(default_factory=dict)
    shuffle_seed: int = 42
    loop_closure: bool | None = None


class ApplySortRequest(BaseModel):
    operation_id: str = ""
    mode: SortMode = SortMode.SMOOTH_FLOW
    ordered_indices: list[int]
    score_before: float = 0.0
    score_after: float = 0.0


class UndoSnapshotRequest(BaseModel):
    operation_id: str = ""
    allow_diff: bool = False


class RecoverRequest(BaseModel):
    preview_id: str = ""
    acknowledge_conflict: bool = False
    operation_id: str = ""
    conflict_token: str = ""


class RefreshVersionsRequest(BaseModel):
    scope: str = "all"
    task_version: str | None = None
    confirm_all: bool = False
    provider: AIProviderMode | None = None


class DiffPatrolRequest(BaseModel):
    active_dirid: int | None = None


class EvaluateCustomOrderRequest(SourceRequest):
    ordered_indices: list[int]
    base_mode: SortMode = SortMode.SMOOTH_FLOW
    locked_positions: dict[int, int] = Field(default_factory=dict)
    loop_closure: bool | None = None
    new_top_count: int = Field(default=0, ge=0)
    incremental_order_source: Literal["current", "history"] = "current"


class SortProofRequest(SourceRequest):
    mode: SortMode = SortMode.SMOOTH_FLOW
    mode_label: str | None = None
    ordered_indices: list[int] | None = None
    is_custom_order: bool = False
    locked_positions: dict[int, int] = Field(default_factory=dict)
    new_top_count: int = Field(default=0, ge=0)
    incremental_order_source: Literal["current", "history"] = "current"
    shuffle_seed: int | None = None
    loop_closure: bool | None = None


class UpdateSettingsRequest(BaseModel):
    include_lyric: bool | None = None
    ai_provider: AIProviderMode | None = None
    gemini_api_key: str | None = None
    clear_gemini_api_key: bool = False
    gemini_model: str | None = None
    gemini_embedding_model: str | None = None
    gemini_thinking_level: str | None = None
    google_cloud_project: str | None = None
    google_cloud_location: str | None = None
    openai_base_url: str | None = None
    openai_api_key: str | None = None
    clear_openai_api_key: bool = False
    openai_model: str | None = None
    openai_embedding_model: str | None = None
    # Version (`config_version` from GET /api/settings) the form was built from; stale saves get 409.
    config_version: str | None = None


class TestAIConnectivityRequest(UpdateSettingsRequest):
    """Optional unsaved draft overrides to probe before saving settings."""


class HeartbeatRequest(BaseModel):
    client_id: str = Field(..., min_length=1, max_length=128)
    wake: bool = False


class ByeRequest(BaseModel):
    client_id: str = Field(..., min_length=1, max_length=128)
