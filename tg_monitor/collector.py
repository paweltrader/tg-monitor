"""Background collector: Telethon listener + DeepSeek pipeline writing to SQLite.

Pipeline per incoming message (each step isolated so one bad message can't kill the loop):
    insert_message -> summarize_post -> insert_post_summary -> update_digest

Backfill uses batched summarization: messages are inserted first, then summarized in
groups of _BACKFILL_BATCH_SIZE to reduce API call overhead.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from telethon import TelegramClient, events

from . import db, filelog, prompts
from .config import DB_PATH, SESSION_PATH, AppConfig, load_config
from .llm import DeepSeekClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("collector")

_BACKFILL_BATCH_SIZE = 20   # posts per LLM batch call
_CHUNK_SIZE = 200           # messages to buffer before summarizing during backfill


class Collector:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.conn = db.connect(DB_PATH)
        db.init_db(self.conn)
        self.llm = DeepSeekClient(
            cfg.llm_api_key, cfg.llm_base_url, cfg.llm_model,
        ) if cfg.has_llm else None
        if self.llm is None:
            logger.warning("DEEPSEEK_API_KEY not set — messages will be stored without summaries.")
        self.client = TelegramClient(str(SESSION_PATH), cfg.tg_api_id, cfg.tg_api_hash)
        self._channel_ids: dict[int, int] = {}  # telethon entity id -> local channel row id

    # -- setup -------------------------------------------------------------
    async def resolve_channels(self) -> list:
        # Warm the entity cache so private channels referenced by numeric id resolve.
        try:
            await self.client.get_dialogs()
        except Exception as exc:
            logger.warning("Could not preload dialogs: %s", exc)

        entities = []
        for ref in self.cfg.channels:
            try:
                entity = await self.client.get_entity(ref)
                title = getattr(entity, "title", None) or getattr(entity, "username", str(ref))
                username = getattr(entity, "username", None)
                local_id = db.upsert_channel(self.conn, entity.id, title, username)
                self._channel_ids[entity.id] = local_id
                entities.append(entity)
                logger.info("Watching: %s (id=%s)", title, entity.id)
            except Exception as exc:
                logger.error("Could not resolve channel %r: %s", ref, exc)
        return entities

    def _set_backfill_status(self, **fields) -> None:
        """Publish backfill progress to the DB so the dashboard can show it."""
        try:
            fields["updated_at"] = datetime.now(timezone.utc).isoformat()
            db.set_setting(self.conn, "backfill_status", json.dumps(fields))
        except Exception:
            pass  # progress reporting must never break ingestion

    # -- message helpers ---------------------------------------------------
    async def _prepare_message(self, chat, msg) -> dict | None:
        """Insert one message into the DB. Returns a data dict if new, None if duplicate."""
        local_channel_id = self._channel_ids.get(chat.id)
        if local_channel_id is None:
            local_channel_id = db.upsert_channel(
                self.conn, chat.id,
                getattr(chat, "title", str(chat.id)), getattr(chat, "username", None),
            )
            self._channel_ids[chat.id] = local_channel_id

        sender = None
        try:
            s = await msg.get_sender()
            sender = getattr(s, "username", None) or getattr(s, "first_name", None)
        except Exception:
            pass

        text = (msg.message or "").strip()
        posted_at = msg.date.isoformat() if msg.date else None
        raw = json.dumps({"id": msg.id, "date": posted_at}, ensure_ascii=False)
        message_id = db.insert_message(
            self.conn, local_channel_id, msg.id, sender, posted_at, text, raw,
        )
        if message_id is None:
            return None  # already processed

        return {
            "message_id": message_id,
            "text": text,
            "local_channel_id": local_channel_id,
            "posted_at": posted_at,
            "channel_name": getattr(chat, "title", None) or getattr(chat, "username", None)
                            or str(getattr(chat, "id", local_channel_id)),
        }

    def _store_summary(self, data: dict, summary, user_prompt: str, pv: int) -> bool:
        """Persist summary, update rolling digest, write file logs. Returns True if significant."""
        significant = summary.significant and summary.score >= self.cfg.significance_threshold
        db.insert_post_summary(
            self.conn, data["message_id"], summary.essence, significant,
            summary.reason, summary.score, self.cfg.llm_model, pv,
            tickers=summary.tickers, sentiment=summary.sentiment,
        )
        existing = db.get_digest(self.conn, data["local_channel_id"])
        existing_text = existing["summary_text"] if existing else ""
        new_digest = self.llm.update_digest(
            existing_text, summary.essence, user_prompt, self.cfg.digest_max_chars,
        )
        db.upsert_digest(self.conn, data["local_channel_id"], new_digest, None, data["posted_at"])
        try:
            filelog.append_post(
                channel=data["channel_name"], posted_at=data["posted_at"],
                essence=summary.essence, tickers=summary.tickers,
                sentiment=summary.sentiment, significant=significant,
                reason=summary.reason, original_text=data["text"],
            )
            filelog.write_digest(data["channel_name"], new_digest)
        except Exception as exc:
            logger.warning("File logging failed: %s", exc)
        return significant

    # -- pipeline ----------------------------------------------------------
    async def process_message(self, chat, msg, quiet: bool = False) -> str:
        """Process one message. Returns: 'new', 'dup', 'empty', or 'error'."""
        try:
            if not (msg.message or "").strip():
                return "empty"

            data = await self._prepare_message(chat, msg)
            if data is None:
                return "dup"

            if self.llm is None:
                return "new"

            user_prompt = prompts.get_active_prompt(self.conn)
            pv = prompts.prompt_version(user_prompt)
            summary = self.llm.summarize_post(data["text"], user_prompt)
            significant = self._store_summary(data, summary, user_prompt, pv)

            if not quiet:
                flag = " [SIGNIFICANT]" if significant else ""
                logger.info("Summarized msg %s in channel %s%s",
                            msg.id, data["local_channel_id"], flag)
            return "new"
        except Exception as exc:
            logger.exception("Failed to process message: %s", exc)
            return "error"

    async def backfill(self, entities: list) -> None:
        if self.cfg.backfill_count <= 0:
            self._set_backfill_status(state="idle")
            return
        for idx, entity in enumerate(entities, start=1):
            name = getattr(entity, "title", None) or getattr(entity, "username", None) \
                or str(getattr(entity, "id", "?"))
            try:
                total = self.cfg.backfill_count
                self._set_backfill_status(state="running", channel=name,
                                          channel_index=idx, channels_total=len(entities),
                                          current=0, total=total)
                counts = {"new": 0, "dup": 0, "empty": 0, "error": 0}
                user_prompt = prompts.get_active_prompt(self.conn)
                pv = prompts.prompt_version(user_prompt)
                fetched = 0
                chunk: list = []

                logger.info("Backfill %s: streaming up to %d messages…", name, total)
                # iter_messages streams via pagination; no memory spike for large counts.
                async for msg in self.client.iter_messages(entity, limit=total):
                    chunk.append(msg)
                    fetched += 1
                    if len(chunk) >= _CHUNK_SIZE:
                        await self._backfill_chunk(
                            entity, chunk, name, idx, entities,
                            counts, user_prompt, pv, fetched, total,
                        )
                        chunk = []

                if chunk:
                    await self._backfill_chunk(
                        entity, chunk, name, idx, entities,
                        counts, user_prompt, pv, fetched, total,
                    )

                logger.info(
                    "Backfill complete for %s: %d new summarized, %d already-seen, "
                    "%d non-text, %d errors.",
                    name, counts["new"], counts["dup"], counts["empty"], counts["error"],
                )
            except Exception as exc:
                logger.error("Backfill failed for %s: %s", name, exc)
        self._set_backfill_status(state="complete")

    async def _backfill_chunk(
        self, entity, msgs: list, name: str, idx: int, entities: list,
        counts: dict, user_prompt: str, pv: int, fetched: int, total: int,
    ) -> None:
        """Insert and summarize one streamed chunk of backfill messages."""
        pending: list[dict] = []
        for msg in reversed(msgs):  # oldest-first within chunk
            try:
                if not (msg.message or "").strip():
                    counts["empty"] += 1
                    continue
                data = await self._prepare_message(entity, msg)
                if data is None:
                    counts["dup"] += 1
                else:
                    pending.append(data)
            except Exception as exc:
                logger.warning("Insert failed for msg %s: %s", msg.id, exc)
                counts["error"] += 1

        if self.llm and pending:
            for batch_start in range(0, len(pending), _BACKFILL_BATCH_SIZE):
                batch = pending[batch_start:batch_start + _BACKFILL_BATCH_SIZE]
                summaries = self.llm.summarize_batch(
                    [d["text"] for d in batch], user_prompt,
                )
                for data, summary in zip(batch, summaries):
                    try:
                        self._store_summary(data, summary, user_prompt, pv)
                        counts["new"] += 1
                    except Exception as exc:
                        logger.warning("Store summary failed: %s", exc)
                        counts["error"] += 1
        else:
            counts["new"] += len(pending)

        self._set_backfill_status(
            state="running", channel=name, channel_index=idx,
            channels_total=len(entities), current=fetched, total=total,
            new=counts["new"], skipped=counts["dup"],
        )
        logger.info(
            "Backfill %s: %d/%d fetched — %d new summarized, %d already-seen so far",
            name, fetched, total, counts["new"], counts["dup"],
        )

    # -- run ---------------------------------------------------------------
    async def run(self) -> None:
        await self.client.start()
        entities = await self.resolve_channels()
        if not entities:
            logger.error("No channels resolved. Check config.yaml and your membership.")
            return
        await self.backfill(entities)

        @self.client.on(events.NewMessage(chats=entities))
        async def handler(event):  # noqa: ANN001
            await self.process_message(event.chat, event.message)

        logger.info("Listening for new messages... (Ctrl+C to stop)")
        await self.client.run_until_disconnected()


def main() -> None:
    cfg = load_config()
    collector = Collector(cfg)
    collector.client.loop.run_until_complete(collector.run())


if __name__ == "__main__":
    main()
