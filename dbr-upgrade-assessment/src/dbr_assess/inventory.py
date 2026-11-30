"""Job inventory: each task, the compute it runs on, its libraries and its source."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator

from .api import ApiError
from .runtimes import RuntimeKey, parse_runtime_key
from .sources import origin_of

CLUSTER_KINDS = frozenset({"job_cluster", "new_cluster", "existing_cluster"})
# Library statuses from /libraries/cluster-status that mean the library is on the cluster.
# FAILED, UNINSTALL_ON_RESTART, UNINSTALLED and in-flight states are excluded.
ACTIVE_LIBRARY_STATUSES = frozenset({"INSTALLED"})

_TASK_TYPES = (
    ("notebook_task", "notebook"),
    ("spark_python_task", "python_file"),
    ("python_wheel_task", "wheel"),
    ("spark_jar_task", "jar"),
    ("spark_submit_task", "spark_submit"),
    ("sql_task", "sql"),
    ("dbt_task", "dbt"),
    ("pipeline_task", "pipeline"),
    ("run_job_task", "run_job"),
    ("condition_task", "condition"),
    ("for_each_task", "for_each"),
)


@dataclass
class Compute:
    label: str
    kind: str  # job_cluster | new_cluster | existing_cluster | serverless | sql_warehouse | pipeline
    spark_version: str | None = None
    spark_conf: dict = field(default_factory=dict)
    spark_env_vars: dict = field(default_factory=dict)
    init_scripts: list = field(default_factory=list)
    data_security_mode: str | None = None
    docker_image: str | None = None
    libraries: list = field(default_factory=list)  # installed on an all-purpose cluster
    note: str = ""

    @property
    def runtime(self) -> RuntimeKey:
        return parse_runtime_key(self.spark_version)

    @property
    def ansi_disabled(self) -> bool:
        return str(self.spark_conf.get("spark.sql.ansi.enabled", "")).strip().lower() == "false"


@dataclass
class TaskSource:
    path: str
    origin: str  # workspace | git | dbfs | volume | cloud
    kind: str  # notebook | file | sql_file


@dataclass
class Task:
    key: str
    type: str
    compute: Compute | None
    source: TaskSource | None = None
    libraries: list = field(default_factory=list)
    detail: str = ""


@dataclass
class RunHealth:
    states: list[str]  # newest first

    @property
    def last(self) -> str | None:
        return self.states[0] if self.states else None

    @property
    def failing(self) -> bool:
        return self.last is not None and self.last != "SUCCESS"


@dataclass
class Job:
    job_id: int
    name: str
    creator: str | None
    tasks: list[Task]
    git_source: dict | None = None
    health: RunHealth | None = None

    @property
    def runtimes(self) -> list[str]:
        labels = {
            task.compute.runtime.label
            for task in self.tasks
            if task.compute is not None and task.compute.spark_version
        }
        return sorted(labels)


def task_type(task: dict) -> str:
    for field_name, name in _TASK_TYPES:
        if field_name not in task:
            continue
        if field_name == "sql_task":
            sql = task["sql_task"] or {}
            for variant in ("file", "query", "dashboard", "alert"):
                if variant in sql:
                    return "sql_file" if variant == "file" else f"sql_{variant}"
            return "sql"
        return name
    return "unknown"


class InventoryBuilder:
    def __init__(self, api, *, include_run_history: bool = True, run_history_limit: int = 5):
        self._api = api
        self._include_run_history = include_run_history
        self._run_history_limit = run_history_limit
        self._clusters: dict[str, Compute] = {}

    def select_jobs(self, name_contains: str | None = None, max_jobs: int | None = None) -> Iterator[dict]:
        needle = (name_contains or "").lower()
        count = 0
        for raw in self._api.list_jobs():
            name = (raw.get("settings") or {}).get("name", "")
            if needle and needle not in name.lower():
                continue
            yield raw
            count += 1
            if max_jobs and count >= max_jobs:
                return

    def build(self, raw: dict) -> Job:
        settings = raw.get("settings") or {}
        if "tasks" not in settings:  # list results can omit them
            raw = self._api.get_job(raw["job_id"])
            settings = raw.get("settings") or {}
        job_clusters = {
            cluster.get("job_cluster_key"): cluster.get("new_cluster") or {}
            for cluster in settings.get("job_clusters", [])
        }
        git_source = settings.get("git_source")
        tasks: list[Task] = []
        for task in settings.get("tasks", []):
            tasks.extend(self._tasks(task, job_clusters, git_source))
        return Job(
            job_id=raw["job_id"],
            name=settings.get("name") or f"job {raw['job_id']}",
            creator=raw.get("creator_user_name"),
            tasks=tasks,
            git_source=git_source,
            health=self._health(raw["job_id"]) if self._include_run_history else None,
        )

    def _tasks(self, task: dict, job_clusters: dict, git_source: dict | None, prefix: str = "") -> list[Task]:
        key = prefix + str(task.get("task_key", "?"))
        kind = task_type(task)
        if kind == "for_each":
            inner = (task.get("for_each_task") or {}).get("task") or {}
            return self._tasks(inner, job_clusters, git_source, prefix=f"{key} > ")
        source, detail = _source_and_detail(task, kind, git_source)
        return [Task(
            key=key,
            type=kind,
            compute=self._compute(task, kind, job_clusters),
            source=source,
            libraries=list(task.get("libraries") or []),
            detail=detail,
        )]

    def _compute(self, task: dict, kind: str, job_clusters: dict) -> Compute | None:
        if task.get("job_cluster_key"):
            key = task["job_cluster_key"]
            label = f"job cluster '{key}'"
            if key not in job_clusters:
                return Compute(label, "job_cluster", note="job cluster definition not found")
            return _from_spec(label, "job_cluster", job_clusters[key])
        if task.get("new_cluster"):
            return _from_spec("task cluster", "new_cluster", task["new_cluster"])
        if task.get("existing_cluster_id"):
            return self._existing_cluster(task["existing_cluster_id"])
        if kind.startswith("sql"):
            warehouse = (task.get("sql_task") or {}).get("warehouse_id", "?")
            return Compute(f"SQL warehouse {warehouse}", "sql_warehouse")
        if kind == "pipeline":
            return Compute("pipeline", "pipeline")
        if kind in ("run_job", "condition"):
            return None
        return Compute("serverless", "serverless")

    def _existing_cluster(self, cluster_id: str) -> Compute:
        if cluster_id not in self._clusters:
            try:
                spec = self._api.get_cluster(cluster_id)
            except ApiError as error:
                compute = Compute(
                    f"all-purpose cluster {cluster_id}", "existing_cluster",
                    note=f"cluster settings could not be read ({error.short})",
                )
            else:
                name = spec.get("cluster_name") or cluster_id
                compute = _from_spec(f"all-purpose cluster '{name}'", "existing_cluster", spec)
                try:
                    compute.libraries = [
                        status.get("library", {})
                        for status in self._api.cluster_libraries(cluster_id)
                        if str(status.get("status", "")).upper() in ACTIVE_LIBRARY_STATUSES
                    ]
                except ApiError as error:
                    compute.note = f"cluster libraries could not be read ({error.short})"
            self._clusters[cluster_id] = compute
        return self._clusters[cluster_id]

    def _health(self, job_id: int) -> RunHealth | None:
        try:
            runs = self._api.list_runs(job_id, limit=self._run_history_limit)
        except ApiError:
            return None
        states = []
        for run in runs:
            state = (run.get("state") or {}).get("result_state")
            if not state:
                state = ((run.get("status") or {}).get("termination_details") or {}).get("code")
            states.append(state or "UNKNOWN")
        return RunHealth(states)


def _from_spec(label: str, kind: str, spec: dict) -> Compute:
    return Compute(
        label=label,
        kind=kind,
        spark_version=spec.get("spark_version"),
        spark_conf=dict(spec.get("spark_conf") or {}),
        spark_env_vars=dict(spec.get("spark_env_vars") or {}),
        init_scripts=list(spec.get("init_scripts") or []),
        data_security_mode=spec.get("data_security_mode"),
        docker_image=(spec.get("docker_image") or {}).get("url"),
    )


def _source_and_detail(task: dict, kind: str, git_source: dict | None) -> tuple[TaskSource | None, str]:
    if kind == "notebook":
        notebook = task["notebook_task"]
        return _source(notebook.get("notebook_path"), notebook.get("source"), git_source, "notebook"), ""
    if kind == "python_file":
        python = task["spark_python_task"]
        return _source(python.get("python_file"), python.get("source"), git_source, "file"), ""
    if kind == "sql_file":
        sql_file = task["sql_task"]["file"]
        return _source(sql_file.get("path"), sql_file.get("source"), git_source, "sql_file"), ""
    if kind == "wheel":
        wheel = task["python_wheel_task"]
        return None, f"{wheel.get('package_name')}:{wheel.get('entry_point')}"
    if kind == "jar":
        return None, task["spark_jar_task"].get("main_class_name", "")
    if kind == "spark_submit":
        return None, " ".join(task["spark_submit_task"].get("parameters", []))[:300]
    if kind == "run_job":
        return None, f"runs job {task['run_job_task'].get('job_id')}"
    if kind == "pipeline":
        return None, f"pipeline {task['pipeline_task'].get('pipeline_id')}"
    return None, ""


def _source(path: str | None, declared: str | None, git_source: dict | None, kind: str) -> TaskSource | None:
    """Where a task's file comes from; a task's source defaults to GIT when the job has a git_source."""
    if not path:
        return None
    declared_source = (declared or ("GIT" if git_source else "WORKSPACE")).upper()
    origin = origin_of(path)
    if declared_source == "GIT" and origin in ("relative", "workspace"):
        origin = "git"
    elif origin == "relative":
        origin = "workspace"
    return TaskSource(path, origin, kind)
