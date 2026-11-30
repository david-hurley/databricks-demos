# Databricks Runtime upgrade assessment

Finds what will break when your jobs move to Databricks Runtime 17.3 LTS. It only reads your
jobs and their code. It never runs, creates or changes a job or cluster.

## How to run it

1. Copy this folder into your workspace:

   ```
   databricks workspace import-dir ./dbr-upgrade-assessment /Workspace/Users/<you>/dbr-assess --profile <profile>
   ```

2. Open `notebooks/preflight`, attach it to a cluster on DBR 13.3 LTS or later, and click
   **Run all**.
3. Open `notebooks/run_assessment` on the same cluster. In `job_ids`, list a few job IDs to
   start, or leave it empty for every job you can see. Click **Run all**.
4. The report shows at the bottom of the notebook. It's also saved as `report.html` in a new
   folder under `/Users/<you>/dbr-assess/`; the notebook prints the path.

Run it as a workspace admin to include every job.

## How to read the preflight

The preflight checks that the tool can run here and read what it needs. Read the bold line at
the top:

| It says | Do this |
| :-- | :-- |
| Ready to run the assessment. | Go to step 3. |
| Ready to run the assessment. First read What to do for: ... | Read those rows, then go to step 3. The report will miss what they describe. |
| Fix these, then run this preflight again: ... | Do what the *What to do* column says, then run the preflight again. |

## How to read the report

**Each job gets one readiness level.** The summary counts them, and the jobs table lists the
worst first.

| Readiness | Meaning | What to do |
| :-- | :-- | :-- |
| blocked | Will fail on 17.3 | Fix it before upgrading |
| needs changes | Very likely to fail, or to give different results | Make the listed changes |
| review | Might behave differently | The job's owner decides |
| no issues found | Nothing known matched. That's not proof it works | Test it on 17.3 |
| not assessed | Some of its code couldn't be read | Read its *Not analyzed* list; check it by hand |

**Each finding is one change.** Open a job's details:

- **Where**: the notebook, cell and line to open.
- **Issue** and **Fix**: what breaks, and what to change.
- **Severity**: how bad it is if it's real. **Confidence**: how sure the tool is that it's
  real. Check `low` ones by hand first.

**LLM review: disabled** means the report comes from the built-in rules only, which is the
default. To add a model's review of each job's code, set `llm_endpoint` to a serving endpoint
in your workspace.

## Then

1. Give each blocked and needs-changes job to its owner to fix.
2. Run the assessment again. Fixed jobs move to "no issues found".
3. Test each job on 17.3 before switching. The report reads the code; it doesn't run it.

More detail (rule coverage, permissions, limits, development): [docs/reference.md](docs/reference.md)
