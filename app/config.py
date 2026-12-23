"""Settings loaded from .env (never committed)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    resumes_dir: Path
    profile_path: Path
    host: str
    port: int
    supabase_url: str = ""
    # repr=False keeps the key out of tracebacks, logs and debug output.
    supabase_key: str = field(default="", repr=False)


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    return Settings(
        resumes_dir=ROOT / "resumes",
        profile_path=ROOT / "profile.json",
        host=os.getenv("APPLYPILOT_HOST", "127.0.0.1"),
        port=int(os.getenv("APPLYPILOT_PORT", "8765")),
        supabase_url=os.getenv("SUPABASE_URL", "").strip(),
        supabase_key=os.getenv("SUPABASE_SECRET_KEY", "").strip(),
    )
