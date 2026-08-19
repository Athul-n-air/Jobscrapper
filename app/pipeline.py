from __future__ import annotations

import logging
import uuid

import httpx

from app import db
from app.findings import Report, Severity
from app.ingestion.remoteok import RemoteOKSource
from app.ingestion.wwr_rss import WWRRssSource

logger = logging.getLogger("pipeline")

# Both sources run every cycle, each behind its own circuit breaker and rate
# limiter. This is deliberately not "try primary, fall back to secondary" —
# with two independent sources it's more resilient to run both and let a
# tripped circuit on one simply mean fewer jobs that cycle, rather than a
# branch that only gets exercised once the primary is already down. See
# DESIGN.md "Ingestion strategy".
SOURCES = [RemoteOKSource(), WWRRssSource()]

_run_lock_held = False


async def run_ingestion() -> Report:
    global _run_lock_held
    report = Report(run_id=uuid.uuid4().hex[:12])

    if _run_lock_held:
        report.add(
            Severity.WARN,
            "run_already_in_progress",
            "a previous ingestion run is still active; skipping this cycle",
            "pipeline",
        )
        report.finish()
        return report

    _run_lock_held = True
    try:
        async with httpx.AsyncClient() as client:
            all_listings = []
            for source in SOURCES:
                listings = await source.run(client, report)
                all_listings.extend(listings)

        report.jobs_ingested = db.upsert_jobs(all_listings)
        report.finish()
        db.save_run_report(report.to_dict())
        logger.info(
            "ingestion run %s: %d jobs from %s (attempted %s)",
            report.run_id, report.jobs_ingested, report.sources_succeeded, report.sources_attempted,
        )
        return report
    finally:
        _run_lock_held = False


def source_status() -> list[dict]:
    return [
        {"name": s.name, "circuit": s.circuit.status()}
        for s in SOURCES
    ]
