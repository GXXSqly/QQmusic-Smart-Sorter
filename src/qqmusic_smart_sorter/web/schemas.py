"""Pydantic request schemas for the local Studio FastAPI endpoints."""

from __future__ import annotations

from pydantic import BaseModel, Field

from ..config import AIProviderMode, SortMode


class StartQRLoginRequest(BaseModel):
    method: str = Field(default="wx", description="QR login channel: wx | qq | mobile")


class LoadPlaylistRequest(BaseModel):
    provider: AIProviderMode | None = None
    force_cloud: bool = False
    refresh_native: bool = False
    refresh_ai: bool = False
    include_lyric: bool = True


class PreviewSortRequest(BaseModel):
    mode: SortMode = SortMode.SMOOTH_FLOW
    locked_positions: dict[int, int] = Field(default_factory=dict)
    new_top_count: int = Field(default=0, ge=0)
    shuffle_seed: int | None = None


class CompareModesRequest(BaseModel):
    locked_positions: dict[int, int] = Field(default_factory=dict)
    shuffle_seed: int = 42


class ApplySortRequest(BaseModel):
    mode: SortMode = SortMode.SMOOTH_FLOW
    ordered_indices: list[int]
    score_before: float = 0.0
    score_after: float = 0.0


class UndoSnapshotRequest(BaseModel):
    allow_diff: bool = False


class RefreshVersionsRequest(BaseModel):
    provider: AIProviderMode | None = None


class DiffPatrolRequest(BaseModel):
    active_dirid: int | None = None


class EvaluateCustomOrderRequest(BaseModel):
    ordered_indices: list[int]
    base_mode: SortMode = SortMode.SMOOTH_FLOW
    locked_positions: dict[int, int] = Field(default_factory=dict)
