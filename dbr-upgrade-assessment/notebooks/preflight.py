# Databricks notebook source
# MAGIC %md
# MAGIC # Runtime assessment preflight
# MAGIC
# MAGIC Checks, in this workspace and on this cluster, everything the assessment relies on: the
# MAGIC Python version, notebook sign-in, importing the package, reading jobs, clusters, notebooks
# MAGIC and DBFS files, and the tool's own parsing of a sample of your real jobs. It takes a minute
# MAGIC or two and changes nothing, except:
# MAGIC
# MAGIC - it writes and then deletes one small file under `output_folder` (your own folder), and
# MAGIC - only if you fill in `table_check_schema`, it writes and then drops a one-row table there.
# MAGIC
# MAGIC Run it before `run_assessment`, on the cluster you plan to use for that.

# COMMAND ----------

dbutils.widgets.text("sample_jobs", "50")
dbutils.widgets.text("llm_endpoint", "")
dbutils.widgets.text("output_folder", "")
dbutils.widgets.text("table_check_schema", "")
dbutils.widgets.text("schema_location", "")

# COMMAND ----------

import base64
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


def call(method, path, params=None, *, body=None):
    url = HOST + path + ("?" + urllib.parse.urlencode(params) if params else "")
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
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
    cluster = call("GET", "/api/2.0/clusters/get", {"cluster_id": cluster_id})
    mode = cluster.get("data_security_mode", "not set")
    record("Access mode", "INFO", f"this cluster: {mode} ({cluster.get('spark_version')})")


def check_sign_in():
    user = call("GET", "/api/2.0/preview/scim/v2/Me").get("userName")
    record("Sign-in from the notebook", "PASS", f"calls the workspace API as {user}")


package = {}


def check_import():
    sys.path.insert(0, os.path.join(project_root, "src"))
    import dbr_assess
    from dbr_assess.api import ApiClient
    from dbr_assess.inventory import InventoryBuilder
    from dbr_assess.sources import SourceCollector

    package.update(api=ApiClient.from_notebook(dbutils), InventoryBuilder=InventoryBuilder,
                   SourceCollector=SourceCollector)
    record("Import the package", "PASS",
           f"dbr_assess {dbr_assess.__version__} from {project_root}/src")


run_check("Runtime", check_runtime)
run_check("Access mode", check_access_mode)
run_check("Sign-in from the notebook", check_sign_in,
          "The notebook context couldn't call the API; check workspace network settings.")
run_check("Import the package", check_import,
          "Workspace files couldn't be imported on this cluster. Build the wheel, upload it to "
          "DBFS and install it with %pip instead (see the README).")

# COMMAND ----------

sample = {"jobs": [], "notebook": None, "dbfs": None, "cluster": None}


def check_jobs():
    limit = int(widget("sample_jobs") or 50)
    token, jobs = None, []
    while len(jobs) < limit:
        page = call("GET", "/api/2.1/jobs/list",
                    {"limit": 25, "expand_tasks": "true", **({"page_token": token} if token else {})})
        jobs += page.get("jobs", [])
        token = page.get("next_page_token")
        if not page.get("has_more") or not token:
            break
    sample["jobs"] = jobs[:limit]
    status = "PASS" if jobs else "WARN"
    record("List jobs", status, f"{len(sample['jobs'])} job(s) sampled",
           "" if jobs else "No jobs are visible to this user; run as a workspace admin to see them all.")


def check_parsing():
    if "InventoryBuilder" not in package:
        record("Parse your jobs", "SKIP", "the package didn't import")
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
                    if task.compute.spark_version:
                        sample["cluster"] = sample["cluster"] or task.compute.label
                    elif task.compute.note:
                        sample["cluster_error"] = f"{task.compute.label}: {task.compute.note}"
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
    if "SourceCollector" in package:
        loaded = package["SourceCollector"](package["api"]).load(sample["notebook"], "workspace", "notebook")
        if isinstance(loaded, str):
            record("Export a notebook", "FAIL", loaded, "The user needs read access to the jobs' notebooks.")
        else:
            record("Export a notebook", "PASS", f"{sample['notebook']}: {len(loaded.cells())} cells")
        return
    exported = call("GET", "/api/2.0/workspace/export", {"path": sample["notebook"], "format": "SOURCE"})
    record("Export a notebook", "PASS", f"{sample['notebook']}: {len(exported.get('content', ''))} bytes")


