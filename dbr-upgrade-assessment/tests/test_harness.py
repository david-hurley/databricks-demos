"""Seed and teardown, the harness steps that write to a workspace, against a recording API."""

import argparse
import json

import pytest

from dbr_assess.api import ApiError
from validation import harness
from validation.estate import PREFIX, TAG

USER = "someone@example.com"


class RecordingApi:
    def __init__(self, refuse=()):
        self.refuse = set(refuse)
        self.imports, self.deleted_paths, self.jobs = [], [], []
        self.next_id = 500

    def current_user(self):
        return USER

    def mkdirs(self, path):
        pass

    def get(self, path, params=None):
        assert path == "/api/2.0/clusters/list-node-types"
        return {"node_types": [{"node_type_id": "r5.4xlarge"}, {"node_type_id": "m5d.large"}]}

    def post(self, path, body):
        if path == "/api/2.0/workspace/import":
            self.imports.append(body)
        elif path == "/api/2.0/workspace/delete":
            self.deleted_paths.append(body["path"])
        elif path == "/api/2.1/jobs/create":
            key = body["name"][len(PREFIX):]
            if key in self.refuse:
                raise ApiError(400, "INVALID_PARAMETER_VALUE", f"{key} is not allowed", path)
            self.next_id += 1
            self.jobs.append({"job_id": self.next_id, "creator_user_name": USER, "settings": body})
            return {"job_id": self.next_id}
        elif path == "/api/2.1/jobs/delete":
            self.jobs = [job for job in self.jobs if job["job_id"] != body["job_id"]]
        return {}

    def list_jobs(self):
        yield from list(self.jobs)

    def get_job(self, job_id):
        for job in self.jobs:
            if job["job_id"] == job_id:
                return job
        raise ApiError(404, "RESOURCE_DOES_NOT_EXIST", f"job {job_id} does not exist", "/api/2.1/jobs/get")


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "STATE_DIR", tmp_path)
    return tmp_path


def test_seed_uploads_everything_and_records_refused_shapes(state_dir, capsys):
    api = RecordingApi(refuse={"legacy_egg"})
    harness.seed(api, argparse.Namespace(profile="test"))
    state = json.loads((state_dir / "test.json").read_text())
    root = f"/Users/{USER}/dbr-assess-validation"
    assert state["root"] == root and state["node_type"] == "m5d.large"
    assert "legacy_egg" in state["rejected"] and "legacy_egg" not in state["jobs"]
    assert len(state["jobs"]) == len(api.jobs) == 11
    assert all(job["settings"]["name"].startswith(PREFIX) and TAG in job["settings"]["tags"] for job in api.jobs)
    assert all("schedule" not in job["settings"] for job in api.jobs)  # never runs on its own
    imported = {body["path"]: body for body in api.imports}
    assert imported[f"{root}/fixtures/etl/ingest_sales"]["language"] == "PYTHON"
    assert imported[f"{root}/fixtures/etl/aggregate_sql"]["language"] == "SQL"
    assert imported[f"{root}/fixtures/init/install_deps.sh"]["format"] == "AUTO"
    assert f"{root}/tool/src/dbr_assess/assess.py" in imported
    assert imported[f"{root}/tool/notebooks/preflight"]["format"] == "SOURCE"
    assert "optional, will be skipped" in capsys.readouterr().out


def test_teardown_deletes_only_the_seeded_jobs_and_folder(state_dir):
    api = RecordingApi()
    harness.seed(api, argparse.Namespace(profile="test"))
    unrelated = {"job_id": 1, "creator_user_name": USER, "settings": {"name": "nightly etl", "tags": {}}}
    api.jobs.append(unrelated)
    harness.teardown(api, argparse.Namespace(profile="test"))
    assert api.jobs == [unrelated]
    assert api.deleted_paths == [f"/Users/{USER}/dbr-assess-validation"]
    assert not (state_dir / "test.json").exists()


def test_teardown_refuses_an_unexpected_folder(state_dir):
    (state_dir / "test.json").write_text(json.dumps({"root": f"/Users/{USER}/projects", "jobs": {}}))
    with pytest.raises(SystemExit):
        harness.teardown(RecordingApi(), argparse.Namespace(profile="test"))


def test_teardown_keeps_jobs_it_did_not_seed(state_dir):
    # A state file from another workspace can name IDs that belong to someone else's jobs here.
    api = RecordingApi()
    someone_elses = {"job_id": 7, "creator_user_name": USER, "settings": {"name": "nightly etl", "tags": {}}}
    api.jobs.append(someone_elses)
    root = f"/Users/{USER}/dbr-assess-validation"
    (state_dir / "test.json").write_text(json.dumps({"root": root, "jobs": {"ingest_sales": 7}}))
    harness.teardown(api, argparse.Namespace(profile="test"))
    assert api.jobs == [someone_elses]
