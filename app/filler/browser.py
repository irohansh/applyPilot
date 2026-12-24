"""Playwright actions on the application page: scan, fill, buttons, blockers,
confirmation. The only things ever clicked are: an Apply link/button that is
outside the form, a Next/Continue that clearly isn't a submit, combobox
options and radio/checkbox options chosen for an answer."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from playwright.sync_api import Error as PwError
from playwright.sync_api import Frame, Page

from .classify import Field, best_option, norm
from .page_js import COMBO_OPTIONS, SCAN

SUBMIT_RX = re.compile(r"\b(submit|send( my)? application|apply( now)?|finish|complete( my)? application|"
                       r"confirm( and submit)?|place application)\b", re.I)
NEXT_RX = re.compile(r"^(next|continue|save (and|&) continue|proceed|next step|next page)\b", re.I)
APPLY_RX = re.compile(r"^(apply( now| here| online| for this (job|position|role|opportunity))?|"
                      r"i'?m interested|start (your |my )?application)$", re.I)
# Workday's "how do you want to apply" dialog, in order of preference.
ENTRY_RX = [re.compile(r"^autofill with resume$", re.I), re.compile(r"^apply manually$", re.I),
            re.compile(r"^use my last application$", re.I)]
CONFIRM_TEXT = re.compile(r"(thank(s| you) for (applying|your application|submitting)|"
                          r"application (has been |was )?(received|submitted)|"
                          r"we('ve| have) received your application|successfully (applied|submitted))", re.I)
CONFIRM_URL = re.compile(r"/(confirmation|thank[s-]?(you)?|submitted|success|application-submitted)(/|$|\?)", re.I)
SKIP_FRAME = re.compile(r"captcha|recaptcha|hcaptcha|googletagmanager|doubleclick|youtube|vimeo", re.I)


@dataclass
class Button:
    bid: str
    tag: str
    text: str
    type: str
    in_form: bool
    href: str
    disabled: bool


@dataclass
class Scan:
    url: str
    title: str
    fields: list[Field] = field(default_factory=list)
    buttons: list[Button] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    password: bool = False
    captcha: bool = False
    text: str = ""
    frame_of: dict[str, Frame] = field(default_factory=dict)

    def signature(self) -> str:
        u = urlsplit(self.url)
        return u.netloc + u.path + "|" + "|".join(sorted(f.label for f in self.fields))


def scan(page: Page) -> Scan:
    out = Scan(url=page.url, title=_safe(lambda: page.title(), ""))
    texts = []
    for i, fr in enumerate(page.frames):
        if fr.is_detached() or (fr != page.main_frame and SKIP_FRAME.search(fr.url or "")):
            continue
        try:
            r = fr.evaluate(SCAN, f"f{i}_")
        except PwError:
            continue
        for d in r["fields"]:
            f = Field(**d, frame=i)
            out.fields.append(f)
            out.frame_of[f.fid] = fr
        for b in r["buttons"]:
            btn = Button(**b)
            out.buttons.append(btn)
            out.frame_of[btn.bid] = fr
        out.errors += r["errors"]
        out.password |= r["password"]
        out.captcha |= r["captcha"]
        texts.append(r["text"])
    out.text = "\n".join(texts)
    if re.match(r"\s*just a moment", out.title, re.I) or re.search(r"verify you are human|attention required", out.title, re.I):
        out.captcha = True     # Cloudflare-style human check
    return out


def _safe(fn, default):
    try:
        return fn()
    except PwError:
        return default


def _loc(sc: Scan, fid: str):
    return sc.frame_of[fid].locator(f'[data-ap-fid="{fid}"]')


# ---- buttons --------------------------------------------------------------------

@dataclass
class Nav:
    submit: list[Button]
    next: list[Button]
    unsure: list[Button]


def classify_buttons(sc: Scan) -> Nav:
    submit, nxt, unsure = [], [], []
    for b in sc.buttons:
        if b.disabled or (b.tag == "a" and not b.in_form):
            continue
        t = b.text.strip()
        if SUBMIT_RX.search(t) and (b.in_form or re.search(r"submit|send", t, re.I)):
            submit.append(b)
        elif NEXT_RX.match(t):
            # A Next that is the form's real submit button might send the
            # application: don't guess, ask the user.
            (unsure if b.type == "submit" and b.in_form else nxt).append(b)
    return Nav(submit, nxt, unsure)


def find_apply(sc: Scan) -> Button | None:
    """An Apply link/button outside any form (opening the application, not sending it)."""
    for rx in ENTRY_RX:
        entry = [b for b in sc.buttons if not b.disabled and rx.match(b.text.strip())]
        if entry:
            return entry[0]
    cands = [b for b in sc.buttons if not b.in_form and not b.disabled and APPLY_RX.match(b.text.strip())]
    links = [b for b in cands if b.tag == "a" and b.href]
    return (links or cands or [None])[0]


def click(sc: Scan, b: Button) -> None:
    sc.frame_of[b.bid].locator(f'[data-ap-btn="{b.bid}"]').click(timeout=8000)


# ---- filling --------------------------------------------------------------------

def read_combo_options(page: Page, sc: Scan, f: Field) -> list[str]:
    el = _loc(sc, f.fid)
    try:
        el.click(timeout=4000)
        page.wait_for_timeout(350)
        opts = el.evaluate(COMBO_OPTIONS, f.fid)
        el.press("Escape")
        return opts
    except PwError:
        return []


def fill(page: Page, sc: Scan, f: Field, value, *, hints: list[str] | None = None) -> bool:
    """Put a value into a field. Returns False if it couldn't be done."""
    el = _loc(sc, f.fid)
    try:
        if f.kind == "file":
            el.set_input_files(value, timeout=10000)
        elif f.kind in ("text", "textarea"):
            el.first.fill(str(value), timeout=6000)
        elif f.kind in ("select", "multiselect"):
            el.select_option(label=value if isinstance(value, list) else str(value), timeout=6000)
        elif f.kind == "combobox":
            return _fill_combo(page, sc, f, str(value), hints or [])
        elif f.kind == "dropdown":
            return _fill_dropdown(page, sc, f, str(value))
        elif f.kind == "date":
            digits = date_digits(str(value), f.parts)
            if not digits:
                return False
            el.click(timeout=4000)
            page.keyboard.type(digits, delay=40)
            page.keyboard.press("Tab")
        elif f.kind == "radio":
            return _check(sc, f, [str(value)])
        elif f.kind == "checkboxes":
            return _check(sc, f, value if isinstance(value, list) else [value])
        else:
            return False
        return True
    except PwError:
        return False


