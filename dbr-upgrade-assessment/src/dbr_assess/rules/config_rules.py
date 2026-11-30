"""Configuration rules: task types, cluster settings, init scripts, libraries and pins."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Callable

from ..inventory import CLUSTER_KINDS, Compute, Task
from ..requirements import Requirement, parse_requirement
from ..runtimes import Transition
from .code_rules import (
    DBR_173_NOTES,
    NUMPY_2,
    PYSPARK_GUIDE,
    PYTHON_312,
    SCALA_213,
    SQL_GUIDE,
    _numpy2,
    _python312,
    _scala213,
    _spark4,
)
from .model import Finding, Location, Severity

INIT_SCRIPTS_DOC = "https://docs.databricks.com/aws/en/init-scripts/"
LIBRARIES_DOC = "https://docs.databricks.com/aws/en/libraries/"
CONTAINERS_DOC = "https://docs.databricks.com/aws/en/compute/custom-containers"

_OLD_SCALA = re.compile(r"_2\.1[012](?![\d])")
_PYTHON_PATH = re.compile(r"\bpython3\.(?:[0-9]|1[01])(?![\d])")
_RENAMED_CONFS = {
    f"spark.sql.legacy.{fmt}.{kind}RebaseModeIn{mode}": f"spark.sql.{fmt}.{kind}RebaseModeIn{mode}"
    for fmt in ("parquet", "avro")
    for kind in ("int96", "datetime")
    for mode in ("Read", "Write")
}
_LEGACY_ACCESS_MODES = {
    "LEGACY_PASSTHROUGH", "LEGACY_TABLE_ACL", "LEGACY_SINGLE_USER", "LEGACY_SINGLE_USER_STANDARD",
}
_WAREHOUSE_TASKS = {"sql_query", "sql_dashboard", "sql_alert", "sql"}


def _jvm_change(t: Transition) -> bool:
    return _spark4(t) or _scala213(t)


def _python_change(t: Transition) -> bool:
    return (
        _python312(t) or _numpy2(t) or _spark4(t) or t.crosses("pandas", "2.0")
    )


@dataclass(frozen=True)
class PinRule:
    package: str
    threshold: str
    applies: Callable[[Transition], bool]
    severity: Severity
    title: str
    detail: str
    confidence: str
    reference: str


# Ordered: the first matching rule for a package is reported.
PIN_RULES: tuple[PinRule, ...] = (
    PinRule(
        "pandas", "2.0", _spark4, Severity.HIGH, "pandas pinned below 2.0",
        "PySpark 4.0 requires pandas 2.0 or later and 17.3 LTS ships pandas 2.2.3. This pin "
        "downgrades it and breaks toPandas, pandas UDFs and the pandas API on Spark.",
        "high", PYSPARK_GUIDE,
    ),
    PinRule(
        "pandas", "2.1.1", _python312, Severity.HIGH, "pandas pin predates Python 3.12 support",
        "pandas releases before 2.1.1 publish no Python 3.12 wheels, so pip falls back to "
        "building from source, which usually fails on a cluster.",
        "medium", PYTHON_312,
    ),
    PinRule(
        "numpy", "1.21", _spark4, Severity.HIGH, "numpy pinned below 1.21",
        "PySpark 4.0 requires NumPy 1.21 or later.", "high", PYSPARK_GUIDE,
    ),
    PinRule(
        "numpy", "1.26", _python312, Severity.HIGH, "numpy pin predates Python 3.12 support",
        "NumPy releases before 1.26.0 publish no Python 3.12 wheels, so pip falls back to "
        "building from source, which usually fails on a cluster.",
        "high", PYTHON_312,
    ),
    PinRule(
        "numpy", "2.0", _numpy2, Severity.LOW, "numpy pinned below 2.0",
        "17.3 LTS ships NumPy 2.1.3; this pin downgrades it underneath libraries built for "
        "NumPy 2. That usually works, but test it.",
        "medium", NUMPY_2,
    ),
    PinRule(
        "pyarrow", "11.0", _spark4, Severity.HIGH, "pyarrow pinned below 11.0",
        "PySpark 4.0 requires PyArrow 11.0 or later.", "high", PYSPARK_GUIDE,
    ),
    PinRule(
        "pyarrow", "14.0", _python312, Severity.HIGH, "pyarrow pin predates Python 3.12 support",
        "PyArrow releases before 14.0 publish no Python 3.12 wheels.", "medium", PYTHON_312,
    ),
    PinRule(
        "scipy", "1.11.2", _python312, Severity.HIGH, "scipy pin predates Python 3.12 support",
        "SciPy releases before 1.11.2 publish no Python 3.12 wheels.", "medium", PYTHON_312,
    ),
    PinRule(
        "matplotlib", "3.8", _python312, Severity.MEDIUM,
        "matplotlib pin predates Python 3.12 support",
        "matplotlib releases before 3.8 publish no Python 3.12 wheels.", "medium", PYTHON_312,
    ),
)

_CONFLICTING_PACKAGES = {
    "pyspark": "Installing pyspark on a cluster shadows the runtime's own Spark and breaks it.",
    "databricks-connect": "databricks-connect is a client library; on a cluster it shadows the "
    "runtime's PySpark.",
    "koalas": "Koalas became the pandas API on Spark (pyspark.pandas); the koalas package does "
    "not work with Spark 4.0.",
}


def check_task(task: Task, transition: Transition) -> tuple[list[Finding], list[str]]:
    """Findings and coverage gaps that follow from the task's type and source."""
    where = Location(resource=f"task {task.key}")
    findings: list[Finding] = []
    gaps: list[str] = []
    if task.type == "jar":
        gaps.append(f"task {task.key}: JAR code is not analyzed")
        if _jvm_change(transition):
            findings.append(Finding(
                "TSK001", Severity.HIGH, "scala-2.13", "JAR task's build is unverified for 17.3 LTS",
                f"Main class {task.detail or '?'}. This tool doesn't read JAR code, so it can't tell "
                "whether the JAR was built for Scala 2.13. A JAR compiled for Scala 2.12 and Spark 3 "
                "won't load on 17.3 LTS, which runs Scala 2.13, Spark 4.0 and Java 17.",
                "Confirm the JAR is built for Spark 4.0.0, Scala 2.13 and JDK 17, rebuild it if not, "
                "then test it on 17.3.",
                "medium", SCALA_213, location=where,
            ))
    elif task.type == "spark_submit":
        gaps.append(f"task {task.key}: spark-submit code is not analyzed")
        if _jvm_change(transition):
            findings.append(Finding(
                "TSK002", Severity.HIGH, "scala-2.13", "spark-submit task needs a Spark 4.0 build",
                f"Parameters: {task.detail or '?'}. JARs or Python code it submits must work on "
                "Spark 4.0, Scala 2.13 and Java 17.",
                "Rebuild and test what it submits on 17.3.", "medium", SCALA_213, location=where,
            ))
    elif task.type == "wheel":
        gaps.append(f"task {task.key}: wheel {task.detail} is not analyzed (binary package)")
        if _python_change(transition):
            findings.append(Finding(
                "TSK003", Severity.MEDIUM, "libraries", "Wheel task code isn't analyzed",
                f"Entry point {task.detail}. The wheel's code can hit the same Python and library "
                "changes as notebook code on the selected target.",
                f"Run the wheel's tests on {transition.target.describe()}, or point this tool at its source.",
                "medium", PYSPARK_GUIDE, location=where,
            ))
    elif task.type == "dbt" and _spark4(transition):
        findings.append(Finding(
            "TSK004", Severity.LOW, "ansi-mode", "dbt task: check the adapter and its SQL",
            "dbt models run as SQL, so they're subject to ANSI mode on 17.3.",
            "Upgrade dbt-databricks and run the models against 17.3 compute.", "medium",
            SQL_GUIDE, location=where,
        ))
    elif task.type == "pipeline":
        gaps.append(f"task {task.key}: {task.detail} picks its runtime from the pipeline channel")
    elif task.type in _WAREHOUSE_TASKS:
        gaps.append(f"task {task.key}: runs on a SQL warehouse, which the cluster upgrade doesn't change")
    elif task.type == "run_job":
        gaps.append(f"task {task.key}: {task.detail}; assess that job on its own")
    elif task.type == "unknown":
        gaps.append(f"task {task.key}: task type not recognized")

    if task.source and task.source.origin == "git":
        gaps.append(
            f"task {task.key}: {task.source.path} comes from the job's Git repository and is not "
            "analyzed"
        )
    if task.compute is not None:
        if task.compute.kind == "serverless":
            gaps.append(f"task {task.key}: runs on serverless compute, whose runtime Databricks manages")
        if task.compute.note:
            gaps.append(f"{task.compute.label}: {task.compute.note}")
    return findings, gaps


