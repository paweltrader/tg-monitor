"""Streamlit dashboard for the stock-discussion monitor.

Read-only against the SQLite DB the collector writes. Shows headline metrics, the
most-discussed tickers with sentiment, a live feed of summarized posts (ticker chips +
bullish/bearish color), per-channel running digests, and an editable monitoring prompt.
"""

from __future__ import annotations

import html

import streamlit as st

from tg_monitor import db, prompts
from tg_monitor.config import DB_PATH, load_config

st.set_page_config(page_title="Stock Monitor", page_icon="📈", layout="wide")

SENTIMENT = {
    "bullish": ("🟢", "#1b8a4b", "Bullish"),
    "bearish": ("🔴", "#c0392b", "Bearish"),
    "mixed":   ("🟠", "#c77f0a", "Mixed"),
    "neutral": ("⚪", "#7a7a7a", "Neutral"),
}

CSS = """
<style>
.chip { display:inline-block; padding:1px 8px; margin:2px 4px 2px 0; border-radius:10px;
        background:#2563eb22; color:#60a5fa; font-size:0.78em; font-weight:600;
        border:1px solid #2563eb55; }
.card { padding:10px 14px; margin-bottom:10px; border-radius:6px;
        background:rgba(255,255,255,0.03); border-left:5px solid #3a3a3a; }
.meta { font-size:0.78em; opacity:0.65; }
.sig  { color:#e53935; font-weight:700; }
.reason { font-size:0.8em; color:#e57373; margin-top:4px; }
.sent-badge { font-size:0.75em; font-weight:700; padding:1px 7px; border-radius:8px; }
</style>
"""


@st.cache_resource
def get_conn():
    conn = db.connect(DB_PATH)
    db.init_db(conn)
    return conn


@st.cache_resource
def get_llm(_cfg):
    """DeepSeek client for on-demand digests; None if no key configured."""
    if not _cfg.has_llm:
        return None
    from tg_monitor.llm import DeepSeekClient
    return DeepSeekClient(_cfg.llm_api_key, _cfg.llm_base_url, _cfg.llm_model)


def fmt_time(value: str | None) -> str:
    return (value or "").replace("T", " ")[:16]


