import json

import pytest
from fakes import USER_HOME, FakeApi, job, magic, notebook

from dbr_assess.assess import AssessmentConfig, run_assessment
from dbr_assess.report import readiness_counts, to_html, to_json, to_markdown, write_local

MAIN = f"{USER_HOME}/etl/main"
LLM_ANSWER = {"choices": [{"message": {"content": (
    "Here you go:\n```json\n" + json.dumps({"findings": [{
        "file": MAIN, "cell": 3, "line": 2, "severity": "high", "category": "pandas-2",
        "title": "mean() now fails on string columns", "explanation": "numeric_only defaults to False.",
        "fix": "Pass numeric_only=True.", "confidence": "medium",
    }]}) + "\n```"
)}}]}


def _workspace_api(**kwargs) -> FakeApi:
    cluster = {"spark_version": "13.3.x-scala2.12",
               "spark_conf": {"spark.sql.legacy.timeParserPolicy": "LEGACY"},
               "init_scripts": [{"workspace": {"destination": f"{USER_HOME}/init/setup.sh"}}]}
    return FakeApi(
        [
            job(1, "nightly <etl>", [
                {"task_key": "load", "job_cluster_key": "main", "notebook_task": {"notebook_path": MAIN}},
                # A second task on the same cluster and notebook: findings aren't repeated.
                {"task_key": "reload", "job_cluster_key": "main", "notebook_task": {"notebook_path": MAIN}},
                {"task_key": "check", "sql_task": {"warehouse_id": "w", "query": {"query_id": "q"}}},
            ], job_clusters=[{"job_cluster_key": "main", "new_cluster": cluster}]),
            job(2, "clean job", [
                {"task_key": "a", "new_cluster": {"spark_version": "16.4.x-scala2.12"},
                 "notebook_task": {"notebook_path": f"{USER_HOME}/clean"}},
            ]),
            job(3, "git job", [
                {"task_key": "a", "new_cluster": {"spark_version": "13.3.x-scala2.12"},
                 "notebook_task": {"notebook_path": "etl/main"}},
            ], git_source={"git_url": "https://example.com/repo.git", "git_branch": "main"}),
            job(4, "warehouse only", [
                {"task_key": "q", "sql_task": {"warehouse_id": "w", "query": {"query_id": "q"}}},
            ]),
            job(5, "serverless wheel", [
                {"task_key": "w", "environment_key": "default",
                 "python_wheel_task": {"package_name": "etl", "entry_point": "main"}},
            ]),
        ],
        workspace={
            MAIN: ("NOTEBOOK", "PYTHON", notebook(
                magic("%pip install pandas==1.5.3"),
                magic("%run ./helpers"),
                "import numpy as np\nimport pandas as pd\nfor k, v in pd.Series([np.float_(1)]).iteritems():\n    print(k)",
                magic("%sql\nSELECT CAST(code AS INT) FROM staging"),
            )),
            f"{USER_HOME}/etl/helpers": ("NOTEBOOK", "PYTHON", notebook("from distutils.util import strtobool")),
            f"{USER_HOME}/init/setup.sh": ("FILE", None, "#!/bin/bash\npip install numpy==1.21.5\n"),
            f"{USER_HOME}/clean": ("NOTEBOOK", "PYTHON", notebook("print('ok')")),
        },
        runs={1: [{"state": {"result_state": "SUCCESS"}}]},
        **kwargs,
    )


def _by_name(result):
    return {assessment.job.name: assessment for assessment in result.jobs}


def test_assesses_jobs_end_to_end_with_rules_only():
    api = _workspace_api()
    result = run_assessment(api, AssessmentConfig(target="17.3"), log=lambda _: None)
    jobs = _by_name(result)
    assert {name: job.readiness for name, job in jobs.items()} == {
        "nightly <etl>": "needs changes",
        "clean job": "no issues found",
        "git job": "not assessed",
        "warehouse only": "not assessed",
        "serverless wheel": "not assessed",
    }
    # Serverless tasks get a note, not runtime-upgrade findings.
    assert jobs["serverless wheel"].findings == []
    assert any("serverless" in gap for gap in jobs["serverless wheel"].gaps)
    etl = jobs["nightly <etl>"]
    rules = sorted({finding.rule_id for finding in etl.findings})
    assert rules == ["ANSI001", "CMP007", "NP001", "PD001", "PIN002", "PY001"]
    # The shared notebook is reported once, under the first task that ran it.
    assert len([f for f in etl.findings if f.rule_id == "PD001"]) == 1
    assert {f.task_key for f in etl.findings} == {"load"}
    # The helper notebook reached through %run, and the init script, were analyzed.
    assert etl.analyzed_sources == sorted([MAIN, f"{USER_HOME}/etl/helpers", f"{USER_HOME}/init/setup.sh"])
    pins = [f for f in etl.findings if f.rule_id == "PIN002"]
    assert {f.snippet for f in pins} == {"pandas==1.5.3", "numpy==1.21.5"}
    assert any("SQL warehouse" in gap for gap in etl.gaps)
    assert any("Git repository" in gap for gap in jobs["git job"].gaps)
    assert result.llm_status == "disabled" and not api.queries
    assert all(f.job_id == 1 and f.job_name == "nightly <etl>" for f in etl.findings)


