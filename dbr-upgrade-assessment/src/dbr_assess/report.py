"""Assessment output: Markdown, HTML, JSON, and local report files."""

from __future__ import annotations

import html
import json
import os
from collections import Counter

from .assess import READINESS_ORDER, AssessmentResult, JobAssessment
from .baseline import baseline_differences, baseline_summary
from .rules.model import Severity

DISCLAIMER = (
    "Static analysis only: no job was run. A job with no findings matched no known upgrade "
    "pattern; that is not proof it works on the target runtime. Review each finding and test "
    "the jobs on the target runtime before switching."
)
SEVERITIES = sorted(Severity, reverse=True)


# -- records ------------------------------------------------------------------

def run_record(result: AssessmentResult) -> dict:
    return {
        "run_id": result.run_id,
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "target": result.target.label,
        "tool_version": result.tool_version,
        "assessed_on": baseline_summary(result.baseline),
        "job_count": len(result.jobs),
        "llm_status": result.llm_status,
        "errors": "\n".join(result.errors),
        "notes": "\n".join(result.notes),
    }


def job_record(result: AssessmentResult, assessment: JobAssessment) -> dict:
    counts = assessment.counts
    health = assessment.job.health
    return {
        "run_id": result.run_id,
        "assessed_at": result.started_at,
        "target": result.target.label,
        "job_id": assessment.job.job_id,
        "job_name": assessment.job.name,
        "creator": assessment.job.creator,
        "readiness": assessment.readiness,
        "current_runtimes": ", ".join(assessment.job.runtimes),
        "tasks": len(assessment.job.tasks),
        "tasks_assessed": assessment.assessed_tasks,
        **{severity.label: counts[severity.label] for severity in SEVERITIES},
        "last_run_state": health.last if health else None,
        "failing_now": health.failing if health else None,
        "analyzed_sources": len(assessment.analyzed_sources),
        "not_analyzed": "\n".join(assessment.gaps),
        "llm_reviewed": assessment.llm_reviewed,
        "error": assessment.error,
    }


def finding_records(result: AssessmentResult) -> list[dict]:
    return [
        {
            "run_id": result.run_id,
            "assessed_at": result.started_at,
            "target": result.target.label,
            **finding.to_record(),
        }
        for finding in result.findings
    ]


def readiness_counts(result: AssessmentResult) -> dict[str, int]:
    counts = Counter(job.readiness for job in result.jobs)
    return {state: counts.get(state, 0) for state in READINESS_ORDER}


def _sorted_jobs(result: AssessmentResult) -> list[JobAssessment]:
    return sorted(
        result.jobs, key=lambda job: (READINESS_ORDER.index(job.readiness), job.job.name.lower())
    )


def to_json(result: AssessmentResult) -> str:
    return json.dumps(
        {
            "run": run_record(result),
            "baseline": result.baseline,
            "jobs": [job_record(result, job) for job in _sorted_jobs(result)],
            "findings": finding_records(result),
        },
        indent=2,
        default=str,
    )


# -- Markdown -----------------------------------------------------------------

def cluster_findings(result: AssessmentResult) -> list[tuple[str, list, list[str]]]:
    """Findings on all-purpose clusters, once per cluster, with the jobs that use each cluster."""
    clusters: dict[str, dict] = {}
    for job in result.jobs:
        for finding in job.findings:
            resource = finding.location.resource or ""
            if finding.location.path or not resource.startswith("all-purpose cluster"):
                continue
            entry = clusters.setdefault(resource.removesuffix(" libraries"), {"findings": {}, "jobs": {}})
            entry["findings"].setdefault((finding.rule_id, finding.title, finding.snippet), finding)
            entry["jobs"][job.job.job_id] = job.job.name
    return [
        (
            label,
            sorted(entry["findings"].values(), key=lambda f: (-int(f.severity), f.rule_id, f.snippet)),
            list(entry["jobs"].values()),
        )
        for label, entry in sorted(clusters.items())
    ]


_CLUSTERS_NOTE = (
    "Findings on all-purpose clusters, listed once per cluster. They also count toward each job "
    "that uses the cluster."
)