def check_dbfs():
    path = sample["dbfs"]
    if not path:
        record("Read from DBFS", "SKIP", "no task in the sample uses a DBFS file or init script")
        return
    api_path = path[len("dbfs:"):] if path.startswith("dbfs:") else path
    try:
        call("GET", "/api/2.0/dbfs/read", {"path": api_path, "length": 1024})
        rest_ok, rest = True, "readable through the DBFS API"
    except Exception as error:
        rest_ok, rest = False, f"not readable through the DBFS API ({error})"[:200]
    local = "/dbfs" + api_path
    fuse_ok = os.path.exists(local)
    fuse = ("readable at " if fuse_ok else "not visible at ") + local
    if rest_ok or fuse_ok:
        record("Read from DBFS", "PASS", f"{path}: {rest}; {fuse}")
    elif "RESOURCE_DOES_NOT_EXIST" in rest or "HTTP 404" in rest:
        # The API answered; the job just points at a file that isn't there.
        record("Read from DBFS", "WARN", f"{path} doesn't exist, though the DBFS API works",
               "A job references a missing DBFS file; the assessment will list it as not analyzed.")
    else:
        record("Read from DBFS", "FAIL", f"{path}: {rest}; {fuse}",
               "DBFS-hosted code will be listed as not analyzed.")


def check_cluster():
    if sample["cluster"]:
        record("Read an all-purpose cluster", "PASS", sample["cluster"])
    elif sample.get("cluster_error"):
        record("Read an all-purpose cluster", "FAIL", sample["cluster_error"],
               "Tasks on all-purpose clusters will be assessed as an unknown runtime; grant "
               "CAN ATTACH TO on those clusters or run as a workspace admin.")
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
    endpoint = call("GET", f"/api/2.0/serving-endpoints/{urllib.parse.quote(name)}")
    ready = (endpoint.get("state") or {}).get("ready")
    record("LLM endpoint", "PASS" if ready in (None, "READY") else "WARN", f"{name}: {ready}")


def check_report_folder():
    user = call("GET", "/api/2.0/preview/scim/v2/Me").get("userName")
    folder = (widget("output_folder") or f"/Users/{user}/dbr-assess") + "/preflight"
    path = f"{folder}/write_check.txt"
    call("POST", "/api/2.0/workspace/mkdirs", body={"path": folder})
    call("POST", "/api/2.0/workspace/import", body={
        "path": path, "format": "AUTO", "overwrite": True,
        "content": base64.b64encode(b"dbr-assess preflight\n").decode(),
    })
    call("POST", "/api/2.0/workspace/delete", body={"path": path})
    record("Write the report folder", "PASS", f"wrote and deleted a file in {folder}")


def check_tables():
    schema = widget("table_check_schema")
    if not schema:
        record("Write result tables", "SKIP", "table_check_schema is empty")
        return
    location = widget("schema_location")
    catalog = spark.sql("SELECT current_catalog()").first()[0]
    warehouse = spark.conf.get("spark.sql.warehouse.dir", "unknown")
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS {schema}" + (f" LOCATION '{location}'" if location else ""))
    table = f"{schema}.dbr_assess_preflight"
    frame = spark.createDataFrame([("preflight", 1)], "check string, value int")
    frame.write.format("delta").mode("append").option("mergeSchema", "true").saveAsTable(table)
    rows = spark.table(table).count()
    spark.sql(f"DROP TABLE IF EXISTS {table}")
    record("Write result tables", "PASS",
           f"wrote, read ({rows} rows) and dropped {table}; default catalog {catalog}, warehouse dir {warehouse}")


run_check("LLM endpoint", check_endpoint)
run_check("Write the report folder", check_report_folder, "Set output_folder to a folder you can write.")
run_check("Write result tables", check_tables,
          "Leave output_schema empty in run_assessment, or set schema_location to a path you can write.")

# COMMAND ----------

colors = {"PASS": "#067647", "WARN": "#b54708", "FAIL": "#b42318", "SKIP": "#667085", "INFO": "#475467"}
import html

rows = "".join(
    f"<tr><td>{html.escape(r['check'])}</td>"
    f"<td style='color:#fff;background:{colors[r['status']]}'>{r['status']}</td>"
    f"<td>{html.escape(r['detail'])}</td><td>{html.escape(r['advice'])}</td></tr>"
    for r in results
)
failed = [r["check"] for r in results if r["status"] == "FAIL"]
verdict = "Ready to run the assessment." if not failed else "Fix these before running: " + ", ".join(failed)
displayHTML(
    "<div style='font-family:sans-serif;font-size:13px'><h3>Preflight</h3>"
    f"<p><b>{verdict}</b></p><table border='1' cellpadding='4' style='border-collapse:collapse'>"
    f"<tr><th>Check</th><th>Status</th><th>Detail</th><th>Advice</th></tr>{rows}</table></div>"
)

# COMMAND ----------

dbutils.notebook.exit(json.dumps({"ready": not failed, "checks": results}))
