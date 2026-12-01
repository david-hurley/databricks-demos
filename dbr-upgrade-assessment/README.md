# Databricks Runtime upgrade assessment

Checks your jobs for code and settings that may break on **Databricks Runtime 16.4 LTS**, and gives
each job a readiness level.

## What it does

* Reads each job's settings, its cluster settings, and the notebooks and files it runs.
* Flags what changes between the job's current runtime and 16.4: for example Python 3.12 removals,
  Java 17, library versions and builds, and cluster settings.
* Shows the report in the notebook.

It only reads. It does not run, change, start or stop any job, cluster or pipeline, and it writes no
tables or files. It reads code but does not run it, so a clean result still needs a test run.

## Run it in your workspace

1. **Create a cluster just for this run**: single node, Databricks Runtime 16.4 LTS
   (`16.4.x-scala2.12`), Dedicated access mode assigned to you, 4 cores / 16 GB, no libraries or init
   scripts, auto-terminate after 30 minutes.
2. **Import this folder** into your workspace, for example under `/Workspace/Users/<you>/dbr-assess`
   (as a Git folder, or with `databricks workspace import-dir`). Keep the folder layout as it is.
3. **Open `notebooks/preflight`**, attach the cluster, and click **Run all**.
4. **Open `notebooks/run_assessment`** on the same cluster. Leave `job_ids` empty to assess every job
   you can see (up to 200; change `max_jobs` to include more), or list a few job IDs to start. Click
   **Run all**; the report appears at the bottom.
5. **Delete the cluster** when you're done.

Run as a workspace admin to include every job; otherwise only jobs you can see are assessed.

## How to read the preflight

| It says | Do this |
| :-- | :-- |
| Ready to run the assessment. | Run the assessment. |
| Ready to run the assessment. First read What to do for: ... | Read those rows; the report will miss what they describe. |
| Fix these, then run this preflight again: ... | Follow the *What to do* column, then rerun preflight. |

If it fails on sign-in or package import, change the cluster's access mode to No isolation shared
and run the preflight again.

## How to read the report

Each job gets one readiness level; the jobs table lists the worst first.

| Readiness | Meaning | What to do |
| :-- | :-- | :-- |
| blocked | Will fail on 16.4 | Fix it before upgrading |
| needs changes | Very likely to fail, or to give different results | Make the listed changes |
| review | Might behave differently | The job's owner decides |
| no issues found | No known issue, and all its code was read; not proof it works | Test it on 16.4 |
| not assessed | Some code couldn't be read (for example JARs or code in Git), or the job doesn't run on a cluster (for example serverless only) | Read *Not analyzed* and check it by hand |

Each job's details show where the issue is, what to change, and how confident the finding is. Check
low-confidence findings by hand.

A job at any readiness level can also list code under *Not analyzed*. The tool couldn't read that
code, so check it by hand too.

## Then

1. Give each blocked and needs-changes job to its owner to fix.
2. Run the assessment again.
3. Test each job on 16.4 before switching.

Cluster JSON, other target runtimes, running from a laptop, and limits:
[docs/reference.md](docs/reference.md)
