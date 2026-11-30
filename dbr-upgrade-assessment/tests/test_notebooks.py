"""Both notebooks, run end to end against a local fake workspace over real HTTP.

These check what a customer run would do to their workspace: every request is
recorded, so the tests can assert the only writes are the tool's own reports.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_workspace import serve
from fakes import USER_HOME, FakeApi, FakeSpark, job, magic, notebook

NOTEBOOKS = Path(__file__).resolve().parent.parent / "notebooks"
TOOL_FOLDER = f"{USER_HOME}/dbr-assess"
MAIN = f"{USER_HOME}/etl/main"
EXTERNAL_ENDPOINT = {
    "state": {"ready": "READY"},
    "config": {"served_entities": [{"name": "gpt", "external_model": {"provider": "openai", "name": "gpt-4o"}}]},
}


class NotebookExit(Exception):
    """dbutils.notebook.exit stops the notebook, like the real one."""


def _option(value):
    return SimpleNamespace(get=lambda: value)


def run_notebook(name: str, url: str, spark: FakeSpark, **widgets) -> tuple[dict, list[str]]:
    """Run notebooks/<name>.py with stand-ins for dbutils and displayHTML; its exit value and HTML."""
    defaults: dict[str, str] = {}
    context = SimpleNamespace(
        apiUrl=lambda: _option(url),
        apiToken=lambda: _option("notebook-token"),
        notebookPath=lambda: _option(f"{TOOL_FOLDER}/notebooks/{name}"),
    )

    def leave(value):
        raise NotebookExit(value)

    dbutils = SimpleNamespace(
        widgets=SimpleNamespace(text=defaults.setdefault, get=lambda key: widgets.get(key, defaults[key])),
        notebook=SimpleNamespace(
            entry_point=SimpleNamespace(getDbutils=lambda: SimpleNamespace(
                notebook=lambda: SimpleNamespace(getContext=lambda: context)
            )),
            exit=leave,
        ),
    )
    shown: list[str] = []
    namespace = {"dbutils": dbutils, "spark": spark, "displayHTML": shown.append}
    with pytest.raises(NotebookExit) as exited:
        exec(compile((NOTEBOOKS / f"{name}.py").read_text(), f"{name}.py", "exec"), namespace)
    return json.loads(exited.value.args[0]), shown


@pytest.fixture(autouse=True)
def isolated_process(monkeypatch):
    for variable in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("no_proxy", "*")  # the fake workspace is on localhost
    monkeypatch.setattr(sys, "path", list(sys.path))  # the notebooks add their src folder


def _estate() -> FakeApi:
    return FakeApi(
        [
            job(1, "nightly etl", [
                {"task_key": "load", "existing_cluster_id": "shared",
                 "notebook_task": {"notebook_path": MAIN}},
                {"task_key": "score", "new_cluster": {"spark_version": "13.3.x-scala2.12"},
                 "spark_python_task": {"python_file": "/dbfs/FileStore/etl/score.py"}},
            ]),
            job(2, "clean job", [
                {"task_key": "a", "new_cluster": {"spark_version": "16.4.x-scala2.12"},
                 "notebook_task": {"notebook_path": f"{USER_HOME}/clean"}},
            ]),
        ],
        clusters={"shared": {"cluster_name": "shared", "spark_version": "13.3.x-scala2.12",
                             "data_security_mode": "NONE"}},
        workspace={
            MAIN: ("NOTEBOOK", "PYTHON", notebook(
                magic("%pip install pandas==1.5.3"),
                "import pandas as pd\nfor k, v in pd.Series([1]).iteritems():\n    print(k)",
            )),
            f"{USER_HOME}/clean": ("NOTEBOOK", "PYTHON", notebook("print('ok')")),
        },
        dbfs={"/FileStore/etl/score.py": "from distutils.util import strtobool\n"},
        endpoints={"external-gpt": EXTERNAL_ENDPOINT},
    )


def test_assessment_notebook_writes_only_its_report_files():
    api, spark = _estate(), FakeSpark()
    with serve(api) as workspace:
        summary, shown = run_notebook("run_assessment", workspace.url, spark)

    assert summary["readiness"] == {"nightly etl": "needs changes", "clean job": "no issues found"}
    assert summary["errors"] == [] and summary["table_rows"] == {}
    # Read-only apart from the reports: one new folder and three files in it, under the user's folder.
    folder = summary["report_folder"]
    assert folder.startswith(f"{TOOL_FOLDER}/")
    assert workspace.writes == [("POST", "/api/2.0/workspace/mkdirs")] + [("POST", "/api/2.0/workspace/import")] * 3
    assert sorted(api.uploads) == [f"{folder}/{name}" for name in ("assessment.json", "report.html", "report.md")]
    assert spark.statements == [] and spark.saved == {}  # no tables unless output_schema is set
    # The DBFS file under /dbfs/ was read through the DBFS API path, and its finding reported.
    dbfs_reads = [args["path"] for method, path, args in workspace.calls if path == "/api/2.0/dbfs/read"]
    assert dbfs_reads == ["/FileStore/etl/score.py"]
    assessment = json.loads(api.uploads[f"{folder}/assessment.json"])
    assert {"PD001", "PIN002", "PY001"} <= {finding["rule_id"] for finding in assessment["findings"]}
    assert "nightly etl" in shown[0]


def test_assessment_notebook_never_sends_code_to_an_external_model():
    api = _estate()
    with serve(api) as workspace:
        summary, _ = run_notebook("run_assessment", workspace.url, FakeSpark(), llm_endpoint="external-gpt")
    assert not api.queries
    assessment = json.loads(api.uploads[f"{summary['report_folder']}/assessment.json"])
    assert "external model provider (openai)" in assessment["run"]["llm_status"]


def test_preflight_is_ready_and_removes_its_check_file():
    api = _estate()
    spark = FakeSpark(conf={"spark.databricks.clusterUsageTags.clusterId": "shared"})
    with serve(api) as workspace:
        summary, shown = run_notebook("preflight", workspace.url, spark, llm_endpoint="external-gpt")

    statuses = {check["check"]: check["status"] for check in summary["checks"]}
    assert statuses == {
        "Runtime": "PASS", "Access mode": "INFO", "Sign-in from the notebook": "PASS",
        "Import the package": "PASS", "List jobs": "PASS", "Parse your jobs": "PASS",
        "Export a notebook": "PASS", "Read from DBFS": "PASS", "Read an all-purpose cluster": "PASS",
        "LLM endpoint": "WARN", "Write the report folder": "PASS", "Write result tables": "SKIP",
    }
    assert summary["ready"] and "Ready to run the assessment. First read What to do for: LLM endpoint" in shown[0]
    assert "What it checks" in shown[0] and "fix this before running the assessment" in shown[0]
    # Its only writes: a check file in the user's folder, deleted again.
    check_file = f"{TOOL_FOLDER}/preflight/write_check.txt"
    writes = [(path, body.get("path")) for method, path, body in workspace.calls if method != "GET"]
    assert writes == [
        ("/api/2.0/workspace/mkdirs", f"{TOOL_FOLDER}/preflight"),
        ("/api/2.0/workspace/import", check_file),
        ("/api/2.0/workspace/delete", check_file),
    ]
    assert api.uploads == {} and spark.statements == []
