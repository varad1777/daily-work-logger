"""Application configuration loaded from environment variables and defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import List

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent


def _parse_slots(raw: str) -> List[str]:
    slots = [part.strip() for part in raw.split(",") if part.strip()]
    return sorted(slots) if slots else ["11:00", "13:00", "15:00", "17:00", "18:00"]


def _parse_work_days(raw: str) -> List[int]:
    days = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            d = int(part)
            if 0 <= d <= 6:
                days.append(d)
    return days or [0, 1, 2, 3, 4]


def _resolve_sheet_url() -> str:
    return os.getenv("GOOGLE_SHEET_URL", "").strip()


@dataclass(frozen=True)
class Settings:
    app_dir: Path
    openrouter_api_key: str
    openrouter_model: str
    google_sheet_url: str
    work_start_time: str
    popup_slots: List[str]
    work_days: List[int]
    db_path: Path
    log_path: Path
    check_interval_seconds: int = 15
    summary_retry_seconds: int = 60

    def missing_credentials(self) -> List[str]:
        """Return missing configuration items required for AI summary generation."""
        missing: List[str] = []
        if not self.openrouter_api_key or self.openrouter_api_key.startswith("sk-or-v1-your-"):
            missing.append("OPENROUTER_API_KEY in .env")
        return missing


def load_settings(env_path: Path | None = None) -> Settings:
    """Load settings from .env (overriding previously loaded env values)."""
    target_env = env_path or (APP_DIR / ".env")
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=True)

    data_dir = APP_DIR / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        app_dir=APP_DIR,
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
        openrouter_model=os.getenv("OPENROUTER_MODEL", "openrouter/free").strip() or "openrouter/free",
        google_sheet_url=_resolve_sheet_url(),
        work_start_time=os.getenv("WORK_START_TIME", "09:00").strip() or "09:00",
        popup_slots=_parse_slots(os.getenv("POPUP_SLOTS", "11:00,13:00,15:00,17:00,18:00")),
        work_days=_parse_work_days(os.getenv("WORK_DAYS", "0,1,2,3,4")),
        db_path=data_dir / "worklog.db",
        log_path=data_dir / "app.log",
    )
