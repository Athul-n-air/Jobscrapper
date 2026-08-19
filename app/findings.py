"""
Structured resilience reporting.

The ingestion pipeline never lets a single bad record, a single dead source,
or a single malformed field kill a run. Instead every anomaly becomes a
Finding attached to the run's Report, and the pipeline decides what to do
next (skip the record, fall back to another source, open the circuit)
based on the *pattern* of findings, not a bare try/except swallowing errors.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class Severity(str, Enum):
    INFO = "info"
    WARN = "warn"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass
class Finding:
    severity: Severity
    code: str
    message: str
    source: str
    context: dict[str, Any] = field(default_factory=dict)
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity.value,
            "code": self.code,
            "message": self.message,
            "source": self.source,
            "context": self.context,
            "at": self.at.isoformat(),
        }


@dataclass
class Report:
    run_id: str
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: datetime | None = None
    findings: list[Finding] = field(default_factory=list)
    jobs_ingested: int = 0
    sources_attempted: list[str] = field(default_factory=list)
    sources_succeeded: list[str] = field(default_factory=list)

    def add(self, severity: Severity, code: str, message: str, source: str, **context: Any) -> None:
        self.findings.append(Finding(severity, code, message, source, context))

    def finish(self) -> None:
        self.finished_at = datetime.now(timezone.utc)

    def worst_severity(self) -> Severity | None:
        order = [Severity.CRITICAL, Severity.ERROR, Severity.WARN, Severity.INFO]
        present = {f.severity for f in self.findings}
        for sev in order:
            if sev in present:
                return sev
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "jobs_ingested": self.jobs_ingested,
            "sources_attempted": self.sources_attempted,
            "sources_succeeded": self.sources_succeeded,
            "worst_severity": self.worst_severity().value if self.worst_severity() else None,
            "findings": [f.to_dict() for f in self.findings],
        }
