# Databricks notebook source
# MAGIC %md
# MAGIC # Runtime assessment preflight
# MAGIC
# MAGIC Checks, in this workspace and on this cluster, everything the assessment relies on: the
# MAGIC Python version, notebook sign-in, importing the package, reading jobs, clusters, notebooks
# MAGIC and DBFS files, and the tool's own parsing of a sample of your real jobs. It makes only
# MAGIC GET requests and never writes workspace files, tables, jobs, or clusters. Running the
# MAGIC notebook still consumes the attached cluster and produces normal platform audit records.
# MAGIC
# MAGIC Run it before `run_assessment`, on the cluster you plan to use for that.

# COMMAND ----------

dbutils.widgets.text("sample_jobs", "50")
dbutils.widgets.text("llm_endpoint", "")

# COMMAND ----------

import itertools
import json
import os
import platform
import sys
import urllib.error
import urllib.parse
import urllib.request

context = dbutils.notebook.entry_point.getDbutils().notebook().getContext()
HOST = context.apiUrl().get().rstrip("/")
TOKEN = context.apiToken().get()
results = []


# A GET-only client for the checks that must work before the package import.
def call(path, params=None):
    url = HOST + path + ("?" + urllib.parse.urlencode(params) if params else "")
    request = urllib.request.Request(
        url,
        method="GET",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = response.read()
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"HTTP {error.code}: {error.read().decode('utf-8', 'replace')[:300]}") from None
    return json.loads(payload) if payload else {}


def record(name, status, detail, advice=""):
    results.append({"check": name, "status": status, "detail": detail, "advice": advice})


def run_check(name, function, advice_on_failure=""):
    try:
        function()
    except Exception as error:  # every failure is reported, none stops the preflight
        record(name, "FAIL", f"{type(error).__name__}: {error}"[:500], advice_on_failure)


def widget(name):
    return dbutils.widgets.get(name).strip()


notebook_path = context.notebookPath().get()
project_root = os.path.dirname(os.path.dirname(notebook_path))
if not project_root.startswith("/Workspace"):
    project_root = "/Workspace" + project_root

# COMMAND ----------

def check_runtime():
    runtime = os.environ.get("DATABRICKS_RUNTIME_VERSION", "unknown")
    python = platform.python_version()
    ok = sys.version_info >= (3, 10)
    record("Runtime", "PASS" if ok else "FAIL", f"DBR {runtime}, Python {python}",
           "" if ok else "Use a cluster on DBR 13.3 LTS or later (Python 3.10+).")


def check_access_mode():
    cluster_id = spark.conf.get("spark.databricks.clusterUsageTags.clusterId")
    cluster = call("/api/2.0/clusters/get", {"cluster_id": cluster_id})
    mode = cluster.get("data_security_mode", "not set")
    record("Access mode", "INFO", f"this cluster: {mode} ({cluster.get('spark_version')})")


def check_sign_in():
    user = call("/api/2.0/preview/scim/v2/Me").get("userName")
    record("Sign-in from the notebook", "PASS", f"calls the workspace API as {user}")


package = {}


def check_import():
    sys.path.insert(0, os.path.join(project_root, "src"))
    import dbr_assess
    from dbr_assess.api import ApiClient
    from dbr_assess.inventory import InventoryBuilder
    from dbr_assess.llm import LlmReviewer
    from dbr_assess.sources import SourceCollector

    package.update(api=ApiClient.from_notebook(dbutils),
                   InventoryBuilder=InventoryBuilder, LlmReviewer=LlmReviewer, SourceCollector=SourceCollector)
    record("Import the package", "PASS",
           f"dbr_assess {dbr_assess.__version__} from {os.path.dirname(dbr_assess.__file__)}")


def package_missing(name):
    """The remaining checks use the tool's own API client, so they need the import."""
    if "api" in package:
        return False
    record(name, "SKIP", "the package didn't import")
    return True


run_check("Runtime", check_runtime)
run_check("Access mode", check_access_mode)
run_check("Sign-in from the notebook", check_sign_in,
          "The notebook context couldn't call the API; check workspace network settings.")
run_check("Import the package", check_import,
          "Workspace files couldn't be imported on this cluster. Use the laptop CLI instead.")

# COMMAND ----------

