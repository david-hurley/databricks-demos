# Databricks Runtime upgrade assessment

A read-only tool that reports what will break when a workspace's jobs move to a newer
Databricks Runtime (17.3 LTS by default). It's built for workspaces on the Hive metastore and
classic compute: it runs as a notebook on the runtime you already have, needs no Unity Catalog,
and never runs or changes a job.

## Roadmap
- [x] `tickets/00-kickoff.md` — Scope and decisions
- [x] `tickets/01-rules-engine-and-notebook.md` — v0.1: inventory, rules, optional LLM review, reports
- [x] `tickets/02-workspace-trial.md` — Trial in a UC workspace with an HMS-style estate: all checks pass
- [ ] `tickets/03-customer-dry-run.md` — First run in the customer workspace; triage false positives
- [ ] `tickets/04-git-sourced-jobs.md` — Analyze tasks whose code lives in Git
- [ ] `tickets/05-llm-review.md` — Validate and tune the optional LLM review
- [ ] `tickets/06-rule-coverage.md` — Verify approximate facts and add rules

## What it does

For every job you can see, the tool:

1. Lists the job's tasks and resolves the compute each one runs on: job clusters, task
   clusters and all-purpose clusters, with their runtime, Spark settings, init scripts,
   container image and libraries.
2. Exports each task's code (notebooks, Python files, SQL files) from the workspace or DBFS. It
   follows `%run`, literal `dbutils.notebook.run(...)` and `%pip install -r` references, and
   reads requirements files and init scripts stored in the workspace or on DBFS.
3. Applies 46 code rules and 9 version-pin rules, plus cluster and library checks. Each rule
   fires only when the job's runtime crosses the version where the behavior changed. For
   example, NumPy 2 removals aren't reported for a job that already runs NumPy 2.
4. Optionally sends each job's code and the findings so far to a model serving endpoint for an
   LLM review. That catches what the patterns can't, such as `numeric_only` defaults and
   implicit coercion under ANSI mode.
5. Gives each job a readiness level (`blocked`, `needs changes`, `review`, `no issues found`
   or `not assessed`) and lists anything it couldn't analyze.

It never runs, creates or edits a job or cluster. The only writes are its report files, in your
workspace folder, and, if you ask for them, three Delta tables in a Hive metastore schema. Its API
client refuses every other write call, and it won't append to existing `runs`, `jobs` or
`findings` tables that it didn't create.

Rule coverage for a move to 17.3 LTS (Spark 4.0, Scala 2.13, Python 3.12, pandas 2.2.3,
NumPy 2.1.3, PyArrow 19.0.1):

| Area | Examples |
| :-- | :-- |
| ANSI mode (on by default) | `CAST`, `.cast("int")`, date parsing, `element_at`; downgraded to info when the cluster sets `spark.sql.ansi.enabled=false` |
| PySpark 4.0 | pandas API on Spark fails with ANSI on, `to_koalas`, `functions import *` |
| pandas 2 | `iteritems`, `append`, `Int64Index`, `mad`, removed `read_csv` arguments, `str.replace` regex default |
| NumPy 1.24 / 2.0 | `np.float_`, `np.NaN`, `np.product`, `np.float`, ... (with the replacement) |
| Python 3.10–3.12 | `distutils`, `imp`, `collections.Mapping`, unittest aliases, hard-coded `python3.10` paths |
| DBR 17.3 | `input_file_name()`, Auto Loader incremental listing default, streaming state store defaults |
| Scala 2.13 | `.to[List]`, `breakOut`, `JavaConversions`, Scala 2.12 Maven coordinates and JARs, JAR tasks |
| Cluster settings | removed `spark.sql.legacy.*RebaseMode*` settings, DBFS init scripts, custom containers, legacy access modes |
| Version pins | pandas < 2, PyArrow < 11, NumPy < 1.21, and pins that predate Python 3.12 wheels; `pyspark` or `koalas` installed as a library |

Component versions per runtime come from the Databricks release notes; see
`src/dbr_assess/runtimes.py`.

## Running it in a workspace

Requirements: classic compute on DBR 13.3 LTS or later (Python 3.10+). No packages to install.

1. Copy the project into the workspace:

   ```
   databricks workspace import-dir ./dbr-upgrade-assessment /Workspace/Users/<you>/dbr-assess --profile <profile>
   ```

2. Run `notebooks/preflight` on the cluster you'll use. In a minute or two it checks the
   Python version, notebook sign-in, the package import, access to jobs, notebooks, clusters
   and DBFS, and the tool's parsing of a sample of your jobs. Fix anything it marks FAIL.
3. Open `notebooks/run_assessment`, attach it to the same cluster and fill in the widgets
   (`target_dbr` defaults to `17.3`). Leave `job_ids` empty to assess every job you can see,
   or list a few to start.
4. Run all cells. The report appears at the bottom of the notebook, and the notebook prints
   where it saved `report.md`, `report.html` and `assessment.json`. If you set `output_schema`
   (empty by default), rows are appended to `<schema>.runs`, `<schema>.jobs` and `<schema>.findings`.

If importing from workspace files doesn't work on your cluster, build the wheel with
`uv build --wheel`, upload it to DBFS and replace the `sys.path` cell with
`%pip install /dbfs/<path>/dbr_assess-0.1.0-py3-none-any.whl`.

### Permissions

It runs as the notebook's user and sees what that user sees: jobs they can view, the code those
jobs run, and the clusters they can read. To include everything, run it as a workspace admin.
The LLM review needs `CAN QUERY` on the endpoint. The tables need permission to create a schema
in the Hive metastore, or an existing schema you can write to. The reports and tables hold job
names, paths and code snippets from every job the runner can see. Without table access control,
anyone on a no-isolation cluster can read a Hive metastore table, so keep the tables off when an
admin runs the tool, or put them in a schema only the right people can read.

### From a laptop

```
uv pip install -e '.[local]'
dbr-assess --profile <profile> --target 17.3 --job-id 123 --out ./assessment
```

## Limits

- It reads code but runs nothing. "No issues found" means no known pattern matched, not that
  the job works on the target runtime.
- It doesn't read code that lives in Git, inside wheels or JARs, in cloud storage or in
  dynamic `%run` paths. Each job's "Not analyzed" list names what it skipped.
- ML runtimes are assessed with the standard runtime's library versions. The 10.4 LTS and
  non-LTS versions are approximate.
- Pattern rules carry a confidence level. `low` means check by hand: for example, the
  `DataFrame.append` rule goes by variable names.
- The LLM review sends each job's code to the serving endpoint you name, in the same
  workspace. It refuses endpoints that forward requests to an external model provider. If the
  endpoint has inference tables or AI Gateway logging turned on, the code is stored there too.
- A job is "no issues found" only when the code of every task on classic compute was read;
  otherwise it is "not assessed", and its "Not analyzed" list says what was missed.

## Development

```
uv run --no-project --python 3.10 --with pytest python -m pytest -q
```

`validation/` recreates a Hive metastore customer's job estate in any workspace (legacy job
settings, legacy code with `expect:` markers, no-isolation clusters) and checks every expected
finding. That's how to test the tool without a Hive metastore workspace; see
`validation/README.md`.
