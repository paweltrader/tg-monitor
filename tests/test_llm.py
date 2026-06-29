"""LLM parsing tests using the module-level _parse_summary (no network)."""

from tg_monitor.llm import PostSummary, _parse_summary, _truncate


def test_parse_valid_json():
    s = _parse_summary(
        '{"essence": "NVDA breakout above 1200", "tickers": ["$nvda", "AMD"], '
        '"sentiment": "Bullish", "significant": true, '
        '"reason": "market-moving", "score": 0.85}'
    )
    assert isinstance(s, PostSummary)
    assert s.essence == "NVDA breakout above 1200"
    assert s.tickers == ["NVDA", "AMD"]      # normalized: $ stripped, uppercased, deduped
    assert s.sentiment == "bullish"          # lowercased + validated
    assert s.significant is True
    assert s.reason == "market-moving"
    assert s.score == 0.85


def test_parse_ticker_normalization_and_bad_sentiment():
    s = _parse_summary('{"essence": "x", "tickers": "TSLA", "sentiment": "rocket"}')
    assert s.tickers == ["TSLA"]             # string coerced to single-item list
    assert s.sentiment == "neutral"          # invalid sentiment falls back to neutral


def test_parse_clamps_score():
    assert _parse_summary('{"essence": "x", "score": 5}').score == 1.0
    assert _parse_summary('{"essence": "x", "score": -2}').score == 0.0


def test_parse_bad_score_defaults_zero():
    s = _parse_summary('{"essence": "x", "score": "high"}')
    assert s.score == 0.0


def test_parse_malformed_json_degrades():
    s = _parse_summary("not json at all {")
    assert s.significant is False
    assert s.score == 0.0
    assert s.essence  # keeps a truncated excerpt


def test_parse_missing_fields():
    s = _parse_summary("{}")
    assert s.essence == "(no essence returned)"
    assert s.significant is False


def test_truncate():
    assert _truncate("hello", 10) == "hello"
    assert _truncate("hello world", 5).endswith("…")
