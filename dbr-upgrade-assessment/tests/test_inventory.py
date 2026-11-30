from fakes import FakeApi, job

from dbr_assess.inventory import InventoryBuilder


def test_resolves_each_task_kind_of_compute_source_and_health():
    api = FakeApi(
        [job(1, "nightly etl", [
            {"task_key": "load", "job_cluster_key": "main",
             "notebook_task": {"notebook_path": "/Users/someone@example.com/etl/load"}},
            {"task_key": "score", "new_cluster": {"spark_version": "14.3.x-cpu-ml-scala2.12"},
             "spark_python_task": {"python_file": "dbfs:/scripts/score.py"},
             "libraries": [{"pypi": {"package": "pandas==1.5.3"}}]},
            {"task_key": "report", "existing_cluster_id": "0101-abc",
             "notebook_task": {"notebook_path": "/Users/someone@example.com/etl/report"}},
            {"task_key": "check", "sql_task": {"warehouse_id": "wh1", "query": {"query_id": "q1"}}},
            {"task_key": "fan_out", "for_each_task": {"inputs": "[1,2]", "task": {
                "task_key": "each", "job_cluster_key": "main",
                "notebook_task": {"notebook_path": "/Users/someone@example.com/etl/each"}}}},
            {"task_key": "next", "run_job_task": {"job_id": 2}},
        ], job_clusters=[{"job_cluster_key": "main", "new_cluster": {
            "spark_version": "13.3.x-scala2.12", "spark_conf": {"spark.sql.ansi.enabled": "false"}}}])],
        clusters={"0101-abc": {"cluster_name": "shared etl", "spark_version": "12.2.x-scala2.12"}},
        cluster_libraries={"0101-abc": [
            {"library": {"pypi": {"package": "numpy==1.21.5"}}, "status": "INSTALLED"}]},
        runs={1: [{"state": {"result_state": "FAILED"}}, {"state": {"result_state": "SUCCESS"}}]},
    )
    built = InventoryBuilder(api).build(api.get_job(1))
    tasks = {task.key: task for task in built.tasks}
    assert list(tasks) == ["load", "score", "report", "check", "fan_out > each", "next"]
    assert tasks["load"].compute.label == "job cluster 'main'" and tasks["load"].compute.ansi_disabled
    assert tasks["score"].compute.runtime.label == "14.3 ML"
    assert (tasks["score"].source.origin, tasks["score"].type) == ("dbfs", "python_file")
    assert tasks["report"].compute.label == "all-purpose cluster 'shared etl'"
    assert tasks["report"].compute.libraries == [{"pypi": {"package": "numpy==1.21.5"}}]
    assert (tasks["check"].type, tasks["check"].compute.kind) == ("sql_query", "sql_warehouse")
    assert tasks["fan_out > each"].compute.runtime.label == "13.3"
    assert tasks["next"].compute is None and tasks["next"].detail == "runs job 2"
    assert built.runtimes == ["12.2", "13.3", "14.3 ML"]
    assert built.health.last == "FAILED" and built.health.failing


def test_git_sourced_tasks_default_to_git():
    api = FakeApi([job(3, "from git", [
        {"task_key": "a", "job_cluster_key": "c", "notebook_task": {"notebook_path": "etl/main"}},
        {"task_key": "b", "job_cluster_key": "c",
         "notebook_task": {"notebook_path": "/Users/someone@example.com/x", "source": "WORKSPACE"}},
    ], git_source={"git_url": "https://example.com/repo.git", "git_branch": "main"})])
    tasks = InventoryBuilder(api, include_run_history=False).build(api.get_job(3)).tasks
    assert [task.source.origin for task in tasks] == ["git", "workspace"]
    assert tasks[0].compute.note == "job cluster definition not found"


def test_selects_by_name_and_limit_and_fetches_missing_tasks():
    api = FakeApi(
        [job(i, name, []) for i, name in ((1, "Sales ETL"), (2, "sales report"), (3, "hr"))],
        list_without_tasks=True,
    )
    builder = InventoryBuilder(api, include_run_history=False)
    selected = list(builder.select_jobs(name_contains="sales", max_jobs=1))
    assert [raw["job_id"] for raw in selected] == [1]
    builder.build(selected[0])
    assert api.get_job_calls == [1]


def test_only_installed_cluster_libraries_count_as_active():
    api = FakeApi(
        [job(5, "j", [{"task_key": "a", "existing_cluster_id": "0101-abc",
                       "notebook_task": {"notebook_path": "/Users/x/nb"}}])],
        clusters={"0101-abc": {"cluster_name": "shared", "spark_version": "13.3.x-scala2.12"}},
        cluster_libraries={"0101-abc": [
            {"library": {"pypi": {"package": "pandas==1.5.3"}}, "status": "INSTALLED"},
            {"library": {"pypi": {"package": "numpy==1.21.5"}}, "status": "FAILED"},
            {"library": {"pypi": {"package": "scipy==1.9.1"}}, "status": "UNINSTALL_ON_RESTART"},
            {"library": {"pypi": {"package": "requests==2.0"}}, "status": "UNINSTALLED"},
            {"library": {"pypi": {"package": "pyarrow==8.0.0"}}, "status": "INSTALLING"},
        ]},
    )
    [task] = InventoryBuilder(api, include_run_history=False).build(api.get_job(5)).tasks
    assert task.compute.libraries == [{"pypi": {"package": "pandas==1.5.3"}}]


def test_unreadable_existing_cluster_is_noted():
    api = FakeApi([job(4, "j", [{"task_key": "a", "existing_cluster_id": "gone",
                                 "notebook_task": {"notebook_path": "/Users/x/nb"}}])])
    [task] = InventoryBuilder(api, include_run_history=False).build(api.get_job(4)).tasks
    assert task.compute.spark_version is None and "could not be read" in task.compute.note
