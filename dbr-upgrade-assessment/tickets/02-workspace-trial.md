# [02] Trial in a real workspace

**Status:** done

## Goal
Show on a UC workspace that the tool will work in a Hive metastore customer's workspace, and
leave only environment checks for the customer's preflight.

## Context
No Hive metastore workspace was available (the test workspace has legacy HMS off). The tool reads
job settings and code through APIs that behave the same on UC, so `validation/` recreates an
HMS-style job estate (legacy settings, legacy code with `expect:` markers, no-isolation
clusters) and checks every expected finding. See `validation/README.md` for the coverage matrix.

## Tasks
- [x] Read-only CLI run against 15 real jobs in a personal UC workspace (2026-11-27)
- [x] Fix: serverless tasks were getting runtime findings (now only a note)
- [x] Validation harness, customer preflight notebook, `/dbfs` fallback (2026-11-28)
- [x] `seed`: all 12 job definitions accepted, including every optional legacy shape (2026-11-29)
- [x] `run` from the laptop: 12/12 pass
- [x] `notebook-run --mode no-isolation --embedded-hms` on 13.3: 12/12 pass; workspace-file
      import and notebook sign-in work on no isolation shared; tables written and read back
      (runs 1, jobs 12, findings 38) in the in-memory Hive metastore (`spark_catalog`)
- [x] `preflight-run` on the same cluster: found two preflight bugs (POST bodies sent as query
      parameters; a missing DBFS file reported as FAIL instead of WARN), fixed, rerun "ready";
      parsed 50 real jobs without errors
- [x] `teardown`: folder and all 12 jobs deleted, verified

## Notes
- The live `seed`, `run`, `notebook-run`, `preflight-run` and `teardown` commands used above have
  since been removed. `validation/harness.py offline` now checks the same 12-job estate in memory
  (12/12 pass on 2026-11-30) and cannot create, run or delete workspace resources.
- Table writing was removed with them, so the customer run needs no `hive_metastore` write access.
- Not run: dedicated access mode on 14.3 (optional; no-isolation is the customer's mode).
- Still only provable at the customer: reading their DBFS / mount files. The preflight checks it.
