"""File logging: posts.jsonl + daily markdown + per-channel digest file."""

import json

import tg_monitor.filelog as filelog


def test_append_post_and_digest(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    monkeypatch.setattr(filelog, "LOGS_DIR", logs)
    monkeypatch.setattr(filelog, "POSTS_JSONL", logs / "posts.jsonl")
    monkeypatch.setattr(filelog, "DIGESTS_DIR", logs / "digests")

    filelog.append_post(
        channel="Market Mercenaries", posted_at="2026-06-24T12:00:00",
        essence="NVDA breakout above 1200", tickers=["NVDA"], sentiment="bullish",
        significant=True, reason="actionable call", original_text="full text here",
    )

    lines = (logs / "posts.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["tickers"] == ["NVDA"]
    assert rec["sentiment"] == "bullish"
    assert rec["significant"] is True

    # Daily markdown file exists and mentions the ticker.
    md_files = list(logs.glob("posts-*.md"))
    assert len(md_files) == 1
    assert "NVDA" in md_files[0].read_text(encoding="utf-8")

    # Per-channel digest file overwritten with latest content.
    path = filelog.write_digest("Market Mercenaries", "Digest v1")
    assert "Digest v1" in path.read_text(encoding="utf-8")
    path = filelog.write_digest("Market Mercenaries", "Digest v2")
    text = path.read_text(encoding="utf-8")
    assert "Digest v2" in text and "Digest v1" not in text