def _md(text) -> str:
    """Text for a Markdown table cell: HTML-escaped (so a job named '<etl>' shows), one line."""
    escaped = html.escape(str(text if text is not None else ""), quote=False)
    return escaped.replace("|", "\\|").replace("\n", " ")


def _md_code(text: str) -> str:
    # Double backticks let a snippet hold single ones, e.g. SQL `db`.`table` names.
    return f"`` {text} ``".replace("|", "\\|")


def to_markdown(result: AssessmentResult) -> str:
    lines = [
        f"# Runtime upgrade assessment: DBR {result.target.label}",
        "",
        f"Run `{result.run_id}`, {result.started_at:%Y-%m-%d %H:%M} UTC, "
        f"dbr-assess {result.tool_version}",
        "",
        f"- **Target:** {result.target.describe()}",
        f"- **Assessed from:** {baseline_summary(result.baseline)}",
        f"- **LLM review:** {result.llm_status}",
        "",
        f"> {DISCLAIMER}",
        "",
    ]
    for note in [*result.notes, *(f"{difference}." for difference in baseline_differences(result.baseline))]:
        lines.append(f"> Note: {_md(note)}")
    lines += ["## Summary", "", "| Readiness | Jobs |", "| :-- | --: |"]
    lines += [f"| {state} | {count} |" for state, count in readiness_counts(result).items()]
    severity_counts = Counter(finding.severity for finding in result.findings)
    lines += ["", "| Severity | Findings |", "| :-- | --: |"]
    lines += [f"| {severity.label} | {severity_counts.get(severity, 0)} |" for severity in SEVERITIES]
    lines += [
        "", "## Jobs", "",
        "| Job | Current runtime | Readiness | Blocker | High | Medium | Low | Last run | Not analyzed |",
        "| :-- | :-- | :-- | --: | --: | --: | --: | :-- | --: |",
    ]
    for job in _sorted_jobs(result):
        counts = job.counts
        health = job.job.health
        lines.append(
            f"| [{_md(job.job.name)}](#job-{job.job.job_id}) ({job.job.job_id}) "
            f"| {_md(', '.join(job.job.runtimes) or '-')} | {job.readiness} "
            f"| {counts['blocker']} | {counts['high']} | {counts['medium']} | {counts['low']} "
            f"| {_md(health.last if health and health.last else '-')} | {len(job.gaps)} |"
        )
    clusters = cluster_findings(result)
    if clusters:
        lines += ["", "## Clusters", "", _CLUSTERS_NOTE]
        for label, findings, jobs in clusters:
            lines += [
                "", f"### {_md(label)}", "", f"Used by: {_md(', '.join(jobs))}", "",
                "| Severity | Rule | Where | Issue | Fix |", "| :-- | :-- | :-- | :-- | :-- |",
            ]
            for finding in findings:
                where = _md(finding.location.label())
                if finding.snippet:
                    where = f"{where}: {_md_code(finding.snippet[:120])}"
                lines.append(
                    f"| {finding.severity.label} | {finding.rule_id} | {where} "
                    f"| **{_md(finding.title)}**. {_md(finding.detail)} | {_md(finding.fix)} |"
                )
    lines += ["", "## Job details"]
    for job in _sorted_jobs(result):
        lines += _markdown_job(job)
    if result.errors:
        lines += ["", "## Errors", ""] + [f"- {_md(error)}" for error in result.errors]
    return "\n".join(lines) + "\n"


def _markdown_job(job: JobAssessment) -> list[str]:
    health = job.job.health
    lines = [
        "",
        f'### <a id="job-{job.job.job_id}"></a>{_md(job.job.name)} (job {job.job.job_id})',
        "",
        f"Readiness: **{job.readiness}**. Current runtime: {', '.join(job.job.runtimes) or 'unknown'}. "
        f"Tasks assessed: {job.assessed_tasks} of {job.cluster_tasks}."
        + (f" Recent runs: {', '.join(health.states)}." if health and health.states else ""),
    ]
    if health and health.failing:
        lines.append(
            "\n> This job's latest run did not succeed on its current runtime, so some failures "
            "after an upgrade may not be caused by it."
        )
    if job.error:
        lines += ["", f"Error: {_md(job.error)}"]
    if job.findings:
        lines += [
            "", "| Severity | Rule | Task | Where | Issue | Fix | Confidence |",
            "| :-- | :-- | :-- | :-- | :-- | :-- | :-- |",
        ]
        for finding in job.findings:
            where = _md(finding.location.label())
            if finding.snippet:
                code = _md_code(finding.snippet[:120])
                where = f"{where}: {code}" if where else code
            issue = f"**{_md(finding.title)}**. {_md(finding.detail)}"
            if finding.reference:
                issue += f" [ref]({finding.reference})"
            lines.append(
                f"| {finding.severity.label} | {finding.rule_id} | {_md(finding.task_key or '-')} "
                f"| {where} | {issue} | {_md(finding.fix)} | {finding.confidence} |"
            )
    if job.gaps:
        lines += ["", "Not analyzed:"] + [f"- {_md(gap)}" for gap in job.gaps]
    return lines


