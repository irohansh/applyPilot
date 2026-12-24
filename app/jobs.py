"""Job-URL parsing: detect the ATS, guess company and job ID, and build a
canonical key used for duplicate detection."""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from urllib.parse import parse_qsl, urlencode, urlsplit

# Query params that only track where a click came from. Anything not listed
# here is kept, because some sites put the job ID in the query (gh_jid, etc.).
_TRACKING_PARAMS = {
    "gh_src", "source", "src", "ref", "referrer", "refid", "lever-source",
    "lever-origin", "lever-via", "trk", "trackingid", "fbclid", "gclid",
    "mc_cid", "mc_eid", "_hsenc", "_hsmi", "sid", "iis", "iisn",
}

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_LOCALE = re.compile(r"^[a-z]{2}(-[A-Za-z]{2})?$")


@dataclass
class JobUrlInfo:
    ats: str          # greenhouse | lever | workday | ashby | smartrecruiters | other
    company: str      # best guess, may be ""
    job_id: str       # best guess, may be ""
    url_key: str      # canonical form for duplicate checks

    def to_dict(self) -> dict:
        return asdict(self)


def clean_http_url(url: str) -> str:
    """Return the URL with https:// added if it has no scheme; raise
    ValueError for anything other than http(s) (javascript:, file:, ...)."""
    url = (url or "").strip()
    if not url:
        return ""
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", url)
    if m and not url.lower().startswith(("http://", "https://")):
        # "host:port/path" has a digit after the colon; any other scheme is rejected
        if not re.match(r"^[A-Za-z0-9.-]+:\d", url):
            raise ValueError("link must start with http:// or https://")
    if "://" not in url:
        url = "https://" + url
    if not urlsplit(url).hostname:
        raise ValueError("link has no host")
    return url


def _is_tracking(key: str) -> bool:
    k = key.lower()
    return k.startswith("utm_") or k in _TRACKING_PARAMS


def url_key(url: str) -> str:
    """Canonical form: no scheme/www/fragment/tracking params/trailing slash,
    and no trailing /apply or /application segment."""
    url = (url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = re.sub(r"/+", "/", parts.path).rstrip("/")
    path = re.sub(r"/(apply|application)(/.*)?$", "", path, flags=re.I)
    if host.endswith("myworkdayjobs.com"):
        segs = path.split("/")
        if len(segs) > 1 and _LOCALE.match(segs[1]):
            path = "/" + "/".join(segs[2:])
        path = re.sub(r"/(apply|autofillwithresume|applymanually)(/.*)?$", "", path, flags=re.I)
    query = sorted((k, v) for k, v in parse_qsl(parts.query) if not _is_tracking(k))
    key = host + path
    if query:
        key += "?" + urlencode(query)
    return key


def parse_job_url(url: str) -> JobUrlInfo:
    key = url_key(url)
    if not key:
        return JobUrlInfo("other", "", "", "")
    full = url if "://" in url else "https://" + url
    parts = urlsplit(full)
    host = (parts.hostname or "").lower().removeprefix("www.")
    segs = [s for s in parts.path.split("/") if s]
    query = dict(parse_qsl(parts.query))

    # Greenhouse: boards.greenhouse.io/<co>/jobs/<id>, job-boards(.eu).greenhouse.io/...,
    # embed: boards.greenhouse.io/embed/job_app?for=<co>&token=<id>, or ?gh_jid=<id> on a company site
    if host.endswith("greenhouse.io"):
        if segs[:1] == ["embed"]:
            return JobUrlInfo("greenhouse", query.get("for", ""), query.get("token", ""), key)
        company = segs[0] if segs else ""
        job_id = segs[2] if len(segs) >= 3 and segs[1] == "jobs" else ""
        return JobUrlInfo("greenhouse", company, job_id, key)
    if "gh_jid" in query:
        return JobUrlInfo("greenhouse", _company_from_host(host), query["gh_jid"], key)

    # Lever: jobs(.eu).lever.co/<co>/<uuid>[/apply]
    if host.endswith("lever.co"):
        company = segs[0] if segs else ""
        job_id = segs[1] if len(segs) >= 2 and re.fullmatch(_UUID, segs[1], re.I) else ""
        return JobUrlInfo("lever", company, job_id, key)

    # Workday: <tenant>.wd<N>.myworkdayjobs.com/[locale/]<site>/job/<loc>/<Title>_<REQID>
    if host.endswith("myworkdayjobs.com"):
        company = host.split(".")[0]
        # the career-site segment is often the real name ("United_Airlines")
        site = segs[segs.index("job") - 1] if "job" in segs and segs.index("job") > 0 else ""
        if site and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}|external|careers?|jobs|search|[A-Za-z]*_?(External|Careers?)(_Site)?", site, re.I) \
                and "_" in site:
            company = site.replace("_", " ")
        job_id = ""
        if "job" in segs:
            tail = segs[segs.index("job") + 1:]
            for seg in reversed(tail):
                if seg.lower() in {"apply", "autofillwithresume", "applymanually"}:
                    continue
                m = re.search(r"_([A-Za-z]*-?\d[\w-]*)$", seg)
                job_id = m.group(1) if m else ""
                break
        return JobUrlInfo("workday", company, job_id, key)

    # Ashby: jobs.ashbyhq.com/<co>/<uuid>[/application]
    if host.endswith("ashbyhq.com"):
        company = segs[0] if segs else ""
        job_id = segs[1] if len(segs) >= 2 and re.fullmatch(_UUID, segs[1], re.I) else ""
        return JobUrlInfo("ashby", company, job_id, key)

    # SmartRecruiters: jobs.smartrecruiters.com/<Co>/<id>-<slug>
    if host.endswith("smartrecruiters.com"):
        company = segs[0] if segs else ""
        m = re.match(r"(\d+)", segs[1]) if len(segs) >= 2 else None
        return JobUrlInfo("smartrecruiters", company, m.group(1) if m else "", key)

    return JobUrlInfo("other", _company_from_host(host), "", key)


def _company_from_host(host: str) -> str:
    host = host.split(":")[0]
    if not host or host == "localhost" or host.replace(".", "").isdigit() or ":" in host:
        return ""   # IP address or localhost: no company in it
    labels = [l for l in host.split(".") if l not in {"careers", "jobs", "apply", "boards", "work"}]
    return labels[-2] if len(labels) >= 2 else (labels[0] if labels else "")
