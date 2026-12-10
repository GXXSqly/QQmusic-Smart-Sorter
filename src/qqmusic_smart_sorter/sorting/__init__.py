"""Deterministic multi-mode playlist sorting engine."""

from .algorithms import (
    LOOP_FRIENDLY_MODES,
    SortResult,
    default_loop_closure_for_mode,
    evaluate_order_smoothness,
    sort_playlist,
)
from .similarity import compute_fusion_similarity_matrix, compute_same_singer_matrix

__all__ = [
    "LOOP_FRIENDLY_MODES",
    "SortResult",
    "compute_fusion_similarity_matrix",
    "compute_same_singer_matrix",
    "default_loop_closure_for_mode",
    "evaluate_order_smoothness",
    "sort_playlist",
]
