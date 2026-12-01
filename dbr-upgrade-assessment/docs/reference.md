# Databricks Runtime upgrade assessment: reference

Start with the [README](../README.md). This page covers the details.

The tool assesses jobs moving to a newer Databricks Runtime, **16.4 LTS by default**. It works with
Hive metastore workspaces and classic compute, and needs no Unity Catalog.

## What it does

For each selected job you can see, the tool:

1. Reads the job's compute: runtime, Spark settings, init scripts, containers and libraries.
2. Reads the notebooks, Python files and SQL files it runs, from the workspace or DBFS. It follows
   `%run`, `dbutils.notebook.run(...)` and `%pip install -r` when the path is written out literally.
3. Applies 46 code rules, 9 version-pin rules, and cluster and library checks. A rule applies only
   if the change it checks falls between the job's current runtime and the target.
4. Optionally asks a model serving endpoint you choose to review the code.
5. Gives each job a readiness level and lists anything it couldn't read.

It only reads. It cannot create, run, edit or delete jobs or clusters, and it writes no tables or
workspace files. The notebook shows the report; the laptop CLI writes it to a local folder. Its API
calls appear in audit logs as usual.

## Rule coverage

For targets 16.4 LTS and 17.3 LTS, component versions are taken from the release notes. The 17.3
target covers Spark 4.0, Scala 2.13, Python 3.12, pandas 2.2.3, NumPy 2.1.3, and PyArrow 19.0.1.
The default 16.4 target keeps Spark 3.5.2, Scala 2.12, pandas 1.5.3 and NumPy 1.26.4, so the ANSI,
PySpark 4.0, pandas 2, NumPy 2, Scala 2.13 and DBR 17.3 rows below apply only to the 17.3 target.
Other targets use the nearest LTS versions and are marked approximate.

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

A clean 16.4 report says nothing about 17.3. If you plan to move to 17.3 later, run both targets.

The report's *Clusters* section lists findings for each all-purpose cluster once, with the jobs that
use it.

## Running in a workspace

You need a classic cluster on DBR 13.3 LTS or later. Nothing has to be installed on it.

* `notebooks/preflight` checks the runtime, sign-in, loading the tool, access to jobs, notebooks,
  clusters and DBFS, and reads a sample of your jobs.
* `notebooks/run_assessment` shows the report and returns a JSON summary keyed by job ID.
  `max_jobs=0` means no limit.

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

The preflight confirms this cluster works. If it fails on sign-in or package import, change the
access mode to No isolation shared and run the preflight again.

### LLM review (opt-in)

Off by default. Setting `llm_endpoint` (or `--llm-endpoint`) sends each job's code to that serving
endpoint, which incurs serving charges and may be logged by the endpoint. Endpoints that forward to
an external model provider are refused. Only use an endpoint you trust with your code; it needs
`CAN QUERY`. Requests are not retried.

### Permissions and data

The tool sees only the jobs, code and clusters the person running it can see. A workspace admin is
needed only to cover every job. Reports contain job names, paths and code snippets, so store them
accordingly.

## From a laptop

```bash
uv pip install -e '.[local]'
dbr-assess --profile <profile> --job-id 123 --out ./assessment
# Optional target override:
dbr-assess --profile <profile> --target 17.3 --job-id 123 --out ./assessment-17.3
```

`--profile` is required. Reports are written only to the `--out` folder.

## Limits

* Reading code can't prove a job works on the target runtime; test it there.
* Code in Git, inside JARs or wheels, in cloud storage or volumes, built from variables, nested too
  deep, or over the size limit is listed under *Not analyzed*.
* A job with unread code, requirements, init scripts or binary libraries can't be `no issues found`.
* ML runtimes are checked with standard-runtime library versions. DBR 10.4 LTS and non-LTS
  versions are approximate.
* Check low-confidence findings by hand.
