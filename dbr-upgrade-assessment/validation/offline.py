"""The estate served from memory, so the harness can be checked without a workspace."""

from __future__ import annotations

from dbr_assess.api import ApiError, workspace_api_path

from .estate import estate
from .oracle import load_fixtures

OFFLINE_ROOT = "/Users/someone@example.com/dbr-assess-validation"


class OfflineApi:
    """Answers the read calls the assessment makes, from the estate and fixtures."""

    def __init__(self, root: str = OFFLINE_ROOT):
        self.specs = estate(root, "offline.node")
        self.jobs = {
            1000 + index: {"job_id": 1000 + index, "creator_user_name": "someone@example.com",
                           "settings": spec.settings}
            for index, spec in enumerate(self.specs)
        }
        self.workspace = {
            f"{root}/fixtures/{fixture.workspace}": fixture for fixture in load_fixtures()
        }

    @staticmethod
    def _missing(path):
        raise ApiError(404, "RESOURCE_DOES_NOT_EXIST", f"{path} does not exist", str(path))

    def get_job(self, job_id):
        return self.jobs.get(job_id) or self._missing(f"job {job_id}")

    def list_jobs(self):
        yield from self.jobs.values()

    def list_runs(self, job_id, limit=5):
        return []

    def get_cluster(self, cluster_id):
        self._missing(cluster_id)

    def cluster_libraries(self, cluster_id):
        return []

    def get_status(self, path):
        fixture = self.workspace.get(workspace_api_path(path)) or self._missing(path)
        if fixture.notebook:
            return {"object_type": "NOTEBOOK", "language": fixture.language}
        return {"object_type": "FILE"}

    def export_text(self, path, *, notebook):
        return (self.workspace.get(workspace_api_path(path)) or self._missing(path)).text

    def dbfs_read_text(self, path, max_bytes):
        self._missing(path)  # DBFS root is off in the workspaces this stands in for

    def get_serving_endpoint(self, name):
        self._missing(name)
