"""DB round-trip: channel -> message -> summary -> digest readback."""

from datetime import datetime, timedelta, timezone

from tg_monitor import db


def _conn(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    db.init_db(conn)
    return conn


def test_message_summary_digest_round_trip(tmp_path):
    conn = _conn(tmp_path)

    ch_id = db.upsert_channel(conn, tg_id=999, title="Test Channel", username="testch")
    assert ch_id > 0

    msg_id = db.insert_message(
        conn, ch_id, tg_msg_id=1, sender="alice",
        posted_at="2026-06-24T10:00:00", text="Big news today", raw_json="{}",
    )
    assert msg_id is not None

    # Idempotent: same (channel, tg_msg_id) returns None the second time.
    assert db.insert_message(conn, ch_id, 1, "alice", None, "dup", "{}") is None

    db.insert_post_summary(
        conn, msg_id, essence="Big news", significant=True,
        significance_reason="urgent", score=0.9, model="deepseek-chat", prompt_version="abc123",
        tickers=["AAPL", "NVDA"], sentiment="bullish",
    )

    rows = db.recent_summaries(conn)
    assert len(rows) == 1
    assert rows[0]["essence"] == "Big news"
    assert rows[0]["significant"] == 1
    assert rows[0]["channel_title"] == "Test Channel"
    assert rows[0]["original_text"] == "Big news today"
    assert db.parse_tickers(rows[0]["tickers"]) == ["AAPL", "NVDA"]
    assert rows[0]["sentiment"] == "bullish"

    # Filters.
    assert len(db.recent_summaries(conn, significant_only=True)) == 1
    assert len(db.recent_summaries(conn, sentiment="bullish")) == 1
    assert len(db.recent_summaries(conn, sentiment="bearish")) == 0
    assert len(db.recent_summaries(conn, ticker="AAPL")) == 1
    assert len(db.recent_summaries(conn, ticker="TSLA")) == 0

    # Ticker aggregation.
    stats = db.ticker_stats(conn)
    by_ticker = {s["ticker"]: s for s in stats}
    assert by_ticker["AAPL"]["count"] == 1
    assert by_ticker["AAPL"]["bullish"] == 1

    db.upsert_digest(conn, ch_id, "Channel summary v1", covers_from=None, covers_to=None)
    db.upsert_digest(conn, ch_id, "Channel summary v2", covers_from=None, covers_to=None)
    digest = db.get_digest(conn, ch_id)
    assert digest["summary_text"] == "Channel summary v2"  # upsert overwrote


def test_ticker_stats_since_days(tmp_path):
    conn = _conn(tmp_path)
    ch = db.upsert_channel(conn, tg_id=7, title="Ch", username=None)
    now = datetime.now(timezone.utc)

    def add(tg_msg_id, ticker, posted_at):
        mid = db.insert_message(conn, ch, tg_msg_id, "u", posted_at.isoformat(),
                                f"t{tg_msg_id}", "{}")
        db.insert_post_summary(conn, mid, essence="e", significant=False,
                               significance_reason="", score=0.1, model="m",
                               prompt_version="v", tickers=[ticker], sentiment="bullish")

    add(1, "RECENT", now - timedelta(days=1))
    add(2, "OLD", now - timedelta(days=100))

    all_tickers = {s["ticker"] for s in db.ticker_stats(conn)}
    assert all_tickers == {"RECENT", "OLD"}

    last5 = {s["ticker"] for s in db.ticker_stats(conn, since_days=5)}
    assert last5 == {"RECENT"}

    last200 = {s["ticker"] for s in db.ticker_stats(conn, since_days=200)}
    assert last200 == {"RECENT", "OLD"}


def test_sender_list_and_filter(tmp_path):
    conn = _conn(tmp_path)
    ch = db.upsert_channel(conn, tg_id=1, title="Ch", username=None)

    def add(tg_msg_id, sender):
        mid = db.insert_message(conn, ch, tg_msg_id, sender, None, f"t{tg_msg_id}", "{}")
        db.insert_post_summary(conn, mid, essence=f"e{tg_msg_id}", significant=False,
                               significance_reason="", score=0.1, model="m", prompt_version="v")

    add(1, "alice")
    add(2, "alice")
    add(3, "bob")
    add(4, None)        # unknown sender (channel broadcast)

    senders = db.list_senders(conn)
    by = {s["sender"]: s["count"] for s in senders}
    assert by["alice"] == 2
    assert by["bob"] == 1
    assert by[db.UNKNOWN_SENDER] == 1

    assert len(db.recent_summaries(conn, senders=["alice"])) == 2
    assert len(db.recent_summaries(conn, senders=["alice", "bob"])) == 3
    assert len(db.recent_summaries(conn, senders=[db.UNKNOWN_SENDER])) == 1
    assert len(db.recent_summaries(conn, senders=["bob", db.UNKNOWN_SENDER])) == 2
    assert len(db.recent_summaries(conn, senders=[])) == 0  # explicit empty selection matches none


def test_settings_round_trip(tmp_path):
    conn = _conn(tmp_path)
    assert db.get_setting(conn, "missing") is None
    db.set_setting(conn, "active_prompt", "watch for X")
    assert db.get_setting(conn, "active_prompt") == "watch for X"
    db.set_setting(conn, "active_prompt", "watch for Y")
    assert db.get_setting(conn, "active_prompt") == "watch for Y"
