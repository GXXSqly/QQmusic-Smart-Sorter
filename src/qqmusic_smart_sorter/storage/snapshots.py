"""Automatic JSON playlist snapshots for 1-click safe rollback (`qmss undo`)."""

from __future__ import annotations

import os
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, Field


class SnapshotSongEntry(BaseModel):
    """Minimal song identity & display info stored inside a playlist snapshot."""

    song_id: int
    song_type: int
    song_mid: str = ""
    title: str = ""
    singers: list[str] = Field(default_factory=list)

    def as_pair(self) -> tuple[int, int]:
        return (self.song_id, self.song_type)


class PlaylistSnapshot(BaseModel):
    """Point-in-time backup of a playlist order captured before any write-back."""

    snapshot_id: str
    version: int = 1
    owner: int | None = None
    declared_total: int | None = None
    dirid: int
    tid: int
    playlist_title: str
    mode: str
    provider_key: str = ""
    created_at: str
    score_before: float = 0.0
    score_after: float = 0.0
    before_songs: list[SnapshotSongEntry]
    after_songs: list[SnapshotSongEntry] = Field(default_factory=list)


class SnapshotManager:
    """Manages local JSON playlist order snapshots inside `snapshots/`."""

    def __init__(self, snapshot_dir: Path) -> None:
        self.damaged_count = 0
        self.snapshot_dir = snapshot_dir
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)

    def _path_for(self, snapshot_id: str) -> Path:
        safe_id = Path(snapshot_id).name
        if safe_id.endswith(".json"):
            safe_id = safe_id[:-5]
        return self.snapshot_dir / f"{safe_id}.json"

    def create_snapshot(
        self,
        *,
        dirid: int,
        tid: int,
        playlist_title: str,
        mode: str,
        provider_key: str,
        owner: int | None = None,
        before_songs: Sequence[SnapshotSongEntry],
        after_songs: Sequence[SnapshotSongEntry] = (),
        score_before: float = 0.0,
        score_after: float = 0.0,
    ) -> tuple[PlaylistSnapshot, Path]:
        now = datetime.now()
        stamp = now.strftime("%Y%m%d-%H%M%S")
        snapshot_id = f"{dirid}_{stamp}_{mode}_{uuid4().hex}"
        path = self._path_for(snapshot_id)
        snapshot = PlaylistSnapshot(
            version=2,
            owner=owner,
            declared_total=len(before_songs),
            snapshot_id=snapshot_id,
            dirid=dirid,
            tid=tid,
            playlist_title=playlist_title,
            mode=mode,
            provider_key=provider_key,
            created_at=now.isoformat(timespec="seconds"),
            score_before=round(score_before, 4),
            score_after=round(score_after, 4),
            before_songs=list(before_songs),
            after_songs=list(after_songs),
        )
        tmp = path.with_suffix(".tmp")
        try:
            with tmp.open("x", encoding="utf-8") as stream:
                stream.write(snapshot.model_dump_json(indent=2))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
            if self.load_snapshot(snapshot_id) != snapshot:
                raise ValueError("快照写入校验失败。")
        finally:
            tmp.unlink(missing_ok=True)
        return snapshot, path

    def load_snapshot(self, snapshot_id: str) -> PlaylistSnapshot:
        path = self._path_for(snapshot_id)
        if not path.exists():
            raise FileNotFoundError("快照不存在。")
        try:
            snap = PlaylistSnapshot.model_validate_json(path.read_text(encoding="utf-8"))
            if snap.snapshot_id != path.stem or snap.version not in (1, 2):
                raise ValueError
            if snap.version == 2 and (
                not snap.before_songs or len(snap.before_songs) != snap.declared_total
                or sorted(t.as_pair() for t in snap.before_songs) != sorted(t.as_pair() for t in snap.after_songs)
            ):
                raise ValueError
            return snap
        except ValueError:
            raise ValueError("快照损坏或版本不兼容，无法还原。") from None

    def list_snapshots(
        self,
        *,
        dirid: int | None = None,
        limit: int = 20,
        owner: int | None = None,
        include_unowned: bool = False,
    ) -> list[PlaylistSnapshot]:
        paths = sorted(
            self.snapshot_dir.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        results: list[PlaylistSnapshot] = []
        for path in paths:
            try:
                snap = self.load_snapshot(path.stem)
                if owner is not None:
                    if snap.owner is None:
                        if not include_unowned:
                            continue
                    elif snap.owner != owner:
                        continue
            except (ValueError, OSError):
                self.damaged_count += 1
                continue
            if dirid is not None and snap.dirid != dirid:
                continue
            results.append(snap)
            if len(results) >= limit:
                break
        return results

    def get_latest_snapshot(self, dirid: int) -> PlaylistSnapshot | None:
        snaps = self.list_snapshots(dirid=dirid, limit=1)
        return snaps[0] if snaps else None
