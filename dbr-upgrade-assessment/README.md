# Databricks Runtime upgrade assessment

Finds what may break when your jobs move to **Databricks Runtime 16.4 LTS** by default.
It reads job settings and source code without running or changing jobs or clusters. The default
CLI makes only GET requests to the workspace and writes reports only on your local machine.

## Run from your laptop (recommended)

```bash
cd dbr-upgrade-assessment
uv pip install -e '.[local]'
dbr-assess --profile <profile> --job-id <job-id> --out ./assessment
```

Choose the profile yourself; it is required so the tool cannot silently select the wrong workspace.
Repeat `--job-id` to assess several jobs, or omit it to assess up to 200 jobs. Use `--max-jobs 0`
for no limit. To assess a different runtime, add `--target 17.3` (or another supported target).

The command writes `report.html`, `report.md`, and `assessment.json` under `./assessment`. It does
not upload them. API reads can still appear in normal platform audit logs.

## Run in a workspace

The notebook displays the same HTML report without saving workspace files or tables:

1. Import this folder into your workspace. This step creates the tool's own workspace files:

   ```bash
   databricks workspace import-dir ./dbr-upgrade-assessment /Workspace/Users/<you>/dbr-assess --profile <profile>
   ```

2. Open `notebooks/preflight`, attach it to an existing cluster on DBR 13.3 LTS or later, and click
   **Run all**. The preflight makes only GET requests; it has no file or table write checks.
3. Open `notebooks/run_assessment` on the same cluster. In `job_ids`, list a few job IDs to start,
   or leave it empty to assess up to 200 jobs. `target_dbr` defaults to `16.4`.
4. Click **Run all**. The report appears at the bottom of the notebook. Nothing is uploaded and no
   result tables are created.

Running a notebook consumes the attached cluster and produces normal platform audit records. The
assessment never starts, stops, creates, or changes a cluster. Run as a workspace admin only when
you need visibility into every job; otherwise use a least-privilege identity and selected job IDs.

## How to read the preflight

| It says | Do this |
| :-- | :-- |
| Ready to run the assessment. | Run the assessment. |
| Ready to run the assessment. First read What to do for: ... | Read those rows; the report will miss what they describe. |
| Fix these, then run this preflight again: ... | Follow the *What to do* column, then rerun preflight. |

## How to read the report

**Each job gets one readiness level.** The summary counts them, and the jobs table lists the worst first.

| Readiness | Meaning | What to do |
| :-- | :-- | :-- |
| blocked | Will fail on the selected target | Fix it before upgrading |
| needs changes | Very likely to fail, or to give different results | Make the listed changes |
| review | Might behave differently | The job's owner decides |
| no issues found | Known rules matched and all relevant code was read; not proof it works | Test it on the selected target |
| not assessed | Some relevant code couldn't be read | Read *Not analyzed* and check it by hand |

Open a job's details for the source location, issue, suggested fix, severity, and confidence. Check
low-confidence findings by hand.

**LLM review is disabled by default.** Setting `llm_endpoint` or `--llm-endpoint` explicitly opts
into endpoint invocations, serving charges, and any endpoint/inference logging. Explicit external-
model endpoints are refused, including legacy endpoint configurations. Custom endpoints must be
trusted with your source code: their model code and network behavior are outside this tool's control.
Invocations are never retried automatically.

## Then

1. Give each blocked and needs-changes job to its owner to fix.
2. Run the assessment again.
3. Test each job on the selected target before switching. The assessment reads code; it doesn't run it.

More detail: [docs/reference.md](docs/reference.md)
