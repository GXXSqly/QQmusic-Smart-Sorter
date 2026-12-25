"""Pure domain rules and safety exceptions shared across sorting, storage, services, and clients.

This module intentionally has ZERO dependencies on external SDKs (`qqmusic_api`),
HTTP/network clients, SQLite, or FastAPI so lower layers (`sorting/`, `storage/`)
can depend on it without creating upward or sideways coupling to `qqmusic/client.py`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

FAVORITES_DIRID = 201

_LABEL_NOISE_PATTERNS = (
    re.compile(r"^\d+$"),
    re.compile(r"人在听"),
    re.compile(r"的人听完"),
    re.compile(r"万?收藏"),
    re.compile(r"万?评论"),
    re.compile(r"(传唱TOP|本周热播|历史上榜|白金单曲|黄金单曲|No\.\d+|私藏$)"),
    re.compile(
        r"(第[一二三四五六七八九十百\d]+届|年度|金曲奖|音乐风云榜|公告牌|MTV|HITO|劲爆|十大|最受欢迎|巅峰榜|由你榜|年榜|榜单|热歌榜|流行指数)"
    ),
)

VERSION_LABELS: dict[str, str] = {
    "original": "原唱",
    "live_original": "原唱 Live",
    "live_cover": "翻唱 Live",
    "live_collab": "原唱合唱 Live",
    "live": "Live 现场",
    "cover": "翻唱",
    "remix": "Remix 混音",
    "acoustic": "不插电/改编",
    "instrumental": "伴奏/纯音",
}

_LIVE_RE = re.compile(
    r"(\blive\b|现场|演唱会|巡演|音乐会|音乐节|舞台版|第\s*\d+\s*期|天赐的声音|我是歌手|声生不息|我们的歌|蒙面唱将|梦想的声音|中国好声音)",
    re.IGNORECASE,
)
_SOLO_CONCERT_RE = re.compile(r"(演唱会|巡回演唱会|巡演|音乐会|Live\s*CD)", re.IGNORECASE)
_VARIETY_SHOW_RE = re.compile(
    r"(第\s*\d+\s*期|天赐的声音|我是歌手|声生不息|我们的歌|蒙面唱将|梦想的声音|中国好声音|披荆斩棘|乘风破浪)",
    re.IGNORECASE,
)
_REMIX_RE = re.compile(
    r"(\bremix(?:es)?\b|\bdj\b|dj版|电音版|mashup|club\s*mix)",
    re.IGNORECASE,
)
_INSTRUMENTAL_RE = re.compile(
    r"(伴奏|\binstrumental\b|off\s*vocal|卡拉ok|纯音乐版)",
    re.IGNORECASE,
)
_ACOUSTIC_RE = re.compile(
    r"(\bacoustic\b|不插电|unplugged|钢琴版|吉他版|弦乐版|清唱版)",
    re.IGNORECASE,
)
_COVER_RE = re.compile(r"(\bcover\b|翻唱|翻自|原唱\s*[:：]|致敬版)", re.IGNORECASE)
_ORIGINAL_ARTIST_RE = re.compile(r"原唱\s*[:：]\s*([^)）\]]+)")

_LRC_TIME_RE = re.compile(r"\[[^\]]*\]")
_LRC_CREDIT_RE = re.compile(
    r"^(作?词|作?曲|编曲|制作人|混音|母带|录音|吉他|贝斯|鼓|弦乐|和声|演唱|歌手|发行|出品|监制|OP|SP|Lyricist|Composer|Arranger|Producer)\s*[:：]",
    re.IGNORECASE,
)


class PlaylistSafetyError(ValueError):
    """Raised whenever a write operation violates playlist integrity or safety guardrails."""


def detect_song_version(
    title: str,
    *,
    subtitle: str = "",
    album: str = "",
    singers: Sequence[str] = (),
    is_original: int | None = None,
    ai_detected_version: str = "",
) -> tuple[str, str]:
    """Identify fine-grained song version: original, live_original, live_cover, live_collab, etc.

    Combines explicit metadata markers with AI music world knowledge (`ai_detected_version`).
    Note: `remix`, `acoustic`, and `instrumental` are matched strictly against `title` + `subtitle`
    so Track #1 (original) inside a single EP like `"TiK-Tok - Remixes"` is NOT misclassified.
    """
    _ = is_original  # Unreliable on QQ Music (frequently 0 on canonical studio originals)

    if ai_detected_version in VERSION_LABELS:
        return (ai_detected_version, VERSION_LABELS[ai_detected_version])

    track_text = " ".join(part for part in (title, subtitle) if part)
    full_text = " ".join(part for part in (title, subtitle, album) if part)

    if _INSTRUMENTAL_RE.search(track_text):
        return ("instrumental", VERSION_LABELS["instrumental"])
    if _REMIX_RE.search(track_text):
        return ("remix", VERSION_LABELS["remix"])

    is_live = bool(_LIVE_RE.search(full_text))
    is_cover_marked = bool(_COVER_RE.search(full_text))

    if is_live:
        if is_cover_marked:
            orig_match = _ORIGINAL_ARTIST_RE.search(full_text)
            if orig_match and singers:
                orig_name = orig_match.group(1).strip().lower()
                if (
                    any(orig_name in s.lower() or s.lower() in orig_name for s in singers)
                    and len(singers) > 1
                ):
                    return ("live_collab", VERSION_LABELS["live_collab"])
            return ("live_cover", VERSION_LABELS["live_cover"])
        if _SOLO_CONCERT_RE.search(full_text) and not _VARIETY_SHOW_RE.search(full_text):
            return ("live_original", VERSION_LABELS["live_original"])
        if _VARIETY_SHOW_RE.search(full_text):
            return ("live", VERSION_LABELS["live"])
        return ("live_original", VERSION_LABELS["live_original"])

    if _ACOUSTIC_RE.search(track_text):
        return ("acoustic", VERSION_LABELS["acoustic"])
    if is_cover_marked:
        return ("cover", VERSION_LABELS["cover"])
    return ("original", VERSION_LABELS["original"])


def clean_official_labels(raw_labels: Sequence[str]) -> list[str]:
    """Filter out listener-count badges, numeric IDs, and award spam from `song.get_labels`."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in raw_labels:
        text = raw.strip()
        if not text or len(text) > 16:
            continue
        if any(pat.search(text) for pat in _LABEL_NOISE_PATTERNS):
            continue
        key = text.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(text)
    return cleaned


def extract_lyric_snippet(
    raw_lrc: str,
    *,
    max_lines: int = 5,
    max_chars: int = 140,
) -> str:
    """Extract a few meaningful lyrical lines while stripping timestamps and credits."""
    if not raw_lrc:
        return ""
    lines: list[str] = []
    total_len = 0
    for raw_line in raw_lrc.splitlines():
        line = _LRC_TIME_RE.sub("", raw_line).strip()
        if not line or len(line) < 2:
            continue
        if _LRC_CREDIT_RE.match(line):
            continue
        if "纯音乐" in line and "欣赏" in line:
            return "纯音乐（无人声歌词）"
        if " - " in line and len(lines) == 0 and len(line) < 40:
            # Usually the opening "Title - Singer" header line
            continue
        lines.append(line)
        total_len += len(line)
        if len(lines) >= max_lines or total_len >= max_chars:
            break
    snippet = " / ".join(lines)
    return snippet[:max_chars]
