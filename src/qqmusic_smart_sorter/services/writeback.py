"""One confirmation, one immutable target, at most one cloud reorder."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict, deque
from pathlib import Path

from ..qqmusic.client import PlaylistSafetyError, SafeQQMusicClient, validate_complete
from ..storage import SnapshotManager, SnapshotSongEntry
from ..storage.operations import Journal, Operation
from .models import TrackMeta


def identities(tracks):
    """Number occurrences to keep duplicate indices unambiguous."""
    counts = Counter()
    result = []
    for t in tracks:
        pair = (t.song_id, t.song_type)
        counts[pair] += 1
        result.append([*pair, counts[pair]])
    return result


def prepare(
    journal: Journal, dirid, tid, tracks, order, *, mode, provider, params, before=0.0, after=0.0, snapshot=None
):
    if not tracks or sorted(order) != list(range(len(tracks))):
        raise PlaylistSafetyError("目标曲序不完整。")
    for i, pos in params.get("locked_positions", {}).items():
        if not 0 <= pos < len(order) or order[pos] != int(i):
            raise PlaylistSafetyError("锁位与目标不一致，请重新预览。")
    source = identities(tracks)
    return journal.prepare(
        dirid,
        tid,
        {
            "source": source,
            "target": [source[i] for i in order],
            "order": order,
            "mode": mode,
            "params": params,
            "provider": provider,
            "undo": snapshot,
            "before": before,
            "after": after,
        },
    )


def restore_order(current, snapshot, allow_diff):
    pairs = [(t.song_id, t.song_type) for t in current]
    original = [e.as_pair() for e in snapshot.before_songs]
    buckets = defaultdict(deque)
    for i, pair in enumerate(pairs):
        buckets[pair].append(i)
    survivors = [buckets[p].popleft() for p in original if buckets[p]]
    added = sorted(i for remaining in buckets.values() for i in remaining)
    removed = len(original) - len(survivors)
    note = f"新增 {len(added)} 首、移除 {removed} 首。新增曲目置顶，已删除的歌曲无法找回。"
    if (added or removed) and not allow_diff:
        raise PlaylistSafetyError(note + " 如需继续，请启用允许差异还原。")
    return added + survivors, note


async def read_tracks(client, db, dirid, tid):
    if client is None:  # isolated demo database
        cached = db.load_playlist_tracks_cache(dirid)
        if not cached or cached.tid != tid or cached.declared_total != len(cached.tracks):
            raise PlaylistSafetyError("演示歌单不完整。")
        return [TrackMeta.from_dict(t) for t in cached.tracks]
    detail, songs = await client.get_playlist_all_songs(songlist_id=tid, dirid=dirid)
    validate_complete(detail.total, songs)
    return [TrackMeta.from_song(s) for s in songs]


async def catalog_entry(client, db, dirid, tid):
    if client is None:
        items = db.load_playlist_catalog()
        matches = [(p.tid, p.title, p.songnum, 0) for p in items if p.dirid == dirid]
    else:
        items = await client.list_created_playlists()
        matches = [(p.id, p.title, p.songnum, p.update_time) for p in items if not p.invalid and p.dirid == dirid]
    if len(matches) != 1 or matches[0][0] != tid:
        raise PlaylistSafetyError("云端歌单已删除或身份已变化，请刷新目录。")
    return matches[0]


async def prepare_undo(client, journal, snapshot, allow_diff):
    if snapshot.owner != journal.session[0] or (client is not None and snapshot.version != 2):
        raise PlaylistSafetyError("无法确认快照归属，仅可只读查看。")
    d, tid = snapshot.dirid, snapshot.tid
    await catalog_entry(client, journal.db, d, tid)
    current = await read_tracks(client, journal.db, d, tid)
    order, note = restore_order(current, snapshot, allow_diff)
    key = prepare(
        journal,
        d,
        tid,
        current,
        order,
        mode="undo",
        provider=snapshot.provider_key,
        params={"allow_diff": allow_diff},
        snapshot=snapshot.snapshot_id,
    )
    return {"operation_id": key, "message": note, "titles": [current[i].title for i in order]}


def _pairs(tracks):
    return [(t.song_id, t.song_type) for t in tracks]


def _backup(folder, owner, op, title, live, target):
    def entries(tracks):
        return [
            SnapshotSongEntry(
                song_id=t.song_id, song_type=t.song_type, song_mid=t.song_mid, title=t.title, singers=list(t.singers)
            )
            for t in tracks
        ]

    snap, _ = SnapshotManager(folder).create_snapshot(
        owner=owner,
        dirid=op.dirid,
        tid=op.tid,
        playlist_title=title,
        mode=op.plan["mode"],
        provider_key=op.plan["provider"],
        score_before=op.plan["before"],
        score_after=op.plan["after"],
        before_songs=entries(live),
        after_songs=entries(target),
    )
    return snap.snapshot_id


def _finish(journal, op, title, tracks, stamp, snapshot):
    db = journal.db
    n = len(tracks)
    result = {
        "ok": True,
        "status": "verified" if snapshot else "unchanged",
        "changed": bool(snapshot),
        "snapshot_id": snapshot,
        "verified_count": n,
        "total": n,
        "cloud_update_time": stamp,
        "dirid": op.dirid,
        "message": "已逐首核验，顺序与确认目标一致。" if snapshot else "顺序已一致，无需重复提交。",
    }
    with db.atomic(journal.session):
        db.check_playlist(op.dirid, op.tid)
        rows = [(p.dirid, p.tid, p.title, p.songnum, p.cloud_update_time) for p in db.load_playlist_catalog()]
        item = (op.dirid, op.tid, title, n, stamp)
        if any(p[0] == op.dirid for p in rows):
            rows = [item if p[0] == op.dirid else p for p in rows]
        else:
            rows.append(item)
        db.save_playlist_catalog(rows)
        db.save_playlist_tracks_cache(
            dirid=op.dirid,
            tid=op.tid,
            title=title,
            declared_total=n,
            tracks=[t.to_dict() for t in tracks],
            cloud_update_time=stamp,
        )
        db.save_playlist_state(dirid=op.dirid, tid=op.tid, title=title, song_ids=[t.song_id for t in tracks])
        journal.record(op.key, "done", result)
    return result


async def execute(client, journal: Journal, folder: Path, confirmation: Operation, *, recover=False):
    """Validate inside the lock. A persisted claim can only enter the read-only path."""
    db, session = journal.db, journal.session
    d, tid = confirmation.dirid, confirmation.tid
    if client is not None and (session[0] <= 0 or getattr(client, "account_id", session[0]) != session[0]):
        raise PlaylistSafetyError("请先确认账号归属。")
    with journal.exclusive(d):
        op = journal.get(confirmation.key)
        if (op.dirid, op.tid, op.plan) != (d, tid, confirmation.plan):
            raise PlaylistSafetyError("确认目标已变化，请刷新。")
        if op.status == "done":
            return dict(op.result, replay=True, message="这次确认已处理，未再次提交。"), None
        pending = journal.pending(d)
        if pending and op.key != pending:
            raise PlaylistSafetyError("上次操作待核验，请先查询结果。")
        if recover and not pending:
            raise PlaylistSafetyError("没有需要核验的操作。")
        snapshot = op.snapshot
        local = op.status == "local"
        expected = [tuple(t[:2]) for t in op.plan["target"]]
        try:
            entry = await catalog_entry(client, db, d, tid)
            live = await read_tracks(client, db, d, tid)
            db.check_session(session)
            db.check_playlist(d, tid)
            if not pending:
                changed = _pairs(live) != expected
                if changed and identities(live) != op.plan["source"]:
                    raise PlaylistSafetyError("云端曲目或顺序已变化，请刷新并重新预览。")
                if Counter(_pairs(live)) != Counter(expected) or entry[2] != len(live):
                    raise PlaylistSafetyError("曲目总数或成员不一致，请重新预览。")
                target = [live[i] for i in op.plan["order"]]
                if changed:
                    if _pairs(target) != expected:
                        raise PlaylistSafetyError("目标校验未通过。")
                    snapshot = _backup(folder, session[0], op, entry[1], live, target)
                journal.claim(op.key, snapshot)
                pending = op.key
                if changed and client is not None:

                    def guard():
                        db.check_session(session)
                        db.check_playlist(d, tid)

                    guard()
                    hooks = {"before_send": guard} if isinstance(client, SafeQQMusicClient) else {}
                    accepted = await client.reorder_songs_safe(
                        dirid=d, tid=tid, current_songs=_pairs(live), target_songs=expected, **hooks
                    )
                    if not accepted:
                        raise RuntimeError
                    await asyncio.sleep(1.5)
                    prior = entry
                    entry = await catalog_entry(client, db, d, tid)
                    live = await read_tracks(client, db, d, tid)
                    if prior[3] == entry[3]:
                        entry = (*entry[:3], 0)
                elif changed:
                    live = target

            if _pairs(live) != expected or entry[2] != len(live):
                raise PlaylistSafetyError("回读结果与目标不一致。")
            # Never associate an old detail response with a newer catalog fingerprint.
            try:
                after = await catalog_entry(client, db, d, tid)
                stamp = entry[3] if entry == after and not recover else 0
            except PlaylistSafetyError:
                raise
            except Exception:
                stamp = 0
            local = True
            journal.record(op.key, "local")
            return _finish(journal, op, entry[1], live, stamp, snapshot), live
        except Exception as exc:
            if not pending and journal.pending(d) == op.key:
                pending = op.key
            if not pending:
                if isinstance(exc, PlaylistSafetyError):
                    raise
                raise PlaylistSafetyError("未提交。请检查网络、歌单和快照目录后重试。") from None
            return {
                "ok": False,
                "status": "local" if local else "pending",
                "snapshot_id": snapshot,
                "operation_id": op.key,
                "dirid": d,
                "message": ("云端曾核验一致，本地待恢复。" if local else "结果待核验，已暂停这张歌单的写入。")
                + " 请只读核验，不要重复提交。",
            }, None