def main() -> None:
    try:
        cfg = load_config()
    except ValueError as exc:
        st.error(str(exc))
        st.stop()

    conn = get_conn()
    st.markdown(CSS, unsafe_allow_html=True)

    try:
        from streamlit_autorefresh import st_autorefresh
        st_autorefresh(interval=cfg.refresh_seconds * 1000, key="feed_refresh")
    except ImportError:
        st.caption("Install streamlit-autorefresh for live updates, or refresh manually.")

    channels = db.list_channels(conn)
    ch_by_id = {c["id"]: c for c in channels}

    # --- Sidebar ----------------------------------------------------------
    with st.sidebar:
        st.header("Filters")
        selected = st.multiselect(
            "Channels",
            options=[c["id"] for c in channels],
            format_func=lambda cid: ch_by_id[cid]["title"] or str(cid),
            default=[c["id"] for c in channels],
        )
        sentiment_choice = st.selectbox(
            "Sentiment", ["All", "bullish", "bearish", "neutral", "mixed"], index=0,
        )
        significant_only = st.toggle("Significant only", value=False)

        stats = db.ticker_stats(conn, channel_ids=selected or None, limit=50)
        ticker_options = ["All"] + [s["ticker"] for s in stats]
        # Single source of truth for the ticker filter, shared with the clickable panel.
        st.session_state.setdefault("ticker", "All")
        if st.session_state["ticker"] not in ticker_options:
            st.session_state["ticker"] = "All"
        ticker_choice = st.selectbox(
            "Ticker", ticker_options, index=ticker_options.index(st.session_state["ticker"]),
        )
        st.session_state["ticker"] = ticker_choice

        sender_rows = db.list_senders(conn, channel_ids=selected or None)
        sender_labels = {f"{s['sender']} ({s['count']})": s["sender"] for s in sender_rows}
        chosen_user_labels = st.multiselect(
            "Users", options=list(sender_labels.keys()),
            help="Filter the feed and the on-demand digest to these users. Empty = all users.",
        )
        selected_senders = [sender_labels[lbl] for lbl in chosen_user_labels]

        st.divider()
        st.header("Monitoring prompt")
        st.caption("Edits apply to posts processed from now on.")
        current_prompt = prompts.get_active_prompt(conn)
        new_prompt = st.text_area("Prompt", value=current_prompt, height=240)
        if st.button("Save prompt", type="primary"):
            version = prompts.set_active_prompt(conn, new_prompt)
            st.success(f"Saved (version {version}).")

    st.title("📈 Stock Discussion Monitor")
    _render_backfill_banner(conn)

    if not channels:
        st.info("No channels yet. Configure `config.yaml` and run `python run_collector.py`.")
        st.stop()

    chan_ids = selected or None
    sent_filter = None if sentiment_choice == "All" else sentiment_choice
    tick_filter = None if ticker_choice == "All" else ticker_choice

    # --- Headline metrics -------------------------------------------------
    all_rows = db.recent_summaries(conn, limit=10000, channel_ids=chan_ids)
    total = len(all_rows)
    sig_count = sum(1 for r in all_rows if r["significant"])
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Posts analyzed", total)
    m2.metric("Significant", sig_count)
    m3.metric("Tickers tracked", len(stats))
    m4.metric("Channels", len(selected) if selected else len(channels))

    # --- Most-discussed tickers (clickable, windowed) --------------------
    head_l, head_r = st.columns([3, 1])
    head_l.subheader("🏷️ Most discussed tickers")
    if tick_filter and head_r.button(f"✖ Clear: {tick_filter}", use_container_width=True):
        st.session_state["ticker"] = "All"
        st.rerun()

    day_opts = ["1", "5", "15", "30", "60", "120", "All"]
    day_choice = st.radio(
        "Window (last N days)", day_opts, index=len(day_opts) - 1,
        horizontal=True, key="ticker_days",
    )
    since_days = None if day_choice == "All" else int(day_choice)
    panel_stats = db.ticker_stats(
        conn, channel_ids=chan_ids, limit=50, since_days=since_days,
    )

    st.caption("Click a ticker to filter the feed (and the on-demand digest) to its posts.")
    if panel_stats:
        top = panel_stats[:12]
        cols = st.columns(min(4, len(top)))
        for i, s in enumerate(top):
            with cols[i % len(cols)]:
                bull, bear = s["bullish"], s["bearish"]
                lean = "🟢" if bull > bear else ("🔴" if bear > bull else "⚪")
                active = st.session_state.get("ticker") == s["ticker"]
                if st.button(
                    f"{lean} {s['ticker']} · {s['count']}×",
                    key=f"tk_{s['ticker']}", use_container_width=True,
                    type="primary" if active else "secondary",
                ):
                    st.session_state["ticker"] = s["ticker"]
                    st.rerun()
                st.caption(f"🟢 {bull} 🔴 {bear} ⚪ {s['other']}")
    else:
        st.caption("No tickers extracted yet.")

    st.divider()
    feed_col, digest_col = st.columns([1, 1])

    # --- Feed -------------------------------------------------------------
    with feed_col:
        label = "Stream"
        if tick_filter:
            label += f" · {tick_filter}"
        st.subheader(label)
        rows = db.recent_summaries(
            conn, limit=200, channel_ids=chan_ids,
            significant_only=significant_only, sentiment=sent_filter, ticker=tick_filter,
            senders=selected_senders or None,
        )
        if not rows:
            st.write("_No posts match the current filters._")
        for r in rows:
            _render_card(r)

    # --- Digests ----------------------------------------------------------
    with digest_col:
        st.subheader("🧪 Digest for selection")
        scope_bits = []
        if chosen_user_labels:
            scope_bits.append("users: " + ", ".join(selected_senders))
        if tick_filter:
            scope_bits.append(f"ticker: {tick_filter}")
        if sent_filter:
            scope_bits.append(f"sentiment: {sent_filter}")
        scope = "; ".join(scope_bits) or "all posts in selected channels"
        st.caption(f"Scope: {scope}")

        llm = get_llm(cfg)
        if llm is None:
            st.info("Set DEEPSEEK_API_KEY in .env to generate digests.")
        elif st.button("Generate digest", type="primary", use_container_width=True):
            essences = [r["essence"] for r in rows if r["essence"]]
            with st.spinner(f"Synthesizing from {len(essences)} posts…"):
                st.session_state["sel_digest"] = llm.synthesize_digest(
                    essences, prompts.get_active_prompt(conn), scope=scope,
                    max_chars=cfg.digest_max_chars,
                )
        if st.session_state.get("sel_digest"):
            st.markdown(st.session_state["sel_digest"])

        st.divider()
        st.subheader("📑 Channel running digests")
        digests = db.get_all_digests(conn)
        if selected:
            digests = [d for d in digests if d["channel_id"] in selected]
        if not digests:
            st.write("_No digests yet._")
        for d in digests:
            with st.expander(f"{d['channel_title']} · {fmt_time(d['updated_at'])}", expanded=False):
                st.write(d["summary_text"] or "_(empty)_")


