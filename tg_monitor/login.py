"""One-time interactive Telegram sign-in.

Run once before starting the collector:

    python -m tg_monitor.login

Prompts for your phone number, the login code Telegram sends you, and (if enabled) your
2FA password. Creates data/tg.session which the collector reuses non-interactively.
"""

from __future__ import annotations

from telethon.sync import TelegramClient

from .config import SESSION_PATH, load_config


def main() -> None:
    cfg = load_config()
    print("Signing in to Telegram (your user account)...")
    with TelegramClient(str(SESSION_PATH), cfg.tg_api_id, cfg.tg_api_hash) as client:
        me = client.get_me()
        name = getattr(me, "first_name", None) or getattr(me, "username", None) or "unknown"
        print(f"[OK] Logged in as: {name} (id={me.id})")
        print(f"Session saved to: {SESSION_PATH}.session")
        print("You can now run: python run_collector.py")


if __name__ == "__main__":
    main()
