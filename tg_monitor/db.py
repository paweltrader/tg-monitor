"""SQLite persistence: schema + CRUD shared by the collector (writer) and dashboard (reader)."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id       INTEGER UNIQUE,
    title       TEXT,
    username    TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    added_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id   INTEGER NOT NULL REFERENCES channels(id),
    tg_msg_id    INTEGER NOT NULL,
    sender       TEXT,
    posted_at    TEXT,
    text         TEXT,
    raw_json     TEXT,
    processed_at TEXT NOT NULL,
    UNIQUE(channel_id, tg_msg_id)
);

CREATE TABLE IF NOT EXISTS post_summaries (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id          INTEGER NOT NULL REFERENCES messages(id),
    essence             TEXT,
    significant         INTEGER NOT NULL DEFAULT 0,
    significance_reason TEXT,
    score               REAL,
    tickers             TEXT,            -- JSON array of ticker strings
    sentiment           TEXT,            -- bullish | bearish | neutral | mixed
    model               TEXT,
    prompt_version      TEXT,
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS digests (
    channel_id   INTEGER PRIMARY KEY REFERENCES channels(id),
    summary_text TEXT,
    covers_from  TEXT,
    covers_to    TEXT,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_summaries_created ON post_summaries(created_at);
CREATE INDEX IF NOT EXISTS idx_messages_channel ON messages(channel_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a connection with WAL mode so reader and writer can share the file."""
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after the first release (idempotent)."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(post_summaries)").fetchall()}
    if "tickers" not in cols:
        conn.execute("ALTER TABLE post_summaries ADD COLUMN tickers TEXT")
    if "sentiment" not in cols:
        conn.execute("ALTER TABLE post_summaries ADD COLUMN sentiment TEXT")


# --- channels -------------------------------------------------------------

def upsert_channel(conn, tg_id: int, title: str, username: Optional[str]) -> int:
    """Insert or update a channel; returns its local row id."""
    cur = conn.execute("SELECT id FROM channels WHERE tg_id = ?", (tg_id,))
    row = cur.fetchone()
    if row:
        conn.execute(
            "UPDATE channels SET title = ?, username = ? WHERE id = ?",
            (title, username, row["id"]),
        )
        conn.commit()
        return row["id"]
    cur = conn.execute(
        "INSERT INTO channels (tg_id, title, username, added_at) VALUES (?, ?, ?, ?)",
        (tg_id, title, username, _now()),
    )
    conn.commit()
    return cur.lastrowid


def list_channels(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM channels ORDER BY title").fetchall()


# --- messages -------------------------------------------------------------

def insert_message(
    conn, channel_id: int, tg_msg_id: int, sender: Optional[str],
    posted_at: Optional[str], text: str, raw_json: str,
) -> Optional[int]:
    """Idempotent insert. Returns the new message id, or None if already stored."""
    try:
        cur = conn.execute(
            "INSERT INTO messages (channel_id, tg_msg_id, sender, posted_at, text, raw_json, processed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (channel_id, tg_msg_id, sender, posted_at, text, raw_json, _now()),
        )
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return None  # duplicate (channel_id, tg_msg_id)


# --- summaries ------------------------------------------------------------

def insert_post_summary(
    conn, message_id: int, essence: str, significant: bool,
    significance_reason: str, score: float, model: str, prompt_version: str,
    tickers: Optional[list[str]] = None, sentiment: str = "neutral",
) -> int:
    cur = conn.execute(
        "INSERT INTO post_summaries "
        "(message_id, essence, significant, significance_reason, score, tickers, sentiment, "
        "model, prompt_version, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (message_id, essence, int(significant), significance_reason, score,
         json.dumps(tickers or []), sentiment, model, prompt_version, _now()),
    )
    conn.commit()
    return cur.lastrowid


def recent_summaries(
    conn, limit: int = 200, channel_ids: Optional[list[int]] = None,
    significant_only: bool = False, sentiment: Optional[str] = None,
    ticker: Optional[str] = None, senders: Optional[list[str]] = None,
) -> list[sqlite3.Row]:
    """Newest-first feed joined with message + channel context."""
    sql = [
        "SELECT s.*, m.text AS original_text, m.posted_at, m.channel_id, m.sender,",
        "       c.title AS channel_title, c.username AS channel_username",
        "FROM post_summaries s",
        "JOIN messages m ON m.id = s.message_id",
        "JOIN channels c ON c.id = m.channel_id",
    ]
    where, params = [], []
    if channel_ids:
        where.append(f"m.channel_id IN ({','.join('?' * len(channel_ids))})")
        params.extend(channel_ids)
    if significant_only:
        where.append("s.significant = 1")
    if sentiment:
        where.append("s.sentiment = ?")
        params.append(sentiment)
    if ticker:
        where.append("s.tickers LIKE ?")
        params.append(f'%"{ticker.upper()}"%')
    if senders is not None:
        where.append(_sender_clause(senders, params))
    if where:
        sql.append("WHERE " + " AND ".join(where))
    sql.append("ORDER BY s.id DESC LIMIT ?")
    params.append(limit)
    return conn.execute(" ".join(sql), params).fetchall()