def _render_backfill_banner(conn) -> None:
    """Show a live progress bar while the collector is backfilling."""
    import json
    raw = db.get_setting(conn, "backfill_status")
    if not raw:
        return
    try:
        s = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return

    if s.get("state") != "running":
        return

    current, total = int(s.get("current", 0)), int(s.get("total", 0))
    channel = s.get("channel", "")
    new, skipped = s.get("new", 0), s.get("skipped", 0)
    pct = current / total if total else 0.0
    label = f"⏳ Backfilling {channel}: {current}/{total}"
    if s.get("channels_total", 1) > 1:
        label += f"  ·  channel {s.get('channel_index', 1)}/{s['channels_total']}"
    st.progress(min(pct, 1.0), text=label)
    st.caption(f"new summarized: {new} · already-seen: {skipped} · "
               f"updated {fmt_time(s.get('updated_at'))} UTC")


def _render_card(r) -> None:
    channel = r["channel_title"] or r["channel_username"] or "?"
    sender = r["sender"] or "unknown"
    when = fmt_time(r["posted_at"] or r["created_at"])
    significant = bool(r["significant"])
    sentiment = (r["sentiment"] or "neutral").lower()
    emoji, color, label = SENTIMENT.get(sentiment, SENTIMENT["neutral"])
    border = "#e53935" if significant else color
    essence = html.escape(r["essence"] or "")
    reason = html.escape(r["significance_reason"] or "")
    tickers = db.parse_tickers(r["tickers"])
    chips = "".join(f"<span class='chip'>{html.escape(t)}</span>" for t in tickers)
    sig_html = "<span class='sig'>🔥 SIGNIFICANT</span>" if significant else ""

    st.markdown(
        f"""
        <div class="card" style="border-left-color:{border};">
          <div class="meta">
            <b>{html.escape(channel)}</b> · 👤 {html.escape(sender)} · {when}
            &nbsp; <span class="sent-badge" style="background:{color}33; color:{color};">
              {emoji} {label}</span>
            &nbsp; {sig_html}
          </div>
          <div style="margin-top:5px;">{essence}</div>
          <div style="margin-top:6px;">{chips}</div>
          {f'<div class="reason">⚠ {reason}</div>' if significant and reason else ''}
        </div>
        """,
        unsafe_allow_html=True,
    )
    if r["original_text"]:
        with st.expander("Original post"):
            st.write(r["original_text"])


if __name__ == "__main__":
    main()
