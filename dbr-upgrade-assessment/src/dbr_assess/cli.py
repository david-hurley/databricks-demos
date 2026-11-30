"""Run the assessment from a laptop with a Databricks CLI profile.

    dbr-assess --profile <profile> --target 17.3 --out ./assessment

The notebook in notebooks/run_assessment.py is the main entry point; this CLI
is for trying the tool against a workspace without opening one.
"""

from __future__ import annotations

import argparse
import sys

from .api import ApiClient
from .assess import AssessmentConfig, run_assessment
from .report import readiness_counts, write_local


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dbr-assess",
        description="Read-only Databricks Runtime upgrade assessment for jobs.",
    )
    parser.add_argument("--profile", help="Databricks CLI profile (default: DEFAULT or env vars)")
    parser.add_argument("--target", default="17.3", help="target runtime, e.g. 17.3")
    parser.add_argument("--job-id", type=int, action="append", default=[], help="repeatable")
    parser.add_argument("--name-contains", help="only jobs whose name contains this text")
    parser.add_argument("--max-jobs", type=int, default=200)
    parser.add_argument("--llm-endpoint", help="serving endpoint for the optional LLM review")
    parser.add_argument("--no-run-history", action="store_true", help="skip recent run states")
    parser.add_argument("--out", default="assessment-output", help="directory for the reports")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    api = ApiClient.from_sdk(args.profile)
    config = AssessmentConfig(
        target=args.target,
        job_ids=args.job_id,
        name_contains=args.name_contains,
        max_jobs=args.max_jobs,
        include_run_history=not args.no_run_history,
        llm_endpoint=args.llm_endpoint,
    )
    result = run_assessment(api, config, log=lambda message: print(message, file=sys.stderr))
    for path in write_local(result, args.out):
        print(path)
    summary = ", ".join(f"{count} {state}" for state, count in readiness_counts(result).items() if count)
    print(f"{len(result.jobs)} job(s): {summary or 'none'}", file=sys.stderr)
    for note in result.notes:
        print(f"note: {note}", file=sys.stderr)
    for error in result.errors:
        print(f"error: {error}", file=sys.stderr)
    return 1 if result.errors else 0


if __name__ == "__main__":
    sys.exit(main())
