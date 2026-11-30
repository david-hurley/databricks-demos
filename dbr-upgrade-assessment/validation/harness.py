"""Validate the assessment against an in-memory estate; no workspace access.

    python validation/harness.py offline

Live seed, notebook-run, and teardown commands were removed so this package has
no validation workflow that creates, runs, or deletes customer resources.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(PROJECT / "src"), str(PROJECT)]

from dbr_assess.assess import AssessmentConfig, run_assessment  # noqa: E402
from dbr_assess.report import to_json  # noqa: E402
from validation.estate import estate  # noqa: E402
from validation.offline import OFFLINE_ROOT, OfflineApi  # noqa: E402
from validation.oracle import check, render  # noqa: E402


def offline() -> int:
    api = OfflineApi()
    result = run_assessment(
        api, AssessmentConfig(target="17.3", job_ids=list(api.jobs)), log=lambda _: None
    )
    state = {"root": OFFLINE_ROOT, "node_type": "offline.node", "rejected": {}}
    results = check(
        json.loads(to_json(result)),
        estate(state["root"], state["node_type"]),
        state["root"],
        rejected=state["rejected"],
    )
    print(render(results))
    return 0 if all(result.status != "fail" for result in results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_subparsers(dest="command", required=True).add_parser(
        "offline", help="check the in-memory estate without a workspace"
    )
    args = parser.parse_args(argv)
    return offline()


if __name__ == "__main__":
    raise SystemExit(main())
