"""Durable confirmations and cross-process exclusion for one local library."""

import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from ..domain import PlaylistSafetyError
from .cache import SongCacheDB

Session = tuple[int, int]


@dataclass(frozen=True)
class Operation:
    key: str
    dirid: int
    tid: int
    status: str
    plan: dict
    snapshot: str | None
    result: dict | None


class Journal:
    def __init__(self, db: SongCacheDB, session: Session):
        self.db = db
        self.session = session
        self.sql = db._conn.execute

    def prepare(self, dirid: int, tid: int, plan: dict) -> str:
        key = uuid4().hex
        with self.db.atomic(self.session):
            self.db.check_playlist(dirid, tid)
            self.sql(
                "DELETE FROM playlist_operations WHERE owner=? AND dirid=? AND tid=? AND status='preview' "
                "AND (json_extract(plan,'$.undo') IS NOT NULL)=?",
                (self.session[0], dirid, tid, plan.get("undo") is not None),
            )
            self.sql(
                "INSERT INTO playlist_operations(operation,owner,generation,dirid,tid,status,plan) "
                "VALUES(?,?,?,?,?,'preview',?)",
                (key, *self.session, dirid, tid, json.dumps(plan)),
            )
        return key

    def invalidate_previews(self, dirid, tid):
        self.sql(
            "DELETE FROM playlist_operations WHERE owner=? AND dirid=? AND tid=? AND status='preview'",
            (self.session[0], dirid, tid),
        )

    def pending(self, dirid: int, tid: int | None = None) -> str | None:
        if tid is None:
            row = self.sql("SELECT tid FROM playlist_catalog WHERE dirid=?", (dirid,)).fetchone()
            if row:
                tid = row[0]
        rows = self.sql(
            "SELECT operation FROM playlist_operations WHERE owner=? AND dirid=? "
            "AND (? IS NULL OR tid=?) AND status IN ('pending','local')",
            (self.session[0], dirid, tid, tid),
        ).fetchall()
        return rows[0][0] if len(rows) == 1 else None

    def get(self, key: str) -> Operation:
        self.db.check_session(self.session)
        row = self.sql(
            "SELECT generation,dirid,tid,status,plan,snapshot,result FROM playlist_operations "
            "WHERE operation=? AND owner=?",
            (key, self.session[0]),
        ).fetchone()
        if not row or (row[3] == "preview" and row[0] != self.session[1]):
            raise PlaylistSafetyError("确认已失效或缺少操作号，请刷新并重新预览。")
        return Operation(
            key, row[1], row[2], row[3], json.loads(row[4]), row[5], json.loads(row[6]) if row[6] else None
        )

    def claim(self, key: str, snapshot: str | None, revision: int | None = None) -> int:
        with self.db.atomic(self.session):
            op = self.get(key)
            self.db.check_playlist(op.dirid, op.tid)
            if revision is not None:
                self.db.check_revision(op.dirid, revision)
                if self.db.tracks_stale(op.dirid):
                    raise PlaylistSafetyError("歌单详情已失效，请先重新加载并预览。")
            if op.status != "preview" or self.pending(op.dirid, op.tid):
                raise PlaylistSafetyError("已有操作待核验，请先检查云端状态。")
            self.sql("UPDATE playlist_operations SET status='pending',snapshot=? WHERE operation=?", (snapshot, key))
            self.db.update_playlist_catalog_entry(dirid=op.dirid, cloud_update_time=0)
            self.sql("UPDATE playlist_tracks_cache SET cloud_update_time=0 WHERE dirid=?", (op.dirid,))

            return self.db.playlist_revision(op.dirid)

    def discard_preview(self, key: str):
        with self.db.atomic():
            self.sql(
                "DELETE FROM playlist_operations WHERE operation=? AND owner=? AND generation=? AND status='preview'",
                (key, *self.session),
            )

    def cancel_unsent(self, key: str):
        # Called only from the pre-send hook. Even a session change cannot
        # turn this specific, provably unsent claim into an uncertain write.
        with self.db.atomic():
            self.sql(
                "DELETE FROM playlist_operations WHERE operation=? AND owner=? AND generation=? AND status='pending'",
                (key, *self.session),
            )

    def record(self, key: str, status: str, result: dict | None = None):
        with self.db.atomic(self.session):
            op = self.get(key)
            if op.status not in ("pending", "local"):
                raise PlaylistSafetyError("操作状态已改变。")
            self.sql(
                "UPDATE playlist_operations SET status=?,result=? WHERE operation=?", (status, json.dumps(result), key)
            )
            if status == "done":
                self.sql(
                    "DELETE FROM playlist_operations WHERE owner=? AND dirid=? AND status='preview'",
                    (self.session[0], op.dirid),
                )

    def dismiss(self, key: str, result: dict):
        """Explicitly acknowledge a verified cloud/local conflict and lift the write pause without retrying."""
        with self.db.atomic(self.session):
            op = self.get(key)
            if op.status not in ("pending", "local"):
                raise PlaylistSafetyError("没有可解除暂停的待核验操作。")
            self.sql(
                "UPDATE playlist_operations SET status='dismissed',result=? WHERE operation=?",
                (json.dumps(result, ensure_ascii=False), key),
            )
            self.sql(
                "DELETE FROM playlist_operations WHERE owner=? AND dirid=? AND status='preview'",
                (self.session[0], op.dirid),
            )
            self.db.update_playlist_catalog_entry(dirid=op.dirid, cloud_update_time=0)
            self.sql("UPDATE playlist_tracks_cache SET cloud_update_time=0 WHERE dirid=?", (op.dirid,))

            self.db.mark_tracks_stale(op.dirid)

    @contextmanager
    def exclusive(self, dirid: int):
        """OS releases the advisory lock on process death. The SQL claim survives."""
        path = self.db.db_path.with_suffix(f".{self.session[0]}.{dirid}.lock")
        with path.open("a+b") as stream:
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise PlaylistSafetyError("歌单正在核验或同步，请稍后查询结果。") from None
            yield