def check_compute(compute: Compute, transition: Transition) -> list[Finding]:
    if compute.kind not in CLUSTER_KINDS:
        return []
    where = Location(resource=compute.label)
    findings: list[Finding] = []
    runtime = compute.runtime
    if not compute.spark_version:
        findings.append(Finding(
            "CMP001", Severity.INFO, "runtime", "Runtime version not set on this compute",
            "The spark_version may come from a cluster policy. Rules were applied as if the "
            "current runtime were unknown, so some findings may not apply.",
            "Check the policy's runtime.", "high", location=where,
        ))
    elif runtime.version is None:
        findings.append(Finding(
            "CMP002", Severity.INFO, "runtime", "Runtime version not recognized",
            f"spark_version '{compute.spark_version}' isn't a standard runtime key, so it was "
            "assessed as unknown.",
            "Check which runtime this compute runs.", "high", location=where,
        ))
    if runtime.is_ml:
        findings.append(Finding(
            "CMP003", Severity.INFO, "runtime", "ML runtime",
            "ML runtimes add many libraries whose versions also change; this assessment uses "
            "the standard runtime's versions.",
            "Compare the ML release notes for your runtime and 17.3 LTS ML.", "high",
            DBR_173_NOTES, location=where,
        ))
    if compute.docker_image:
        findings.append(Finding(
            "CMP004", Severity.HIGH, "runtime", "Custom container image",
            f"Image {compute.docker_image} is built for the current runtime.",
            f"Rebuild the image on a {transition.target.label}-compatible Databricks base image.", "medium",
            CONTAINERS_DOC, location=where,
        ))
    if compute.data_security_mode in _LEGACY_ACCESS_MODES:
        findings.append(Finding(
            "CMP005", Severity.MEDIUM, "access-mode", "Legacy access mode",
            f"data_security_mode {compute.data_security_mode} is a legacy access mode.",
            f"Confirm it's still available on {transition.target.label} in your workspace, or move to dedicated mode.",
            "low", location=where,
        ))
    if _spark4(transition):
        for key, value in compute.spark_conf.items():
            if key in _RENAMED_CONFS:
                findings.append(Finding(
                    "CMP006", Severity.HIGH, "spark-4", "Renamed Spark configuration",
                    f"{key} was removed in Spark 4.0.",
                    f"Rename it to {_RENAMED_CONFS[key]} (value {value}).", "medium",
                    SQL_GUIDE, location=where, snippet=f"{key}={value}",
                ))
            elif key.startswith("spark.sql.legacy."):
                findings.append(Finding(
                    "CMP007", Severity.INFO, "spark-4", "Legacy Spark configuration",
                    f"{key} keeps old behavior; check it still exists and means the same in Spark 4.0.",
                    "Check the flag against the Spark 4.0 SQL migration guide.", "low",
                    SQL_GUIDE, location=where, snippet=f"{key}={value}",
                ))
            elif key == "spark.sql.ansi.enabled" and str(value).lower() == "false":
                findings.append(Finding(
                    "CMP008", Severity.INFO, "ansi-mode", "ANSI mode is turned off",
                    "This compute sets spark.sql.ansi.enabled=false, so ANSI findings for its tasks "
                    "are informational.",
                    "Keep it off to preserve old semantics, or turn it on and fix the ANSI findings.",
                    "high", location=where, snippet=f"{key}={value}",
                ))
    if _python312(transition):
        for key, value in compute.spark_env_vars.items():
            if _PYTHON_PATH.search(str(value)):
                findings.append(Finding(
                    "CMP009", Severity.MEDIUM, "python-3.12", "Environment variable names an old Python",
                    f"{key} points at a Python 3.x path that won't exist on {transition.target.label} "
                    f"(Python {transition.target.python}).",
                    "Use /databricks/python3/bin/python3 or remove the override.", "medium",
                    PYTHON_312, location=where, snippet=f"{key}={value}",
                ))
    for script in compute.init_scripts:
        kind, destination = init_script_destination(script)
        if kind == "dbfs":
            findings.append(Finding(
                "CMP010", Severity.MEDIUM, "init-scripts", "Init script stored on DBFS",
                f"{destination}: init scripts on DBFS are end-of-life.",
                f"Move it to workspace files or cloud storage, and confirm it runs on {transition.target.label}.",
                "medium", INIT_SCRIPTS_DOC, location=where,
            ))
        if kind not in ("dbfs", "workspace", "volumes"):
            findings.append(Finding(
                "CMP011", Severity.INFO, "init-scripts", "Init script not read",
                f"{destination or script} is in {kind} storage, which this tool doesn't read.",
                f"Check it for python3.x paths, pip pins and OS packages that change on {transition.target.label}.",
                "high", INIT_SCRIPTS_DOC, location=where,
            ))
    return findings


