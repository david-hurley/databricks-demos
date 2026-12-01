"""Configuration rules: task types, cluster settings, init scripts, libraries and pins."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Callable

from ..inventory import CLUSTER_KINDS, Compute, Task
from ..requirements import Requirement, parse_requirement
from ..runtimes import Transition, version_tuple
from .code_rules import (
    DBR_173_NOTES,
    JAVA_17,
    NUMPY_2,
    PYSPARK_GUIDE,
    PYTHON_312,
    SCALA_213,
    SQL_GUIDE,
    _java11,
    _java17,
    _numpy2,
    _python312,
    _scala213,
    _spark4,
    fill_target,
)
from .model import Finding, Location, Severity

INIT_SCRIPTS_DOC = "https://docs.databricks.com/aws/en/init-scripts/"
LIBRARIES_DOC = "https://docs.databricks.com/aws/en/libraries/"
CONTAINERS_DOC = "https://docs.databricks.com/aws/en/compute/custom-containers"
PIP_DOWNLOAD_DOC = "https://pip.pypa.io/en/stable/cli/pip_download/"
MSSQL_JDBC_DOC = "https://learn.microsoft.com/en-us/sql/connect/jdbc/system-requirements-for-the-jdbc-driver"

_TRUE = {"1", "true", "yes", "on"}
_HIGH_CONCURRENCY_KEYS = (
    "spark.databricks.cluster.profile", "spark.databricks.python.defaultPythonRepl",
    "spark.databricks.repl.allowedLanguages",
)
_JAVA_OPTION_KEYS = ("spark.driver.extraJavaOptions", "spark.executor.extraJavaOptions")
_CLASSPATH_KEYS = ("spark.driver.extraClassPath", "spark.executor.extraClassPath")
_DBFS_PATH = re.compile(r"(?:^|[:\s])(?:/dbfs/|dbfs:)")
# JVM options that Java 8 accepted and that were removed before Java 17.
_REMOVED_JVM_FLAGS = re.compile(
    r"-XX:[+-]?(?P<flag>UseConcMarkSweepGC|UseCMS\w+|CMS\w+|UseParNewGC|PrintGCDateStamps|"
    r"PrintGCTimeStamps|PrintGCApplicationStoppedTime|UseGCLogFileRotation|NumberOfGCLogFiles|"
    r"GCLogFileSize|PermSize|MaxPermSize|AggressiveOpts)\b"
)
# Builds named for one Databricks Runtime, e.g. monitoring_1.0.0.dbr-14.3-lts.jar.
_RUNTIME_BUILD = re.compile(r"(?i)dbr[-_.]?(?P<major>\d+)\.(?P<minor>\d+)")
_JRE_BUILD = re.compile(r"(?i)\.jre(?P<java>\d+)\b")
# Versions that start with the Spark version they're built for, e.g. 3.4.1_0.20.3.
_SPARK_BUILD = re.compile(r"^(?P<major>[34])\.(?P<minor>\d+)\.\d+_")
_JAR_NAME = re.compile(r"^(?P<artifact>.+?)-(?P<version>\d.*?)(?:\.jar)?$")
_SLF4J1_BINDINGS = {"log4j-slf4j-impl", "slf4j-log4j12", "slf4j-reload4j"}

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
        "PySpark 4.0 requires pandas 2.0 or later and {target} ships pandas {pandas}. This pin "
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
        "{target} ships NumPy {numpy}; this pin downgrades it underneath libraries built for "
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
    target = transition.target
    stack = f"Spark {target.spark}, Scala {target.scala} and Java {target.java}"
    if task.type == "jar":
        gaps.append(f"task {task.key}: JAR code is not analyzed")
        if _jvm_change(transition):
            findings.append(Finding(
                "TSK001", Severity.HIGH, "scala-2.13", f"JAR task's build is unverified for DBR {target.label}",
                f"Main class {task.detail or '?'}. This tool doesn't read JAR code, so it can't tell "
                f"whether the JAR was built for Scala {target.scala}. A JAR compiled for Scala 2.12 and "
                f"Spark 3 won't load on DBR {target.label}, which runs {stack}.",
                f"Confirm the JAR is built for {stack}, rebuild it if not, then test it on "
                f"DBR {target.label}.",
                "medium", SCALA_213, location=where,
            ))
    elif task.type == "spark_submit":
        gaps.append(f"task {task.key}: spark-submit code is not analyzed")
        if _jvm_change(transition):
            findings.append(Finding(
                "TSK002", Severity.HIGH, "scala-2.13", "spark-submit task needs a Spark 4.0 build",
                f"Parameters: {task.detail or '?'}. JARs or Python code it submits must work on "
                f"{stack}.",
                f"Rebuild and test what it submits on DBR {target.label}.", "medium", SCALA_213, location=where,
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
            f"dbt models run as SQL, so they're subject to ANSI mode on DBR {target.label}.",
            f"Upgrade dbt-databricks and run the models against DBR {target.label} compute.", "medium",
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
            f"Compare the ML release notes for your runtime and DBR {transition.target.label} ML.", "high",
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
    findings.extend(_settings_findings(compute, transition, where))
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


def _python_minor_changes(t: Transition) -> bool:
    if t.source is None:
        return True
    return version_tuple(t.source.python)[:2] != version_tuple(t.target.python)[:2]


def _runtime_changes(t: Transition) -> bool:
    return t.source is None or t.source.version != t.target.version


def _settings_findings(compute: Compute, transition: Transition, where: Location) -> list[Finding]:
    """Environment variables and Spark settings that need attention on the target."""
    findings: list[Finding] = []
    target = transition.target
    env = {key: str(value) for key, value in compute.spark_env_vars.items()}
    conf = {key: str(value) for key, value in compute.spark_conf.items()}

    no_index = env.get("PIP_NO_INDEX", "").strip().lower() in _TRUE
    find_links = env.get("PIP_FIND_LINKS", "").strip()
    if (no_index or find_links) and _python_minor_changes(transition):
        python = ".".join(str(part) for part in version_tuple(target.python)[:2])
        current = f"Python {transition.source.python}" if transition.source else "the current Python"
        findings.append(Finding(
            "CMP012", Severity.HIGH if no_index else Severity.MEDIUM, "libraries",
            "pip installs from a local package folder",
            f"This compute installs Python libraries from {find_links or 'a local folder'}"
            + (" and never from PyPI (PIP_NO_INDEX)" if no_index else "")
            + f". Packages downloaded for {current} won't install on Python {target.python}: packages "
            f"with compiled code need cp{python.replace('.', '')} wheels, and source-only packages also "
            "need setuptools and wheel in the folder.",
            f"Build a separate folder for DBR {target.label} with `pip download --python-version {python} "
            "--only-binary=:all:` for every library and its dependencies, add setuptools and wheel, and "
            "point this variable at it on the new compute. Keep the old folder for rollback.",
            "high", PIP_DOWNLOAD_DOC, location=where,
            snippet="; ".join(f"{key}={env[key]}" for key in ("PIP_NO_INDEX", "PIP_FIND_LINKS") if key in env),
        ))

    if conf.get("spark.databricks.cluster.profile", "").strip().lower() == "serverless" and _runtime_changes(transition):
        findings.append(Finding(
            "CMP013", Severity.MEDIUM, "access-mode", "Legacy High Concurrency cluster settings",
            "spark.databricks.cluster.profile=serverless marks the legacy High Concurrency cluster "
            "type (not serverless compute). These settings come from old cluster definitions.",
            f"Create the DBR {target.label} compute with an explicit access mode (for example No isolation "
            "shared, to keep today's behavior) instead of copying these settings, then test.",
            "medium", location=where,
            snippet="; ".join(f"{key}={conf[key]}" for key in _HIGH_CONCURRENCY_KEYS if key in conf),
        ))

    if _java17(transition):
        flags = sorted({
            match["flag"] for key in _JAVA_OPTION_KEYS for match in _REMOVED_JVM_FLAGS.finditer(conf.get(key, ""))
        })
        if flags:
            findings.append(Finding(
                "CMP014", Severity.HIGH, "java-17", "JVM options removed before Java 17",
                f"{', '.join(flags)}: these Java 8 options were removed from the JVM. On DBR {target.label} "
                f"(Java {target.java}) the JVM ignores them with a warning or refuses to start.",
                "Remove them. G1 is the default collector; replace GC logging flags with -Xlog:gc*.",
                "medium", JAVA_17, location=where,
                snippet="; ".join(f"{key}={conf[key]}" for key in _JAVA_OPTION_KEYS if key in conf)[:240],
            ))

    classpath = [f"{key}={conf[key]}" for key in _CLASSPATH_KEYS if _DBFS_PATH.search(conf.get(key, ""))]
    if classpath and _runtime_changes(transition):
        findings.append(Finding(
            "CMP015", Severity.LOW, "libraries", "JVM classpath includes a DBFS folder",
            "Files on this classpath (often log4j configuration) load ahead of the runtime's own. "
            f"Check they still match the logging setup and library versions on DBR {target.label}.",
            "Compare the files with the target runtime, and move them to workspace files or a volume "
            "when you next change them.",
            "medium", location=where, snippet="; ".join(classpath)[:240],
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
                    f"{coordinates} is a Scala 2.12 artifact; DBR {transition.target.label} runs Scala "
                    f"{transition.target.scala} only.",
                    "Use the _2.13 artifact of a release built for Spark 4.0.", "high",
                    SCALA_213, location=where, snippet=coordinates,
                ))
            parts = coordinates.split(":")
            artifact = parts[1] if len(parts) > 1 else coordinates
            version = parts[2] if len(parts) > 2 else ""
            findings.extend(_jvm_library_findings(coordinates, artifact, version, coordinates, transition, where))
        elif "jar" in library:
            path = str(library["jar"])
            name = posixpath.basename(path)
            parsed = _JAR_NAME.match(name)
            artifact, version = (parsed["artifact"], parsed["version"]) if parsed else (name, "")
            specific = _jvm_library_findings(name, artifact, version, path, transition, where)
            if _scala213(transition) and _OLD_SCALA.search(name):
                findings.append(Finding(
                    "LIB002", Severity.BLOCKER, "scala-2.13", "JAR library built for Scala 2.12",
                    f"{name} is named as a Scala 2.12 build; DBR {transition.target.label} runs Scala "
                    f"{transition.target.scala} only.",
                    "Install a Scala 2.13 build compiled for Spark 4.0.", "high",
                    SCALA_213, location=where, snippet=path,
                ))
            elif _jvm_change(transition) and "_2.13" not in name and not specific:
                findings.append(Finding(
                    "LIB003", Severity.HIGH, "scala-2.13", "JAR library may need a new build",
                    f"{name}: JARs compiled against Spark 3 / Scala 2.12 / Java 8 usually fail on "
                    "Spark 4.0 / Scala 2.13 / Java 17.",
                    "Confirm it's built for Scala 2.13 and Spark 4.0, or rebuild it.", "low",
                    SCALA_213, location=where, snippet=path,
                ))
            elif _java17(transition) and not specific:
                findings.append(Finding(
                    "LIB003", Severity.LOW, "java-17", "JAR library may need a Java 17 build",
                    f"{name}: JARs built for Java 8 usually run on Java {transition.target.java}, but code "
                    "that uses JDK internals, removed Java EE APIs (javax.xml.bind) or reflection can fail.",
                    f"Check the library supports Java 17, or rebuild it, then test on DBR {transition.target.label}.",
                    "low", JAVA_17, location=where, snippet=path,
                ))
            findings.extend(specific)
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


def _jvm_library_findings(
    name: str, artifact: str, version: str, snippet: str, transition: Transition, where: Location
) -> list[Finding]:
    """Findings from a JVM library's name and version: builds tied to another runtime, Java or Spark."""
    findings: list[Finding] = []
    target = transition.target
    artifact = artifact.lower()
    built_for = _RUNTIME_BUILD.search(name)
    if built_for and (int(built_for["major"]), int(built_for["minor"])) != target.version:
        findings.append(Finding(
            "LIB006", Severity.HIGH, "libraries", "Library built for another runtime",
            f"{name} is named as a build for DBR {built_for['major']}.{built_for['minor']}. Builds tied "
            "to one runtime usually depend on its Spark, Scala and Java versions and its logging setup.",
            f"Get or build the DBR {target.label} version (Spark {target.spark}, Java {target.java}), "
            "or replace the library. Check any init script that installs or configures it.",
            "high", location=where, snippet=snippet,
        ))
    jre = _JRE_BUILD.search(version or name)
    if jre and int(jre["java"]) < 11 and _java11(transition):
        findings.append(Finding(
            "LIB007", Severity.MEDIUM, "java-17", "Library built for Java 8",
            f"{name} is the jre{jre['java']} build. DBR {target.label} runs Java {target.java}; the Java 8 "
            "build usually loads but isn't the build made for this Java version.",
            "Use the jre11 (or newer) build of the same or a later version, and test the jobs that use it.",
            "medium", MSSQL_JDBC_DOC if "mssql" in artifact else JAVA_17, location=where, snippet=snippet,
        ))
    spark_build = _SPARK_BUILD.match(version)
    target_spark = version_tuple(target.spark)[:2]
    if spark_build and (int(spark_build["major"]), int(spark_build["minor"])) != target_spark:
        findings.append(Finding(
            "LIB008", Severity.MEDIUM, "libraries", "Library built for another Spark version",
            f"{name} is built for Spark {spark_build['major']}.{spark_build['minor']}; DBR {target.label} "
            f"runs Spark {target.spark}. Data source libraries use Spark internals that change between "
            "minor versions.",
            f"Use the release built for Spark {target_spark[0]}.{target_spark[1]}.",
            "medium", location=where, snippet=snippet,
        ))
    if artifact.startswith(("log4j-", "slf4j-", "logback-")) and _runtime_changes(transition):
        detail = (
            f"{name} adds a logging library next to the runtime's own log4j 2 and SLF4J. A different "
            f"version on the classpath can break or duplicate logging on DBR {target.label}."
        )
        if artifact in _SLF4J1_BINDINGS and target_spark >= (3, 4):
            detail += f" {artifact} binds SLF4J 1.x; Spark 3.4 and later use SLF4J 2."
        findings.append(Finding(
            "LIB009", Severity.MEDIUM, "libraries", "Logging library installed on the cluster",
            detail,
            f"Remove it unless something needs it; otherwise match the version DBR {target.label} ships "
            "(see its release notes).",
            "medium", location=where, snippet=snippet,
        ))
    if artifact.startswith("spark-xml") and target.version >= (14, 3) and _runtime_changes(transition):
        findings.append(Finding(
            "LIB010", Severity.LOW, "libraries", "spark-xml is built into the runtime",
            f"{name}: Databricks Runtime 14.3 and later read and write XML natively, so this library "
            "duplicates built-in support.",
            "Use format(\"xml\") and remove the library.", "medium", location=where, snippet=snippet,
        ))
    elif artifact == "azure-data-lake-store-sdk" and _runtime_changes(transition):
        findings.append(Finding(
            "LIB010", Severity.LOW, "libraries", "ADLS Gen1 SDK",
            f"{name} is the SDK for Azure Data Lake Storage Gen1, which Microsoft retired on "
            "February 29, 2024.",
            "Remove it after checking nothing still imports it.", "medium", location=where, snippet=snippet,
        ))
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
                f"{requirement.text}: {fill_target(rule.detail, transition.target)}",
                f"Raise or remove the {requirement.name} pin, then test on DBR {transition.target.label}.",
                rule.confidence, rule.reference, location=where, snippet=requirement.text,
            )
    return None
