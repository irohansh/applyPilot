"""Decide, for each empty field: fill it (and with what), leave it blank, or
ask the user. Order of trust: your dashboard answer > profile.json >
reusable custom answers > Claude (with checked evidence)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import profile as prof
from .classify import (RESTRICTED, SENSITIVE, Field, best_option, custom_answer, evidence_ok, file_role,
                       standard_key, standard_value, topics_of)
from .llm import Answerer, LlmAnswer, LlmError

ASK_MESSAGES = {
    "question": "Not in your profile or resume. Answer here or in the browser.",
    "restricted": "Only answered from profile.json, and it doesn't cover this. Answer here or in the browser.",
    "consent": "Consent or terms box. Read it and tick it in the browser if you agree.",
    "sensitive": "Sensitive question, never filled automatically. Answer it in the browser if you want to.",
    "file": "File upload I can't provide. Attach it in the browser if you want to.",
}


@dataclass
class Decision:
    fid: str
    action: str                       # fill | skip | ask
    value: str | list[str] | None = None
    source: str = ""
    kind: str = ""                    # for ask: question | restricted | consent | sensitive | file
    reason: str = ""


def flatten(obj, prefix="") -> list[str]:
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += flatten(v, f"{prefix}{k}.")
    elif isinstance(obj, list):
        for v in obj:
            out += flatten(v, prefix)
    elif obj is not None and str(obj).strip():
        out.append(f"{prefix.rstrip('.')}: {obj}")
    return out


def _cap(f: Field, v: str) -> str:
    limit = f.max_length or (4000 if f.kind == "textarea" else 1000)
    return v[:limit]


class Resolver:
    def __init__(self, profile: dict, resume: str, resume_path: Path, answerer: Answerer | None,
                 log: Callable[[str, str], None]):
        self.profile = profile
        self.resume = resume
        self.resume_path = resume_path
        self.answerer = answerer
        self.log = log
        self.job_page: dict = {}       # {"title", "url"} of the current page, for context

    # ---- entry point ----------------------------------------------------------------

    def resolve(self, fields: list[Field]) -> dict[str, Decision]:
        out: dict[str, Decision] = {}
        to_general: list[Field] = []
        to_restricted: dict[str, tuple[Field, set[str]]] = {}

        for f in fields:
            d = self._local(f, to_general, to_restricted)
            if d:
                out[f.fid] = d

        # Claude: general questions first; anything it tags as restricted goes on.
        for f, a in self._ask_general(to_general):
            if a is None:
                out[f.fid] = self._unknown(f, "question")
                continue
            t = a.topic
            if t in RESTRICTED:
                to_restricted[f.fid] = (f, {t})
            elif t == "sensitive":
                out[f.fid] = self._sensitive(f)
            elif t == "consent":
                out[f.fid] = Decision(f.fid, "ask", kind="consent", reason=ASK_MESSAGES["consent"])
            else:
                out[f.fid] = self._accept(f, a, self._general_sources(), "resume/profile (Claude)", "question")

        for fid, d in self._ask_restricted(list(to_restricted.values())).items():
            out[fid] = d
        return out

    def _cover_letter(self) -> Path | None:
        raw = prof.get(self.profile, "cover_letter_path")
        if not raw:
            return None
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        if path.is_file() and path.suffix.lower() in (".pdf", ".docx", ".doc", ".txt", ".rtf"):
            return path
        self.log("cover_letter_path in profile.json doesn't point to a .pdf/.docx file; skipping it.", "warn")
        return None

    # ---- deterministic part -----------------------------------------------------------

    def _local(self, f: Field, to_general: list, to_restricted: dict) -> Decision | None:
        role = file_role(f)
        if role == "resume":
            return Decision(f.fid, "fill", str(self.resume_path), "selected resume")
        if role == "cover_letter":
            cl = self._cover_letter()
            if cl:
                return Decision(f.fid, "fill", str(cl), "cover_letter_path in profile.json")
        if role:
            return Decision(f.fid, "ask", kind="file", reason=ASK_MESSAGES["file"]) if f.required \
                else Decision(f.fid, "skip", reason=f"{role.replace('_', ' ')} upload left empty")

        topics = topics_of(f.label, f.options)
        if SENSITIVE.search(f.section or ""):
            topics.add("sensitive")       # e.g. everything under "Voluntary Self-Identification"
        if "consent" in topics or f.kind == "checkbox":
            return Decision(f.fid, "ask", kind="consent", reason=ASK_MESSAGES["consent"])
        if "sensitive" in topics:
            return self._sensitive(f)
        restricted = topics & set(RESTRICTED)
        if restricted:
            subset = prof.restricted_subset(self.profile, restricted)
            if not prof.covers(subset, restricted) or prof.unanswered_place(f.label, self.profile, restricted):
                return Decision(f.fid, "ask", kind="restricted", reason=ASK_MESSAGES["restricted"])
            only = next(iter(subset.values())) if len(subset) == 1 else None
            if isinstance(only, str) and not f.is_choice and f.kind != "combobox":
                return Decision(f.fid, "fill", _cap(f, only.strip()), "profile.json")
            to_restricted[f.fid] = (f, restricted)
            return None

        key = standard_key(f)
        if key:
            v = standard_value(key, self.profile)
            if v:
                if f.kind in ("select", "multiselect", "dropdown") or (f.kind == "combobox" and f.options and key != "city"):
                    match = best_option(v, f.options)
                    if match:
                        return Decision(f.fid, "fill", match, "profile.json")
                else:
                    return Decision(f.fid, "fill", _cap(f, v), "profile.json")

        ca = custom_answer(f.label, self.profile)
        if ca is not None:
            d = self._from_value(f, ca, "custom answer in profile.json")
            if d:
                return d

        to_general.append(f)
        return None

    def _from_value(self, f: Field, value, source: str) -> Decision | None:
        if f.kind == "checkboxes":
            vals = value if isinstance(value, list) else [value]
            picked = [best_option(str(v), f.options) for v in vals]
            return Decision(f.fid, "fill", picked, source) if picked and all(picked) else None
        value = ", ".join(value) if isinstance(value, list) else str(value)
        if f.is_choice:
            m = best_option(value, f.options)
            return Decision(f.fid, "fill", m, source) if m else None
        return Decision(f.fid, "fill", _cap(f, value), source)

    def _sensitive(self, f: Field) -> Decision:
        if f.required:
            return Decision(f.fid, "ask", kind="sensitive", reason=ASK_MESSAGES["sensitive"])
        return Decision(f.fid, "skip", reason="sensitive question left blank")

    def _unknown(self, f: Field, kind: str, why: str = "") -> Decision:
        if f.required:
            return Decision(f.fid, "ask", kind=kind, reason=why or ASK_MESSAGES[kind])
        return Decision(f.fid, "skip", reason=why or "optional and not in your profile or resume, left blank")

    # ---- Claude -------------------------------------------------------------------

    @staticmethod
    def _payload(f: Field) -> dict:
        d = {"id": f.fid, "question": f.label, "type": f.kind, "required": f.required}
        if f.section:
            d["section"] = f.section
        if f.kind == "date":
            d["format"] = "YYYY-MM-DD" if "DD" in f.parts else "YYYY-MM"
        if f.options:
            d["options"] = f.options[:200]
        if f.hint:
            d["hint"] = f.hint
        if f.max_length:
            d["max_length"] = f.max_length
        return d

    def _general_sources(self) -> list[str]:
        g = prof.general_subset(self.profile)
        return ["\n".join(flatten(g)), json.dumps(g, ensure_ascii=False), self.resume]

    def _ask_general(self, fields: list[Field]) -> list[tuple[Field, LlmAnswer | None]]:
        if not fields:
            return []
        if not self.answerer:
            return [(f, None) for f in fields]
        try:
            answers = self.answerer.general([self._payload(f) for f in fields],
                                            prof.general_subset(self.profile), self.resume, self.job_page)
        except LlmError as e:
            self.log(f"Claude unavailable: {e}. Those questions need you.", "warn")
            return [(f, None) for f in fields]
        by_id = {a.id: a for a in answers}
        return [(f, by_id.get(f.fid)) for f in fields]

    def _ask_restricted(self, items: list[tuple[Field, set[str]]]) -> dict[str, Decision]:
        out: dict[str, Decision] = {}
        if not items:
            return out
        topics = set().union(*(t for _, t in items))
        subset = prof.restricted_subset(self.profile, topics)
        ready = []
        for f, t in items:
            if not prof.covers(subset, t) or prof.unanswered_place(f.label, self.profile, t):
                out[f.fid] = Decision(f.fid, "ask", kind="restricted", reason=ASK_MESSAGES["restricted"])
            else:
                ready.append(f)
        if not ready:
            return out
        if not self.answerer:
            for f in ready:
                out[f.fid] = Decision(f.fid, "ask", kind="restricted",
                                      reason="Needs Claude to match your profile answer to this question. Answer here or in the browser.")
            return out
        try:
            answers = self.answerer.restricted([self._payload(f) for f in ready], subset, self.job_page)
        except LlmError as e:
            self.log(f"Claude unavailable: {e}. Those questions need you.", "warn")
            answers = []
        by_id = {a.id: a for a in answers}
        sources = ["\n".join(flatten(subset)), json.dumps(subset, ensure_ascii=False)]
        for f in ready:
            a = by_id.get(f.fid)
            if a is None:
                out[f.fid] = Decision(f.fid, "ask", kind="restricted", reason=ASK_MESSAGES["restricted"])
            else:
                d = self._accept(f, a, sources, "profile.json (matched by Claude)", "restricted")
                # restricted questions always ask when unknown, even if optional
                if d.action == "skip":
                    d = Decision(f.fid, "ask", kind="restricted", reason=ASK_MESSAGES["restricted"])
                out[f.fid] = d
        return out

    def _accept(self, f: Field, a: LlmAnswer, sources: list[str], source: str, ask_kind: str) -> Decision:
        raw = a.choices if f.kind == "checkboxes" else a.answer
        if not raw or (isinstance(raw, str) and not raw.strip()):
            return self._unknown(f, ask_kind)
        if not evidence_ok(a.evidence, sources):
            self.log(f"Discarded an unsupported answer for “{f.label[:60]}”.", "warn")
            return self._unknown(f, ask_kind)
        d = self._from_value(f, raw, source)
        if not d:
            self.log(f"Claude's answer for “{f.label[:60]}” matched no option; discarded.", "warn")
            return self._unknown(f, ask_kind)
        return d