def date_digits(value: str, parts: list[str]) -> str | None:
    """'2027-07-15' / '07/15/2027' / 'July 2027' -> digits in the picker's order."""
    months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    v = value.strip().lower()
    y = m = d = None
    if mt := re.fullmatch(r"(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", v):
        y, m, d = mt.group(1), mt.group(2), mt.group(3)
    elif mt := re.fullmatch(r"(\d{1,2})/(?:(\d{1,2})/)?(\d{4})", v):
        m, d, y = mt.group(1), mt.group(2), mt.group(3)
    elif mt := re.fullmatch(r"([a-z]{3})[a-z]*\.? (?:(\d{1,2}),? )?(\d{4})", v):
        if mt.group(1) in months:
            m, d, y = str(months.index(mt.group(1)) + 1), mt.group(2), mt.group(3)
    if not (y and m) or not 1 <= int(m) <= 12:
        return None
    vals = {"MM": f"{int(m):02d}", "DD": f"{int(d):02d}" if d else None, "YYYY": y}
    out = [vals.get(p) for p in parts or ["MM", "DD", "YYYY"]]
    return None if any(x is None for x in out) else "".join(out)


def _fill_dropdown(page: Page, sc: Scan, f: Field, value: str) -> bool:
    el = _loc(sc, f.fid)
    fr = sc.frame_of[f.fid]
    for _ in range(2):
        el.click(timeout=4000)
        opts = _stable_options(page, el, f.fid)
        m = best_option(value, opts)
        if m is not None:
            try:
                fr.locator(f'[data-ap-combo-opt="{f.fid}:{opts.index(m)}"]').first.click(timeout=3000)
                page.wait_for_timeout(250)
                return norm(el.inner_text()) == norm(m) or norm(m) in norm(el.inner_text())
            except PwError:
                pass
        try:
            page.keyboard.press("Escape")
        except PwError:
            pass
    return False


