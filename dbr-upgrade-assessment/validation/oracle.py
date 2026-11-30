"""Compare an assessment.json against the estate's expected results.

Every expected finding must be reported, at the right file, cell and line, and
any rule finding that wasn't expected fails the job: a false positive counts as
much as a miss.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .estate import JobSpec

FIXTURES = Path(__file__).parent / "fixtures"
MARKER = re.compile(r"(?:#|--|//)\s*expect:\s*(?P<rules>[A-Z]+\d{3}(?:\s+[A-Z]+\d{3})*)\s*$")
_HEADER = re.compile(r"^(?:#|--|//) Databricks notebook source\s*$")
_SEPARATOR = re.compile(r"^(?:#|--|//) COMMAND -+\s*$")
_NOTEBOOK_LANGUAGES = {".py": "PYTHON", ".sql": "SQL", ".scala": "SCALA", ".r": "R"}


@dataclass(frozen=True)
class Fixture:
    relative: str  # path under validation/fixtures, e.g. "etl/ingest_sales.py"
    workspace: str  # path under the workspace fixtures folder; notebooks drop the extension
    notebook: bool
    language: str | None  # notebook language for the import API
    text: str


def load_fixtures(directory: Path = FIXTURES) -> list[Fixture]:
    fixtures = []
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        text = path.read_text(encoding="utf-8")
        relative = path.relative_to(directory).as_posix()
        notebook = bool(_HEADER.match(text.split("\n", 1)[0]))
        workspace = relative[: -len(path.suffix)] if notebook else relative
        language = _NOTEBOOK_LANGUAGES.get(path.suffix.lower()) if notebook else None
        fixtures.append(Fixture(relative, workspace, notebook, language, text))
    return fixtures


def expected_markers(fixture: Fixture) -> Counter:
    """Counter of (rule_id, fixture path, cell, line) for each expect: marker."""
    positions = _positions(fixture)
    expected: Counter = Counter()
    for number, line in enumerate(fixture.text.split("\n"), start=1):
        match = MARKER.search(line)
        if match:
            cell, position = positions[number]
            for rule in match["rules"].split():
                expected[(rule, fixture.relative, cell, position)] += 1
    return expected


def _positions(fixture: Fixture) -> dict[int, tuple[int | None, int]]:
    """Line in the fixture file -> (cell, line within the cell) as the notebook editor shows it."""
    lines = fixture.text.split("\n")
    if not fixture.notebook:
        return {number: (None, number) for number in range(1, len(lines) + 1)}
    positions: dict[int, tuple[int | None, int]] = {}
    cell, current = 1, []

    def flush():
        while current and not current[0][1].strip():
            current.pop(0)
        for position, (number, _) in enumerate(current, start=1):
            positions[number] = (cell, position)

    for number, line in enumerate(lines[1:], start=2):
        if _SEPARATOR.match(line):
            flush()
            cell, current = cell + 1, []
        else:
            current.append((number, line))
    flush()
    return positions


@dataclass
class JobCheck:
    spec: JobSpec
    status: str  # pass | fail | skipped
    readiness: str | None = None
    missing: list[str] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)
    gap_misses: list[str] = field(default_factory=list)
    note: str = ""


def check(
    assessment: dict,
    specs: list[JobSpec],
    root: str,
    *,
    rejected: dict[str, str] | None = None,
    fixtures: list[Fixture] | None = None,
) -> list[JobCheck]:
    fixtures = fixtures if fixtures is not None else load_fixtures()
    rejected = rejected or {}
    by_relative = {fixture.relative: fixture for fixture in fixtures}
    workspace_to_fixture = {f"{root}/fixtures/{f.workspace}": f.relative for f in fixtures}
    jobs = {job["job_name"]: job for job in assessment.get("jobs", [])}
    findings = defaultdict(list)
    for finding in assessment.get("findings", []):
        if finding.get("origin") == "rule":
            findings[finding["job_name"]].append(finding)

    results = []
    for spec in specs:
        if spec.key in rejected:
            status = "skipped" if spec.optional else "fail"
            results.append(JobCheck(spec, status, note=f"workspace refused the job: {rejected[spec.key]}"))
            continue
        job = jobs.get(spec.name)
        if job is None:
            results.append(JobCheck(spec, "fail", note="job missing from the assessment"))
            continue
        expected: Counter = Counter()
        for relative in spec.sources:
            expected += expected_markers(by_relative[relative])
        for rule in spec.config:
            expected[(rule, None, None, None)] += 1
        actual: Counter = Counter()
        for finding in findings[spec.name]:
            path = finding.get("path")
            if path:
                path = workspace_to_fixture.get(_strip_workspace(path), path)
                actual[(finding["rule_id"], path, finding.get("cell"), finding.get("line"))] += 1
            else:
                actual[(finding["rule_id"], None, None, None)] += 1
        gaps = [gap for gap in (job.get("not_analyzed") or "").split("\n") if gap]
        result = JobCheck(
            spec,
            "pass",
            readiness=job.get("readiness"),
            missing=[_label(key) for key in sorted((expected - actual).elements(), key=str)],
            unexpected=[_label(key) for key in sorted((actual - expected).elements(), key=str)],
            gap_misses=[text for text in spec.gaps if not any(text in gap for gap in gaps)],
        )
        if result.missing or result.unexpected or result.gap_misses or result.readiness != spec.readiness:
            result.status = "fail"
        results.append(result)
    return results


def _strip_workspace(path: str) -> str:
    return path[len("/Workspace"):] if path.startswith("/Workspace/") else path


def _label(key: tuple) -> str:
    rule, path, cell, line = key
    if path is None:
        return f"{rule} (configuration)"
    where = f"cell {cell}, line {line}" if cell is not None else f"line {line}"
    return f"{rule} at {path} {where}"


def render(results: list[JobCheck]) -> str:
    lines = []
    for result in results:
        mark = {"pass": "PASS", "fail": "FAIL", "skipped": "SKIP"}[result.status]
        lines.append(f"{mark}  {result.spec.key:<22} {result.spec.description}")
        if result.note:
            lines.append(f"        {result.note}")
        if result.readiness is not None and result.readiness != result.spec.readiness:
            lines.append(f"        readiness: expected '{result.spec.readiness}', got '{result.readiness}'")
        lines += [f"        missing:    {item}" for item in result.missing]
        lines += [f"        unexpected: {item}" for item in result.unexpected]
        lines += [f"        no gap mentioning: {item}" for item in result.gap_misses]
    counts = Counter(result.status for result in results)
    lines.append(
        f"\n{counts['pass']} passed, {counts['fail']} failed, {counts['skipped']} skipped "
        f"(skipped = optional legacy shapes this workspace won't store)"
    )
    return "\n".join(lines)
