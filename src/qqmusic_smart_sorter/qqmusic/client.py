"""Rate-limited, safety-guarded wrapper around `qqmusic-api-python`."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from qqmusic_api import (
    Client,
    Credential,
    CredentialExpiredError,
    CredentialInvalidError,
    CredentialRefreshError,
    HTTPError,
    LoginAuthExpiredError,
    NetworkError,
    RatelimitedError,
    TimeoutNetworkError,
)
from qqmusic_api.models.base import Song
from qqmusic_api.models.search import SongSearch
from qqmusic_api.models.songlist import CreateDeleteSonglistResp, GetSonglistDetailResponse
from qqmusic_api.models.user import UserPlaylistSummary
from qqmusic_api.modules.search import SearchType

from ..domain import (
    FAVORITES_DIRID as FAVORITES_DIRID,
)
from ..domain import (
    VERSION_LABELS as VERSION_LABELS,
)
from ..domain import (
    PlaylistSafetyError as PlaylistSafetyError,
)
from ..domain import (
    clean_official_labels as clean_official_labels,
)
from ..domain import (
    detect_song_version as detect_song_version,
)
from ..domain import (
    extract_lyric_snippet as extract_lyric_snippet,
)
from ..providers.base import SongNativeFeatures
from ..providers.send_policy import OutboundCancelled, lyrics_allowed_now

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

_AUTH_FATAL_ERRORS = (
    CredentialExpiredError,
    CredentialInvalidError,
    LoginAuthExpiredError,
)
_TRANSIENT_FETCH_ERRORS = (
    NetworkError,
    TimeoutNetworkError,
    HTTPError,
    RatelimitedError,
    TimeoutError,
    ConnectionError,
    OSError,
)

PHASE0_TEST_PLAYLIST_PREFIX = "[QMSS-Phase0-Test]"


@dataclass(frozen=True)
class SongNativeSignalReport:
    """Result of probing QQ Music's free native metadata signals for one track."""

    song_id: int
    song_mid: str
    song_type: int
    title: str
    singers: list[str]
    album: str
    bpm_from_track: int = 0
    genres: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    pub_times: list[str] = field(default_factory=list)
    official_labels: list[str] = field(default_factory=list)
    similar_songs_count: int = 0
    similar_song_samples: list[str] = field(default_factory=list)
    similar_tags: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def validate_complete(total: int, songs: Sequence[Song]) -> None:
    if total != len(songs) or any(s.id <= 0 or s.type is None for s in songs):
        raise PlaylistSafetyError("歌单总数或曲目标识校验失败，请重新加载完整歌单。")


def validate_reorder_permutation(
    current_songs: Sequence[tuple[int, int]],
    target_songs: Sequence[tuple[int, int]],
) -> None:
    """Strictly verify `target_songs` is an exact permutation of `current_songs`.

    `SeqSonglist` requires submitting EVERY song in the playlist; omitting songs scrambles
    unsubmitted tracks, and submitting unknown songs triggers error code 80095.
    """
    if not current_songs:
        raise PlaylistSafetyError("Refusing to reorder an empty playlist.")

    if len(target_songs) != len(current_songs):
        raise PlaylistSafetyError(
            f"Track count mismatch before reorder: current={len(current_songs)}, "
            f"target={len(target_songs)}. Aborting to prevent scrambling."
        )

    if Counter(target_songs) != Counter(current_songs):
        missing = Counter(current_songs) - Counter(target_songs)
        extra = Counter(target_songs) - Counter(current_songs)
        raise PlaylistSafetyError(
            f"Track identity set mismatch before reorder! missing={dict(missing)}, extra={dict(extra)}."
        )


def validate_test_playlist_deletion(
    dirid: int,
    playlist_name: str,
    *,
    required_prefix: str = PHASE0_TEST_PLAYLIST_PREFIX,
) -> None:
    """Ensure automated cleanup can NEVER delete a user's real playlist or '我喜欢'."""
    if dirid <= 0:
        raise PlaylistSafetyError(f"Invalid dirid={dirid}; refusing to delete.")
    if dirid == FAVORITES_DIRID:
        raise PlaylistSafetyError("Refusing to delete '我喜欢' (dirid=201).")
    if not required_prefix or not playlist_name.startswith(required_prefix):
        raise PlaylistSafetyError(
            f"Playlist name '{playlist_name}' does not start with required test prefix "
            f"'{required_prefix}'. Refusing to delete."
        )


