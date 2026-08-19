from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from app import config
from app.models import JobListing

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT,
    tags TEXT,
    salary TEXT,
    posted_at TEXT,
    ingested_at TEXT NOT NULL,
    first_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    jobs_ingested INTEGER,
    report_json TEXT NOT NULL
);
"""


def init_db() -> None:
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def upsert_jobs(listings: list[JobListing]) -> int:
    if not listings:
        return 0
    now = datetime.now().isoformat()
    with get_conn() as conn:
        for job in listings:
            conn.execute(
                """
                INSERT INTO jobs (id, source, source_id, title, company, url, location, tags,
                                   salary, posted_at, ingested_at, first_seen_at)
                VALUES (:id, :source, :source_id, :title, :company, :url, :location, :tags,
                        :salary, :posted_at, :ingested_at, :first_seen_at)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title, company=excluded.company, url=excluded.url,
                    location=excluded.location, tags=excluded.tags, salary=excluded.salary,
                    posted_at=excluded.posted_at, ingested_at=excluded.ingested_at
                """,
                {
                    "id": job.id,
                    "source": job.source,
                    "source_id": job.source_id,
                    "title": job.title,
                    "company": job.company,
                    "url": job.url,
                    "location": job.location,
                    "tags": json.dumps(job.tags),
                    "salary": job.salary,
                    "posted_at": job.posted_at.isoformat() if job.posted_at else None,
                    "ingested_at": job.ingested_at.isoformat(),
                    "first_seen_at": now,
                },
            )
    return len(listings)


def list_jobs(source: str | None = None, q: str | None = None, limit: int = 200) -> list[dict]:
    query = "SELECT * FROM jobs WHERE 1=1"
    params: list[object] = []
    if source:
        query += " AND source = ?"
        params.append(source)
    if q:
        query += " AND (title LIKE ? OR company LIKE ?)"
        like = f"%{q}%"
        params.extend([like, like])
    query += " ORDER BY first_seen_at DESC LIMIT ?"
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(query, params).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["tags"] = json.loads(d["tags"]) if d["tags"] else []
        result.append(d)
    return result


def job_count() -> int:
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


def save_run_report(report_dict: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO runs (run_id, started_at, finished_at, jobs_ingested, report_json)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                finished_at=excluded.finished_at, jobs_ingested=excluded.jobs_ingested,
                report_json=excluded.report_json
            """,
            (
                report_dict["run_id"],
                report_dict["started_at"],
                report_dict["finished_at"],
                report_dict["jobs_ingested"],
                json.dumps(report_dict),
            ),
        )


def latest_run_report() -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT report_json FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
    return json.loads(row["report_json"]) if row else None
