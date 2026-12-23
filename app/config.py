"""Settings loaded from .env (never committed)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    db_path: Path
    resumes_dir: Path
    profile_path: Path
    host: str
    port: int


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    data_dir = Path(os.getenv("APPLYPILOT_DATA_DIR") or ROOT / "data")
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    return Settings(
        db_path=data_dir / "applypilot.db",
        resumes_dir=ROOT / "resumes",
        profile_path=ROOT / "profile.json",
        host=os.getenv("APPLYPILOT_HOST", "127.0.0.1"),
        port=int(os.getenv("APPLYPILOT_PORT", "8765")),
    )
