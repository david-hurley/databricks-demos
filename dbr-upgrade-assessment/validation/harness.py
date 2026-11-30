"""Seed the validation estate into a workspace, assess it, and check the results.

    python validation/harness.py offline
    python validation/harness.py --profile <p> seed
    python validation/harness.py --profile <p> run
    python validation/harness.py --profile <p> notebook-run --mode no-isolation [--embedded-hms]
    python validation/harness.py --profile <p> notebook-run --mode dedicated [--schema <catalog.schema>]
    python validation/harness.py --profile <p> preflight-run --mode no-isolation [--embedded-hms]
    python validation/harness.py --profile <p> check --assessment <assessment.json>
    python validation/harness.py --profile <p> teardown

Seeding creates notebooks, files and job definitions under
/Users/<you>/dbr-assess-validation. The jobs are never run. Only
notebook-run starts compute: one single-node job cluster that ends with the run.
"""

from __future__ import annotations

import argparse
import base64
import json
import posixpath
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(PROJECT / "src"), str(PROJECT)]

from dbr_assess.api import ApiClient, ApiError  # noqa: E402
from dbr_assess.assess import AssessmentConfig, run_assessment  # noqa: E402
from dbr_assess.report import to_json, write_local  # noqa: E402
from validation.estate import PREFIX, TAG, estate  # noqa: E402
from validation.offline import OFFLINE_ROOT, OfflineApi  # noqa: E402
from validation.oracle import check, load_fixtures, render  # noqa: E402

STATE_DIR = PROJECT / "validation" / ".state"
ROOT_NAME = "dbr-assess-validation"
PREFERRED_NODE_TYPES = ("m5d.large", "m5.large", "i3.xlarge", "Standard_D4ds_v5", "Standard_DS3_v2", "n2-standard-4")
RUNTIMES = {"no-isolation": "13.3.x-scala2.12", "dedicated": "14.3.x-scala2.12"}
# A throwaway in-memory Hive metastore, so a no-isolation cluster in a workspace
# without legacy HMS can still exercise Hive-metastore table writes.
EMBEDDED_HMS_CONF = {
    "spark.sql.catalogImplementation": "hive",
    "spark.sql.hive.metastore.version": "2.3.9",
    "spark.sql.hive.metastore.jars": "builtin",
    "spark.hadoop.javax.jdo.option.ConnectionURL": "jdbc:derby:memory:dbr_assess_hms;create=true",
    "spark.hadoop.javax.jdo.option.ConnectionDriverName": "org.apache.derby.jdbc.EmbeddedDriver",
    "spark.hadoop.datanucleus.autoCreateSchema": "true",
    "spark.hadoop.datanucleus.schema.autoCreateTables": "true",
    "spark.hadoop.datanucleus.fixedDatastore": "false",
    "spark.hadoop.hive.metastore.schema.verification": "false",
    "spark.sql.warehouse.dir": "file:/local_disk0/tmp/dbr_assess_hms_warehouse",
}


# -- state --------------------------------------------------------------------------

def _state_path(profile: str | None) -> Path:
    return STATE_DIR / f"{profile or 'default'}.json"


def _load_state(profile: str | None) -> dict | None:
    path = _state_path(profile)
    return json.loads(path.read_text()) if path.exists() else None


def _require_state(profile: str | None) -> dict:
    state = _load_state(profile)
    if state is None:
        sys.exit("Nothing seeded for this profile yet: run `seed` first.")
    return state


