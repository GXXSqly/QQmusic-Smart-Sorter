"""Shared domain services unifying CLI (`workflow.py`) and Web Studio (`web/`)."""

from .health import analyze_playlist_health
from .models import (
    FULL_COMPARE_MODES,
    MODE_LABELS,
    ApplySortOutcome,
    DiffPatrolResult,
    LoadedPlaylistContext,
    PlaylistDiffItem,
    TrackMeta,
    UndoSnapshotOutcome,
    VersionBackfillOutcome,
    compute_baseline_diff,
    get_or_compute_sort,
    select_playlist,
)
from .playlist_service import (
    apply_playlist_order_safe,
    compute_undo_restore_pairs,
    enrich_playlist_tracks,
    latch_cloud_update_time,
    patrol_playlists_diff,
    refresh_missing_version_profiles,
    undo_snapshot_safe,
)
from .qr_session import QRLoginSession, WebQRAuthManager

__all__ = [
    "ApplySortOutcome",
    "DiffPatrolResult",
    "FULL_COMPARE_MODES",
    "LoadedPlaylistContext",
    "MODE_LABELS",
    "PlaylistDiffItem",
    "QRLoginSession",
    "TrackMeta",
    "UndoSnapshotOutcome",
    "VersionBackfillOutcome",
    "WebQRAuthManager",
    "analyze_playlist_health",
    "apply_playlist_order_safe",
    "compute_baseline_diff",
    "compute_undo_restore_pairs",
    "enrich_playlist_tracks",
    "get_or_compute_sort",
    "latch_cloud_update_time",
    "patrol_playlists_diff",
    "refresh_missing_version_profiles",
    "select_playlist",
    "undo_snapshot_safe",
]
