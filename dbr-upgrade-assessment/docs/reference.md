# Databricks Runtime upgrade assessment: reference

The simple guide is the [README](../README.md).

A read-only assessment for jobs moving to a newer Databricks Runtime, **16.4 LTS by default**.
It supports Hive metastore workspaces and classic compute, needs no Unity Catalog, and never runs
or changes your jobs or clusters.

## What it does

For every selected job visible to the caller, the tool:

1. Resolves task compute, runtimes, Spark settings, init scripts, containers, and installed libraries.
2. Exports notebooks, Python files, and SQL files from the workspace or DBFS. It follows literal
   `%run`, `dbutils.notebook.run(...)`, and `%pip install -r` references and reads requirements files
   and supported init scripts.
3. Applies 46 code rules and 9 version-pin rules, plus cluster and library checks. Rules fire only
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
The default 16.4 target keeps Spark 3.5.2, Scala 2.12, pandas 1.5.3 and NumPy 1.26.4, so the ANSI,
PySpark 4.0, pandas 2, NumPy 2, Scala 2.13 and DBR 17.3 rows below apply only to the 17.3 target.
Finding text names the selected target (for example "DBR 16.4 LTS runs Python 3.12.3"); other
targets borrow the nearest LTS facts and are marked approximate.

| Area | Examples |
| :-- | :-- |
| ANSI mode | `CAST`, `.cast("int")`, date parsing, `element_at`; informational when ANSI is explicitly off |
| PySpark 4.0 | pandas API on Spark with ANSI, `to_koalas`, wildcard function imports |
| pandas 2 | `iteritems`, `append`, `Int64Index`, `mad`, removed `read_csv` arguments |
| NumPy 1.24 / 2.0 | `np.float_`, `np.NaN`, `np.product`, `np.float`, with replacements |
| Python 3.10–3.12 | `distutils`, `imp`, `collections.Mapping`, unittest aliases, old Python paths |
| DBR 17.3 | `input_file_name()`, Auto Loader listing defaults, streaming state-store defaults |
| Scala 2.13 | `breakOut`, `JavaConversions`, Scala 2.12 Maven coordinates and JARs |
| Java 8 → 17 | removed JVM options (CMS, GC logging), `jre8` driver builds, `javax.xml.bind` in Scala, JARs to check for Java 17 |
| Library builds | builds named for another runtime (`dbr-14.3`), builds for another Spark version (`3.4.1_0.20.3`), log4j/SLF4J JARs, `spark-xml`, ADLS Gen1 SDK |
| Cluster settings | removed rebase settings, DBFS init scripts, custom containers, legacy access modes, offline pip folders (`PIP_NO_INDEX`/`PIP_FIND_LINKS`), legacy High Concurrency settings, DBFS on the JVM classpath |
| Version pins | incompatible pandas/PyArrow/NumPy pins and pins without target-Python wheels |

### Which target to pick

| Target | Main changes checked |
| :-- | :-- |
| `16.4` (default) | Python 3.12 removals, NumPy 1.24 removals, Spark 3.5 changes, version pins without Python 3.12 wheels, Java 8 → 17, library builds, cluster settings |
| `17.3` | All of the above, plus ANSI SQL mode on by default, PySpark 4.0, pandas 2, NumPy 2, Scala 2.13, and DBR 17.3 default changes |

The report's *Clusters* section lists findings on all-purpose clusters once per cluster, with the
jobs that use each one.

A clean 16.4 report says nothing about 17.3; run both targets if a later move to 17.3 is planned.

## Running in a workspace

Requirements: a classic cluster on DBR 13.3 LTS or later (Python 3.10+), with no packages to
install. The recommended setup is a dedicated single-node 16.4 LTS cluster created only for the run;
see *Assessment cluster* below. Importing the project creates the tool's own workspace files, as
does any optional manual wheel upload. The assessment itself performs only reads.

`notebooks/preflight` checks the runtime, sign-in, package import, access to jobs/notebooks/clusters/
DBFS, and parsing of a job sample. It contains no workspace-file or table write probes.
`notebooks/run_assessment` displays HTML and exits a JSON summary keyed by job ID. `target_dbr`
defaults to `16.4`; `max_jobs=0` means unlimited. It has no `output_folder` or `output_schema` mode.

### Assessment cluster

| Setting | Value | Why |
| :-- | :-- | :-- |
| Runtime | 16.4 LTS, standard (not ML), Photon off: `16.4.x-scala2.12` | Supported LTS. This cluster's runtime does not change the findings; `target_dbr` does |
| Access mode | Dedicated (single user), assigned to the person running the assessment | Works with Hive metastore; isolates the run |
| Size | Single node, no workers | The tool only calls REST APIs and matches text |
| Node type | 4 cores, 16 GB, e.g. Azure `Standard_D4ds_v5`, AWS `m5d.xlarge`, GCP `n2-standard-4` | Smallest common general-purpose size |
| Libraries / init scripts | None; use a policy that adds none | Standard library only |
| Auto-terminate | 30 minutes | Stops when idle |

```json
{
  "cluster_name": "dbr-assess",
  "spark_version": "16.4.x-scala2.12",
  "runtime_engine": "STANDARD",
  "node_type_id": "<node-type>",
  "num_workers": 0,
  "data_security_mode": "SINGLE_USER",
  "single_user_name": "<user>",
  "autotermination_minutes": 30,
  "spark_conf": {
    "spark.databricks.cluster.profile": "singleNode",
    "spark.master": "local[*, 4]"
  },
  "custom_tags": {"ResourceClass": "SingleNode"}
}
```

```bash
databricks clusters create --json @cluster.json --profile <profile>
databricks clusters permanent-delete <cluster-id> --profile <profile>   # after the assessment
```

Dedicated mode on 16.4 has not yet been run end to end; the preflight checks it. If the preflight
fails on sign-in or package import, use No isolation shared, which was tested on 13.3 LTS.

### LLM review (opt-in)

Disabled by default. Setting `llm_endpoint` or `--llm-endpoint` opts into endpoint invocations,
serving charges, and any endpoint or inference logging. Explicit external-model endpoints are
refused, including legacy endpoint configurations. Custom endpoints must be trusted with your source
code. Invocations are never retried automatically.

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

Repository only: `tests/`, `validation/` and `tickets/` are left out of `git archive` copies
(see `.gitattributes`).

```bash
uv run --no-project --python 3.10 --with pytest python -m pytest -q
uv run --no-project --python 3.10 python validation/harness.py offline
```

`validation/` is offline-only. It recreates a legacy job estate in memory and checks expected findings
without importing fixtures, creating jobs, starting compute, or deleting workspace resources.