# -- HTML -----------------------------------------------------------------------

_COLORS = {
    "blocker": "#b42318", "high": "#c4320a", "medium": "#b54708", "low": "#475467",
    "info": "#667085", "blocked": "#b42318", "needs changes": "#c4320a", "review": "#b54708",
    "no issues found": "#067647", "not assessed": "#667085",
}
_STYLE = """
<style>
.ba{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;font-size:13px;color:#101828}
.ba table{border-collapse:collapse;margin:8px 0 16px}
.ba th,.ba td{border:1px solid #d0d5dd;padding:4px 8px;text-align:left;vertical-align:top}
.ba th{background:#f2f4f7}
.ba .tag{color:#fff;border-radius:4px;padding:1px 6px;font-size:12px;white-space:nowrap}
.ba code{background:#f2f4f7;padding:0 3px;border-radius:3px}
.ba .note{background:#fffaeb;border-left:3px solid #b54708;padding:6px 10px;margin:8px 0}
.ba details{margin:6px 0}
.ba summary{cursor:pointer;font-weight:600}
</style>
"""


def _e(text) -> str:
    return html.escape(str(text if text is not None else ""))


def _tag(label: str) -> str:
    return f'<span class="tag" style="background:{_COLORS.get(label, "#667085")}">{_e(label)}</span>'


def to_html(result: AssessmentResult) -> str:
    parts = [
        _STYLE, '<div class="ba">',
        f"<h2>Runtime upgrade assessment: DBR {_e(result.target.label)}</h2>",
        f"<p>Run <code>{_e(result.run_id)}</code>, {result.started_at:%Y-%m-%d %H:%M} UTC, "
        f"dbr-assess {_e(result.tool_version)}</p>",
        "<ul>",
        f"<li><b>Target:</b> {_e(result.target.describe())}</li>",
        f"<li><b>Assessed from:</b> {_e(baseline_summary(result.baseline))}</li>",
        f"<li><b>LLM review:</b> {_e(result.llm_status)}</li>",
        "</ul>",
        f'<div class="note">{_e(DISCLAIMER)}</div>',
    ]
    for note in [*result.notes, *(f"{difference}." for difference in baseline_differences(result.baseline))]:
        parts.append(f'<div class="note">{_e(note)}</div>')
    parts.append("<h3>Summary</h3><table><tr><th>Readiness</th><th>Jobs</th></tr>")
    for state, count in readiness_counts(result).items():
        parts.append(f"<tr><td>{_tag(state)}</td><td>{count}</td></tr>")
    parts.append("</table>")
    parts.append(
        "<h3>Jobs</h3><table><tr><th>Job</th><th>Current runtime</th><th>Readiness</th>"
        "<th>Blocker</th><th>High</th><th>Medium</th><th>Low</th><th>Last run</th>"
        "<th>Not analyzed</th></tr>"
    )
    for job in _sorted_jobs(result):
        counts = job.counts
        health = job.job.health
        parts.append(
            f"<tr><td>{_e(job.job.name)} ({job.job.job_id})</td>"
            f"<td>{_e(', '.join(job.job.runtimes) or '-')}</td><td>{_tag(job.readiness)}</td>"
            f"<td>{counts['blocker']}</td><td>{counts['high']}</td><td>{counts['medium']}</td>"
            f"<td>{counts['low']}</td><td>{_e(health.last if health and health.last else '-')}</td>"
            f"<td>{len(job.gaps)}</td></tr>"
        )
    parts.append("</table>")
    clusters = cluster_findings(result)
    if clusters:
        parts.append(f"<h3>Clusters</h3><p>{_e(_CLUSTERS_NOTE)}</p>")
        for label, findings, jobs in clusters:
            parts.append(
                f"<details><summary>{_e(label)} <span style='font-weight:400'>{len(findings)} "
                f"finding(s), used by {len(jobs)} job(s)</span></summary>"
                f"<p>Used by: {_e(', '.join(jobs))}</p>"
                "<table><tr><th>Severity</th><th>Rule</th><th>Where</th><th>Issue</th><th>Fix</th></tr>"
            )
            for finding in findings:
                where = _e(finding.location.label())
                if finding.snippet:
                    where += f": <code>{_e(finding.snippet[:120])}</code>"
                parts.append(
                    f"<tr><td>{_tag(finding.severity.label)}</td><td>{_e(finding.rule_id)}</td>"
                    f"<td>{where}</td><td><b>{_e(finding.title)}</b>. {_e(finding.detail)}</td>"
                    f"<td>{_e(finding.fix)}</td></tr>"
                )
            parts.append("</table></details>")
    parts.append("<h3>Job details</h3>")
    for job in _sorted_jobs(result):
        parts.append(_html_job(job))
    if result.errors:
        parts.append("<h3>Errors</h3><ul>" + "".join(f"<li>{_e(e)}</li>" for e in result.errors) + "</ul>")
    parts.append("</div>")
    return "\n".join(parts)


