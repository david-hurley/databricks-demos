"""Snapshot of the runtime the assessment itself runs on.

Recorded for context: it shows what the customer's current runtime actually
provides, and flags when its library versions differ from the release notes
(for example because of cluster-installed libraries).
"""

from __future__ import annotations

import os
import platform
import sys

from .runtimes import LTS_RUNTIMES, compare_versions, parse_target, version_tuple

_TRACKED = ("pandas", "numpy", "pyarrow", "pyspark", "scipy", "scikit-learn", "databricks-sdk")


def capture_baseline(spark=None) -> dict:
    from importlib import metadata

    packages = {}
    for distribution in metadata.distributions():
        name = (distribution.metadata.get("Name") or "").lower()
        if name:
            packages[name] = distribution.version
    baseline = {
        "runtime": os.environ.get("DATABRICKS_RUNTIME_VERSION"),
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "packages": dict(sorted(packages.items())),
    }
    if spark is not None:
        baseline["spark"] = spark.version
        try:
            baseline["spark_version_key"] = spark.conf.get(
                "spark.databricks.clusterUsageTags.sparkVersion"
            )
        except Exception:  # not a Databricks cluster
            baseline["spark_version_key"] = None
    return baseline


def baseline_summary(baseline: dict | None) -> str:
    if not baseline:
        return "not captured (run from a notebook to record it)"
    packages = baseline.get("packages", {})
    tracked = ", ".join(f"{name} {packages[name]}" for name in _TRACKED if name in packages)
    runtime = baseline.get("runtime") or "unknown runtime"
    return f"DBR {runtime}, Python {baseline.get('python')}" + (f"; {tracked}" if tracked else "")


def baseline_differences(baseline: dict | None) -> list[str]:
    """Where this cluster's libraries differ from its runtime's release notes."""
    if not baseline or not baseline.get("runtime"):
        return []
    try:
        version = parse_target(str(baseline["runtime"]))
    except ValueError:
        return []
    facts = LTS_RUNTIMES.get(version)
    if facts is None:
        return []
    packages = baseline.get("packages", {})
    differences = []
    for name in ("pandas", "numpy", "pyarrow"):
        installed = packages.get(name)
        expected = getattr(facts, name)
        if installed and compare_versions(version_tuple(installed), version_tuple(expected)) != 0:
            differences.append(
                f"{name} {installed} is installed here, but DBR {facts.label} ships {expected}"
            )
    return differences
