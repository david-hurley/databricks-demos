# Databricks notebook source
# DBTITLE 1,About this notebook
# MAGIC %md
# MAGIC # Runtime upgrade assessment (read-only)
# MAGIC
# MAGIC Reads jobs, clusters, and source code without changing them. The report is displayed below;
# MAGIC this notebook never uploads reports or writes tables. Its API client permits only GET requests
# MAGIC unless you explicitly opt into LLM review. Running the notebook consumes the attached cluster
# MAGIC and produces normal platform audit records.
# MAGIC
# MAGIC Runs on Databricks Runtime 13.3 LTS or later, on any access mode that can run Python.
# MAGIC
# MAGIC | Widget | Meaning |
# MAGIC | :-- | :-- |
# MAGIC | `target_dbr` | Runtime to assess against; default `16.4`, or for example `17.3` |
# MAGIC | `job_ids` | Comma-separated job IDs; empty assesses every job you can see |
# MAGIC | `name_contains` | Only jobs whose name contains this text |
# MAGIC | `max_jobs` | Upper limit when assessing every job; `0` means unlimited |
# MAGIC | `llm_endpoint` | Optional serving endpoint for an extra LLM review; leave empty for read-only, rules-only analysis |

# COMMAND ----------

dbutils.widgets.text("target_dbr", "16.4")
dbutils.widgets.text("job_ids", "")
dbutils.widgets.text("name_contains", "")
dbutils.widgets.text("max_jobs", "200")
dbutils.widgets.text("llm_endpoint", "")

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
from dbr_assess.report import to_html

# COMMAND ----------

def widget(name):
    return dbutils.widgets.get(name).strip()

config = AssessmentConfig(
    target=widget("target_dbr") or "16.4",
    job_ids=[int(part) for part in widget("job_ids").replace(" ", "").split(",") if part],
    name_contains=widget("name_contains") or None,
    max_jobs=int(widget("max_jobs") or 200),
    llm_endpoint=widget("llm_endpoint") or None,
)
api = ApiClient.from_notebook(
    dbutils, allow_endpoint_invocations=bool(config.llm_endpoint)
)
result = run_assessment(api, config, baseline=capture_baseline(spark))

for note in result.notes:
    print(f"note: {note}")
for error in result.errors:
    print(f"error: {error}")

# COMMAND ----------

displayHTML(to_html(result))

# COMMAND ----------

# Job IDs keep this machine-readable summary unique when jobs share a name.
import json

dbutils.notebook.exit(json.dumps({
    "run_id": result.run_id,
    "target": result.target.label,
    "jobs": len(result.jobs),
    "readiness": {str(job.job.job_id): job.readiness for job in result.jobs},
    "llm_status": result.llm_status,
    "baseline": result.baseline,
    "notes": result.notes,
    "errors": result.errors,
}))
