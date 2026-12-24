"""Referral outreach: parse recipient lists, fill templates, validate mails.

No guessing: a name is taken from an address only when the local part is
clearly "first.last" (jane.doe@, jane_doe@, jane-doe@). Any placeholder left
unfilled blocks the mail.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import asdict, dataclass
from email.utils import getaddresses

PLACEHOLDERS = ("name", "company", "role", "job_link")
EMAIL_RX = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.[A-Za-z]{2,63}$")
FIND_EMAILS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}")
ROLE_WORDS = {
    "admin", "careers", "career", "contact", "dev", "engineering", "enquiries", "hello", "help", "hiring",
    "hr", "info", "jobs", "job", "mail", "marketing", "noreply", "no", "reply", "office", "people",
    "press", "recruiter", "recruiting", "recruitment", "sales", "support", "talent", "team", "test",
    "university", "campus", "apply", "applications", "hr", "founders", "ops", "accounts", "billing",
}
TOKEN = re.compile(r"\{([A-Za-z_]+)\}")
MAX_RECIPIENTS = 200


@dataclass
class Recipient:
    email: str
    name: str = ""
    name_source: str = ""   # given | address | ""
    valid: bool = True
    duplicate: bool = False
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def valid_email(email: str) -> bool:
    return len(email) <= 320 and bool(EMAIL_RX.match(email)) and ".." not in email


def name_from_email(email: str) -> str:
    """'jane.doe@x' -> 'Jane'. Anything less clear-cut -> '' (never guess)."""
    local = email.split("@", 1)[0].split("+", 1)[0].lower()
    parts = re.split(r"[._-]", local)
    if not 2 <= len(parts) <= 3:
        return ""
    if not all(p.isalpha() and len(p) >= 2 for p in parts):
        return ""
    if any(p in ROLE_WORDS for p in parts):
        return ""
    return parts[0].capitalize()


def first_name(name: str) -> str:
    words = [w for w in name.split() if not re.fullmatch(r"(mr|mrs|ms|mx|dr|prof)\.?", w, re.I)]
    return words[0].strip(",") if words else ""


def _clean_name(raw: str) -> str:
    raw = re.sub(r"[<>\"\[\]()]", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip(" ,;:\t-")
    return raw[:200] if re.search(r"[A-Za-z]", raw) else ""


def _from_csv(text: str) -> list[tuple[str, str]] | None:
    first = text.lstrip().splitlines()[0] if text.strip() else ""
    if not re.search(r"\be-?mail\b", first, re.I):
        return None
    dialect = csv.Sniffer().sniff(first, delimiters=",;\t") if any(d in first for d in ",;\t") else csv.excel
    rows = list(csv.DictReader(io.StringIO(text.strip()), dialect=dialect))
    if not rows:
        return []
    cols = {c.lower().strip(): c for c in rows[0].keys() if c}
    ecol = next((cols[c] for c in cols if re.fullmatch(r"e-?mail( address)?", c)), None)
    ncol = next((cols[c] for c in cols if re.fullmatch(r"(first ?name|name|full ?name)", c)), None)
    if not ecol:
        return None
    return [((r.get(ecol) or "").strip(), (r.get(ncol) or "").strip() if ncol else "") for r in rows]


def _from_lines(text: str) -> list[tuple[str, str]]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if "<" in line and ">" in line:                  # "Jane Doe <jane@x.com>, Bob <b@y.com>"
            for name, addr in getaddresses([line]):
                if addr:
                    out.append((addr, name))
            continue
        found = FIND_EMAILS.findall(line)
        if len(found) == 1:                              # "jane@x.com, Jane Doe" / "Jane Doe jane@x.com"
            rest = line.replace(found[0], " ")
            out.append((found[0], rest))
        elif found:                                      # several addresses on one line
            out += [(e, "") for e in found]
        else:
            for tok in re.split(r"[,;\s]+", line):       # report things that look like broken addresses
                if "@" in tok:
                    out.append((tok, ""))
    return out


def parse_recipients(text: str) -> list[Recipient]:
    pairs = _from_csv(text)
    if pairs is None:
        pairs = _from_lines(text)
    seen: set[str] = set()
    out: list[Recipient] = []
    for raw_email, raw_name in pairs[: MAX_RECIPIENTS * 2]:
        email = raw_email.strip().strip("<>,;'\"").lower()
        r = Recipient(email=email)
        if not valid_email(email):
            r.valid, r.error = False, "Not a valid email address"
        elif email in seen:
            r.duplicate, r.error = True, "Listed more than once"
        else:
            seen.add(email)
            given = _clean_name(raw_name)
            if given:
                r.name, r.name_source = given, "given"
            elif (guess := name_from_email(email)):
                r.name, r.name_source = guess, "address"
        out.append(r)
    return out


def render(text: str, ctx: dict[str, str]) -> str:
    """Fill {name} {company} {role} {job_link}. Empty or unknown placeholders
    are left as-is, so validation blocks the mail."""
    def sub(m: re.Match) -> str:
        key = m.group(1)
        val = (ctx.get(key) or "").strip() if key in PLACEHOLDERS else ""
        return val if val else m.group(0)
    return TOKEN.sub(sub, text)


def unfilled(text: str) -> list[str]:
    """Placeholders still present after rendering."""
    return sorted({m.group(1) for m in TOKEN.finditer(text)})


def context(application: dict | None, name: str) -> dict[str, str]:
    a = application or {}
    return {"name": first_name(name), "company": a.get("company", ""), "role": a.get("role", ""),
            "job_link": a.get("url", "")}


def problems(subject: str, body: str) -> list[str]:
    out = []
    if not subject.strip():
        out.append("Subject is empty")
    if "\n" in subject or "\r" in subject:
        out.append("Subject must be one line")
    if len(subject) > 300:
        out.append("Subject is too long")
    if not body.strip():
        out.append("Body is empty")
    if len(body) > 20000:
        out.append("Body is too long")
    left = unfilled(subject + "\n" + body)
    if left:
        out.append("Unfilled: " + ", ".join("{" + p + "}" for p in left))
    return out
