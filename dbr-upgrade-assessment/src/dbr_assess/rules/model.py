"""Findings and their severities."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum


class Severity(IntEnum):
    INFO = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    BLOCKER = 4

    @property
    def label(self) -> str:
        return self.name.lower()

    @classmethod
    def from_label(cls, text: str | None, default: "Severity" = None) -> "Severity":
        try:
            return cls[str(text).strip().upper()]
        except KeyError:
            return default if default is not None else cls.MEDIUM


@dataclass(frozen=True)
class Location:
    path: str | None = None
    cell: int | None = None  # notebooks only
    line: int | None = None  # line within the cell for notebooks, within the file otherwise
    file_line: int | None = None  # line in the exported source file
    resource: str | None = None  # non-file locations, e.g. "job cluster 'main'"

    def label(self) -> str:
        if self.path:
            parts = [self.path]
            if self.cell is not None:
                parts.append(f"cell {self.cell}")
            if self.line is not None:
                parts.append(f"line {self.line}")
            return ", ".join(parts)
        return self.resource or ""


@dataclass
class Finding:
    rule_id: str
    severity: Severity
    category: str
    title: str
    detail: str
    fix: str = ""
    confidence: str = "medium"  # high | medium | low
    reference: str = ""
    origin: str = "rule"  # rule | llm
    location: Location = field(default_factory=Location)
    snippet: str = ""
    job_id: int | None = None
    job_name: str | None = None
    task_key: str | None = None

    def to_record(self) -> dict:
        return {
            "job_id": self.job_id,
            "job_name": self.job_name,
            "task_key": self.task_key,
            "rule_id": self.rule_id,
            "origin": self.origin,
            "severity": self.severity.label,
            "severity_rank": int(self.severity),
            "category": self.category,
            "title": self.title,
            "detail": self.detail,
            "fix": self.fix,
            "confidence": self.confidence,
            "reference": self.reference,
            "path": self.location.path,
            "cell": self.location.cell,
            "line": self.location.line,
            "file_line": self.location.file_line,
            "resource": self.location.resource,
            "location": self.location.label(),
            "snippet": self.snippet,
        }
