from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import ftfy
import httpx

from app.findings import Report, Severity
from app.ingestion.base import SourceClient, fetch_with_retry
from app.models import JobListing

API_URL = "https://remoteok.com/api"


class RemoteOKSource(SourceClient):
    """RemoteOK's public JSON endpoint. No auth, explicitly meant to be
    machine-readable (the first array element is their own terms-of-use
    blurb, not a listing) — this is the "public job-board API" the scope
    guardrail asks for."""

    name = "remoteok"

    async def fetch_raw(self, client: httpx.AsyncClient, report: Report) -> Any:
        response = await fetch_with_retry(client, API_URL, report, self.name)
        # RemoteOK's JSON responses don't always declare a charset, and
        # httpx's encoding sniffer can misdetect on content mixing many
        # languages. JSON is UTF-8 by spec, so decode explicitly instead of
        # trusting the guess.
        return json.loads(response.content.decode("utf-8"))

    def parse(self, raw: Any, report: Report) -> list[JobListing]:
        if not isinstance(raw, list):
            report.add(Severity.CRITICAL, "unexpected_shape",
                       f"expected a JSON array, got {type(raw).__name__}", self.name)
            return []

        listings: list[JobListing] = []
        mojibake_repairs = 0
        for item in raw:
            # First element is RemoteOK's ToS/legal notice, not a job — it has
            # no "id" field. This is exactly the kind of undocumented shape
            # quirk that would otherwise silently corrupt a naive parser.
            if not isinstance(item, dict) or "id" not in item:
                continue
            try:
                posted_at = None
                if item.get("date"):
                    try:
                        posted_at = datetime.fromisoformat(item["date"].replace("Z", "+00:00"))
                    except ValueError:
                        report.add(Severity.INFO, "date_parse_failed",
                                   f"could not parse date {item.get('date')!r}", self.name,
                                   job_id=item.get("id"))

                title, t_fixed = _clean(item.get("position") or item.get("title") or "Untitled")
                company, c_fixed = _clean(item.get("company") or "Unknown")
                location, l_fixed = _clean(item.get("location") or None)
                if t_fixed or c_fixed or l_fixed:
                    mojibake_repairs += 1

                listings.append(JobListing(
                    source=self.name,
                    source_id=str(item["id"]),
                    title=title,
                    company=company,
                    url=item.get("url") or f"https://remoteok.com/remote-jobs/{item['id']}",
                    location=location,
                    tags=item.get("tags") or [],
                    salary=_format_salary(item),
                    posted_at=posted_at,
                    ingested_at=datetime.now(timezone.utc),
                ))
            except Exception as exc:  # noqa: BLE001 - one bad record must not drop the batch
                report.add(Severity.WARN, "record_skipped",
                           f"could not normalize record: {exc}", self.name,
                           job_id=item.get("id"))

        if mojibake_repairs:
            report.add(Severity.INFO, "encoding_repaired",
                       f"repaired mangled (double-encoded) UTF-8 text on {mojibake_repairs} record(s) "
                       "— a known RemoteOK upstream data-quality issue, not ours", self.name,
                       count=mojibake_repairs)
        return listings


def _clean(text: str | None) -> tuple[str | None, bool]:
    """Repair mojibake (RemoteOK occasionally serves double-encoded UTF-8
    for non-Latin company/location names). Returns (text, was_fixed)."""
    if not text:
        return text, False
    fixed = ftfy.fix_text(text)
    return fixed, fixed != text


def _format_salary(item: dict) -> str | None:
    lo, hi = item.get("salary_min"), item.get("salary_max")
    if lo and hi:
        return f"${lo:,} - ${hi:,}"
    if lo:
        return f"${lo:,}+"
    return None
