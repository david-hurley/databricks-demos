# [01] Rules engine, notebook and reports (v0.1)

**Status:** done

## Goal
A notebook that assesses every visible job against a target runtime and writes a report.

## Context
Dependency-free Python package (`src/dbr_assess`), stdlib only, Python 3.10+.

## Tasks
- [x] REST client with notebook-context, token and databricks-sdk auth; retries on 429/5xx
- [x] Job inventory: job/task/all-purpose clusters, for_each tasks, Git sources, run history
- [x] Source export from workspace and DBFS; follow `%run`, `dbutils.notebook.run`, `%pip -r`
- [x] Runtime facts for 10.4–17.3 LTS from the release notes; version-crossing gates
- [x] 45 code rules, 9 pin rules, task / compute / library checks
- [x] Optional LLM review (chat-completions endpoint, JSON findings, size budget)
- [x] Markdown / HTML / JSON reports (local files from the CLI, inline HTML in the notebook)
- [x] 148 unit and integration tests passing (Python 3.12 on serverless, 2026-11-30)

## Notes
- Workspace report upload and Delta result tables were removed later so the assessment performs
  only reads; the API client is GET-only apart from opted-in LLM endpoint invocations.
- Rule text names the selected target runtime instead of a fixed "17.3 LTS" (2026-11-30).