def init_script_destination(script: dict) -> tuple[str, str]:
    for kind, value in script.items():
        if isinstance(value, dict):
            return kind, str(value.get("destination", ""))
    return "unknown", ""


def check_libraries(libraries: list[dict], transition: Transition, resource: str) -> list[Finding]:
    where = Location(resource=resource)
    findings: list[Finding] = []
    for library in libraries:
        if "maven" in library:
            coordinates = str((library["maven"] or {}).get("coordinates", ""))
            if _scala213(transition) and _OLD_SCALA.search(coordinates):
                findings.append(Finding(
                    "LIB001", Severity.BLOCKER, "scala-2.13", "Maven library built for Scala 2.12",
                    f"{coordinates} is a Scala 2.12 artifact; 17.3 LTS runs Scala 2.13 only.",
                    "Use the _2.13 artifact of a release built for Spark 4.0.", "high",
                    SCALA_213, location=where, snippet=coordinates,
                ))
        elif "jar" in library:
            path = str(library["jar"])
            name = posixpath.basename(path)
            if _scala213(transition) and _OLD_SCALA.search(name):
                findings.append(Finding(
                    "LIB002", Severity.BLOCKER, "scala-2.13", "JAR library built for Scala 2.12",
                    f"{name} is named as a Scala 2.12 build; 17.3 LTS runs Scala 2.13 only.",
                    "Install a Scala 2.13 build compiled for Spark 4.0.", "high",
                    SCALA_213, location=where, snippet=path,
                ))
            elif _jvm_change(transition) and "_2.13" not in name:
                findings.append(Finding(
                    "LIB003", Severity.HIGH, "scala-2.13", "JAR library may need a new build",
                    f"{name}: JARs compiled against Spark 3 / Scala 2.12 / Java 8 usually fail on "
                    "Spark 4.0 / Scala 2.13 / Java 17.",
                    "Confirm it's built for Scala 2.13 and Spark 4.0, or rebuild it.", "low",
                    SCALA_213, location=where, snippet=path,
                ))
        elif "egg" in library:
            if transition.crosses_runtime((14, 0)):
                findings.append(Finding(
                    "LIB004", Severity.HIGH, "libraries", "Egg library",
                    f"{library['egg']}: Python egg libraries aren't supported on DBR 14.0 and above.",
                    "Rebuild it as a wheel.", "medium", LIBRARIES_DOC, location=where,
                ))
        elif "whl" in library:
            if _python_change(transition):
                findings.append(Finding(
                    "LIB005", Severity.LOW, "libraries", "Wheel library isn't analyzed",
                    f"{library['whl']}: its code can hit the same Python and library changes as "
                    "notebook code on the selected target.",
                    f"Check it installs and runs on {transition.target.label}.", "medium", LIBRARIES_DOC,
                    location=where,
                ))
        elif "pypi" in library:
            requirement = parse_requirement(str((library["pypi"] or {}).get("package", "")))
            if requirement:
                finding = check_requirement(requirement, transition, where)
                if finding:
                    findings.append(finding)
    return findings


def check_requirement(requirement: Requirement, transition: Transition, where: Location) -> Finding | None:
    if not requirement.applies_to_python(transition.target.python):
        return None  # e.g. pandas==1.5.3; python_version < "3.12" isn't installed on 3.12
    if requirement.name in _CONFLICTING_PACKAGES:
        return Finding(
            "PIN001", Severity.HIGH, "libraries", f"{requirement.name} installed as a library",
            _CONFLICTING_PACKAGES[requirement.name], "Remove it from the job's libraries.",
            "high", LIBRARIES_DOC, location=where, snippet=requirement.text,
        )
    for rule in PIN_RULES:
        if (
            rule.package == requirement.name
            and rule.applies(transition)
            and requirement.excludes_at_least(rule.threshold)
        ):
            return Finding(
                "PIN002", rule.severity, "libraries", rule.title,
                f"{requirement.text}: {rule.detail}",
                f"Raise or remove the {requirement.name} pin, then test on {transition.target.label}.",
                rule.confidence, rule.reference, location=where, snippet=requirement.text,
            )
    return None
