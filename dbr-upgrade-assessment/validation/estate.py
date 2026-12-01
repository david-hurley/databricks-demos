"""Job definitions shaped like a legacy Hive metastore workspace, with expected results.

The jobs are only created, never run: the assessment reads their settings and
code, so defining them is enough and starts no compute. Code-level expectations
live next to the code as ``expect:`` comments in validation/fixtures; the specs
here hold the job-level ones (readiness, configuration findings, coverage gaps).

Optional jobs use shapes a modern workspace may refuse to store (DBFS init
scripts, egg libraries, custom containers, legacy access modes). If the
workspace rejects one, the harness reports it as skipped rather than failed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

PREFIX = "dbr-assess-validation: "
TAG = "dbr_assess_validation"


@dataclass
class JobSpec:
    key: str
    description: str
    settings: dict
    sources: list[str] = field(default_factory=list)  # fixture paths whose expect: markers apply
    readiness: str = "needs changes"
    config: list[str] = field(default_factory=list)  # rule IDs of findings without a file
    gaps: list[str] = field(default_factory=list)  # substrings expected in "not analyzed"
    optional: bool = False

    @property
    def name(self) -> str:
        return PREFIX + self.key


def _cluster(spark_version: str, node_type: str, **extra) -> dict:
    return {"spark_version": spark_version, "node_type_id": node_type, "num_workers": 1, **extra}


def _notebook(task_key: str, path: str, **compute) -> dict:
    return {"task_key": task_key, "notebook_task": {"notebook_path": path, "source": "WORKSPACE"}, **compute}


def _settings(key: str, tasks: list[dict], **extra) -> dict:
    return {
        "name": PREFIX + key,
        "tags": {TAG: "true"},
        "max_concurrent_runs": 1,
        "tasks": tasks,
        **extra,
    }


def estate(root: str, node_type: str) -> list[JobSpec]:
    """The job estate under workspace folder ``root`` (no /Workspace prefix)."""
    fixtures = f"{root}/fixtures"
    clean = f"{fixtures}/etl/clean"
    specs = [
        JobSpec(
            "ingest_sales", "DBR 12.2 job cluster, no isolation, %run chain, %pip pins, SQL cell",
            _settings("ingest_sales", [_notebook("ingest", f"{fixtures}/etl/ingest_sales", job_cluster_key="etl")],
                      job_clusters=[{"job_cluster_key": "etl", "new_cluster": _cluster(
                          "12.2.x-scala2.12", node_type, data_security_mode="NONE",
                          spark_conf={"spark.sql.legacy.parquet.datetimeRebaseModeInWrite": "CORRECTED"},
                      )}]),
            sources=["etl/ingest_sales.py", "etl/common/config.py"],
            config=["CMP006"],
        ),
        JobSpec(
            "score_customers", "DBR 13.3 ML task cluster, Python file, requirements file, koalas",
            _settings("score_customers", [{
                "task_key": "score",
                "new_cluster": _cluster("13.3.x-cpu-ml-scala2.12", node_type, data_security_mode="NONE"),
                "spark_python_task": {"python_file": f"/Workspace{fixtures}/etl/score_customers.py"},
                "libraries": [
                    {"requirements": f"/Workspace{fixtures}/etl/requirements.txt"},
                    {"pypi": {"package": "koalas==1.8.2"}},
                ],
            }]),
            sources=["etl/score_customers.py", "etl/requirements.txt"],
            config=["CMP003", "PIN001"],
        ),
        JobSpec(
            "aggregate_sql", "DBR 13.3, SQL notebook with a Python cell, workspace init script",
            _settings("aggregate_sql", [_notebook("aggregate", f"{fixtures}/etl/aggregate_sql", job_cluster_key="sql")],
                      job_clusters=[{"job_cluster_key": "sql", "new_cluster": _cluster(
                          "13.3.x-scala2.12", node_type, data_security_mode="NONE",
                          init_scripts=[{"workspace": {"destination": f"{fixtures}/init/install_deps.sh"}}],
                      )}]),
            sources=["etl/aggregate_sql.sql", "init/install_deps.sh"],
        ),
        JobSpec(
            "legacy_udfs", "DBR 13.3, Scala notebook, Scala 2.12 Maven library",
            _settings("legacy_udfs", [_notebook(
                "udfs", f"{fixtures}/etl/legacy_udfs", job_cluster_key="scala",
                libraries=[{"maven": {"coordinates": "com.example:legacy-udfs_2.12:1.0.0"}}],
            )], job_clusters=[{"job_cluster_key": "scala", "new_cluster": _cluster("13.3.x-scala2.12", node_type)}]),
            sources=["etl/legacy_udfs.scala"],
            readiness="blocked",
            config=["LIB001"],
        ),
        JobSpec(
            "clean", "DBR 16.4 with code that is fine on 17.3 (negative control)",
            _settings("clean", [_notebook("clean", clean, new_cluster=_cluster("16.4.x-scala2.12", node_type))]),
            readiness="no issues found",
        ),
        JobSpec(
            "missing_notebook", "Task pointing at a notebook that doesn't exist",
            _settings("missing_notebook", [_notebook(
                "gone", f"{fixtures}/etl/does_not_exist", new_cluster=_cluster("13.3.x-scala2.12", node_type)
            )]),
            readiness="not assessed",
            gaps=["not found"],
        ),
        JobSpec(
            "git_sourced", "Task code in a Git repository",
            _settings("git_sourced", [{
                "task_key": "main",
                "new_cluster": _cluster("13.3.x-scala2.12", node_type),
                "notebook_task": {"notebook_path": "etl/main"},
            }], git_source={"git_url": "https://github.com/example/legacy-etl", "git_provider": "gitHub",
                            "git_branch": "main"}),
            readiness="not assessed",
            gaps=["Git repository"],
            optional=True,
        ),
        JobSpec(
            "legacy_jar_task", "DBR 10.4 JAR task with a DBFS JAR library",
            _settings("legacy_jar_task", [{
                "task_key": "jar",
                "new_cluster": _cluster("10.4.x-scala2.12", node_type),
                "spark_jar_task": {"main_class_name": "com.example.etl.Main"},
                "libraries": [{"jar": "dbfs:/FileStore/jars/etl-assembly-1.0.jar"}],
            }]),
            readiness="needs changes",
            config=["TSK001", "LIB003"],
            gaps=["JAR code is not analyzed"],
            optional=True,
        ),
        JobSpec(
            "legacy_init_scripts", "DBFS and S3 init scripts",
            _settings("legacy_init_scripts", [_notebook("clean", clean, new_cluster=_cluster(
                "13.3.x-scala2.12", node_type,
                init_scripts=[{"dbfs": {"destination": "dbfs:/databricks/init/legacy.sh"}},
                              {"s3": {"destination": "s3://example-bucket/init/setup.sh", "region": "us-west-2"}}],
            ))]),
            readiness="review",
            config=["CMP010", "CMP011"],
            gaps=["dbfs:/databricks/init/legacy.sh"],
            optional=True,
        ),
        JobSpec(
            "legacy_container", "Custom container image",
            _settings("legacy_container", [_notebook("clean", clean, new_cluster=_cluster(
                "13.3.x-scala2.12", node_type, docker_image={"url": "registry.example.com/etl/runtime:13.3"},
            ))]),
            config=["CMP004"],
            optional=True,
        ),
        JobSpec(
            "legacy_access_mode", "Table-ACL access mode and a pinned Python 3.10 interpreter",
            _settings("legacy_access_mode", [_notebook("clean", clean, new_cluster=_cluster(
                "13.3.x-scala2.12", node_type, data_security_mode="LEGACY_TABLE_ACL",
                spark_env_vars={"PYSPARK_PYTHON": "/databricks/python3/bin/python3.10"},
            ))]),
            readiness="review",
            config=["CMP005", "CMP009"],
            optional=True,
        ),
        JobSpec(
            "legacy_egg", "Python egg library",
            _settings("legacy_egg", [_notebook(
                "clean", clean, new_cluster=_cluster("13.3.x-scala2.12", node_type),
                libraries=[{"egg": "dbfs:/FileStore/eggs/legacy_utils-0.1-py3.9.egg"}],
            )]),
            config=["LIB004"],
            optional=True,
        ),
        JobSpec(
            "legacy_jvm_cluster",
            "DBR 14.3: offline pip folder, High Concurrency settings, Java 8 JVM options and JARs",
            _settings("legacy_jvm_cluster", [_notebook(
                "clean", clean, job_cluster_key="jvm",
                libraries=[
                    {"jar": "dbfs:/FileStore/libraries/monitoring_1.0.0.dbr-14.3-lts.jar"},
                    {"jar": "dbfs:/FileStore/libraries/mssql-jdbc-11.2.2.jre8.jar"},
                    {"jar": "dbfs:/FileStore/libraries/log4j-core-2.17.2.jar"},
                    {"maven": {"coordinates": "com.crealytics:spark-excel_2.12:3.4.1_0.20.3"}},
                    {"maven": {"coordinates": "com.databricks:spark-xml_2.12:0.17.0"}},
                ],
            )], job_clusters=[{"job_cluster_key": "jvm", "new_cluster": _cluster(
                "14.3.x-scala2.12", node_type, data_security_mode="NONE",
                spark_conf={
                    "spark.databricks.cluster.profile": "serverless",
                    "spark.databricks.python.defaultPythonRepl": "pythonshell",
                    "spark.driver.extraClassPath": "/dbfs/FileStore/logging-configs/",
                    "spark.executor.extraJavaOptions": "-XX:+UseConcMarkSweepGC",
                },
                spark_env_vars={"PIP_FIND_LINKS": "file:///dbfs/FileStore/libraries", "PIP_NO_INDEX": "1"},
            )}]),
            readiness="blocked",
            config=["CMP012", "CMP013", "CMP014", "CMP015", "LIB006", "LIB007", "LIB009",
                    "LIB001", "LIB008", "LIB001", "LIB010"],
            optional=True,
        ),
    ]
    return specs
