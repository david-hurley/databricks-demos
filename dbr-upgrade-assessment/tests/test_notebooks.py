"""Both notebooks run against a fake workspace and must issue only GETs by default."""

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


def test_assessment_notebook_makes_no_workspace_mutations():
    api, spark = _estate(), FakeSpark()
    with serve(api) as workspace:
        summary, shown = run_notebook("run_assessment", workspace.url, spark)

    assert summary["readiness"] == {"1": "needs changes", "2": "no issues found"}
    assert summary["errors"] == [] and summary["llm_status"] == "disabled"
    assert summary["target"] == "16.4 LTS"
    assert workspace.writes == []
    assert api.uploads == {} and api.folders == []
    assert spark.statements == [] and spark.saved == {}
    dbfs_reads = [args["path"] for method, path, args in workspace.calls if path == "/api/2.0/dbfs/read"]
    assert dbfs_reads == ["/FileStore/etl/score.py"]
    assert "nightly etl" in shown[0]


def test_notebook_summary_distinguishes_jobs_with_the_same_name():
    api = _estate()
    api.jobs[3] = job(3, "clean job", [
        {"task_key": "a", "new_cluster": {"spark_version": "16.4.x-scala2.12"},
         "notebook_task": {"notebook_path": f"{USER_HOME}/clean"}},
    ])
    with serve(api) as workspace:
        summary, _ = run_notebook("run_assessment", workspace.url, FakeSpark())
    assert summary["readiness"] == {
        "1": "needs changes", "2": "no issues found", "3": "no issues found",
    }
    assert summary["jobs"] == 3


def test_assessment_notebook_never_sends_code_to_an_external_model():
    api = _estate()
    with serve(api) as workspace:
        summary, _ = run_notebook("run_assessment", workspace.url, FakeSpark(), llm_endpoint="external-gpt")
    assert not api.queries
    assert workspace.writes == []
    assert "external model provider (openai)" in summary["llm_status"]


def test_preflight_is_ready_without_writes():
    api = _estate()
    spark = FakeSpark(conf={"spark.databricks.clusterUsageTags.clusterId": "shared"})
    with serve(api) as workspace:
        summary, shown = run_notebook("preflight", workspace.url, spark, llm_endpoint="external-gpt")

    statuses = {check["check"]: check["status"] for check in summary["checks"]}
    assert statuses == {
        "Runtime": "PASS", "Access mode": "INFO", "Sign-in from the notebook": "PASS",
        "Import the package": "PASS", "List jobs": "PASS", "Parse your jobs": "PASS",
        "Export a notebook": "PASS", "Read from DBFS": "PASS", "Read an all-purpose cluster": "PASS",
        "LLM endpoint": "WARN",
    }
    assert summary["ready"] and "Ready to run the assessment. First read What to do for: LLM endpoint" in shown[0]
    assert "What it checks" in shown[0] and "fix this before running the assessment" in shown[0]
    assert workspace.writes == []
    assert api.uploads == {} and api.folders == []
    assert spark.statements == [] and spark.saved == {}