def test_findings_are_sorted_most_severe_first():
    result = run_assessment(_workspace_api(), AssessmentConfig(target="17.3", job_ids=[1]), log=lambda _: None)
    ranks = [int(f.severity) for f in result.jobs[0].findings]
    assert ranks == sorted(ranks, reverse=True)


def test_llm_review_adds_findings_after_the_rule_findings():
    api = _workspace_api(endpoints={"review-model": {"state": {"ready": "READY"}}}, responses=[LLM_ANSWER])
    result = run_assessment(api, AssessmentConfig(target="17.3", job_ids=[1], llm_endpoint="review-model"), log=lambda _: None)
    [etl] = result.jobs
    llm = [f for f in etl.findings if f.origin == "llm"]
    assert [(f.title, f.location.cell, f.location.line) for f in llm] == [
        ("mean() now fails on string columns", 3, 2),
    ]
    assert etl.llm_reviewed and result.llm_status == "enabled (review-model)"
    [query] = api.queries
    prompt = query["messages"][1]["content"]
    assert "Already detected" in prompt and "PD001" in prompt
    assert "DBR 13.3 LTS" in prompt and "DBR 17.3 LTS" in prompt
    assert "temperature" not in query  # some Claude endpoints reject it


def test_unavailable_llm_endpoint_falls_back_to_rules():
    messages = []
    result = run_assessment(_workspace_api(), AssessmentConfig(target="17.3", job_ids=[1], llm_endpoint="missing"),
                            log=messages.append)
    assert result.llm_status.startswith("skipped: endpoint 'missing' is not available")
    assert result.jobs[0].findings and not result.jobs[0].llm_reviewed
    assert any("rules only" in message for message in messages)


def test_unreadable_job_ids_are_reported_as_errors():
    result = run_assessment(_workspace_api(), AssessmentConfig(job_ids=[1, 99]), log=lambda _: None)
    assert [job.job.job_id for job in result.jobs] == [1]
    assert result.errors == ["job 99: could not be read (HTTP 404 RESOURCE_DOES_NOT_EXIST)"]


def test_reports_cover_every_job_and_escape_html(tmp_path):
    api = _workspace_api()
    result = run_assessment(api, AssessmentConfig(target="17.3"), log=lambda _: None)
    markdown = to_markdown(result)
    assert "| blocked | 0 |" in markdown and "| needs changes | 1 |" in markdown
    assert "nightly &lt;etl&gt;" in markdown and "<etl>" not in markdown  # shows instead of vanishing
    assert "PD001" in markdown and "Static analysis only" in markdown
    page = to_html(result)
    assert "nightly &lt;etl&gt;" in page and "nightly <etl>" not in page
    data = json.loads(to_json(result))
    assert len(data["jobs"]) == 5 and len(data["findings"]) == len(result.findings)
    assert readiness_counts(result)["not assessed"] == 3

    written = write_local(result, str(tmp_path))
    assert sorted(p.split("/")[-1] for p in written) == ["assessment.json", "report.html", "report.md"]
    assert api.folders == [] and api.uploads == {}


def _one_job(*tasks, **workspace) -> FakeApi:
    return FakeApi([job(1, "j", list(tasks))], workspace=workspace)


def _assess(api: FakeApi, **config):
    config.setdefault("target", "17.3")
    return run_assessment(api, AssessmentConfig(include_run_history=False, **config), log=lambda _: None)


