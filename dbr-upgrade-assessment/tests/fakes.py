"""In-memory stand-ins for the REST API and Spark, shaped like their real responses."""

from __future__ import annotations

from types import SimpleNamespace

from dbr_assess.api import ApiError, dbfs_api_path, workspace_api_path

USER_HOME = "/Users/someone@example.com"


def notebook(*cells: str, language: str = "python") -> str:
    """A SOURCE-format notebook export with the given cells."""
    prefix = {"python": "#", "sql": "--", "scala": "//", "r": "#"}[language]
    separator = f"\n\n{prefix} COMMAND ----------\n\n"
    return f"{prefix} Databricks notebook source\n" + separator.join(cells) + "\n"


def magic(text: str, language: str = "python") -> str:
    """A cell written in another language, as the exporter writes it (MAGIC lines)."""
    prefix = {"python": "#", "sql": "--", "scala": "//"}[language]
    return "\n".join(f"{prefix} MAGIC {line}".rstrip() for line in text.split("\n"))


def job(job_id: int, name: str, tasks: list[dict], **settings) -> dict:
    return {
        "job_id": job_id,
        "creator_user_name": "someone@example.com",
        "settings": {"name": name, "tasks": tasks, **settings},
    }


def _missing(path: str):
    raise ApiError(404, "RESOURCE_DOES_NOT_EXIST", f"{path} does not exist", path)


class FakeApi:
    def __init__(
        self,
        jobs=(),
        *,
        clusters=None,
        cluster_libraries=None,
        workspace=None,
        dbfs=None,
        runs=None,
        endpoints=None,
        responses=None,
        list_without_tasks=False,
    ):
        self.jobs = {entry["job_id"]: entry for entry in jobs}
        self.clusters = clusters or {}
        self.cluster_library_map = cluster_libraries or {}
        # path -> (object_type, language, text); language is None for files
        self.workspace = workspace or {}
        self.dbfs = dbfs or {}
        self.runs = runs or {}
        self.endpoints = endpoints or {}
        self.responses = list(responses or [])
        self.list_without_tasks = list_without_tasks
        self.queries: list[dict] = []
        self.uploads: dict[str, bytes] = {}
        self.folders: list[str] = []
        self.get_job_calls: list[int] = []
        self.export_calls: list[str] = []

    def list_jobs(self):
        for entry in self.jobs.values():
            settings = dict(entry["settings"])
            if self.list_without_tasks:
                settings.pop("tasks", None)
            yield {"job_id": entry["job_id"], "settings": settings,
                   "creator_user_name": entry.get("creator_user_name")}

    def get_job(self, job_id):
        self.get_job_calls.append(job_id)
        if job_id not in self.jobs:
            _missing(f"job {job_id}")
        return self.jobs[job_id]

    def list_runs(self, job_id, limit=5):
        return self.runs.get(job_id, [])[:limit]

    def get_cluster(self, cluster_id):
        if cluster_id not in self.clusters:
            _missing(cluster_id)
        return self.clusters[cluster_id]

    def cluster_libraries(self, cluster_id):
        # Library statuses, as /libraries/cluster-status returns them.
        return list(self.cluster_library_map.get(cluster_id, []))

    def get_status(self, path):
        entry = self.workspace.get(workspace_api_path(path))
        if entry is None:
            _missing(path)
        object_type, language, _ = entry
        status = {"object_type": object_type, "path": path}
        if language:
            status["language"] = language
        return status

    def export_text(self, path, *, notebook):
        self.export_calls.append(path)
        entry = self.workspace.get(workspace_api_path(path))
        if entry is None:
            _missing(path)
        return entry[2]

    def dbfs_read_text(self, path, max_bytes):
        text = self.dbfs.get(dbfs_api_path(path))
        if text is None:
            _missing(path)
        return text[:max_bytes], len(text) > max_bytes

    def get_serving_endpoint(self, name):
        if name not in self.endpoints:
            _missing(name)
        return self.endpoints[name]

    def query_endpoint(self, name, payload, timeout=300.0):
        self.queries.append(payload)
        return self.responses.pop(0)

    def current_user(self):
        return "someone@example.com"

    def mkdirs(self, path):
        self.folders.append(path)

    def import_file(self, path, content):
        self.uploads[path] = content


class FakeWriter:
    def __init__(self, frame):
        self.frame = frame
        self.options = {}

    def format(self, name):
        self.frame.format = name
        return self

    def mode(self, name):
        self.frame.mode = name
        return self

    def option(self, key, value):
        self.options[key] = value
        return self

    def saveAsTable(self, name):
        self.frame.spark.saved[name] = self.frame


class FakeFrame:
    def __init__(self, spark, rows, schema):
        self.spark, self.rows, self.schema = spark, rows, schema
        self.write = FakeWriter(self)


class FakeSpark:
    version = "3.4.1"

    def __init__(self, tables=None, conf=None):
        self.statements: list[str] = []
        self.saved: dict[str, FakeFrame] = {}
        self.tables = dict(tables or {})  # name -> columns, for tables that already exist
        self.catalog = SimpleNamespace(tableExists=lambda name: name in self.tables)
        settings = dict(conf or {})
        self.conf = SimpleNamespace(get=lambda key, *default: settings.get(key, *default))

    def table(self, name):
        return SimpleNamespace(columns=self.tables[name])

    def sql(self, statement):
        self.statements.append(statement)

    def createDataFrame(self, rows, schema):
        return FakeFrame(self, rows, schema)
