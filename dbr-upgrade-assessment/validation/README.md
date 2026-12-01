# Offline validation

`validation/` checks the assessment against an in-memory Hive-metastore-style job estate. It does
not authenticate to or call a workspace. The former live `seed`, `run`, `notebook-run`,
`preflight-run`, and `teardown` commands were removed so validation cannot create, run, overwrite,
or delete customer resources.

The fixtures cover:

- Legacy job settings and runtime keys, access modes, init scripts, libraries, containers, and Git sources.
- A 14.3 cluster with an offline pip folder, High Concurrency settings, a removed JVM option, a DBFS
  classpath, and JARs built for another runtime, Java 8 or another Spark version.
- Workspace notebook parsing, cell/line mapping, `%run` chains, SQL, Python, and Scala rules.
- Missing sources, unsupported sources, binary code, and readiness coverage gaps.
- Positive findings and negative controls such as `results.append`, `np.float64`, `TRY_CAST`, and
  `collections.abc`.

Every `expect:` marker must be reported at its exact cell and line, every job must receive its
expected readiness, and any unexpected finding fails validation. The offline harness explicitly
selects DBR 17.3 so it continues to exercise the 17.3 rules even though the customer default is 16.4.

Run from `dbr-upgrade-assessment/`:

```bash
uv run --no-project --python 3.10 --with pytest python -m pytest -q
uv run --no-project --python 3.10 python validation/harness.py offline
```

The unit tests also run both notebooks against a local fake workspace over HTTP and assert that
their default flows make no non-GET requests, Spark writes, workspace uploads, or table writes.
No real workspace is needed for these checks.