UNKNOWN_SENDER = "(unknown)"


def list_senders(conn, channel_ids: Optional[list[int]] = None) -> list[dict]:
    """Distinct message senders (with post counts) for the channel selection.

    NULL senders (channel broadcasts / anonymous admins) are bucketed as UNKNOWN_SENDER.
    """
    sql = ["SELECT sender, COUNT(*) AS n FROM messages"]
    params: list = []
    if channel_ids:
        sql.append(f"WHERE channel_id IN ({','.join('?' * len(channel_ids))})")
        params.extend(channel_ids)
    sql.append("GROUP BY sender ORDER BY n DESC")
    rows = conn.execute(" ".join(sql), params).fetchall()
    return [{"sender": r["sender"] or UNKNOWN_SENDER, "count": r["n"]} for r in rows]


def _sender_clause(senders: list[str], params: list) -> str:
    """Build a WHERE fragment for a sender selection, handling the UNKNOWN bucket."""
    real = [s for s in senders if s != UNKNOWN_SENDER]
    parts = []
    if real:
        parts.append(f"m.sender IN ({','.join('?' * len(real))})")
        params.extend(real)
    if UNKNOWN_SENDER in senders:
        parts.append("m.sender IS NULL")
    return "(" + " OR ".join(parts) + ")" if parts else "1=0"


def parse_tickers(value: Optional[str]) -> list[str]:
    """Decode a stored tickers JSON column into a list (tolerant of nulls/bad data)."""
    if not value:
        return []
    try:
        data = json.loads(value)
        return [str(t) for t in data] if isinstance(data, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def ticker_stats(
    conn, channel_ids: Optional[list[int]] = None, limit: int = 15,
    since_days: Optional[int] = None,
) -> list[dict]:
    """Most-mentioned tickers with a bullish/bearish/other sentiment breakdown.

    ``since_days`` limits to posts whose channel date (falling back to processed time) is
    within the last N days; None means all time.
    """
    sql = [
        "SELECT s.tickers, s.sentiment FROM post_summaries s",
        "JOIN messages m ON m.id = s.message_id",
    ]
    where, params = [], []
    if channel_ids:
        where.append(f"m.channel_id IN ({','.join('?' * len(channel_ids))})")
        params.extend(channel_ids)
    if since_days:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).isoformat()
        where.append("COALESCE(m.posted_at, s.created_at) >= ?")
        params.append(cutoff)
    if where:
        sql.append("WHERE " + " AND ".join(where))
    rows = conn.execute(" ".join(sql), params).fetchall()

    counts: Counter = Counter()
    sentiments: dict[str, Counter] = {}
    for r in rows:
        sent = (r["sentiment"] or "neutral").lower()
        for t in parse_tickers(r["tickers"]):
            counts[t] += 1
            sentiments.setdefault(t, Counter())[sent] += 1

    out = []
    for ticker, total in counts.most_common(limit):
        sc = sentiments[ticker]
        out.append({
            "ticker": ticker, "count": total,
            "bullish": sc.get("bullish", 0), "bearish": sc.get("bearish", 0),
            "other": sc.get("neutral", 0) + sc.get("mixed", 0),
        })
    return out


# --- digests --------------------------------------------------------------

def get_digest(conn, channel_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM digests WHERE channel_id = ?", (channel_id,)).fetchone()


def upsert_digest(conn, channel_id: int, summary_text: str,
                  covers_from: Optional[str], covers_to: Optional[str]) -> None:
    existing = get_digest(conn, channel_id)
    cf = covers_from or (existing["covers_from"] if existing else _now())
    conn.execute(
        "INSERT INTO digests (channel_id, summary_text, covers_from, covers_to, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(channel_id) DO UPDATE SET "
        "summary_text = excluded.summary_text, covers_to = excluded.covers_to, "
        "updated_at = excluded.updated_at",
        (channel_id, summary_text, cf, covers_to or _now(), _now()),
    )
    conn.commit()


def get_all_digests(conn) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT d.*, c.title AS channel_title, c.username AS channel_username "
        "FROM digests d JOIN channels c ON c.id = d.channel_id "
        "ORDER BY d.updated_at DESC"
    ).fetchall()


# --- settings -------------------------------------------------------------

def get_setting(conn, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