def _html_job(job: JobAssessment) -> str:
    health = job.job.health
    counts = job.counts
    summary = (
        f"{_e(job.job.name)} (job {job.job.job_id}) {_tag(job.readiness)} "
        f"<span style='font-weight:400'>{counts['blocker']} blocker, {counts['high']} high, "
        f"{counts['medium']} medium, {counts['low']} low</span>"
    )
    parts = [f"<details><summary>{summary}</summary>"]
    parts.append(
        f"<p>Current runtime: {_e(', '.join(job.job.runtimes) or 'unknown')}. "
        f"Tasks assessed: {job.assessed_tasks} of {job.cluster_tasks}."
        + (f" Recent runs: {_e(', '.join(health.states))}." if health and health.states else "")
        + "</p>"
    )
    if health and health.failing:
        parts.append(
            '<div class="note">The latest run did not succeed on the current runtime, so some '
            "failures after an upgrade may not be caused by it.</div>"
        )
    if job.error:
        parts.append(f"<p>Error: {_e(job.error)}</p>")
    if job.findings:
        parts.append(
            "<table><tr><th>Severity</th><th>Rule</th><th>Task</th><th>Where</th><th>Issue</th>"
            "<th>Fix</th><th>Confidence</th></tr>"
        )
        for finding in job.findings:
            where = _e(finding.location.label())
            if finding.snippet:
                where += f"<br><code>{_e(finding.snippet[:160])}</code>"
            reference = (
                f' <a href="{_e(finding.reference)}" target="_blank">ref</a>' if finding.reference else ""
            )
            parts.append(
                f"<tr><td>{_tag(finding.severity.label)}</td><td>{_e(finding.rule_id)}</td>"
                f"<td>{_e(finding.task_key or '-')}</td><td>{where}</td>"
                f"<td><b>{_e(finding.title)}</b>. {_e(finding.detail)}{reference}</td>"
                f"<td>{_e(finding.fix)}</td><td>{_e(finding.confidence)}</td></tr>"
            )
        parts.append("</table>")
    if job.gaps:
        parts.append("<p>Not analyzed:</p><ul>" + "".join(f"<li>{_e(g)}</li>" for g in job.gaps) + "</ul>")
    parts.append("</details>")
    return "\n".join(parts)


# -- destinations ---------------------------------------------------------------

def _files(result: AssessmentResult) -> dict[str, str]:
    return {
        "report.md": to_markdown(result),
        "report.html": to_html(result),
        "assessment.json": to_json(result),
    }


def write_local(result: AssessmentResult, directory: str) -> list[str]:
    os.makedirs(directory, exist_ok=True)
    written = []
    for name, content in _files(result).items():
        path = os.path.join(directory, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        written.append(path)
    return written
