"""Deterministic rules: what a field is about, standard profile values, and
matching an answer to a field's options. No LLM involved here."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .. import profile as prof


@dataclass
class Field:
    fid: str
    kind: str              # text | textarea | select | multiselect | combobox | radio | checkboxes | checkbox | file
    label: str
    required: bool = False
    options: list[str] = field(default_factory=list)
    value: str | list[str] = ""
    name: str = ""
    id: str = ""
    autocomplete: str = ""
    input_type: str = ""
    hint: str = ""
    max_length: int = 0
    section: str = ""      # nearest heading above the field
    parts: list[str] = field(default_factory=list)   # date pickers: ["MM", "DD", "YYYY"]
    frame: int = 0

    @property
    def filled(self) -> bool:
        return bool(self.value) if isinstance(self.value, list) else bool(str(self.value).strip())

    @property
    def is_choice(self) -> bool:
        return self.kind in ("select", "multiselect", "radio", "checkboxes", "dropdown") \
            or (self.kind == "combobox" and bool(self.options))


# ---- topics ---------------------------------------------------------------------

SENSITIVE = re.compile(
    r"\b(gender|sex|sexual orientation|transgender|race|racial|ethnic(ity)?|hispanic|latin[oax]|"
    r"veteran|military status|protected veteran|disabilit(y|ies)|disabled|pronouns?|"
    r"date of birth|birth ?date|age|religio(n|us)|marital|pregnan\w*|caste|national origin|"
    r"criminal|convict(ed|ion)|felony|arrest(ed)?|self[- ]identif\w*|voluntary (self|disclosure)|eeo|"
    r"aboriginal|indigenous|lgbt\w*)\b", re.I)
CONSENT = re.compile(
    r"\b(consent|i agree|agree to|i acknowledge|acknowledg\w*|privacy (policy|notice|statement)|terms (and|&) conditions|"
    r"terms of (use|service)|i certify|certify that|attest|gdpr|i understand|i confirm|"
    r"true and (complete|accurate)|accurate and complete|background (check|screening)|data (processing|retention))\b", re.I)
WORK_AUTH = re.compile(
    r"(authori[sz]ed to work|work authori[sz]ation|eligib(le|ility) to work|right to work|"
    r"legally (permitted|allowed|able|eligible|authori[sz]ed) to work|work permit|visa status|immigration status|"
    r"citizenship|\bcitizen\b|nationality|employment eligibility|lawfully (employ|work)|permanent resident|green card)", re.I)
SPONSORSHIP = re.compile(
    r"(sponsor|h-?1b|visa (support|transfer|assistance)|(require|need)s? (a |an )?(work )?visa|employment visa|"
    r"immigration (support|assistance))", re.I)
SALARY = re.compile(
    r"(salary|compensation|\bpay\b|\bctc\b|remuneration|expected (pay|package|wage)|desired (pay|wage)|"
    r"current package|hourly rate|rate expectations?|\bwages?\b|\blpa\b|annual (pay|package)|stipend)", re.I)

RESTRICTED = ("salary", "work_authorization", "sponsorship")


def topics_of(label: str, options: list[str] | None = None) -> set[str]:
    """Local topic tags. Consent/sensitive look at the question; restricted
    topics look at the question only (options like 'Yes, I'm a citizen' don't
    turn an unrelated question into a work-authorization one)."""
    text = label or ""
    out = set()
    if SENSITIVE.search(text):
        out.add("sensitive")
    if CONSENT.search(text) or any(CONSENT.search(o) for o in (options or []) if re.match(r"\s*(yes|no)\b", o, re.I)):
        out.add("consent")
    if WORK_AUTH.search(text):
        out.add("work_authorization")
    if SPONSORSHIP.search(text):
        out.add("sponsorship")
    if SALARY.search(text):
        out.add("salary")
    return out


# ---- standard fields from profile.json -------------------------------------------

def _k(f: Field) -> str:
    return " ".join([f.name, f.id, f.autocomplete]).lower()


STANDARD_RULES: list[tuple[str, callable]] = [
    ("first_name", lambda f, l, k: re.search(r"\b(first[_ ]?name|fname|given[-_ ]name)\b", k) or re.match(r"(legal )?first name|given name", l)),
    ("last_name", lambda f, l, k: re.search(r"\b(last[_ ]?name|lname|surname|family[-_ ]name)\b", k) or re.match(r"(legal )?(last name|surname|family name)", l)),
    ("preferred_name", lambda f, l, k: re.match(r"preferred (first )?name", l)),
    ("middle_name", lambda f, l, k: re.match(r"middle name", l) or "middle_name" in k),
    ("full_name", lambda f, l, k: f.name == "name" or f.autocomplete == "name" or re.fullmatch(r"(full |legal |your )?name", l)),
    ("email", lambda f, l, k: f.input_type == "email" or re.match(r"e-?mail( address)?$", l)),
    ("phone", lambda f, l, k: f.input_type == "tel" or re.match(r"(phone|mobile|cell)( number)?$", l)),
    ("postal_code", lambda f, l, k: re.match(r"(postal|zip|pin) ?(code)?$|postcode", l) or re.search(r"postal|zip", k)),
    ("address_line_2", lambda f, l, k: re.match(r"address (line )?2", l)),
    ("address_line_1", lambda f, l, k: re.match(r"(street |home |postal |current )?address( line 1)?$", l)),
    ("state", lambda f, l, k: re.match(r"(state|province|region)( / province)?$", l)),
    ("city", lambda f, l, k: re.match(r"(current )?location( \(city\))?$|city$|current city", l) or f.name == "location"),
    ("country", lambda f, l, k: re.match(r"country( of residence)?$", l)),
    ("current_company", lambda f, l, k: f.name == "org" or re.match(r"current (company|employer)", l)),
    ("current_title", lambda f, l, k: re.match(r"current (job )?(title|role|position)", l)),
    ("linkedin", lambda f, l, k: "linkedin" in l or "linkedin" in k),
    ("github", lambda f, l, k: "github" in l or "github" in k),
    ("portfolio", lambda f, l, k: re.search(r"portfolio|personal (web)?site|^website( url)?$|blog", l) or "portfolio" in k),
]


def standard_key(f: Field) -> str | None:
    if f.kind in ("file", "radio", "checkboxes", "checkbox"):
        return None
    label = f.label.lower().strip()
    k = _k(f)
    for key, rule in STANDARD_RULES:
        if rule(f, label, k):
            return key
    return None


def standard_value(key: str, p: dict) -> str:
    if key == "full_name":
        return prof.get(p, "full_name") or " ".join(
            x for x in (prof.get(p, "first_name"), prof.get(p, "middle_name"), prof.get(p, "last_name")) if x)
    if key in ("city", "state", "postal_code", "address_line_1", "address_line_2"):
        return prof.get(p, f"location.{key}")
    if key == "country":
        return prof.get(p, "location.country")
    if key in ("linkedin", "github", "portfolio"):
        v = prof.get(p, f"links.{key}")
        return v or (prof.get(p, "links.website") if key == "portfolio" else "")
    return prof.get(p, key)


def file_role(f: Field) -> str | None:
    if f.kind != "file":
        return None
    l = f.label.lower()
    if re.search(r"cover", l):
        return "cover_letter"
    if re.search(r"resume|résumé|\bcv\b|curriculum", l) or "resume" in _k(f):
        return "resume"
    if re.search(r"resume|résumé|\bcv\b", (f.section or "").lower()):   # Workday: "Autofill with Resume"
        return "resume"
    return "other"


# ---- matching -------------------------------------------------------------------

def norm(s: str) -> str:
    s = re.sub(r"\+\d[\d\s-]*$", "", s or "")          # trailing dial codes: "India +91"
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def best_option(value: str, options: list[str]) -> str | None:
    """Unambiguous option for a value, or None."""
    v = norm(value)
    if not v:
        return None
    exact = [o for o in options if norm(o) == v]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None
    starts = [o for o in options if norm(o).startswith(v + " ")]
    if len(starts) == 1:
        return starts[0]
    words = [o for o in options if re.search(rf"\b{re.escape(v)}\b", norm(o))]
    if len(words) == 1:
        return words[0]
    return None


def custom_answer(label: str, p: dict) -> str | list[str] | None:
    items = p.get("custom_answers") or []
    q = norm(label)
    if not q:
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        cq, ans = norm(str(item.get("question", ""))), item.get("answer")
        if not cq or not prof.has_value(ans):
            continue
        if cq == q or (min(len(cq), len(q)) >= 15 and (cq in q or q in cq)):
            return ans
    return None


def evidence_ok(evidence: str, sources: list[str]) -> bool:
    """The model must quote its source; the quote has to really be there."""
    e = norm(evidence)
    if len(e) < 2:
        return False
    return any(e in norm(s) for s in sources if s)
