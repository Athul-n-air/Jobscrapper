from __future__ import annotations

from typing import Any

import httpx
import pytest

from app import config, db, pipeline
from app.findings import Report
from app.ingestion.base import SourceClient
from app.models import JobListing


class WorkingSource(SourceClient):
    name = "working"

    async def fetch_raw(self, client: httpx.AsyncClient, report: Report) -> Any:
        return {"ok": True}

    def parse(self, raw: Any, report: Report) -> list[JobListing]:
        return [JobListing(source=self.name, source_id="1", title="Engineer", company="Acme", url="https://x/1")]


class DownSource(SourceClient):
    name = "down"

    async def fetch_raw(self, client: httpx.AsyncClient, report: Report) -> Any:
        raise ConnectionError("simulated: source is blocking us")

    def parse(self, raw: Any, report: Report) -> list[JobListing]:
        raise AssertionError("parse should never be called if fetch_raw failed")


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "test.sqlite3"))
    db.init_db()
    return config.DB_PATH


async def test_one_source_down_does_not_block_the_other(isolated_db, monkeypatch):
    monkeypatch.setattr(pipeline, "SOURCES", [DownSource(), WorkingSource()])

    report = await pipeline.run_ingestion()

    assert report.jobs_ingested == 1
    assert "working" in report.sources_succeeded
    assert "down" not in report.sources_succeeded
    assert any(f.source == "down" and f.code == "source_unreachable" for f in report.findings)
    assert db.job_count() == 1


async def test_down_source_trips_its_own_circuit_breaker(isolated_db, monkeypatch):
    down = DownSource()
    monkeypatch.setattr(pipeline, "SOURCES", [down, WorkingSource()])
    down.circuit.failure_threshold = 1

    await pipeline.run_ingestion()

    assert down.circuit.state.value == "open"


async def test_concurrent_run_is_skipped_not_queued(isolated_db, monkeypatch):
    monkeypatch.setattr(pipeline, "SOURCES", [WorkingSource()])
    pipeline._run_lock_held = True
    try:
        report = await pipeline.run_ingestion()
        assert report.jobs_ingested == 0
        assert any(f.code == "run_already_in_progress" for f in report.findings)
    finally:
        pipeline._run_lock_held = False
