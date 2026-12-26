"""One confirmation, one immutable target, at most one cloud reorder."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import Counter, defaultdict, deque
from pathlib import Path

from ..domain import PlaylistSafetyError
from ..qqmusic.client import SafeQQMusicClient, validate_complete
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


def restore_order_details(current, snapshot, allow_diff):
    pairs = [(t.song_id, t.song_type) for t in current]
    original = [e.as_pair() for e in snapshot.before_songs]
    buckets = defaultdict(deque)
    for i, pair in enumerate(pairs):
        buckets[pair].append(i)
    survivors: list[int] = []
    removed_entries = []
    for entry, pair in zip(snapshot.before_songs, original, strict=True):
        if buckets[pair]:
            survivors.append(buckets[pair].popleft())
        else:
            removed_entries.append(entry)
    added = sorted(i for remaining in buckets.values() for i in remaining)
    removed = len(removed_entries)
    order = added + survivors
    moved_count = sum(1 for new_pos, orig_idx in enumerate(order) if new_pos != orig_idx)
    warning = "已删除的歌曲无法找回，仅可恢复仍在歌单中的曲目顺序。"
    note = f"新增 {len(added)} 首、移除 {removed} 首、位置变动 {moved_count} 首。新增曲目置顶，{warning}"
    if (added or removed) and not allow_diff:
        raise PlaylistSafetyError(note + " 如需继续，请启用允许差异还原。")
    return {
        "order": order,
        "note": note,
        "warning": warning,
        "added_count": len(added),
        "removed_count": removed,
        "moved_count": moved_count,
        "added_tracks": [
            {
                "song_id": current[i].song_id,
                "song_type": current[i].song_type,
                "title": current[i].title,
                "singers": list(current[i].singers),
            }
            for i in added
        ],
        "removed_tracks": [
            {
                "song_id": e.song_id,
                "song_type": e.song_type,
                "title": e.title,
                "singers": list(e.singers),
            }
            for e in removed_entries
        ],
    }


def restore_order(current, snapshot, allow_diff):
    details = restore_order_details(current, snapshot, allow_diff)
    return details["order"], details["note"]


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
    db = journal.db
    revision = db.playlist_revision(d)
    entry = await catalog_entry(client, journal.db, d, tid)
    current = await read_tracks(client, journal.db, d, tid)
    details = restore_order_details(current, snapshot, allow_diff)
    with db.atomic(journal.session):
        db.check_playlist(d, tid)
        db.check_revision(d, revision)
        if db.tracks_stale(d) and entry[2] == len(current):
            # A new undo preview has just re-read the full detail.
            db.save_playlist_tracks_cache(dirid=d, tid=tid, title=entry[1], declared_total=len(current),
                                          tracks=[t.to_dict() for t in current], cloud_update_time=0)
    order = details["order"]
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
    return {
        "operation_id": key,
        "playlist_title": entry[1] or snapshot.playlist_title,
        "total": len(current),
        "message": details["note"],
        "warning": details["warning"],
        "added_count": details["added_count"],
        "removed_count": details["removed_count"],
        "moved_count": details["moved_count"],
        "added_tracks": details["added_tracks"],
        "removed_tracks": details["removed_tracks"],
        "titles": [current[i].title for i in order],
    }


def _pairs(tracks):
    return [(t.song_id, t.song_type) for t in tracks]


CONFLICT_TOKEN_TTL_SECONDS = 600


def _conflict_digest(issued: int, account: int, dirid: int, key: str, live, kind: str) -> str:
    payload = json.dumps([issued, account, dirid, key, kind, identities(live)], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def issue_conflict_token(account: int, dirid: int, key: str, live, kind: str, *, now: float | None = None) -> str:
    """Short-lived token binding a dismissal to exactly the cloud order the user was shown."""
    issued = int(now if now is not None else time.time())
    return f"{issued}.{_conflict_digest(issued, account, dirid, key, live, kind)}"


def conflict_token_matches(
    token: str, account: int, dirid: int, key: str, live, kind: str, *, now: float | None = None
) -> bool:
    try:
        issued_text, digest = str(token or "").split(".", 1)
        issued = int(issued_text)
    except ValueError:
        return False
    current = now if now is not None else time.time()
    if not 0 <= current - issued <= CONFLICT_TOKEN_TTL_SECONDS:
        return False
    return digest == _conflict_digest(issued, account, dirid, key, live, kind)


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


def _finish(journal, op, title, tracks, stamp, snapshot, revision, *, demo):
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
        if db.playlist_revision(op.dirid) != revision:
            # A newer observation won the race. Record the receipt only.
            db.mark_tracks_stale(op.dirid)
            result.update(details_stale=True, cloud_update_time=0,
                          message="曾核验目标一致，随后歌单信息又有变化，请重新加载。")
            journal.record(op.key, "done", result)
            return result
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
        db.save_playlist_state(
            dirid=op.dirid,
            tid=op.tid,
            title=title,
            song_ids=[t.song_id for t in tracks],
            song_pairs=[(t.song_id, t.song_type) for t in tracks],
        )
        result["details_stale"] = not demo and not stamp
        if result["details_stale"]:
            db.mark_tracks_stale(op.dirid)
            result["message"] += "目录时间不可靠，下次加载将重新读取云端。"
        journal.record(op.key, "done", result)
    return result


def _summarize_cloud_diff(live: list[TrackMeta], expected: list[tuple[int, int]], source: list[list[int]] | None):
    live_pairs = _pairs(live)
    live_counts = Counter(live_pairs)
    expected_counts = Counter(expected)
    added_counts = live_counts - expected_counts
    removed_counts = expected_counts - live_counts
    added_count = sum(added_counts.values())
    removed_count = sum(removed_counts.values())
    same_multiset = live_counts == expected_counts
    moved_positions = (
        sum(1 for a, b in zip(live_pairs, expected, strict=True) if a != b)
        if same_multiset
        else 0
    )
    matches_source = bool(source is not None and identities(live) == source)
    return {
        "live_count": len(live),
        "expected_count": len(expected),
        "same_multiset": same_multiset,
        "added_count": added_count,
        "removed_count": removed_count,
        "moved_positions": moved_positions,
        "matches_source": matches_source,
        "live_titles_preview": [t.title for t in live[:6]],
        "changed_positions": [
            {
                "position": i + 1,
                "title": live[i].title if i < len(live) else None,
                "previous": live[i - 1].title if 0 < i <= len(live) else None,
                "next": live[i + 1].title if i + 1 < len(live) else None,
            }
            for i in range(max(len(live), len(expected)))
            if i >= len(live) or i >= len(expected) or live_pairs[i] != expected[i]
        ],
    }


async def execute(
    client,
    journal: Journal,
    folder: Path,
    confirmation: Operation,
    *,
    recover: bool = False,
    acknowledge_conflict: bool = False,
    conflict_token: str = "",
):
    """Validate inside the lock. A persisted claim can only enter the read-only path.

    Dismissing a pause requires `conflict_token` issued by an earlier read-only check for
    the very same cloud order; if the cloud changed since, the pause stays and the new
    difference (with a fresh token) is returned instead.
    """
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
        pending = journal.pending(d, tid)
        if pending and op.key != pending:
            raise PlaylistSafetyError("上次操作待核验，请先查询结果。")
        if recover and not pending:
            raise PlaylistSafetyError("没有需要核验的操作。")
        snapshot = op.snapshot
        local = op.status == "local"
        expected = [tuple(t[:2]) for t in op.plan["target"]]
        revision = db.playlist_revision(d)
        cloud_read_failed = False
        sent = False
        try:
            try:
                entry = await catalog_entry(client, db, d, tid)
                live = await read_tracks(client, db, d, tid)
            except Exception:
                if pending:
                    cloud_read_failed = True
                raise
            db.check_session(session)
            db.check_playlist(d, tid)
            if not pending:
                changed = _pairs(live) != expected
                drift = changed and identities(live) != op.plan["source"]
                inconsistent = Counter(_pairs(live)) != Counter(expected) or entry[2] != len(live)
                if drift or inconsistent:
                    with db.atomic(session):
                        db.check_playlist(d, tid)
                        db.check_revision(d, revision)
                        db.mark_tracks_stale(d)
                        journal.invalidate_previews(d, tid)
                if drift:
                    raise PlaylistSafetyError("云端曲目或顺序已变化，请刷新并重新预览。")
                if inconsistent:
                    raise PlaylistSafetyError("曲目总数或成员不一致，请重新预览。")
                target = [live[i] for i in op.plan["order"]]
                if changed:
                    if _pairs(target) != expected:
                        raise PlaylistSafetyError("目标校验未通过。")
                    snapshot = _backup(folder, session[0], op, entry[1], live, target)
                try:
                    revision = journal.claim(op.key, snapshot, revision)
                except PlaylistSafetyError:
                    journal.discard_preview(op.key)
                    raise
                pending = op.key
                if changed and client is not None:

                    def guard():
                        nonlocal sent, pending
                        try:
                            with db.atomic(session):
                                db.check_playlist(d, tid)
                                db.check_revision(d, revision)
                                if db.tracks_stale(d):
                                    raise PlaylistSafetyError("歌单已变化，请重新加载并预览。")
                        except PlaylistSafetyError:
                            journal.cancel_unsent(op.key)
                            pending = None
                            raise
                        sent = True

                    hooks = {}
                    if isinstance(client, SafeQQMusicClient):
                        hooks["before_send"] = guard
                    else:
                        guard()
                    accepted = await client.reorder_songs_safe(
                        dirid=d, tid=tid, current_songs=_pairs(live), target_songs=expected, **hooks
                    )
                    if not accepted:
                        raise RuntimeError
                    await asyncio.sleep(1.5)
                    prior = entry
                    try:
                        entry = await catalog_entry(client, db, d, tid)
                        live = await read_tracks(client, db, d, tid)
                    except Exception:
                        cloud_read_failed = True
                        raise
                    if prior[3] == entry[3]:
                        entry = (*entry[:3], 0)
                elif changed:
                    live = target

            if entry[2] != len(live):
                cloud_read_failed = True
                raise PlaylistSafetyError("云端目录曲目数与详情不一致。")
            if _pairs(live) != expected:
                cloud_diff = _summarize_cloud_diff(live, expected, op.plan.get("source"))
                cloud_diff["playlist_title"] = entry[1]
                if local:
                    conflict_kind = "cloud_drifted_after_verify"
                    msg = (
                        f"云端曾核验与目标一致，但之后已在外部再次变动"
                        f"（当前 {cloud_diff['live_count']} 首，较确认目标新增 {cloud_diff['added_count']} 首、"
                        f"移除 {cloud_diff['removed_count']} 首），本地尚未覆盖。"
                        "请查看差异后决定是否解除暂停并重新加载。"
                    )
                elif cloud_diff["matches_source"]:
                    conflict_kind = "still_source"
                    msg = (
                        "只读核验结果：云端仍是操作前的原始顺序（发送前中断或云端未生效），绝未自动重试。"
                        "确认后可解除暂停并重新预览。"
                    )
                else:
                    conflict_kind = "third_order"
                    snap_hint = f"（已保留原快照 {snapshot}，解除暂停后可预览还原）" if snapshot else ""
                    msg = (
                        f"只读核验结果：云端处于既非原顺序也非确认目标的第三种顺序"
                        f"（当前 {cloud_diff['live_count']} 首，较目标新增 {cloud_diff['added_count']} 首、"
                        f"移除 {cloud_diff['removed_count']} 首），绝未自动重试。{snap_hint}"
                    )
                if recover and acknowledge_conflict:
                    if not conflict_token_matches(conflict_token, session[0], d, op.key, live, conflict_kind):
                        return {
                            "ok": False,
                            "status": "local" if local else "pending",
                            "conflict_kind": conflict_kind,
                            "cloud_diff": cloud_diff,
                            "can_dismiss": True,
                            "conflict_token": issue_conflict_token(session[0], d, op.key, live, conflict_kind),
                            "conflict_changed": True,
                            "snapshot_id": snapshot,
                            "operation_id": op.key,
                            "dirid": d,
                            "message": (
                                "云端顺序与你刚才查看的不同（或确认已超时），暂停保持不变。"
                                "请查看下面的最新差异后再决定是否解除。 " + msg
                            ),
                        }, None
                    dismissed = {
                        "ok": True,
                        "dismissed": True,
                        "status": "dismissed",
                        "conflict_kind": conflict_kind,
                        "cloud_diff": cloud_diff,
                        "snapshot_id": snapshot,
                        "operation_id": op.key,
                        "dirid": d,
                        "message": "已按你的确认解除暂停（未自动重试云端写入），请重新加载歌单查看最新云端顺序。",
                    }
                    journal.dismiss(op.key, dismissed)
                    return dismissed, None
                return {
                    "ok": False,
                    "status": "local" if local else "pending",
                    "conflict_kind": conflict_kind,
                    "cloud_diff": cloud_diff,
                    "can_dismiss": True,
                    "conflict_token": issue_conflict_token(session[0], d, op.key, live, conflict_kind),
                    "snapshot_id": snapshot,
                    "operation_id": op.key,
                    "dirid": d,
                    "message": msg,
                }, None
            # Never associate an old detail response with a newer catalog fingerprint.
            try:
                after = await catalog_entry(client, db, d, tid)
                stamp = entry[3] if entry == after and not recover else 0
            except PlaylistSafetyError:
                raise
            except Exception:
                stamp = 0
            journal.record(op.key, "local")
            local = True
            result = _finish(journal, op, entry[1], live, stamp, snapshot, revision, demo=client is None)
            return result, live
        except Exception as exc:
            if not pending and journal.pending(d, tid) == op.key:
                pending = op.key
            if not pending:
                if isinstance(exc, PlaylistSafetyError):
                    raise
                raise PlaylistSafetyError("未提交。请检查网络、歌单和快照目录后重试。") from None
            if cloud_read_failed and sent:
                conflict_kind = "readback_failed"
                msg = (
                    "调整请求已发出，但回读云端未能得到完整结果，云端可能已经改变。"
                    "结果待核验，已暂停这张歌单的写入；请稍后只读核验，不要重复提交。"
                )
            elif cloud_read_failed:
                conflict_kind = "network_error"
                msg = (
                    "只读核验失败（无法读取完整云端歌单）。本次核验没有重发任何写入，"
                    "暂停保持不变，请检查网络后再次核验。"
                )
            elif local:
                conflict_kind = "local_persist_failed"
                msg = "云端已核验一致，但本地保存失败，仍待恢复。请再次只读核验以补齐本地记录，不要重复提交。"
            else:
                conflict_kind = "pending_unknown"
                msg = "结果待核验，已暂停这张歌单的写入。请只读核验，不要重复提交。"
            return {
                "ok": False,
                "status": "local" if local else "pending",
                "conflict_kind": conflict_kind,
                "can_dismiss": False,
                "snapshot_id": snapshot,
                "operation_id": op.key,
                "dirid": d,
                "message": msg,
            }, None
