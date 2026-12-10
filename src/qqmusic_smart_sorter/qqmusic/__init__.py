"""Rate-limited, safety-guarded QQ Music protocol wrapper."""

from .client import (
    FAVORITES_DIRID,
    PHASE0_TEST_PLAYLIST_PREFIX,
    VERSION_LABELS,
    PlaylistSafetyError,
    SafeQQMusicClient,
    SongNativeSignalReport,
    clean_official_labels,
    detect_song_version,
    extract_lyric_snippet,
    validate_reorder_permutation,
    validate_test_playlist_deletion,
)

__all__ = [
    "FAVORITES_DIRID",
    "PHASE0_TEST_PLAYLIST_PREFIX",
    "VERSION_LABELS",
    "PlaylistSafetyError",
    "SafeQQMusicClient",
    "SongNativeSignalReport",
    "clean_official_labels",
    "detect_song_version",
    "extract_lyric_snippet",
    "validate_reorder_permutation",
    "validate_test_playlist_deletion",
]