sample = {"jobs": [], "notebook": None, "dbfs": None, "cluster": None}


def check_jobs():
    if package_missing("List jobs"):
        return
    limit = int(widget("sample_jobs") or 50)
    jobs = list(itertools.islice(package["api"].list_jobs(), limit))
    sample["jobs"] = jobs
    record("List jobs", "PASS" if jobs else "WARN", f"{len(jobs)} job(s) sampled",
           "" if jobs else "No jobs are visible to this user; run as a workspace admin to see them all.")


def check_parsing():
    if package_missing("Parse your jobs"):
        return
    builder = package["InventoryBuilder"](package["api"], include_run_history=False)
    kinds, runtimes, task_types, failures = {}, {}, {}, []
    for raw in sample["jobs"]:
        try:
            job = builder.build(raw)
        except Exception as error:
            failures.append(f"job {raw.get('job_id')}: {type(error).__name__}: {error}")
            continue
        for task in job.tasks:
            task_types[task.type] = task_types.get(task.type, 0) + 1
            if task.compute is not None:
                kinds[task.compute.kind] = kinds.get(task.compute.kind, 0) + 1
                if task.compute.spark_version:
                    label = task.compute.runtime.label
                    runtimes[label] = runtimes.get(label, 0) + 1
                for script in task.compute.init_scripts:
                    for storage, value in script.items():
                        if storage == "dbfs" and isinstance(value, dict) and not sample["dbfs"]:
                            sample["dbfs"] = value.get("destination")
                if task.compute.kind == "existing_cluster":
                    if task.compute.note:
                        sample["cluster_error"] = f"{task.compute.label}: {task.compute.note}"
                    elif task.compute.spark_version:
                        sample["cluster"] = sample["cluster"] or task.compute.label
            if task.source and task.source.origin == "workspace" and task.source.kind == "notebook":
                sample["notebook"] = sample["notebook"] or task.source.path
            if task.source and task.source.origin == "dbfs":
                sample["dbfs"] = sample["dbfs"] or task.source.path
    detail = (f"task types {task_types}; compute {kinds}; current runtimes {runtimes}"
              + (f"; {len(failures)} failed: {failures[:3]}" if failures else ""))
    record("Parse your jobs", "FAIL" if failures else "PASS", detail,
           "Send the failing job IDs to the tool's maintainers." if failures else "")


def check_export():
    if not sample["notebook"]:
        record("Export a notebook", "SKIP", "no workspace notebook task in the sample")
        return
    loaded = package["SourceCollector"](package["api"]).load(sample["notebook"], "workspace", "notebook")
    if isinstance(loaded, str):
        record("Export a notebook", "FAIL", loaded, "The user needs read access to the jobs' notebooks.")
    elif loaded.truncated:
        record("Export a notebook", "WARN", f"{sample['notebook']}: exceeds the analysis size limit",
               "The assessment will mark this source as not fully analyzed.")
    else:
        record("Export a notebook", "PASS", f"{sample['notebook']}: {len(loaded.cells())} cells")


def check_dbfs():
    path = sample["dbfs"]
    if not path:
        record("Read from DBFS", "SKIP", "no task in the sample uses a DBFS file or init script")
        return
    loaded = package["SourceCollector"](package["api"]).load(path, "dbfs", "file")
    if not isinstance(loaded, str):
        record("Read from DBFS", "PASS", f"{path}: read {len(loaded.text)} characters")
    elif "not found" in loaded:
        record("Read from DBFS", "WARN", loaded,
               "A job references a missing DBFS file; the assessment will list it as not analyzed.")
    else:
        record("Read from DBFS", "FAIL", loaded,
               "DBFS-hosted code will be listed as not analyzed.")


def check_cluster():
    if sample.get("cluster_error"):
        record("Read an all-purpose cluster", "FAIL", sample["cluster_error"],
               "Cluster settings or libraries could not be read; grant CAN ATTACH TO on those "
               "clusters or run as a workspace admin.")
    elif sample["cluster"]:
        record("Read an all-purpose cluster", "PASS", sample["cluster"])
    else:
        record("Read an all-purpose cluster", "SKIP", "no task in the sample runs on an all-purpose cluster")


