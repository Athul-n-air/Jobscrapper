from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from pydantic import BaseModel, field_validator


class JobListing(BaseModel):
    """Normalized job record. Only `source`, `title`, `company`, and `url`
    are required — everything else is optional so that a source dropping or
    renaming a field (a markup/schema change) degrades a single field to
    None instead of throwing the whole record away. See DESIGN.md
    "Resilience"."""

    source: str
    source_id: str | None = None
    title: str
    company: str
    url: str
    location: str | None = None
    tags: list[str] = []
    salary: str | None = None
    posted_at: datetime | None = None
    ingested_at: datetime = datetime.now(timezone.utc)

    @field_validator("title", "company", mode="before")
    @classmethod
    def _coerce_str(cls, v: object) -> str:
        return str(v).strip() if v is not None else ""

    @property
    def id(self) -> str:
        basis = self.source_id or self.url
        return hashlib.sha256(f"{self.source}:{basis}".encode()).hexdigest()[:16]