class SafeQQMusicClient:
    """Single-threaded, rate-limited QQ Music API wrapper with strict write guardrails."""

    def __init__(
        self,
        credential: Credential,
        *,
        delay_min: float = 0.35,
        delay_max: float = 0.80,
        device_path: str | None = None,
    ) -> None:
        self._credential = credential
        self._delay_min = max(0.0, delay_min)
        self._delay_max = max(self._delay_min, delay_max)
        self._device_path = device_path
        self._client: Client | None = None
        self._last_request_at: float = 0.0

    async def open(self) -> SafeQQMusicClient:
        if self._client is None:
            self._client = Client(
                credential=self._credential,
                device_path=self._device_path,
                max_concurrency=1,
            )
            await self._client.__aenter__()
        return self

    async def close(self) -> None:
        if self._client is not None:
            client = self._client
            self._client = None
            await client.__aexit__(None, None, None)

    async def __aenter__(self) -> SafeQQMusicClient:
        return await self.open()

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._client is not None:
            client = self._client
            self._client = None
            await client.__aexit__(exc_type, exc_val, exc_tb)

    @property
    def raw(self) -> Client:
        if self._client is None:
            raise RuntimeError("SafeQQMusicClient must be used inside `async with` or after `open()`.")
        return self._client

    async def check_expired(self) -> bool:
        """Check credential expiry on the active connection without creating a second Client."""
        return bool(await self.raw.login.check_expired(self._credential))

    async def refresh_credential(self) -> Credential | None:
        """Attempt to refresh an expired credential on the active connection."""
        try:
            refreshed = await self.raw.login.refresh_credential(self._credential)
        except CredentialRefreshError:
            return None
        return refreshed if refreshed.is_valid() else None

    async def _polite_pause(self) -> None:
        if self._last_request_at > 0.0 and self._delay_max > 0.0:
            target_gap = random.uniform(self._delay_min, self._delay_max)
            remaining = target_gap - (time.monotonic() - self._last_request_at)
            if remaining > 0.0:
                await asyncio.sleep(remaining)
        self._last_request_at = time.monotonic()

    async def list_created_playlists(self) -> list[UserPlaylistSummary]:
        """Read-only: list playlists created by the logged-in user."""
        await self._polite_pause()
        resp = await self.raw.user.get_created_songlist(self._credential.musicid)
        return list(resp.playlists)

    async def search_songs(self, keyword: str, *, num: int = 5) -> list[SongSearch]:
        """Search public catalog songs by keyword."""
        await self._polite_pause()
        resp = await self.raw.search.search_by_type(
            keyword=keyword,
            search_type=SearchType.SONG,
            num=num,
            page=1,
        )
        return list(resp.song or [])

    async def create_playlist(self, dirname: str) -> CreateDeleteSonglistResp:
        """Create a new playlist under the logged-in account."""
        await self._polite_pause()
        resp = await self.raw.songlist.create(dirname)
        if resp.retCode != 0 or resp.dirid <= 0:
            raise RuntimeError(
                f"Failed to create playlist '{dirname}': retCode={resp.retCode}, "
                f"dirid={resp.dirid}, tid={resp.id}"
            )
        return resp

    async def add_songs(
        self,
        dirid: int,
        song_info: Sequence[tuple[int, int]],
        *,
        tid: int = 0,
    ) -> bool:
        """Add songs `(song_id, song_type)` to a playlist."""
        await self._polite_pause()
        return await self.raw.songlist.add_songs(
            dirid=dirid,
            song_info=list(song_info),
            tid=tid,
        )

    async def get_playlist_all_songs(
        self,
        songlist_id: int,
        *,
        dirid: int = 0,
        page_size: int = 50,
    ) -> tuple[GetSonglistDetailResponse, list[Song]]:
        """Fetch every page of a playlist with polite pauses and verify total track count."""
        page = 1
        all_songs: list[Song] = []
        first_resp: GetSonglistDetailResponse | None = None

        while True:
            await self._polite_pause()
            if dirid == FAVORITES_DIRID and songlist_id == 0 and self._credential.encrypt_uin:
                resp = await self.raw.user.get_fav_song(
                    self._credential.encrypt_uin,
                    page=page,
                    num=page_size,
                )
            else:
                resp = await self.raw.songlist.get_detail(
                    songlist_id=songlist_id,
                    dirid=dirid,
                    num=page_size,
                    page=page,
                )
            if first_resp is None:
                first_resp = resp
            if resp.total != first_resp.total:
                raise PlaylistSafetyError("分页期间歌单总数变化，请刷新。")
            all_songs.extend(resp.songs)

            if not resp.hasmore or len(resp.songs) == 0 or len(all_songs) >= resp.total:
                break
            page += 1

        assert first_resp is not None
        validate_complete(first_resp.total, all_songs)
        return first_resp, all_songs

    @property
    def account_id(self) -> int:
        return self._credential.musicid

    async def reorder_songs_safe(
        self,
        *,
        dirid: int,
        tid: int,
        current_songs: Sequence[tuple[int, int]],
        target_songs: Sequence[tuple[int, int]],
        before_send: Callable[[], None] | None = None,
    ) -> bool:
        """Safely invoke `SeqSonglist` after verifying exact multiset equality."""
        validate_reorder_permutation(current_songs, target_songs)
        await self._polite_pause()
        if before_send is not None:
            before_send()
        return await self.raw.songlist.reorder_songs(
            dirid=dirid,
            song_info=list(target_songs),
            tid=tid,
        )

    async def delete_test_playlist_guarded(
        self,
        *,
        dirid: int,
        playlist_name: str,
        required_prefix: str = PHASE0_TEST_PLAYLIST_PREFIX,
    ) -> CreateDeleteSonglistResp:
        """Delete ONLY a verified temporary test playlist created by this tool."""
        validate_test_playlist_deletion(
            dirid=dirid,
            playlist_name=playlist_name,
            required_prefix=required_prefix,
        )
        await self._polite_pause()
        return await self.raw.songlist.delete(dirid=dirid)

    async def _call_native_endpoint(
        self,
        op_name: str,
        song_id: int,
        call: Callable[[], Awaitable[_T]],
        *,
        max_retries: int = 1,
        retry_delay: float = 1.0,
    ) -> tuple[_T | None, str | None, bool]:
        """Call one native metadata endpoint, re-raising auth failures and classifying transient errors.

        Returns `(result_or_none, error_message_or_none, is_transient_error)`.
        """
        attempts = max(0, int(max_retries))
        for attempt in range(attempts + 1):
            try:
                await self._polite_pause()
                if op_name == "get_lyric" and not lyrics_allowed_now():
                    return None, None, False
                return (await call(), None, False)
            except OutboundCancelled:
                raise
            except _AUTH_FATAL_ERRORS:
                raise
            except _TRANSIENT_FETCH_ERRORS as exc:
                if attempt < attempts:
                    wait = retry_delay * (2.0 if isinstance(exc, RatelimitedError) else 1.0)
                    logger.warning(
                        "Native endpoint %s failed for song_id=%s (%s: %s); retrying in %.1fs",
                        op_name,
                        song_id,
                        type(exc).__name__,
                        "transient",
                        wait,
                    )
                    if wait > 0.0:
                        await asyncio.sleep(wait)
                    continue
                err = f"{op_name}: {type(exc).__name__}"
                logger.warning("Native endpoint %s transient failure for song_id=%s: %s", op_name, song_id, err)
                return (None, err, True)
            except Exception as exc:
                err = f"{op_name}: {type(exc).__name__}"
                logger.warning("Native endpoint %s failed for song_id=%s: %s", op_name, song_id, err)
                return (None, err, False)
        return (None, f"{op_name}: exhausted retries", True)

    async def fetch_song_native_features(
        self,
        song: Song,
        *,
        include_related_playlists: bool = True,
        include_lyric: bool = True,
        max_retries: int = 1,
        retry_delay: float = 1.0,
    ) -> SongNativeFeatures:
        """Fetch sanitized native signals for one track (cached globally in SQLite by caller).

        Distinguishes official empty metadata from transient/core API failures: when core
        endpoints (`get_detail`/`get_similar_song`) or transient network/rate-limit errors fail,
        the returned `SongNativeFeatures` is flagged with `fetch_degraded=True` so callers avoid
        permanently poisoning `songs_native`.
        """
        singers = [s.name for s in song.singer if s.name]
        genre = ""
        language = ""
        pub_time = song.time_public or ""
        raw_labels: list[str] = []
        similar_song_ids: list[int] = []
        related_titles: list[str] = []
        lyric_snippet = ""
        errors: list[str] = []
        transient_failure = False
        core_failure = False

        # 1) Detail: genre, language, pub_time (core metadata)
        detail, err, is_transient = await self._call_native_endpoint(
            "get_detail",
            song.id,
            lambda: self.raw.song.get_detail(song.id),
            max_retries=max_retries,
            retry_delay=retry_delay,
        )
        if detail is not None:
            genres = [item.value for item in detail.genre if item.value]
            languages = [item.value for item in detail.lan if item.value]
            pub_times = [item.value for item in detail.pub_time if item.value]
            if genres:
                genre = "/".join(genres[:2])
            if languages:
                language = "/".join(languages[:2])
            if pub_times:
                pub_time = pub_times[0]
        elif err is not None:
            errors.append(err)
            core_failure = True
            transient_failure = transient_failure or is_transient

        # 2) Labels (cleaned of listener counts & awards noise)
        labels_resp, err, is_transient = await self._call_native_endpoint(
            "get_labels",
            song.id,
            lambda: self.raw.song.get_labels(song.id),
            max_retries=max_retries,
            retry_delay=retry_delay,
        )
        if labels_resp is not None:
            raw_labels.extend(lbl.tag_txt for lbl in labels_resp.labels if lbl.tag_txt)
        elif err is not None:
            errors.append(err)
            transient_failure = transient_failure or is_transient

        # 3) Similar song graph + attached tags (core official similarity graph)
        sim_resp, err, is_transient = await self._call_native_endpoint(
            "get_similar_song",
            song.id,
            lambda: self.raw.song.get_similar_song(song.id),
            max_retries=max_retries,
            retry_delay=retry_delay,
        )
        if sim_resp is not None:
            seen_ids: set[int] = set()
            for group in sim_resp.song:
                for sim_track in group.song:
                    if sim_track.id > 0 and sim_track.id not in seen_ids:
                        seen_ids.add(sim_track.id)
                        similar_song_ids.append(sim_track.id)
            for tag_item in sim_resp.tag:
                if isinstance(tag_item, dict):
                    txt = (
                        tag_item.get("tagName")
                        or tag_item.get("tagTxt")
                        or tag_item.get("name")
                        or ""
                    )
                    if txt:
                        raw_labels.append(str(txt))
        elif err is not None:
            errors.append(err)
            core_failure = True
            transient_failure = transient_failure or is_transient

        # 4) Related public playlists (strong mood/scene co-occurrence clues)
        if include_related_playlists:
            rel_resp, err, is_transient = await self._call_native_endpoint(
                "get_related_songlist",
                song.id,
                lambda: self.raw.song.get_related_songlist(song.id),
                max_retries=max_retries,
                retry_delay=retry_delay,
            )
            if rel_resp is not None:
                for pl in rel_resp.songlist[:5]:
                    if pl.title:
                        related_titles.append(pl.title.strip())
            elif err is not None:
                errors.append(err)
                transient_failure = transient_failure or is_transient

        # 5) Short lyric snippet (mood/theme context for AI; non-transient API "no lyric" is benign)
        #    The privacy gate is re-checked right before this request (may raise OutboundCancelled).
        if include_lyric and song.mid and lyrics_allowed_now():
            lrc_resp, err, is_transient = await self._call_native_endpoint(
                "get_lyric",
                song.id,
                lambda: self.raw.lyric.get_lyric(song.mid, song_type=song.type),
                max_retries=max_retries,
                retry_delay=retry_delay,
            )
            if lrc_resp is not None:
                lyric_snippet = extract_lyric_snippet(lrc_resp.lyric)
            elif err is not None:
                errors.append(err)
                transient_failure = transient_failure or is_transient

        fetch_degraded = transient_failure or core_failure or (len(errors) >= 2)
        if fetch_degraded:
            logger.warning(
                "Song %s (%s) native feature fetch degraded (%d errors); will NOT be cached permanently.",
                song.id,
                song.name,
                len(errors),
            )

        album_name = song.album.name if song.album else ""
        subtitle = song.subtitle or ""
        version_code, _ = detect_song_version(
            song.name,
            subtitle=subtitle,
            album=album_name,
            singers=singers,
            is_original=song.ov,
        )

        return SongNativeFeatures(
            song_id=song.id,
            song_mid=song.mid,
            song_type=song.type,
            title=song.name,
            subtitle=subtitle,
            singers=singers,
            album=album_name,
            cover_url=song.cover_url(150),
            is_original=song.ov,
            version_type=version_code,
            bpm=song.bpm or 0,
            interval_sec=song.interval or 0,
            genre=genre,
            language=language,
            pub_time=pub_time,
            official_labels=clean_official_labels(raw_labels),
            similar_song_ids=similar_song_ids,
            related_playlist_titles=related_titles,
            lyric_snippet=lyric_snippet,
            fetch_degraded=fetch_degraded,
            fetch_errors=errors,
        )

    async def probe_song_native_signals(self, song: Song) -> SongNativeSignalReport:
        """Probe QQ Music's native detail (genre/lan/pub_time), labels, and similar songs."""
        singers = [s.name for s in song.singer if s.name]
        genres: list[str] = []
        languages: list[str] = []
        pub_times: list[str] = []
        official_labels: list[str] = []
        similar_samples: list[str] = []
        similar_tags: list[str] = []
        similar_count = 0
        errors: list[str] = []

        # 1) song.get_detail (Web endpoint: genre, language, pub_time)
        try:
            await self._polite_pause()
            detail = await self.raw.song.get_detail(song.id)
            genres = [item.value for item in detail.genre if item.value]
            languages = [item.value for item in detail.lan if item.value]
            pub_times = [item.value for item in detail.pub_time if item.value]
        except Exception as exc:
            errors.append(f"get_detail: {type(exc).__name__}")

        # 2) song.get_labels (Official style/mood tags)
        try:
            await self._polite_pause()
            labels_resp = await self.raw.song.get_labels(song.id)
            official_labels = [lbl.tag_txt for lbl in labels_resp.labels if lbl.tag_txt]
        except Exception as exc:
            errors.append(f"get_labels: {type(exc).__name__}")

        # 3) song.get_similar_song (Official similar-song graph)
        try:
            await self._polite_pause()
            sim_resp = await self.raw.song.get_similar_song(song.id)
            seen_ids: set[int] = set()
            for group in sim_resp.song:
                for sim_track in group.song:
                    if sim_track.id not in seen_ids:
                        seen_ids.add(sim_track.id)
                        if len(similar_samples) < 3:
                            sim_singer = sim_track.singer[0].name if sim_track.singer else ""
                            similar_samples.append(
                                f"{sim_track.name} - {sim_singer}" if sim_singer else sim_track.name
                            )
            similar_count = len(seen_ids)
            for tag_item in sim_resp.tag:
                if isinstance(tag_item, dict):
                    txt = (
                        tag_item.get("tagName")
                        or tag_item.get("tagTxt")
                        or tag_item.get("name")
                        or ""
                    )
                    if txt:
                        similar_tags.append(str(txt))
        except Exception as exc:
            errors.append(f"get_similar_song: {type(exc).__name__}")

        return SongNativeSignalReport(
            song_id=song.id,
            song_mid=song.mid,
            song_type=song.type,
            title=song.name,
            singers=singers,
            album=song.album.name if song.album else "",
            bpm_from_track=song.bpm,
            genres=genres,
            languages=languages,
            pub_times=pub_times,
            official_labels=official_labels,
            similar_songs_count=similar_count,
            similar_song_samples=similar_samples,
            similar_tags=similar_tags,
            errors=errors,
        )