def test_shared_code_keeps_the_severity_of_its_strictest_cluster():
    shared = {"notebook_task": {"notebook_path": MAIN}}
    ansi_off = {"spark_version": "13.3.x-scala2.12", "spark_conf": {"spark.sql.ansi.enabled": "false"}}
    api = _one_job(
        {"task_key": "a_ansi_off", "new_cluster": ansi_off, **shared},
        {"task_key": "b_ansi_on", "new_cluster": {"spark_version": "13.3.x-scala2.12"}, **shared},
        **{MAIN: ("NOTEBOOK", "PYTHON", notebook('spark.sql("SELECT CAST(code AS INT) FROM t")'))},
    )
    [assessment] = _assess(api).jobs
    [cast] = [finding for finding in assessment.findings if finding.rule_id == "ANSI001"]
    assert (cast.severity.label, cast.task_key) == ("medium", "b_ansi_on")
    assert assessment.readiness == "review"


def test_a_job_with_unread_code_is_not_reported_clean():
    api = _one_job(
        {"task_key": "read", "new_cluster": {"spark_version": "16.4.x-scala2.12"},
         "notebook_task": {"notebook_path": f"{USER_HOME}/clean"}},
        {"task_key": "unread", "new_cluster": {"spark_version": "13.3.x-scala2.12"},
         "notebook_task": {"notebook_path": f"{USER_HOME}/gone"}},
        **{f"{USER_HOME}/clean": ("NOTEBOOK", "PYTHON", notebook("print('ok')"))},
    )
    [assessment] = _assess(api).jobs
    assert (assessment.readiness, assessment.assessed_tasks, assessment.cluster_tasks) == ("not assessed", 1, 2)


def test_an_unexpected_job_shape_is_reported_and_the_run_continues():
    api = FakeApi([
        job(1, "odd", [{"task_key": "a", "new_cluster": {"spark_version": "13.3.x-scala2.12"},
                        "notebook_task": None}]),
        job(2, "jar", [{"task_key": "a", "new_cluster": {"spark_version": "13.3.x-scala2.12"},
                        "spark_jar_task": {"main_class_name": "com.example.Main"}}]),
    ])
    result = _assess(api, job_ids=[1, 2])
    odd, jar = result.jobs
    assert odd.readiness == "not assessed" and odd.error.startswith("assessment failed (AttributeError")
    assert jar.readiness == "needs changes"


def test_the_job_limit_is_stated_in_the_report():
    api = FakeApi([job(i, f"job {i}", [{"task_key": "q", "sql_task": {"warehouse_id": "w"}}]) for i in range(4)])
    result = _assess(api, max_jobs=3)
    assert len(result.jobs) == 3 and result.errors == []
    assert "Only the first 3 jobs were assessed" in to_markdown(result)
    assert not _assess(api, max_jobs=4).notes


def test_default_target_is_16_4_lts():
    result = run_assessment(_workspace_api(), AssessmentConfig(job_ids=[1]), log=lambda _: None)
    assert result.target.label == "16.4 LTS"
    assert {finding.rule_id for finding in result.findings}.isdisjoint({"ANSI001", "PD001", "NP001"})


def test_negative_job_limit_is_rejected():
    with pytest.raises(ValueError, match="max_jobs"):
        run_assessment(FakeApi(), AssessmentConfig(max_jobs=-1), log=lambda _: None)


def test_unread_init_script_prevents_a_clean_readiness():
    api = _one_job({
        "task_key": "a", "new_cluster": {
            "spark_version": "16.4.x-scala2.12",
            "init_scripts": [{"s3": {"destination": "s3://example-bucket/init.sh"}}],
        },
        "notebook_task": {"notebook_path": f"{USER_HOME}/clean"},
    }, **{f"{USER_HOME}/clean": ("NOTEBOOK", "PYTHON", notebook("print('ok')"))})
    [assessment] = _assess(api).jobs
    assert assessment.readiness == "not assessed"
    assert any("init script is not analyzed" in gap for gap in assessment.gaps)


def test_unknown_task_type_prevents_a_clean_readiness():
    api = _one_job({
        "task_key": "mystery", "new_cluster": {"spark_version": "16.4.x-scala2.12"},
        "new_task_type": {},
    })
    [assessment] = _assess(api).jobs
    assert assessment.readiness == "not assessed"
    assert any("task type not recognized" in gap for gap in assessment.gaps)


def test_binary_library_prevents_a_clean_readiness():
    api = _one_job({
        "task_key": "a", "new_cluster": {"spark_version": "16.4.x-scala2.12"},
        "notebook_task": {"notebook_path": f"{USER_HOME}/clean"},
        "libraries": [{"whl": "dbfs:/FileStore/example.whl"}],
    }, **{f"{USER_HOME}/clean": ("NOTEBOOK", "PYTHON", notebook("print('ok')"))})
    [assessment] = _assess(api, target="16.4").jobs
    assert assessment.readiness == "not assessed"
    assert any("binary library code is not analyzed" in gap for gap in assessment.gaps)
