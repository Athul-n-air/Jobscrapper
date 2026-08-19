from __future__ import annotations

from datetime import datetime, timezone
from time import mktime
from typing import Any

import feedparser
import httpx

from app.findings import Report, Severity
from app.ingestion.base import SourceClient, fetch_with_retry
from app.models import JobListing

FEED_URL = "https://weworkremotely.com/remote-jobs.rss"


class WWRRssSource(SourceClient):
    """We Work Remotely's public RSS feed — the second, independent source.
    Different transport (XML vs JSON), different failure modes, so it
    genuinely covers the pipeline when RemoteOK is degraded rather than
    just being a second copy of the same risk."""

    name = "weworkremotely"

    async def fetch_raw(self, client: httpx.AsyncClient, report: Report) -> Any:
        response = await fetch_with_retry(client, FEED_URL, report, self.name)
        return response.text

    def parse(self, raw: Any, report: Report) -> list[JobListing]:
        parsed = feedparser.parse(raw)
        if parsed.bozo:
            report.add(Severity.ERROR, "malformed_feed",
                       f"feed did not parse cleanly: {parsed.bozo_exception}", self.name)
        if not parsed.entries:
            return []

        listings: list[JobListing] = []
        for entry in parsed.entries:
            try:
                title = getattr(entry, "title", "") or ""
                link = getattr(entry, "link", "") or ""
                if not title.strip() and not link.strip():
                    # feedparser recovers a best-effort empty entry from
                    # truncated/malformed XML instead of raising — nothing
                    # usable here, and the bozo finding above already
                    # flagged the malformed feed itself.
                    continue
                # WWR encodes "Company: Position" in <title> — no dedicated
                # <company> element. If a listing ever omits the separator
                # (a markup change), fall back to the whole title as the
                # position rather than dropping the record.
                if ": " in title:
                    company, _, position = title.partition(": ")
                else:
                    company, position = "Unknown", title
                    report.add(Severity.INFO, "title_format_unexpected",
                               f"no ': ' separator in title {title!r}", self.name)

                posted_at = None
                if getattr(entry, "published_parsed", None):
                    posted_at = datetime.fromtimestamp(mktime(entry.published_parsed), tz=timezone.utc)

                region = getattr(entry, "region", None)
                job_type = getattr(entry, "type", None)
                category = getattr(entry, "category", None)
                tags = [t for t in (job_type, category) if t]

                listings.append(JobListing(
                    source=self.name,
                    source_id=getattr(entry, "id", None) or getattr(entry, "link", None),
                    title=position.strip() or "Untitled",
                    company=company.strip() or "Unknown",
                    url=getattr(entry, "link", ""),
                    location=region or None,
                    tags=tags,
                    salary=None,
                    posted_at=posted_at,
                    ingested_at=datetime.now(timezone.utc),
                ))
            except Exception as exc:  # noqa: BLE001 - one bad entry must not drop the batch
                report.add(Severity.WARN, "record_skipped",
                           f"could not normalize entry: {exc}", self.name)
        return listings
