# TG Monitor

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

A local app that watches your **Telegram channels**, runs each post through an
**LLM** (DeepSeek direct or Azure AI Foundry) to extract its essence, keeps a **running
digest** per channel, and shows a **live stream** of summaries in a Streamlit dashboard with
**significant items highlighted**. What counts as "significant" is driven by a **customizable
prompt** you can edit in the UI.

Tuned for **stock-discussion channels**: each post is tagged with the **tickers** mentioned and
a **bullish / bearish / neutral / mixed** sentiment, and the dashboard surfaces the
most-discussed tickers with their sentiment lean. Everything is also written to **plain log
files** (`logs/`) as a durable, greppable record.

## How it works

Two decoupled processes share a local SQLite file:

```
Telegram (your user account, MTProto)
        │  new messages
        ▼
 run_collector.py ──► LLM (essence + significance) ──────► data/monitor.db
                       └► rolling per-channel digest ──────┘
                                                            │
   app.py (Streamlit) ◄─────────────── reads ──────────────┘
```

- **Collector** keeps one persistent Telegram connection and does all the LLM work.
- **Dashboard** is read-only, so refreshing it never disturbs the live connection.

## Requirements

Python 3.10 or later.

## Setup

```bash
python -m venv .venv

# Mac / Linux
source .venv/bin/activate
# Windows
.venv\Scripts\activate

pip install -r requirements.txt

# Mac / Linux
cp .env.example .env
# Windows
copy .env.example .env
```

Fill in `.env`:

| Variable | Description |
|---|---|
| `TG_API_ID` | From <https://my.telegram.org> → *API development tools* |
| `TG_API_HASH` | Same source as above |
| `DEEPSEEK_API_KEY` | From <https://platform.deepseek.com> (Option A) |
| `DEEPSEEK_BASE_URL` | Default: `https://api.deepseek.com` |
| `DEEPSEEK_MODEL` | Default: `deepseek-v4-flash` |
| `AZURE_ENABLED` | Set `True` to use Azure instead of DeepSeek direct (Option B) |
| `AZURE_DEEPSEEK_API_KEY` | Azure AI Foundry key (Option B) |
| `AZURE_DEEPSEEK_BASE_URL` | Azure endpoint URL (Option B) |
| `AZURE_DEEPSEEK_MODEL` | Azure model name (Option B) |

Edit `config.yaml` to list the channels you want to watch (you must already be a member):

```yaml
channels:
  - "@somechannel"        # public username/link
  - -1001234567890        # numeric id for a private channel
```

See [Configuration reference](#configuration-reference) for all `config.yaml` options.

## First-time login (once)

```bash
python -m tg_monitor.login
```

Enter your phone number, the code Telegram sends you, and your 2FA password if you have one.
This creates `data/tg.session`, reused non-interactively afterwards.

To find the numeric ID of a private channel (needed for `config.yaml` if it has no public username):

```bash
python -m tg_monitor.list_dialogs
```

This prints all channels and groups your account belongs to with their titles, usernames, and numeric IDs.

## Run

Open two terminals:

```bash
python run_collector.py          # 1) background collector (keep running)
streamlit run app.py             # 2) dashboard  →  http://localhost:8501
```

On startup the collector **backfills** recent history from each channel (controlled by
`backfill_count` in `config.yaml`). Already-seen messages are deduped before any LLM call,
so raising the count after the first run is cheap — only genuinely new posts cost tokens.
Backfill progress is shown in a banner at the top of the dashboard.

In the dashboard you can filter by channel, user, sentiment, and ticker, toggle
"significant only", see headline metrics and the most-discussed tickers, and edit the
**monitoring prompt** — saved edits apply to all posts the collector processes from then on.

**Digests** come in two forms:
- **Digest for selection** (on-demand): pick any combination of users / ticker / sentiment and
  click *Generate digest* — the LLM synthesizes a fresh digest from just the filtered posts.
- **Channel running digests**: the always-updating per-channel digest the collector maintains.

## File logs

Alongside the SQLite DB, the collector writes plain files under `logs/` (gitignored):

| File | Description |
|---|---|
| `logs/posts.jsonl` | One JSON record per summarized post. Append-only; ideal for `grep`/`jq`. |
| `logs/posts-YYYY-MM-DD.md` | Human-readable daily log of the same posts. |
| `logs/digests/<channel>.md` | Each channel's current rolling digest, overwritten on update. |

## Configuration reference

All options live in `config.yaml`:

| Key | Default | Description |
|---|---|---|
| `channels` | `[]` | List of channel usernames (`@name`) or numeric IDs to watch. |
| `backfill_count` | `500` | Messages to pull per channel on startup as a catch-up window. |
| `significance_threshold` | `0.6` | Minimum score for a post to be flagged as significant. |
| `refresh_seconds` | `10` | Dashboard auto-refresh interval. |
| `digest_max_chars` | `4000` | Max characters in a rolling digest before the LLM compresses it. |

## Tests

```bash
pytest -q
```

All tests are pure parsing/logic — no network or API keys required.

## Security

- **Never commit `.env`** — it contains your Telegram credentials and LLM API keys. It is listed in `.gitignore`.
- **Never commit `data/tg.session`** — it grants full access to your Telegram account. It is covered by `.gitignore`.
- This app uses a **Telegram user account** (MTProto), not a bot. Keep your session file secure and revoke it from Telegram's active sessions if compromised.

## Notes

- Processes **text and captions** only (no media analysis yet).
- Significant items are **highlighted in the UI**; push notifications are not included yet.
- Single-user, local-only.
- Switch LLM backends at any time by toggling `AZURE_ENABLED` in `.env` and restarting the collector.
- Prompt changes are versioned: every summary row stores a `prompt_version` (sha1 of the prompt text) so you can tell which prompt produced which summaries.

## Contributing

Bug reports and pull requests are welcome. For significant changes, please open an issue first to discuss what you'd like to change. Make sure tests pass before submitting a PR:

```bash
pytest -q
```

## License

MIT — see [LICENSE](LICENSE) for details.
