"""The validation estate passes offline, so a workspace failure points at the environment."""

import json

from dbr_assess.assess import AssessmentConfig, run_assessment
from dbr_assess.report import to_json
from validation.offline import OFFLINE_ROOT, OfflineApi
from validation.oracle import check, expected_markers, load_fixtures, render


def _offline_assessment() -> tuple[dict, OfflineApi]:
    api = OfflineApi()
    result = run_assessment(
        api, AssessmentConfig(target="17.3", job_ids=list(api.jobs)), log=lambda _: None
    )
    return json.loads(to_json(result)), api


def test_every_estate_job_matches_its_expectations_offline():
    assessment, api = _offline_assessment()
    results = check(assessment, api.specs, OFFLINE_ROOT)
    assert all(result.status == "pass" for result in results), render(results)


def test_markers_resolve_to_notebook_cells_and_file_lines():
    fixtures = {fixture.relative: fixture for fixture in load_fixtures()}
    notebook = expected_markers(fixtures["etl/ingest_sales.py"])
    assert notebook[("SPK001", "etl/ingest_sales.py", 4, 6)] == 1
    assert notebook[("PIN002", "etl/ingest_sales.py", 3, 1)] == 2
    assert notebook[("ANSI001", "etl/ingest_sales.py", 6, 3)] == 1
    plain = expected_markers(fixtures["init/install_deps.sh"])
    assert set(plain) == {("PY009", "init/install_deps.sh", None, 3), ("PIN002", "init/install_deps.sh", None, 3)}


def test_the_oracle_catches_misses_false_positives_and_wrong_readiness():
    assessment, api = _offline_assessment()
    findings = assessment["findings"]
    dropped = next(f for f in findings if f["rule_id"] == "SPK001")
    findings.remove(dropped)
    findings.append({**dropped, "rule_id": "PD002", "line": 1})
    clean = next(job for job in assessment["jobs"] if job["job_name"].endswith(": clean"))
    clean["readiness"] = "review"
    results = {result.spec.key: result for result in check(assessment, api.specs, OFFLINE_ROOT)}
    ingest = results["ingest_sales"]
    assert ingest.status == "fail"
    assert ingest.missing == ["SPK001 at etl/ingest_sales.py cell 4, line 6"]
    assert ingest.unexpected == ["PD002 at etl/ingest_sales.py cell 4, line 1"]
    assert results["clean"].status == "fail"


def test_refused_optional_jobs_are_skipped_but_required_ones_fail():
    assessment, api = _offline_assessment()
    rejected = {"legacy_egg": "egg libraries are not supported", "clean": "quota"}
    results = {r.spec.key: r for r in check(assessment, api.specs, OFFLINE_ROOT, rejected=rejected)}
    assert results["legacy_egg"].status == "skipped"
    assert results["clean"].status == "fail"
