from datetime import datetime, timezone

from dbr_assess.assess import AssessmentResult, JobAssessment
from dbr_assess.inventory import Job
from dbr_assess.report import cluster_findings, to_html, to_markdown
from dbr_assess.rules import Finding, Location, Severity
from dbr_assess.runtimes import facts_for

SHARED = "all-purpose cluster 'shared-etl'"


def finding(rule_id, resource, snippet="", severity=Severity.HIGH, path=None):
    return Finding(rule_id, severity, "libraries", f"title {rule_id}", "detail", "fix",
                   location=Location(path=path, resource=resource), snippet=snippet)


def result_with_shared_cluster() -> AssessmentResult:
    result = AssessmentResult("run1", datetime.now(timezone.utc), facts_for((16, 4)))
    for job_id, name in ((1, "ingest"), (2, "publish")):
        assessment = JobAssessment(Job(job_id, name, None, []))
        assessment.findings = [
            finding("LIB006", f"{SHARED} libraries", "dbfs:/libs/monitoring_1.0.0.dbr-14.3-lts.jar"),
            finding("CMP012", SHARED, "PIP_NO_INDEX=1"),
            finding("LIB009", f"{SHARED} libraries", "dbfs:/libs/log4j-core-2.17.2.jar", Severity.MEDIUM),
            finding("CMP004", "job cluster 'main'"),  # job cluster: stays with its job
            finding("PY001", None, path=f"/Users/someone@example.com/{name}"),
        ]
        result.jobs.append(assessment)
    return result


def test_cluster_findings_are_listed_once_per_all_purpose_cluster():
    [(label, findings, jobs)] = cluster_findings(result_with_shared_cluster())
    assert label == SHARED
    assert jobs == ["ingest", "publish"]
    assert [f.rule_id for f in findings] == ["CMP012", "LIB006", "LIB009"]


def test_reports_include_the_clusters_section():
    result = result_with_shared_cluster()
    markdown = to_markdown(result)
    assert "## Clusters" in markdown and "Used by: ingest, publish" in markdown
    assert markdown.index("## Clusters") < markdown.index("## Job details")
    html = to_html(result)
    assert "<h3>Clusters</h3>" in html and "used by 2 job(s)" in html


def test_no_clusters_section_without_all_purpose_cluster_findings():
    result = result_with_shared_cluster()
    for job in result.jobs:
        job.findings = [f for f in job.findings if not (f.location.resource or "").startswith("all-purpose")]
    assert cluster_findings(result) == []
    assert "## Clusters" not in to_markdown(result)
