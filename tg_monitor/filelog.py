"""Plain-file logging alongside the SQLite DB.

- Every summarized post is appended to ``logs/posts.jsonl`` (one JSON object per line) and to
  a human-readable daily file ``logs/posts-YYYY-MM-DD.md``.
- Each channel's current rolling digest is written to ``logs/digests/<channel>.md`` (overwritten
  on every update, so the file always holds the latest digest).

These files are append/overwrite only and never read back by the app — they exist as a durable,
greppable record you can keep outside the database.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .config import LOGS_DIR

POSTS_JSONL = LOGS_DIR / "posts.jsonl"
DIGESTS_DIR = LOGS_DIR / "digests"


def _ensure_dirs() -> None:
    LOGS_DIR.mkdir(exist_ok=True)
    DIGESTS_DIR.mkdir(exist_ok=True)


def _safe_name(name: str) -> str:
    """Filesystem-safe slug for a channel title."""
    slug = re.sub(r"[^\w\-]+", "_", (name or "channel").strip()).strip("_")
    return slug[:60] or "channel"


def append_post(
    *, channel: str, posted_at: str | None, essence: str, tickers: Iterable[str],
    sentiment: str, significant: bool, reason: str, original_text: str,
) -> None:
    """Append one post to the JSONL log and the daily Markdown log."""
    _ensure_dirs()
    now = datetime.now(timezone.utc)
    tickers = list(tickers or [])

    record = {
        "logged_at": now.isoformat(),
        "channel": channel,
        "posted_at": posted_at,
        "tickers": tickers,
        "sentiment": sentiment,
        "significant": significant,
        "essence": essence,
        "reason": reason,
        "original_text": original_text,
    }
    with POSTS_JSONL.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    daily = LOGS_DIR / f"posts-{now.strftime('%Y-%m-%d')}.md"
    flag = " 🔥" if significant else ""
    tick = f" [{', '.join(tickers)}]" if tickers else ""
    when = (posted_at or now.isoformat()).replace("T", " ")[:16]
    line = f"- **{when}** · {channel} · _{sentiment}_{tick}{flag}: {essence}\n"
    with daily.open("a", encoding="utf-8") as fh:
        fh.write(line)


def write_digest(channel: str, digest_text: str) -> Path:
    """Overwrite the channel's digest Markdown file with the latest digest."""
    _ensure_dirs()
    path = DIGESTS_DIR / f"{_safe_name(channel)}.md"
    updated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    content = f"# Digest — {channel}\n\n_Updated: {updated}_\n\n{digest_text or '(empty)'}\n"
    path.write_text(content, encoding="utf-8")
    return path
