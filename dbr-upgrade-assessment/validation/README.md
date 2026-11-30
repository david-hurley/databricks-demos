# Validating the tool on a UC workspace, for a Hive metastore customer

The assessment never reads table data or runs a job. It reads job settings and code through
the Jobs, Workspace, Clusters and DBFS APIs, and those behave the same in a Unity Catalog
workspace. So you can test almost all of it on your own workspace by recreating a Hive
metastore customer's *job estate* there: legacy job settings, legacy code, and clusters set up
the way theirs are. The few things a UC workspace can't stand in for are checked by
`notebooks/preflight` inside the customer's workspace before the real run.

## What differs at the customer, and how each difference is covered

| Customer difference | Could break | Covered on your workspace by | Left for the customer preflight |
| :-- | :-- | :-- | :-- |
| Legacy job settings: DBR 10.4–13.3 and ML keys, no-isolation and table-ACL access modes, DBFS/S3 init scripts, egg / JAR / Scala 2.12 Maven libraries, containers, Git sources | Parsing, config rules | `seed` stores them as job definitions that never run; `run` checks every expected finding | Shapes your workspace refuses to store (reported SKIP); "Parse your jobs" runs the real parser over the customer's jobs |
| Hive-metastore-era code: two-part names, `/mnt` paths, `STORED AS`, `%run` chains, pandas 1.x, NumPy aliases, Scala 2.12, SQL and Scala notebooks | Export, cell/line mapping, code rules | Fixtures in `fixtures/` with `expect:` markers, round-tripped through the real import/export API | — |
| Clusters in no-isolation shared mode on 13.3 | Importing from workspace files, notebook sign-in, `displayHTML` | `notebook-run --mode no-isolation` | "Import the package", "Sign-in from the notebook" |
| Result tables in `hive_metastore` | `CREATE SCHEMA`, Delta `saveAsTable` on a Hive metastore | `--embedded-hms`: the test cluster gets an in-memory Hive metastore (experimental) | "Write result tables" (opt-in) |
| Code and init scripts on DBFS and mounts | Reading sources | Unit tests cover the `/dbfs` fallback; a workspace with DBFS root off can't test it | "Read from DBFS" |
| The runner's permissions | Partial visibility | `missing_notebook` checks a 404 becomes a "not analyzed" note | "List jobs", "Export a notebook", "Read an all-purpose cluster" |
| Serving endpoint availability | LLM review | `run --llm-endpoint <name>` | "LLM endpoint" |

The pass criterion is strict. Every `expect:` marker must be reported at its exact cell and line,
every job must get its expected readiness, and **any finding that wasn't expected fails the job**.
The fixtures include look-alike lines (`results.append`, `np.float64`, `TRY_CAST`,
`collections.abc`) to catch false positives.

## Running it

Sign in first (`databricks auth login --profile <profile>`). Then, from
`hms-runtime-assessment/`:

```
uv run --no-project --python 3.10 python validation/harness.py offline
uv run --no-project --python 3.10 --with databricks-sdk python validation/harness.py --profile <profile> seed
uv run --no-project --python 3.10 --with databricks-sdk python validation/harness.py --profile <profile> run
uv run --no-project --python 3.10 --with databricks-sdk python validation/harness.py --profile <profile> notebook-run --mode no-isolation --embedded-hms
uv run --no-project --python 3.10 --with databricks-sdk python validation/harness.py --profile <profile> preflight-run --mode no-isolation --embedded-hms
uv run --no-project --python 3.10 --with databricks-sdk python validation/harness.py --profile <profile> notebook-run --mode dedicated
uv run --no-project --python 3.10 --with databricks-sdk python validation/harness.py --profile <profile> teardown
```

| Step | What it does | Cost |
| :-- | :-- | :-- |
| `offline` | The same checks against an in-memory copy of the estate | none |
| `seed` | Uploads fixtures and the tool to `/Users/<you>/dbr-assess-validation`, creates 12 job definitions (tagged, no schedule, never run) | none |
| `run` | Assesses the seeded jobs from your machine and checks the results | none |
| `notebook-run` | Runs `notebooks/run_assessment` on a single-node job cluster shaped like the customer's, then fetches `assessment.json` and checks it | ~10–15 min of one node |
| `preflight-run` | Runs `notebooks/preflight` on the same kind of cluster | ~10 min of one node |
| `teardown` | Deletes the seeded jobs and the folder | none |

If `--embedded-hms` fails at cluster start, your workspace refuses an external metastore
configuration. Run without it, and rely on the preflight's table check at the customer.

## At the customer

1. Import the project, attach `notebooks/preflight` to the cluster they'll use, and run it.
   Leave `table_check_schema` empty unless they agree to a one-row test table.
2. Fix anything marked FAIL; the advice column says how.
3. Run `notebooks/run_assessment` with a few `job_ids` and `output_schema` empty, then widen it.
