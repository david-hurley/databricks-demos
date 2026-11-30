"""Run the assessment: inventory, deterministic rules, optional LLM review, readiness."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable

from . import __version__
from .api import ApiError
from .inventory import CLUSTER_KINDS, InventoryBuilder, Job, Task
from .llm import LlmReviewer
from .requirements import pip_install_args, requirements_from_pip_args, requirements_from_text
from .rules import (
    Finding,
    Location,
    Severity,
    check_compute,
    check_libraries,
    check_requirement,
    check_source,
    check_task,
    init_script_destination,
)
from .runtimes import RuntimeFacts, Transition, facts_for, facts_for_key, parse_target
from .sources import ANALYZED_LANGUAGES, SourceCollector, SourceFile, origin_of

READINESS_ORDER = ("blocked", "needs changes", "review", "no issues found", "not assessed")
_UNREAD_SOURCE_TASKS = {
    "notebook", "python_file", "sql_file", "wheel", "jar", "spark_submit", "dbt", "unknown",
}


@dataclass
class AssessmentConfig:
    target: str = "16.4"
    job_ids: list[int] = field(default_factory=list)
    name_contains: str | None = None
    max_jobs: int = 200
    include_run_history: bool = True
    llm_endpoint: str | None = None
    llm_max_chars: int = 150_000


@dataclass
class JobAssessment:
    job: Job
    findings: list[Finding] = field(default_factory=list)
    analyzed_sources: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    cluster_tasks: int = 0  # tasks on classic compute, the ones a runtime upgrade affects
    assessed_tasks: int = 0
    error: str | None = None
    llm_reviewed: bool = False

    @property
    def counts(self) -> dict[str, int]:
        counts = {severity.label: 0 for severity in Severity}
        for finding in self.findings:
            counts[finding.severity.label] += 1
        return counts

    @property
    def readiness(self) -> str:
        if self.error:
            return "not assessed"
        worst = max((finding.severity for finding in self.findings), default=None)
        if worst is None or worst == Severity.INFO:
            # Unread code can't count as clean: every cluster task must have been read.
            complete = self.assessed_tasks and self.assessed_tasks >= self.cluster_tasks
            return "no issues found" if complete else "not assessed"
        if worst == Severity.BLOCKER:
            return "blocked"
        if worst == Severity.HIGH:
            return "needs changes"
        return "review"


@dataclass
class AssessmentResult:
    run_id: str
    started_at: datetime
    target: RuntimeFacts
    tool_version: str = __version__
    baseline: dict | None = None
    jobs: list[JobAssessment] = field(default_factory=list)
    llm_status: str = "disabled"
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    finished_at: datetime | None = None

    @property
    def findings(self) -> list[Finding]:
        return [finding for job in self.jobs for finding in job.findings]


def run_assessment(
    api,
    config: AssessmentConfig,
    *,
    baseline: dict | None = None,
    log: Callable[[str], None] = print,
) -> AssessmentResult:
    if config.max_jobs < 0:
        raise ValueError("max_jobs must be zero (unlimited) or a positive integer")
    target = facts_for(parse_target(config.target))
    result = AssessmentResult(
        run_id=uuid.uuid4().hex[:12],
        started_at=datetime.now(timezone.utc),
        target=target,
        baseline=baseline,
    )
    reviewer = None
    if config.llm_endpoint:
        reviewer = LlmReviewer(api, config.llm_endpoint, max_chars=config.llm_max_chars)
        problem = reviewer.check_available()
        if problem:
            result.llm_status = f"skipped: {problem}"
            log(f"LLM review {result.llm_status}; continuing with rules only")
            reviewer = None
        else:
            result.llm_status = f"enabled ({config.llm_endpoint})"

    inventory = InventoryBuilder(api, include_run_history=config.include_run_history)
    collector = SourceCollector(api)
    raw_jobs = _select_jobs(api, inventory, config, result)
    log(f"Assessing {len(raw_jobs)} job(s) for DBR {target.label}")
    for position, raw in enumerate(raw_jobs, start=1):
        name = (raw.get("settings") or {}).get("name", raw.get("job_id"))
        log(f"[{position}/{len(raw_jobs)}] {name}")
        try:
            assessment = assess_job(raw, inventory, collector, target, reviewer)
        except Exception as error:  # one unexpected job shape must not end the whole run
            assessment = _not_assessed(raw, f"assessment failed ({type(error).__name__}: {error})")
            log(f"  {assessment.error}")
        result.jobs.append(assessment)
    result.finished_at = datetime.now(timezone.utc)
    return result


def _select_jobs(api, inventory: InventoryBuilder, config: AssessmentConfig, result: AssessmentResult) -> list[dict]:
    if config.job_ids:
        selected = []
        for job_id in config.job_ids:
            try:
                selected.append(api.get_job(job_id))
            except ApiError as error:
                result.errors.append(f"job {job_id}: could not be read ({error.short})")
        return selected
    limit = config.max_jobs
    try:
        # One past the limit, to tell whether the limit cut the list short.
        selected = list(inventory.select_jobs(config.name_contains, limit + 1 if limit else None))
    except ApiError as error:
        result.errors.append(f"could not list jobs: {error}")
        return []
    if limit and len(selected) > limit:
        result.notes.append(f"Only the first {limit} jobs were assessed; raise max_jobs to include the rest.")
    return selected[:limit] if limit else selected


def assess_job(
    raw: dict,
    inventory: InventoryBuilder,
    collector: SourceCollector,
    target: RuntimeFacts,
    reviewer: LlmReviewer | None = None,
) -> JobAssessment:
    try:
        job = inventory.build(raw)
    except ApiError as error:
        return _not_assessed(raw, f"could not read the job ({error.short})")

    assessment = JobAssessment(job)
    seen: dict[tuple, int] = {}  # finding key -> its index in assessment.findings
    sources: dict[str, SourceFile] = {}
    transitions: list[Transition] = []
    ansi_disabled_everywhere = True

    def add(findings: Iterable[Finding], task: Task) -> None:
        for finding in findings:
            finding.job_id, finding.job_name, finding.task_key = job.job_id, job.name, task.key
            key = (finding.rule_id, finding.location.label(), finding.snippet, finding.title)
            if key not in seen:
                seen[key] = len(assessment.findings)
                assessment.findings.append(finding)
            elif finding.severity > assessment.findings[seen[key]].severity:
                # Shared code on a stricter cluster (for example ANSI on) keeps the higher severity.
                assessment.findings[seen[key]] = finding

    for task in job.tasks:
        transition = Transition(_current_facts(task), target)
        task_findings, gaps = check_task(task, transition)
        assessment.gaps.extend(gaps)
        compute = task.compute
        # Serverless, warehouse and pipeline compute aren't part of a cluster runtime upgrade.
        if compute is None or compute.kind not in CLUSTER_KINDS:
            continue
        assessment.cluster_tasks += 1
        add(task_findings, task)
        transitions.append(transition)
        ansi_disabled_everywhere = ansi_disabled_everywhere and compute.ansi_disabled
        add(check_compute(compute, transition), task)
        add(check_libraries(task.libraries, transition, f"task {task.key} libraries"), task)
        add(check_libraries(compute.libraries, transition, f"{compute.label} libraries"), task)
        files, code_read = _task_sources(task, collector, assessment.gaps)
        if code_read:
            assessment.assessed_tasks += 1
        for source in files:
            sources.setdefault(source.path, source)
            add(check_source(source, transition, ansi_disabled=compute.ansi_disabled), task)
            add(pin_findings(source, transition), task)

    assessment.analyzed_sources = sorted(sources)
    if reviewer is not None and sources and transitions:
        try:
            reviewed = reviewer.review(
                job.name, _oldest(transitions), list(sources.values()), assessment.findings,
                ansi_disabled=ansi_disabled_everywhere,
            )
        except Exception as error:  # the review is optional; keep the rule findings
            assessment.gaps.append(f"LLM review failed: {error}")
        else:
            assessment.llm_reviewed = True
            for finding in reviewed:
                finding.job_id, finding.job_name = job.job_id, job.name
                assessment.findings.append(finding)
    assessment.gaps = list(dict.fromkeys(assessment.gaps))
    assessment.findings.sort(
        key=lambda f: (-int(f.severity), f.task_key or "", f.location.label(), f.rule_id)
    )
    return assessment


def _not_assessed(raw: dict, reason: str) -> JobAssessment:
    settings = raw.get("settings") or {}
    stub = Job(raw.get("job_id"), settings.get("name", "?"), raw.get("creator_user_name"), [])
    return JobAssessment(stub, error=reason)


def _current_facts(task: Task) -> RuntimeFacts | None:
    if task.compute is None or task.compute.kind not in CLUSTER_KINDS:
        return None
    return facts_for_key(task.compute.runtime)


def _oldest(transitions: list[Transition]) -> Transition:
    known = [transition for transition in transitions if transition.source is not None]
    return min(known, key=lambda t: t.source.version) if known else transitions[0]


def _task_sources(
    task: Task, collector: SourceCollector, gaps: list[str]
) -> tuple[list[SourceFile], bool]:
    """The task's code and dependencies, and whether all relevant code was analyzed."""
    files: list[SourceFile] = []
    code_read = task.source is None and task.type not in _UNREAD_SOURCE_TASKS
    if task.source and task.source.origin != "git":
        collected = collector.collect(task.source.path, task.source.origin, task.source.kind)
        files.extend(collected.files)
        gaps.extend(collected.gaps)
        code_read = bool(collected.files) and not collected.gaps
    supporting_code_read = True
    singles: list[tuple[str, str, str]] = []
    for library in [*task.libraries, *task.compute.libraries]:
        if "requirements" in library:
            path = str(library["requirements"])
            singles.append((path, origin_of(path), "requirements"))
        for artifact in ("whl", "jar", "egg"):
            if artifact in library:
                gaps.append(f"{library[artifact]}: binary library code is not analyzed")
                supporting_code_read = False
    for script in task.compute.init_scripts:
        kind, destination = init_script_destination(script)
        if destination and kind in ("workspace", "dbfs"):
            singles.append((destination, kind, "init_script"))
        elif destination:
            gaps.append(f"{destination}: {kind} init script is not analyzed")
            supporting_code_read = False
    for path, origin, kind in singles:
        loaded = collector.load(path, origin, kind)
        if isinstance(loaded, str):
            gaps.append(loaded)
            supporting_code_read = False
        else:
            files.append(loaded)
            if loaded.truncated:
                gaps.append(f"{path}: only the first {collector.max_bytes} bytes were analyzed")
                supporting_code_read = False
    return files, code_read and supporting_code_read


def pin_findings(source: SourceFile, transition: Transition) -> list[Finding]:
    """Version pins in a requirements file or in pip install commands in the code."""
    findings: list[Finding] = []
    if source.kind == "requirements":
        for number, requirement in requirements_from_text(source.text):
            location = Location(path=source.path, line=number, file_line=number)
            finding = check_requirement(requirement, transition, location)
            if finding:
                findings.append(finding)
        return findings
    for cell in source.cells():
        if cell.language not in ANALYZED_LANGUAGES:  # Markdown can mention pip commands
            continue
        for line in cell.lines:
            text = line.text.strip()
            # %pip works in notebooks of every language; other pip commands are Python or shell.
            if text.startswith("#") or not (cell.language in ("python", "shell") or text.startswith("%pip")):
                continue
            args = pip_install_args(line.text)
            if not args:
                continue
            location = Location(
                path=source.path,
                cell=cell.index if source.is_notebook else None,
                line=line.cell_line if source.is_notebook else line.number,
                file_line=line.number,
            )
            for requirement in requirements_from_pip_args(args):
                finding = check_requirement(requirement, transition, location)
                if finding:
                    findings.append(finding)
    return findings
