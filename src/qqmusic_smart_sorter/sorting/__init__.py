"""Deterministic multi-mode playlist sorting engine."""

from .algorithms import SortResult, evaluate_order_smoothness, sort_playlist
from .similarity import compute_fusion_similarity_matrix, compute_same_singer_matrix

__all__ = [
    "SortResult",
    "compute_fusion_similarity_matrix",
    "compute_same_singer_matrix",
    "evaluate_order_smoothness",
    "sort_playlist",
]
