# Databricks notebook source
# MAGIC %md
# MAGIC # Runtime upgrade assessment (read-only)
# MAGIC
# MAGIC Reads the jobs in this workspace and reports what is likely to break when they move to
# MAGIC the target Databricks Runtime. Nothing is run and no job is changed: the notebook only
# MAGIC lists and exports jobs, clusters and code, then writes its report to your workspace
# MAGIC folder and, if you name one, to a schema in the Hive metastore.
# MAGIC
# MAGIC Runs on Databricks Runtime 13.3 LTS or later, on any access mode that can run Python.
# MAGIC
# MAGIC | Widget | Meaning |
# MAGIC | :-- | :-- |
# MAGIC | `target_dbr` | Runtime to assess against, e.g. `17.3` |
# MAGIC | `job_ids` | Comma-separated job IDs; empty assesses every job you can see |
# MAGIC | `name_contains` | Only jobs whose name contains this text |
# MAGIC | `max_jobs` | Upper limit when assessing every job |
# MAGIC | `llm_endpoint` | Optional serving endpoint for an LLM code review; empty means rules only |
# MAGIC | `output_schema` | Optional schema for the result tables, e.g. `dbr_assess`; empty (the default) writes no tables |
# MAGIC | `schema_location` | Optional storage location for that schema |
# MAGIC | `output_folder` | Workspace folder for the reports; empty means `/Users/<you>/dbr-assess` |

# COMMAND ----------

dbutils.widgets.text("target_dbr", "17.3")
dbutils.widgets.text("job_ids", "")
dbutils.widgets.text("name_contains", "")
dbutils.widgets.text("max_jobs", "200")
dbutils.widgets.text("llm_endpoint", "")
dbutils.widgets.text("output_schema", "")
dbutils.widgets.text("schema_location", "")
dbutils.widgets.text("output_folder", "")

# COMMAND ----------

# Import the package from this project's src folder, next to this notebook's folder.
import os
import sys

notebook_path = (
    dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
)
project_root = os.path.dirname(os.path.dirname(notebook_path))
if not project_root.startswith("/Workspace"):
    project_root = "/Workspace" + project_root
sys.path.insert(0, os.path.join(project_root, "src"))

from dbr_assess.api import ApiClient
from dbr_assess.assess import AssessmentConfig, run_assessment
from dbr_assess.baseline import capture_baseline
from dbr_assess.report import to_html, write_tables, write_workspace

# COMMAND ----------

def widget(name):
    return dbutils.widgets.get(name).strip()

config = AssessmentConfig(
    target=widget("target_dbr") or "17.3",
    job_ids=[int(part) for part in widget("job_ids").replace(" ", "").split(",") if part],
    name_contains=widget("name_contains") or None,
    max_jobs=int(widget("max_jobs") or 200),
    llm_endpoint=widget("llm_endpoint") or None,
)
api = ApiClient.from_notebook(dbutils)
result = run_assessment(api, config, baseline=capture_baseline(spark))

# COMMAND ----------

output_folder = widget("output_folder") or f"/Users/{api.current_user()}/dbr-assess"
report_folder = write_workspace(api, result, output_folder)
print(f"Reports: /Workspace{report_folder}")

table_rows = {}
if widget("output_schema"):
    tables = write_tables(
        spark, result, widget("output_schema"), widget("schema_location") or None
    )
    # Read this run's rows back, to confirm the tables are usable from this cluster.
    table_rows = {
        table: spark.table(table).where(f"run_id = '{result.run_id}'").count() for table in tables
    }
    print("Tables: " + ", ".join(f"{table} ({rows} rows)" for table, rows in table_rows.items()))

for note in result.notes:
    print(f"note: {note}")
for error in result.errors:
    print(f"error: {error}")

# COMMAND ----------

displayHTML(to_html(result))

# COMMAND ----------

# Summary for jobs and scripts that run this notebook (dbutils.notebook.run, runs/get-output).
import json

dbutils.notebook.exit(json.dumps({
    "run_id": result.run_id,
    "report_folder": report_folder,
    "jobs": len(result.jobs),
    "readiness": {job.job.name: job.readiness for job in result.jobs},
    "table_rows": table_rows,
    "errors": result.errors,
}))
