"""Run the assessment from a laptop with a Databricks CLI profile.

    dbr-assess --profile <profile> --target 16.4 --out ./assessment

The CLI is the customer entry point. It writes reports only on the local machine
and uses GET-only workspace APIs unless LLM review is explicitly enabled.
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
    parser.add_argument("--profile", required=True, help="explicit Databricks CLI profile to read")
    parser.add_argument("--target", default="16.4", help="target runtime (default: 16.4 LTS)")
    parser.add_argument("--job-id", type=int, action="append", default=[], help="repeatable")
    parser.add_argument("--name-contains", help="only jobs whose name contains this text")
    parser.add_argument("--max-jobs", type=int, default=200, help="maximum jobs to assess; 0 is unlimited")
    parser.add_argument(
        "--llm-endpoint",
        help="opt in to endpoint invocations, serving charges, and endpoint logging for LLM review",
    )
    parser.add_argument("--no-run-history", action="store_true", help="skip recent run states")
    parser.add_argument("--out", default="assessment-output", help="directory for the reports")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    api = ApiClient.from_sdk(
        args.profile, allow_endpoint_invocations=bool(args.llm_endpoint)
    )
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
