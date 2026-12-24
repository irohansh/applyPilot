"""Settings loaded from .env (never committed)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "claude-sonnet-5-6"
EFFORTS = ("low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class Settings:
    resumes_dir: Path
    profile_path: Path
    host: str
    port: int
    supabase_url: str = ""
    # repr=False keeps the keys out of tracebacks, logs and debug output.
    supabase_key: str = field(default="", repr=False)
    anthropic_key: str = field(default="", repr=False)
    model: str = DEFAULT_MODEL
    effort: str = "medium"
    browser_profile_dir: Path = ROOT / "data" / "browser-profile"
    headless: bool = False
    gmail_client_id: str = ""
    gmail_client_secret: str = field(default="", repr=False)
    gmail_token_path: Path = ROOT / "data" / "gmail_token.json"
    outreach_daily_limit: int = 20
    outreach_delay_seconds: float = 45.0


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    return Settings(
        resumes_dir=ROOT / "resumes",
        profile_path=ROOT / "profile.json",
        host=os.getenv("APPLYPILOT_HOST", "127.0.0.1"),
        port=int(os.getenv("APPLYPILOT_PORT", "8765")),
        supabase_url=os.getenv("SUPABASE_URL", "").strip(),
        supabase_key=os.getenv("SUPABASE_SECRET_KEY", "").strip(),
        anthropic_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        model=os.getenv("APPLYPILOT_MODEL", "").strip() or DEFAULT_MODEL,
        effort=_effort(os.getenv("APPLYPILOT_EFFORT", "")),
        headless=os.getenv("APPLYPILOT_HEADLESS", "").strip().lower() in ("1", "true", "yes"),
        gmail_client_id=os.getenv("GMAIL_CLIENT_ID", "").strip(),
        gmail_client_secret=os.getenv("GMAIL_CLIENT_SECRET", "").strip(),
        outreach_daily_limit=_int(os.getenv("OUTREACH_DAILY_LIMIT"), 20, 1, 500),
        outreach_delay_seconds=float(_int(os.getenv("OUTREACH_DELAY_SECONDS"), 45, 5, 3600)),
    )


def _int(raw: str | None, default: int, lo: int, hi: int) -> int:
    try:
        return min(max(int(str(raw).strip()), lo), hi)
    except (TypeError, ValueError):
        return default


def _effort(raw: str) -> str:
    raw = raw.strip().lower()
    return raw if raw in EFFORTS else "medium"
