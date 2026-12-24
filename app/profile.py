"""Your details for filling applications, from profile.json (git-ignored).

Salary, work authorization and sponsorship answers are *restricted*: the
filler takes them from these profile fields only, never from the resume or
a guess, and pauses to ask you when they're missing.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

# topic -> profile keys that may answer it (and nothing else may)
RESTRICTED_KEYS = {
    "salary": ("salary_expectation", "current_salary", "expected_stipend"),
    "work_authorization": ("work_authorization", "nationality"),
    "sponsorship": ("requires_sponsorship",),
}
ALL_RESTRICTED = {k for keys in RESTRICTED_KEYS.values() for k in keys}
# Never sent to Claude: sensitive questions are never filled automatically anyway.
SENSITIVE_KEYS = {"pronouns", "gender", "ethnicity", "race", "disability", "veteran_status",
                  "date_of_birth", "religion", "marital_status"}


class ProfileError(Exception):
    pass


def load_profile(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProfileError(f"profile.json can't be read: {e}") from None
    if not isinstance(data, dict):
        raise ProfileError("profile.json must contain a JSON object")
    return {k: v for k, v in data.items() if not k.startswith("_")}   # "_notes" etc. are comments


def get(profile: dict, dotted: str) -> str:
    """profile value at 'a.b' as a trimmed string ('' when missing)."""
    cur: Any = profile
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(part)
    if cur is None or isinstance(cur, (dict, list)):
        return ""
    return str(cur).strip()


def has_value(v: Any) -> bool:
    if isinstance(v, dict):
        return any(has_value(x) for x in v.values())
    if isinstance(v, list):
        return any(has_value(x) for x in v)
    return v is not None and str(v).strip() != ""


def restricted_subset(profile: dict, topics: set[str]) -> dict[str, Any]:
    """Only the restricted answers for the given topics, and only if filled in."""
    out = {}
    for topic in topics:
        for key in RESTRICTED_KEYS[topic]:
            if has_value(profile.get(key)):
                out[key] = profile[key]
    return out


COUNTRY_ALIASES = {
    "united states": ("united states", "usa", "u.s.a", "u.s.", "us", "america"),
    "united kingdom": ("united kingdom", "uk", "u.k.", "britain", "great britain", "england"),
    "united arab emirates": ("united arab emirates", "uae"),
}


def _mentions(question: str, place: str) -> bool:
    import re
    q = " " + re.sub(r"\s+", " ", question.lower()) + " "
    for alias in COUNTRY_ALIASES.get(place.lower(), (place.lower(),)):
        if re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", q):
            return True
    return False


def unanswered_place(question: str, profile: dict, topics: set[str]) -> str | None:
    """A country/region the question names whose restricted answer is empty in
    profile.json (e.g. sponsorship for 'United States' when only India is filled)."""
    for t in topics:
        for key in RESTRICTED_KEYS[t]:
            v = profile.get(key)
            if not isinstance(v, dict):
                continue
            for place, ans in v.items():
                if not has_value(ans) and _mentions(question, place):
                    return place
    return None


def covers(subset: dict, topics: set[str]) -> bool:
    """Every topic has at least one filled-in profile answer."""
    return all(any(k in subset for k in RESTRICTED_KEYS[t]) for t in topics)


def general_subset(profile: dict) -> dict[str, Any]:
    """What Claude may use for ordinary questions: no restricted or sensitive entries."""
    return {k: v for k, v in profile.items()
            if k not in ALL_RESTRICTED and k not in SENSITIVE_KEYS and k != "cover_letter_path"}


def remember_answer(path: Path, question: str, answer: str | list[str]) -> None:
    """Add/replace a reusable answer in profile.json's custom_answers."""
    raw: dict = {}
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
    items = [a for a in raw.get("custom_answers", [])
             if isinstance(a, dict) and a.get("question", "").strip().lower() != question.strip().lower()]
    items.append({"question": question.strip(), "answer": answer})
    raw["custom_answers"] = items
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".profile-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
