"""Active monitoring prompt management.

The prompt the user can customize ("what I'm looking for / what's significant") is stored
in the `settings` table once edited from the dashboard, falling back to the file
`prompts/default_prompt.md`. A short content hash is the `prompt_version`, recorded on every
summary so we can tell which prompt produced it.
"""

from __future__ import annotations

import hashlib

from . import db
from .config import DEFAULT_PROMPT_PATH

_SETTING_KEY = "active_prompt"


def prompt_version(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def file_default() -> str:
    if DEFAULT_PROMPT_PATH.exists():
        return DEFAULT_PROMPT_PATH.read_text(encoding="utf-8").strip()
    return "Summarize the essence of each post; flag anything important."


def get_active_prompt(conn) -> str:
    """Stored override if present, else the on-disk default."""
    stored = db.get_setting(conn, _SETTING_KEY)
    return stored if stored else file_default()


def set_active_prompt(conn, text: str) -> str:
    """Persist a new active prompt; returns its version hash."""
    text = text.strip()
    db.set_setting(conn, _SETTING_KEY, text)
    return prompt_version(text)