def _save_state(profile: str | None, state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    _state_path(profile).write_text(json.dumps(state, indent=2))


def _report(assessment: dict, state: dict) -> int:
    results = check(
        assessment, estate(state["root"], state["node_type"]), state["root"], rejected=state["rejected"]
    )
    print(render(results))
    return 0 if all(result.status != "fail" for result in results) else 1


# -- commands -----------------------------------------------------------------------

def offline(_args) -> int:
    api = OfflineApi()
    result = run_assessment(api, AssessmentConfig(job_ids=list(api.jobs)), log=lambda _: None)
    state = {"root": OFFLINE_ROOT, "node_type": "offline.node", "rejected": {}}
    return _report(json.loads(to_json(result)), state)


def seed(api: ApiClient, args) -> int:
    me = api.current_user()
    root = f"/Users/{me}/{ROOT_NAME}"
    previous = _load_state(args.profile)
    if previous:
        _delete_jobs(api, previous, me)
    node_type = _pick_node_type(api)
    print(f"Uploading fixtures and the tool to {root}")
    for fixture in load_fixtures():
        _import(api, f"{root}/fixtures/{fixture.workspace}", fixture.text.encode(), fixture.language)
    for path in sorted((PROJECT / "src" / "dbr_assess").rglob("*.py")):
        relative = path.relative_to(PROJECT).as_posix()
        _import(api, f"{root}/tool/{relative}", path.read_bytes())
    for path in sorted((PROJECT / "notebooks").glob("*.py")):
        _import(api, f"{root}/tool/notebooks/{path.stem}", path.read_bytes(), "PYTHON")

    jobs, rejected = {}, {}
    for spec in estate(root, node_type):
        try:
            jobs[spec.key] = api.post("/api/2.1/jobs/create", spec.settings)["job_id"]
            print(f"  created {spec.key} ({jobs[spec.key]})")
        except ApiError as error:
            rejected[spec.key] = error.message[:300]
            kind = "optional, will be skipped" if spec.optional else "REQUIRED"
            print(f"  refused {spec.key} [{kind}]: {error.message[:200]}")
    _save_state(args.profile, {
        "root": root, "node_type": node_type, "jobs": jobs, "rejected": rejected,
        "seeded_at": datetime.now(timezone.utc).isoformat(),
    })
    print(f"Seeded {len(jobs)} job definitions (none run), {len(rejected)} refused. Node type {node_type}.")
    return 0


def run_local(api: ApiClient, args) -> int:
    state = _require_state(args.profile)
    config = AssessmentConfig(job_ids=list(state["jobs"].values()), llm_endpoint=args.llm_endpoint)
    result = run_assessment(api, config)
    out = STATE_DIR / f"reports-{datetime.now():%Y%m%d-%H%M%S}"
    write_local(result, str(out))
    print(f"Reports: {out}")
    return _report(json.loads(to_json(result)), state)


def _run_notebook(api: ApiClient, state: dict, notebook: str, args, parameters: dict) -> dict | None:
    """Run a tool notebook on a single-node job cluster; its exit value, or None if it failed."""
    runtime = args.runtime or RUNTIMES[args.mode]
    spark_conf = {"spark.databricks.cluster.profile": "singleNode", "spark.master": "local[*]"}
    if args.embedded_hms:
        spark_conf.update(EMBEDDED_HMS_CONF)
    cluster = {
        "spark_version": runtime,
        "node_type_id": state["node_type"],
        "num_workers": 0,
        "spark_conf": spark_conf,
        "custom_tags": {"ResourceClass": "SingleNode"},
        "data_security_mode": "NONE" if args.mode == "no-isolation" else "SINGLE_USER",
    }
    if args.mode == "dedicated":
        cluster["single_user_name"] = api.current_user()
    submitted = api.post("/api/2.1/jobs/runs/submit", {
        "run_name": f"{ROOT_NAME} {notebook} ({args.mode}, {runtime})",
        "tasks": [{
            "task_key": "notebook",
            "new_cluster": cluster,
            "notebook_task": {
                "notebook_path": f"{state['root']}/tool/notebooks/{notebook}",
                "base_parameters": parameters,
            },
            "timeout_seconds": 3600,
        }],
    })
    run = _wait_for_run(api, submitted["run_id"], args.timeout_minutes)
    output = api.get("/api/2.1/jobs/runs/get-output", {"run_id": run["tasks"][0]["run_id"]})
    if (run.get("state") or {}).get("result_state") != "SUCCESS":
        print(f"Notebook run failed: {output.get('error', run.get('state'))}")
        print((output.get("error_trace") or "")[-3000:])
        return None
    return json.loads((output.get("notebook_output") or {}).get("result") or "{}")


def preflight_run(api: ApiClient, args) -> int:
    state = _require_state(args.profile)
    summary = _run_notebook(api, state, "preflight", args, {
        "sample_jobs": "50",
        "output_folder": f"{state['root']}/reports",
        "table_check_schema": args.schema or ("dbr_assess" if args.embedded_hms else ""),
        "llm_endpoint": args.llm_endpoint or "",
    })
    if summary is None:
        return 1
    for check in summary.get("checks", []):
        print(f"{check['status']:<5} {check['check']}: {check['detail']}")
        if check["advice"]:
            print(f"      advice: {check['advice']}")
    print("Preflight says ready." if summary.get("ready") else "Preflight found failures.")
    return 0 if summary.get("ready") else 1


def notebook_run(api: ApiClient, args) -> int:
    state = _require_state(args.profile)
    parameters = {
        "target_dbr": "17.3",
        "job_ids": ",".join(str(job_id) for job_id in state["jobs"].values()),
        "output_folder": f"{state['root']}/reports",
        "output_schema": args.schema or ("dbr_assess" if args.embedded_hms else ""),
        "llm_endpoint": args.llm_endpoint or "",
    }
    summary = _run_notebook(api, state, "run_assessment", args, parameters)
    if summary is None:
        return 1
    print(f"Notebook summary: {json.dumps(summary, indent=2)}")
    assessment = json.loads(api.export_text(f"{summary['report_folder']}/assessment.json", notebook=False))
    baseline = assessment.get("baseline") or {}
    print(f"Assessed from: DBR {baseline.get('runtime')}, Python {baseline.get('python')}")
    code = _report(assessment, state)
    schema = parameters["output_schema"]
    if schema:
        rows = summary.get("table_rows") or {}
        if all(rows.get(f"{schema}.{table}", 0) > 0 for table in ("runs", "jobs", "findings")):
            print(f"PASS  tables: {rows}")
        else:
            print(f"FAIL  tables: expected rows read back from {schema}.runs/jobs/findings, got {rows}")
            code = 1
    return code


def check_file(_api, args) -> int:
    state = _require_state(args.profile)
    return _report(json.loads(Path(args.assessment).read_text()), state)


def teardown(api: ApiClient, args) -> int:
    state = _load_state(args.profile) or {}
    me = api.current_user()
    deleted = _delete_jobs(api, state, me)
    for job in api.list_jobs():
        if _is_seeded(job, me):
            deleted += _delete_job(api, job["job_id"], me)
    root = state.get("root") or f"/Users/{me}/{ROOT_NAME}"
    if not root.endswith(f"/{ROOT_NAME}"):
        sys.exit(f"Refusing to delete unexpected folder {root}")
    try:
        api.post("/api/2.0/workspace/delete", {"path": root, "recursive": True})
        print(f"Deleted {root}")
    except ApiError as error:
        if error.status != 404:
            raise
    _state_path(args.profile).unlink(missing_ok=True)
    print(f"Deleted {deleted} job(s).")
    return 0


# -- helpers --------------------------------------------------------------------------

def _import(api: ApiClient, path: str, content: bytes, language: str | None = None) -> None:
    api.mkdirs(posixpath.dirname(path))
    body = {"path": path, "content": base64.b64encode(content).decode("ascii"), "overwrite": True}
    body.update({"format": "SOURCE", "language": language} if language else {"format": "AUTO"})
    api.post("/api/2.0/workspace/import", body)


def _is_seeded(job: dict, me: str) -> bool:
    settings = job.get("settings") or {}
    return (settings.get("name", "").startswith(PREFIX) and TAG in (settings.get("tags") or {})
            and job.get("creator_user_name") == me)


def _delete_jobs(api: ApiClient, state: dict, me: str) -> int:
    return sum(_delete_job(api, job_id, me) for job_id in (state.get("jobs") or {}).values())


def _delete_job(api: ApiClient, job_id: int, me: str) -> int:
    """Delete a job only if it is one the harness seeded: a stale state file can hold
    IDs from another workspace, where the same IDs belong to someone else's jobs."""
    try:
        if not _is_seeded(api.get_job(job_id), me):
            print(f"  kept job {job_id}: not a seeded validation job")
            return 0
        api.post("/api/2.1/jobs/delete", {"job_id": job_id})
        return 1
    except ApiError as error:
        if error.status in (400, 404):  # already gone
            return 0
        raise


def _pick_node_type(api: ApiClient) -> str:
    node_types = api.get("/api/2.0/clusters/list-node-types").get("node_types", [])
    available = {
        node["node_type_id"]: node for node in node_types
        if not node.get("is_deprecated") and not node.get("is_hidden")
    }
    for preferred in PREFERRED_NODE_TYPES:
        if preferred in available:
            return preferred
    candidates = [n for n in available.values() if n.get("memory_mb", 0) >= 8192 and not n.get("num_gpus")]
    if not candidates:
        sys.exit("No suitable node type found in this workspace.")
    return min(candidates, key=lambda n: (n.get("num_cores", 0), n.get("memory_mb", 0)))["node_type_id"]


def _wait_for_run(api: ApiClient, run_id: int, timeout_minutes: int) -> dict:
    deadline = time.monotonic() + timeout_minutes * 60
    last = None
    while True:
        run = api.get("/api/2.1/jobs/runs/get", {"run_id": run_id})
        state = run.get("state") or {}
        current = (state.get("life_cycle_state"), state.get("result_state"))
        if last is None:
            print(f"Run {run_id}: {run.get('run_page_url')}")
        if current != last:
            print(f"  {current[0]} {current[1] or ''}".rstrip())
            last = current
        if current[0] in ("TERMINATED", "SKIPPED", "INTERNAL_ERROR"):
            return run
        if time.monotonic() > deadline:
            sys.exit(f"Timed out after {timeout_minutes} minutes; run {run_id} is still {current[0]}")
        time.sleep(20)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", help="Databricks CLI profile; required for workspace commands")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("offline", help="check the estate without a workspace")
    commands.add_parser("seed", help="upload fixtures and the tool, create the job definitions")
    run_parser = commands.add_parser("run", help="assess the seeded jobs from this machine")
    run_parser.add_argument("--llm-endpoint")
    for name, help_text in (
        ("notebook-run", "assess the seeded jobs from the run_assessment notebook on a cluster"),
        ("preflight-run", "run the preflight notebook on a cluster"),
    ):
        notebook_parser = commands.add_parser(name, help=help_text)
        notebook_parser.add_argument("--mode", choices=sorted(RUNTIMES), required=True)
        notebook_parser.add_argument("--runtime", help="override the runtime key, e.g. 14.3.x-scala2.12")
        notebook_parser.add_argument("--embedded-hms", action="store_true",
                                     help="give the cluster an in-memory Hive metastore and use it for tables")
        notebook_parser.add_argument("--schema", help="schema for the table writes")
        notebook_parser.add_argument("--llm-endpoint")
        notebook_parser.add_argument("--timeout-minutes", type=int, default=45)
    check_parser = commands.add_parser("check", help="check an assessment.json from a manual run")
    check_parser.add_argument("--assessment", required=True)
    commands.add_parser("teardown", help="delete the seeded jobs and folder")
    args = parser.parse_args(argv)

    if args.command == "offline":
        return offline(args)
    if not args.profile:
        parser.error("--profile is required for workspace commands")
    # Unlike the assessment, the harness creates, runs and deletes its own jobs.
    api = ApiClient.from_sdk(args.profile, allow_writes=True)
    handlers = {"seed": seed, "run": run_local, "notebook-run": notebook_run,
                "preflight-run": preflight_run, "check": check_file, "teardown": teardown}
    return handlers[args.command](api, args)


if __name__ == "__main__":
    sys.exit(main())
