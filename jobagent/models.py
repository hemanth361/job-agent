"""Core data types shared by sources, scoring, tailoring and the tracker."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from jobagent.funding import Funding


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
