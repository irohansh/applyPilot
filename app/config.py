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
    )


def _effort(raw: str) -> str:
    raw = raw.strip().lower()
    return raw if raw in EFFORTS else "medium"