def read_options(page: Page, sc: Scan, f: Field) -> list[str]:
    """Options of a combobox or drop-down button, read by opening it."""
    if f.kind == "combobox":
        return read_combo_options(page, sc, f)
    el = _loc(sc, f.fid)
    try:
        el.click(timeout=4000)
        opts = _stable_options(page, el, f.fid)
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
        return opts
    except PwError:
        return []


def _check(sc: Scan, f: Field, values: list[str]) -> bool:
    ok = True
    for v in values:
        if v not in f.options:
            return False
        i = f.options.index(v)
        box = sc.frame_of[f.fid].locator(f'[data-ap-fid="{f.fid}"][data-ap-opt="{i}"]')
        try:
            box.check(timeout=4000)
        except PwError:
            try:   # styled inputs: click the label instead
                box.evaluate("e => (e.closest('label') || e).click()")
                ok &= box.is_checked()
            except PwError:
                ok = False
    return ok


def _fill_combo(page: Page, sc: Scan, f: Field, value: str, hints: list[str]) -> bool:
    el = _loc(sc, f.fid)
    fr = sc.frame_of[f.fid]
    attempts = [value] + ([value.split(",")[0].split()[0]] if " " in value or "," in value else [])
    for typed in attempts:
        el.click(timeout=4000)
        el.fill("")
        el.press_sequentially(typed[:60], delay=25)
        opts = _stable_options(page, el, f.fid)
        pick = _pick(value, opts, hints)
        if pick is None:
            continue
        for _ in range(2):   # the list may re-render between reading and clicking
            opts = el.evaluate(COMBO_OPTIONS, f.fid)       # re-tag the current option elements
            target = _pick(value, opts, hints)
            if target is None:
                break
            try:
                fr.locator(f'[data-ap-combo-opt="{f.fid}:{target}"]').first.click(timeout=3000)
                page.wait_for_timeout(200)
                return True
            except PwError:
                page.wait_for_timeout(300)
    try:
        el.press("Escape")
        el.fill("")
    except PwError:
        pass
    return False


def _stable_options(page: Page, el, token: str) -> list[str]:
    """Options once they stop changing (they may load from the network)."""
    prev: list[str] | None = None
    for _ in range(20):
        page.wait_for_timeout(250)
        opts = el.evaluate(COMBO_OPTIONS, token)
        loading = len(opts) == 1 and re.search(r"no (options|results)|loading|searching", opts[0], re.I)
        if opts and not loading and opts == prev:
            return opts
        prev = opts
    return prev or []


def _pick(value: str, opts: list[str], hints: list[str]) -> int | None:
    if not opts:
        return None
    m = best_option(value, opts)
    if m is not None:
        return opts.index(m)
    # "Gurugram" → "Gurugram, Haryana, India": options starting with the value,
    # narrowed by hints (state, country) until exactly one is left.
    v = norm(value)
    cands = [i for i, o in enumerate(opts) if norm(o).startswith(v)]
    for h in hints:
        if len(cands) <= 1:
            break
        hn = norm(h)
        narrowed = [i for i in cands if hn and re.search(rf"\b{re.escape(hn)}\b", norm(opts[i]))]
        if narrowed:
            cands = narrowed
    return cands[0] if len(cands) == 1 else None


# ---- page state -----------------------------------------------------------------

def is_confirmation(page: Page, form_url: str) -> bool:
    try:
        url = page.url
        if url != form_url and CONFIRM_URL.search(urlsplit(url).path + ("?" + urlsplit(url).query if urlsplit(url).query else "")):
            return True
        sc = scan(page)
    except PwError:
        return False
    if not CONFIRM_TEXT.search(sc.text):
        return False
    # The job description itself may say "thank you for applying"; require the form to be gone.
    still_form = any(f.kind != "file" for f in sc.fields) and classify_buttons(sc).submit
    return not still_form
