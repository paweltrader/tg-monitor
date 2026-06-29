"""DeepSeek client wrapper: per-post summarization/flagging and rolling-digest updates.

Uses the OpenAI SDK pointed at DeepSeek's OpenAI-compatible endpoint
(https://api.deepseek.com). DeepSeek supports JSON mode via
response_format={"type": "json_object"} as long as the word "json" appears in the prompt.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Optional

from openai import OpenAI

logger = logging.getLogger(__name__)


@dataclass
class PostSummary:
    essence: str
    significant: bool
    reason: str
    score: float
    tickers: list[str]
    sentiment: str  # bullish | bearish | neutral | mixed


_SUMMARY_SYSTEM = """You are a stock-market monitoring assistant. The user will give you their \
monitoring brief, then a single Telegram post. Extract the essence, the stock tickers mentioned, \
the directional expectation, and decide whether the post is significant according to the brief.

Respond ONLY with a JSON object of the form:
{"essence": "<concise plain-language summary incl. levels/targets/timeframe>", \
"tickers": ["AAPL", "NVDA"], \
"sentiment": "bullish|bearish|neutral|mixed", \
"significant": true|false, \
"reason": "<one short sentence on why it is or isn't significant>", \
"score": <0.0-1.0 importance>}

Rules: use uppercase ticker symbols when identifiable, else the company name. Use an empty \
tickers list if none are mentioned. sentiment reflects the expected direction for those names; \
use "neutral" when there is no directional view."""

_BATCH_SUMMARY_SYSTEM = """You are a stock-market monitoring assistant. The user will give you \
their monitoring brief and a numbered list of Telegram posts. Analyze each post independently.

Respond ONLY with a JSON object:
{"results": [<obj1>, <obj2>, ...]}

Each obj has the same fields as usual:
{"essence": "<concise summary incl. levels/targets/timeframe>", \
"tickers": ["AAPL"], \
"sentiment": "bullish|bearish|neutral|mixed", \
"significant": true|false, \
"reason": "<one short sentence>", \
"score": <0.0-1.0>}

Return exactly one result per post, in the same order as the input."""

_DIGEST_SYSTEM = """You maintain a running digest of a Telegram channel for the user. \
Given the user's monitoring brief, the existing digest, and a new post essence, return an \
updated digest as plain text. Keep it concise, chronological-ish, and focused on what matters \
per the brief. Merge or drop stale points so the digest stays within the requested length. \
Return ONLY the updated digest text (no JSON, no preamble)."""


