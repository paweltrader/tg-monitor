"""Configuration loading: merges config.yaml with .env credentials."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

# Project root = parent of this package directory.
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
LOGS_DIR = ROOT / "logs"
PROMPTS_DIR = ROOT / "prompts"
DB_PATH = DATA_DIR / "monitor.db"
SESSION_PATH = DATA_DIR / "tg"  # Telethon appends ".session"
DEFAULT_PROMPT_PATH = PROMPTS_DIR / "default_prompt.md"
CONFIG_PATH = ROOT / "config.yaml"


@dataclass
class AppConfig:
    # Telegram
    tg_api_id: int
    tg_api_hash: str
    # DeepSeek direct
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    # Azure Foundry
    azure_enabled: bool
    azure_deepseek_api_key: str
    azure_deepseek_base_url: str
    azure_deepseek_model: str
    # Runtime / behaviour
    channels: list = field(default_factory=list)
    backfill_count: int = 20
    significance_threshold: float = 0.6
    refresh_seconds: int = 10
    digest_max_chars: int = 4000

    @property
    def has_llm(self) -> bool:
        if self.azure_enabled:
            return bool(self.azure_deepseek_api_key)
        return bool(self.deepseek_api_key)

    @property
    def llm_api_key(self) -> str:
        return self.azure_deepseek_api_key if self.azure_enabled else self.deepseek_api_key

    @property
    def llm_base_url(self) -> str:
        return self.azure_deepseek_base_url if self.azure_enabled else self.deepseek_base_url

    @property
    def llm_model(self) -> str:
        return self.azure_deepseek_model if self.azure_enabled else self.deepseek_model


def load_config() -> AppConfig:
    """Load config.yaml + .env into a single AppConfig.

    Credentials come from the environment; runtime knobs come from config.yaml.
    Raises ValueError if required Telegram credentials are missing.
    """
    load_dotenv(ROOT / ".env")

    yaml_cfg = {}
    if CONFIG_PATH.exists():
        yaml_cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}

    api_id = os.getenv("TG_API_ID", "").strip()
    api_hash = os.getenv("TG_API_HASH", "").strip()
    if not api_id or not api_hash:
        raise ValueError(
            "Missing TG_API_ID / TG_API_HASH. Copy .env.example to .env and fill them in "
            "(get them from https://my.telegram.org)."
        )

    azure_enabled = os.getenv("AZURE_ENABLED", "false").strip().lower() in ("1", "true", "yes")

    DATA_DIR.mkdir(exist_ok=True)

    return AppConfig(
        tg_api_id=int(api_id),
        tg_api_hash=api_hash,
        deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
        deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip(),
        deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash").strip(),
        azure_enabled=azure_enabled,
        azure_deepseek_api_key=os.getenv("AZURE_DEEPSEEK_API_KEY", "").strip(),
        azure_deepseek_base_url=os.getenv("AZURE_DEEPSEEK_BASE_URL", "").strip(),
        azure_deepseek_model=os.getenv("AZURE_DEEPSEEK_MODEL",
                                       os.getenv("AZURE_DEPLOYMENT_NAME", "")).strip(),
        channels=list(yaml_cfg.get("channels", []) or []),
        backfill_count=int(yaml_cfg.get("backfill_count", 20)),
        significance_threshold=float(yaml_cfg.get("significance_threshold", 0.6)),
        refresh_seconds=int(yaml_cfg.get("refresh_seconds", 10)),
        digest_max_chars=int(yaml_cfg.get("digest_max_chars", 4000)),
    )
