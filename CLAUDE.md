# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# First-time Telegram login (creates data/tg.session)
python -m tg_monitor.login

# Run the collector (keep running in background)
python run_collector.py

# Run the Streamlit dashboard
streamlit run app.py

# Tests (no network required — all tests are pure parsing/logic)
pytest -q

# Run a single test file
pytest tests/test_llm.py -q
```

## Architecture

Two processes share a single SQLite file (`data/monitor.db`). The collector owns all writes; the dashboard is read-only.

```
Telegram (MTProto user account)
        │
        ▼
 run_collector.py  →  LLM (DeepSeek or Azure)  →  data/monitor.db
                        └─ rolling digest ────────────────┘
                                                           │
  streamlit app.py  ◄──────────── reads ──────────────────┘
```

### Module map

| Module | Role |
|---|---|
| `tg_monitor/config.py` | Loads `.env` + `config.yaml` into `AppConfig`. Computed properties `llm_api_key`, `llm_base_url`, `llm_model` switch between DeepSeek direct and Azure based on `AZURE_ENABLED`. |
| `tg_monitor/llm.py` | `DeepSeekClient` wraps the OpenAI SDK (works for both backends). Key methods: `summarize_post` (single), `summarize_batch` (N posts, one API call, falls back per-post on mismatch), `update_digest` (rolling), `synthesize_digest` (on-demand from filtered essences). |
| `tg_monitor/collector.py` | `Collector` class: resolves channels, backfills history, listens for live messages. `_prepare_message` inserts and returns `None` on duplicate. `_store_summary` is shared by live and backfill paths. Backfill streams via `iter_messages` in chunks of 200, batch-summarized in groups of 20. |
| `tg_monitor/db.py` | All SQLite CRUD. Schema: `channels`, `messages`, `post_summaries`, `digests`, `settings`. |
| `tg_monitor/prompts.py` | Active prompt resolution: checks `settings` table first, falls back to `prompts/default_prompt.md`. Every summary records a `prompt_version` (sha1 hash). Prompt is editable live from the dashboard sidebar. |
| `tg_monitor/filelog.py` | Writes `logs/posts.jsonl`, `logs/posts-YYYY-MM-DD.md`, `logs/digests/<channel>.md` alongside the DB. |
| `app.py` | Streamlit dashboard. Stateless between refreshes (uses `st.cache_resource` for DB connection and LLM client). |

### LLM backend switching

`AppConfig` has three computed properties that abstract which backend is active:
- `cfg.llm_api_key` / `cfg.llm_base_url` / `cfg.llm_model`

Both backends use the same `openai.OpenAI` client pointed at different base URLs. Toggle with `AZURE_ENABLED=True/False` in `.env` and restart the collector.

### Deduplication

`db.insert_message` uses a `UNIQUE(channel_id, tg_msg_id)` constraint and returns `None` on conflict. `_prepare_message` propagates this: a `None` return means skip without any LLM call. Backfill re-runs are therefore safe and cheap.

### Prompt versioning

`prompts.prompt_version(text)` returns a 10-char sha1 hex stored as `prompt_version` on every `post_summary` row. This lets you tell which prompt produced which summaries.