class DeepSeekClient:
    def __init__(self, api_key: str, base_url: str, model: str, timeout: int = 60):
        if not api_key:
            raise ValueError("DEEPSEEK_API_KEY is not set.")
        self.model = model
        self.client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout)
        logger.info("DeepSeek client ready: %s @ %s", model, base_url)

    # -- per-post ----------------------------------------------------------
    def summarize_post(self, text: str, user_prompt: str) -> PostSummary:
        """Summarize one post and flag significance. Degrades gracefully on any failure."""
        user_msg = (
            f"MONITORING BRIEF:\n{user_prompt}\n\n"
            f"POST:\n{text}\n\n"
            "Return the JSON object described in the system message."
        )
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": _SUMMARY_SYSTEM},
                    {"role": "user", "content": user_msg},
                ],
                response_format={"type": "json_object"},
                temperature=0.2,
            )
            content = resp.choices[0].message.content or "{}"
            return _parse_summary(content)
        except Exception as exc:  # network, auth, parsing upstream, etc.
            logger.warning("summarize_post failed: %s", exc)
            return PostSummary(essence=_truncate(text, 280), significant=False,
                               reason="LLM error; stored raw excerpt.", score=0.0,
                               tickers=[], sentiment="neutral")

    # -- batch per-post ----------------------------------------------------
    def summarize_batch(self, texts: list[str], user_prompt: str) -> list[PostSummary]:
        """Summarize multiple posts in one API call. Falls back to per-post on any failure."""
        if not texts:
            return []
        numbered = "\n\n".join(f"[{i + 1}]\n{t}" for i, t in enumerate(texts))
        user_msg = (
            f"MONITORING BRIEF:\n{user_prompt}\n\n"
            f"POSTS — analyze each independently:\n{numbered}\n\n"
            f'Return a JSON object with a "results" array of exactly {len(texts)} objects, one per post in order.'
        )
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": _BATCH_SUMMARY_SYSTEM},
                    {"role": "user", "content": user_msg},
                ],
                response_format={"type": "json_object"},
                temperature=0.2,
            )
            content = resp.choices[0].message.content or "{}"
            data = json.loads(content)
            raw_results = data.get("results", [])
            if len(raw_results) != len(texts):
                raise ValueError(f"Expected {len(texts)} results, got {len(raw_results)}")
            return [_parse_summary(json.dumps(r)) for r in raw_results]
        except Exception as exc:
            logger.warning("summarize_batch failed (%s), falling back to per-post", exc)
            return [self.summarize_post(t, user_prompt) for t in texts]

    # -- rolling digest ----------------------------------------------------
    def update_digest(self, existing_digest: str, new_essence: str,
                      user_prompt: str, max_chars: int = 4000) -> str:
        user_msg = (
            f"MONITORING BRIEF:\n{user_prompt}\n\n"
            f"EXISTING DIGEST (keep under ~{max_chars} characters):\n{existing_digest or '(empty)'}\n\n"
            f"NEW POST ESSENCE:\n{new_essence}\n\n"
            "Return the updated digest text only."
        )
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": _DIGEST_SYSTEM},
                    {"role": "user", "content": user_msg},
                ],
                temperature=0.3,
            )
            updated = (resp.choices[0].message.content or "").strip()
            return updated or existing_digest
        except Exception as exc:
            logger.warning("update_digest failed: %s", exc)
            # Fall back to appending the essence so we never lose information.
            appended = f"{existing_digest}\n- {new_essence}".strip()
            return _truncate(appended, max_chars)


    # -- on-demand digest for a filtered selection -------------------------
    def synthesize_digest(self, items: list[str], user_prompt: str,
                          scope: str = "", max_chars: int = 4000) -> str:
        """Build a one-shot digest from a list of post essences (already filtered)."""
        if not items:
            return "(no posts match the current selection)"
        joined = "\n".join(f"- {it}" for it in items[:200])
        user_msg = (
            f"MONITORING BRIEF:\n{user_prompt}\n\n"
            f"SELECTION: {scope or 'all'}\n\n"
            f"POST ESSENCES (newest first):\n{joined}\n\n"
            f"Write a single concise digest (under ~{max_chars} characters) of what these posts "
            "say: group by ticker where useful, note the prevailing bullish/bearish view, and "
            "surface the actionable calls. Return the digest text only."
        )
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": _DIGEST_SYSTEM},
                    {"role": "user", "content": user_msg},
                ],
                temperature=0.3,
            )
            return (resp.choices[0].message.content or "").strip() or "(empty digest)"
        except Exception as exc:
            logger.warning("synthesize_digest failed: %s", exc)
            return "Digest generation failed: " + str(exc)


def _truncate(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _parse_summary(content: str) -> PostSummary:
    """Parse the model's JSON defensively; never raise."""
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return PostSummary(essence=_truncate(content, 280), significant=False,
                           reason="Unparseable LLM response.", score=0.0,
                           tickers=[], sentiment="neutral")

    essence = str(data.get("essence", "")).strip() or "(no essence returned)"
    significant = bool(data.get("significant", False))
    reason = str(data.get("reason", "")).strip()
    try:
        score = float(data.get("score", 0.0))
    except (TypeError, ValueError):
        score = 0.0
    score = max(0.0, min(1.0, score))

    raw_tickers = data.get("tickers", []) or []
    if isinstance(raw_tickers, str):
        raw_tickers = [raw_tickers]
    tickers = []
    for t in raw_tickers:
        t = str(t).strip().lstrip("$").upper()
        if t and t not in tickers:
            tickers.append(t)

    sentiment = str(data.get("sentiment", "neutral")).strip().lower()
    if sentiment not in {"bullish", "bearish", "neutral", "mixed"}:
        sentiment = "neutral"

    return PostSummary(essence=essence, significant=significant, reason=reason, score=score,
                       tickers=tickers, sentiment=sentiment)
