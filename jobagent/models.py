"""Core data types shared by sources, scoring, tailoring and the tracker."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlencode, urlsplit

if TYPE_CHECKING:
    from jobagent.funding import Funding


TRACKING_PARAMS = ("utm_", "ref", "source", "src", "gh_src", "lever-source", "trk")


def posting_url(url: str) -> str | None:
    """Comparable form of a job's own URL, or None when it isn't specific to one posting.

    Tracking parameters are dropped so the same posting matches across boards and days. Placeholders
    seen in the real tracker ("naukri.com", "naukri invite (Gmail)") and a bare careers page match nothing:
    a real posting URL has a scheme and either two path segments or an id-like query value (one with a digit),
    so "linkedin.com/jobs-tracker?stage=applied", also in the tracker, is not a posting either.
    """
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    query = sorted((k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(TRACKING_PARAMS))
    path = "/".join(seg for seg in parts.path.split("/") if seg)
    has_id = any(any(c.isdigit() for c in v) for _, v in query)  # ?gh_jid=123 yes, ?stage=applied no
    if path.count("/") < 1 and not has_id:
        return None
    host = parts.netloc.lower().removeprefix("www.")
    return f"{host}/{path}" + (f"?{urlencode(query)}" if query else "")


@dataclass
class Job:
    source: str
    title: str
    company: str
    url: str
    description: str = ""
    location: str = ""
    remote: bool = False
    tags: list[str] = field(default_factory=list)
    salary_min: float | None = None  # annual, in `currency`
    salary_max: float | None = None
    currency: str = ""
    posted_at: datetime | None = None
    # filled in by the pipeline
    score: float = 0.0
    score_breakdown: dict[str, float] = field(default_factory=dict)
    matched_skills: list[str] = field(default_factory=list)
    funding: Funding | None = None

    @property
    def key(self) -> str:
        """Stable de-dup key: same company + normalised title = same job across boards."""
        norm = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()  # noqa: E731
        return hashlib.sha1(f"{norm(self.company)}|{norm(self.title)}".encode()).hexdigest()[:16]

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", f"{self.company}-{self.title}".lower()).strip("-")[:80]
