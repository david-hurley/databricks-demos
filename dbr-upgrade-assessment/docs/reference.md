# Databricks Runtime upgrade assessment: reference

The simple guide is the [README](../README.md).

A read-only assessment for jobs moving to a newer Databricks Runtime, **16.4 LTS by default**.
It supports Hive metastore workspaces and classic compute, needs no Unity Catalog, and never runs
or changes a customer's job or cluster.

## What it does

For every selected job visible to the caller, the tool:

1. Resolves task compute, runtimes, Spark settings, init scripts, containers, and installed libraries.
2. Exports notebooks, Python files, and SQL files from the workspace or DBFS. It follows literal
   `%run`, `dbutils.notebook.run(...)`, and `%pip install -r` references and reads requirements files
   and supported init scripts.
3. Applies 45 code rules and 9 version-pin rules, plus cluster and library checks. Rules fire only
   when the source-to-target transition crosses the relevant behavior change. Python environment
   markers are evaluated against the target runtime's Python version.
4. Optionally sends source and existing findings to an explicitly selected model serving endpoint.
5. Assigns `blocked`, `needs changes`, `review`, `no issues found`, or `not assessed` readiness and
   lists coverage gaps.

The default API client is GET-only. It has no workspace report or Delta-table writer and cannot
create, run, edit, or delete jobs or clusters. Reports are displayed in the notebook or written only
to the caller's local directory. API reads and notebook execution still produce normal audit records;
notebook execution consumes the attached cluster.

## Rule coverage

Targets 16.4 LTS and 17.3 LTS have exact component facts in `src/dbr_assess/runtimes.py`. The 17.3
target covers Spark 4.0, Scala 2.13, Python 3.12, pandas 2.2.3, NumPy 2.1.3, and PyArrow 19.0.1.

| Area | Examples |
| :-- | :-- |
| ANSI mode | `CAST`, `.cast("int")`, date parsing, `element_at`; informational when ANSI is explicitly off |
| PySpark 4.0 | pandas API on Spark with ANSI, `to_koalas`, wildcard function imports |
| pandas 2 | `iteritems`, `append`, `Int64Index`, `mad`, removed `read_csv` arguments |
| NumPy 1.24 / 2.0 | `np.float_`, `np.NaN`, `np.product`, `np.float`, with replacements |
| Python 3.10–3.12 | `distutils`, `imp`, `collections.Mapping`, unittest aliases, old Python paths |
| DBR 17.3 | `input_file_name()`, Auto Loader listing defaults, streaming state-store defaults |
| Scala 2.13 | `breakOut`, `JavaConversions`, Scala 2.12 Maven coordinates and JARs |
| Cluster settings | removed rebase settings, DBFS init scripts, custom containers, legacy access modes |
| Version pins | incompatible pandas/PyArrow/NumPy pins and pins without target-Python wheels |

## Running in a workspace

Requirements: an existing classic cluster on DBR 13.3 LTS or later (Python 3.10+), with no packages
to install. Importing the project creates the tool's own workspace files, as does any optional manual
wheel upload. The assessment itself performs only reads.

`notebooks/preflight` checks the runtime, sign-in, package import, access to jobs/notebooks/clusters/
DBFS, and parsing of a job sample. It contains no workspace-file or table write probes.
`notebooks/run_assessment` displays HTML and exits a JSON summary keyed by job ID. `target_dbr`
defaults to `16.4`; `max_jobs=0` means unlimited. It has no `output_folder` or `output_schema` mode.

### Permissions

The caller sees only jobs, source, and clusters available to its identity. Use selected job IDs and a
least-privilege identity where possible; workspace admin is needed only for complete estate visibility.
LLM review additionally needs `CAN QUERY` on the selected endpoint.

Reports contain job names, paths, and matching code snippets. Local reports inherit the destination
directory's protections. Endpoint invocations may also store source in inference tables or AI Gateway
logs.

## From a laptop

```bash
uv pip install -e '.[local]'
dbr-assess --profile <profile> --job-id 123 --out ./assessment
# Optional target override:
dbr-assess --profile <profile> --target 17.3 --job-id 123 --out ./assessment-17.3
```

`--profile` is required. Without `--llm-endpoint`, every workspace request is a GET and reports are
written only locally.

## Limits

- Static analysis cannot prove a job works on the target runtime.
- Git sources, binary package code, cloud/volume sources, dynamic references, sources beyond the
  recursion limit, and content beyond the per-file byte limit produce coverage gaps.
- Unread task code, requirements, init scripts, or binary libraries prevent `no issues found` readiness.
- ML runtimes use standard-runtime library versions. DBR 10.4 LTS and non-LTS versions are approximate.
- Pattern rules carry confidence levels; inspect low-confidence findings manually.
- Explicit external-model endpoints are refused. Custom endpoint code, logging, and downstream network
  behavior cannot be verified by this tool. Invocations can incur charges and are not retried.

## Development

```bash
uv run --no-project --python 3.10 --with pytest python -m pytest -q
uv run --no-project --python 3.10 python validation/harness.py offline
```

`validation/` is offline-only. It recreates a legacy job estate in memory and checks expected findings
without importing fixtures, creating jobs, starting compute, or deleting workspace resources.
