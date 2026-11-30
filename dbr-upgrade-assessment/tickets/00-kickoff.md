# [00] Kickoff

**Status:** done

## Goal
Agree the scope of a read-only runtime upgrade assessment for Hive metastore workspaces on
classic compute.

## Context
Testing jobs by running them on the target runtime in a sandbox needs Unity Catalog for the
sandbox's schemas and artifacts, and it has to intercept every write to protect production. A
tool that only reads job settings and code needs neither, so it works on a Hive metastore.

## Tasks
- [x] Oldest runtime the tool must run on: DBR 13.3 / 14.3 LTS (Python 3.10)
- [x] Target runtime: 17.3 LTS (Spark 4); other targets work as a parameter
- [x] LLM review: optional, rules always run

## Notes
- Nothing in the workspace is run or changed; only list/get/export APIs are used.
- Standard library only, so it installs on any cluster without package access; the LLM review
  calls the serving endpoint's REST API directly.
