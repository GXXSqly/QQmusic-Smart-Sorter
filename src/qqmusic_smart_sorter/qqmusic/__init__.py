"""Rate-limited, safety-guarded QQ Music protocol wrapper."""

from .client import (
    FAVORITES_DIRID,
    FAVORITES_READ_ONLY_REASON,
    PHASE0_TEST_PLAYLIST_PREFIX,
    VERSION_LABELS,
    PlaylistSafetyError,
    SafeQQMusicClient,
    SongNativeSignalReport,
    build_qqmusic_song_url,
    clean_official_labels,
    detect_song_version,
    extract_lyric_snippet,
    validate_reorder_permutation,
    validate_test_playlist_deletion,
)

__all__ = [
    "FAVORITES_DIRID",
    "FAVORITES_READ_ONLY_REASON",
    "PHASE0_TEST_PLAYLIST_PREFIX",
    "VERSION_LABELS",
    "PlaylistSafetyError",
    "SafeQQMusicClient",
    "SongNativeSignalReport",
    "build_qqmusic_song_url",
    "clean_official_labels",
    "detect_song_version",
    "extract_lyric_snippet",
    "validate_reorder_permutation",
    "validate_test_playlist_deletion",
]