run_check("List jobs", check_jobs, "The user can't list jobs; check workspace entitlements.")
run_check("Parse your jobs", check_parsing)
run_check("Export a notebook", check_export)
run_check("Read from DBFS", check_dbfs)
run_check("Read an all-purpose cluster", check_cluster)

# COMMAND ----------

def check_endpoint():
    name = widget("llm_endpoint")
    if not name:
        record("LLM endpoint", "SKIP", "no endpoint named; the assessment will use rules only")
        return
    if package_missing("LLM endpoint"):
        return
    problem = package["LlmReviewer"](package["api"], name).check_available()
    if problem:
        record("LLM endpoint", "WARN", problem, "The assessment will skip the LLM review and use rules only.")
    else:
        record("LLM endpoint", "PASS", f"{name} is ready")


run_check("LLM endpoint", check_endpoint)

# COMMAND ----------

# DBTITLE 1,Show preflight results
import html

# What each check makes sure of, in plain terms. Every recorded check needs an entry.
WHAT_IT_CHECKS = {
    "Runtime": "This cluster can run the tool: DBR 13.3 LTS or later (Python 3.10+). This is the cluster "
               "you run the tool on, not the runtime your jobs use.",
    "Access mode": "This cluster's access mode, for the record. Any mode that runs Python works.",
    "Sign-in from the notebook": "The tool can call the workspace API as you, using the notebook's own "
                                 "sign-in. There's no token to create.",
    "Import the package": "The tool's code loads from the folder you imported it into.",
    "List jobs": "Which jobs you can see. The assessment covers only these, so run it as a workspace admin "
                 "to cover every job.",
    "Parse your jobs": "The tool reads the settings of a sample of your real jobs (tasks, clusters, "
                       "runtimes) without errors. It only reads them.",
    "Export a notebook": "The tool can read the code your jobs run. Code you can't read is listed as "
                         "not analyzed.",
    "Read from DBFS": "The tool can read code and init scripts kept on DBFS or mounts.",
    "Read an all-purpose cluster": "The tool can read the runtime and libraries of the all-purpose clusters "
                                   "your jobs use. Otherwise those tasks are assessed as an unknown runtime.",
    "LLM endpoint": "Optional: the endpoint named for the extra LLM review is ready to use. Endpoints that "
                    "forward to an external model provider are refused. Only use an endpoint you trust "
                    "with your job code; it can incur serving costs and may log requests.",
}
STATUS_MEANING = {
    "PASS": "works",
    "WARN": "works, but the assessment will miss something: read What to do",
    "FAIL": "fix this before running the assessment",
    "SKIP": "not needed for this setup",
    "INFO": "for the record, nothing to do",
}
colors = {"PASS": "#067647", "WARN": "#b54708", "FAIL": "#b42318", "SKIP": "#667085", "INFO": "#475467"}


def tag(status):
    return f"<span style='color:#fff;background:{colors[status]};padding:1px 6px;border-radius:3px'>{status}</span>"


rows = "".join(
    f"<tr><td><b>{html.escape(r['check'])}</b></td><td>{tag(r['status'])}</td>"
    f"<td>{html.escape(WHAT_IT_CHECKS[r['check']])}</td>"
    f"<td>{html.escape(r['detail'])}</td><td>{html.escape(r['advice'])}</td></tr>"
    for r in results
)
failed = [r["check"] for r in results if r["status"] == "FAIL"]
warned = [r["check"] for r in results if r["status"] == "WARN"]
if failed:
    verdict = "Fix these, then run this preflight again: " + ", ".join(failed)
elif warned:
    verdict = "Ready to run the assessment. First read What to do for: " + ", ".join(warned)
else:
    verdict = "Ready to run the assessment."
legend = "<br>".join(f"{tag(status)} {html.escape(meaning)}" for status, meaning in STATUS_MEANING.items())
displayHTML(
    "<div style='font-family:sans-serif;font-size:13px'><h3>Preflight</h3>"
    f"<p style='font-size:15px'><b>{html.escape(verdict)}</b></p><p>{legend}</p>"
    "<table border='1' cellpadding='4' style='border-collapse:collapse'>"
    "<tr><th>Check</th><th>Status</th><th>What it checks</th><th>Result</th><th>What to do</th></tr>"
    f"{rows}</table></div>"
)

# COMMAND ----------

dbutils.notebook.exit(json.dumps({"ready": not failed, "checks": results}))
