"""List the channels/groups your account belongs to, so you can pick what to monitor.

    python -m tg_monitor.list_dialogs

Prints each channel's title, @username (if any), and numeric id. Copy the @username or the
numeric id into the `channels:` list in config.yaml. Uses the existing saved session
(run tg_monitor.login first); read-only.
"""

from __future__ import annotations

from telethon.sync import TelegramClient

from .config import SESSION_PATH, load_config


def main() -> None:
    cfg = load_config()
    with TelegramClient(str(SESSION_PATH), cfg.tg_api_id, cfg.tg_api_hash) as client:
        print(f"{'TITLE':<40} {'USERNAME':<22} {'ID':>16}  TYPE")
        print("-" * 90)
        for dialog in client.iter_dialogs():
            if not (dialog.is_channel or dialog.is_group):
                continue
            entity = dialog.entity
            username = getattr(entity, "username", None)
            uname = f"@{username}" if username else "(private/no username)"
            kind = "channel" if dialog.is_channel else "group"
            title = (dialog.name or "")[:38]
            print(f"{title:<40} {uname:<22} {dialog.id:>16}  {kind}")
        print("-" * 90)
        print("Add the @username (preferred) or the numeric ID to config.yaml -> channels:")


if __name__ == "__main__":
    main()
