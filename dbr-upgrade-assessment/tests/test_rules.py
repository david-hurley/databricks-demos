import pytest
from fakes import magic, notebook

from dbr_assess.assess import pin_findings
from dbr_assess.inventory import Compute, Task, TaskSource
from dbr_assess.requirements import parse_requirement
from dbr_assess.rules import (
    Location,
    Severity,
    check_compute,
    check_libraries,
    check_requirement,
    check_source,
    check_task,
)
from dbr_assess.rules.code_rules import MAX_HITS_PER_RULE
from dbr_assess.runtimes import Transition, facts_for
from dbr_assess.sources import SourceFile

TARGET = facts_for((17, 3))
FROM_13 = Transition(facts_for((13, 3)), TARGET)
FROM_16 = Transition(facts_for((16, 4)), TARGET)
ALREADY_THERE = Transition(TARGET, TARGET)


def python_file(code: str) -> SourceFile:
    return SourceFile("/Users/someone@example.com/job.py", "python", "file", code)


def rule_ids(source: SourceFile, transition=FROM_13, **kwargs) -> list[str]:
    return [finding.rule_id for finding in check_source(source, transition, **kwargs)]


def test_findings_point_at_the_notebook_cell_and_line():
    source = SourceFile("/Users/someone@example.com/nb", "python", "notebook", notebook(
        "import pandas as pd",
        "for key, value in pd.Series([1]).iteritems():\n    print(key)",
    ))
    [finding] = check_source(source, FROM_13)
    assert finding.rule_id == "PD001" and finding.severity == Severity.HIGH
    assert (finding.location.cell, finding.location.line) == (2, 1)
    assert finding.snippet.startswith("for key, value")


def test_rules_only_apply_when_the_runtime_crosses_the_change():
    code = "import pandas as pd\nfrom distutils.version import LooseVersion\nx = pd.Series().iteritems()\n"
    assert set(rule_ids(python_file(code), FROM_13)) == {"PY001", "PD001"}
    # 16.4 already runs Python 3.12, but still has pandas 1.5.3.
    assert rule_ids(python_file(code), FROM_16) == ["PD001"]
    assert rule_ids(python_file(code), ALREADY_THERE) == []


def test_comments_are_ignored():
    assert rule_ids(python_file("import pandas as pd\n# df.iteritems() used to work\n")) == []


def test_rule_text_names_the_selected_target():
    import re

    from dbr_assess.rules import CODE_RULES, PIN_RULES
    from dbr_assess.rules.code_rules import fill_target

    placeholder = re.compile(r"\{(?:target|python|numpy|pandas|scala|spark|java)\}")
    for facts in (facts_for((16, 4)), TARGET, facts_for((18, 0))):
        for text in [*(r.detail for r in CODE_RULES), *(r.fix for r in CODE_RULES), *(r.detail for r in PIN_RULES)]:
            assert not placeholder.search(fill_target(text, facts))
    to_16 = Transition(facts_for((13, 3)), facts_for((16, 4)))
    [finding] = check_source(python_file("import distutils\n"), to_16)
    assert "DBR 16.4 LTS runs Python 3.12.3" in finding.detail and "17.3" not in finding.detail
    to_18 = Transition(facts_for((13, 3)), facts_for((18, 0)))
    findings, _ = check_task(Task("t", "jar", Compute("c", "job_cluster"), detail="Main"), to_18)
    assert findings[0].title == "JAR task's build is unverified for DBR 18.0"


def test_numpy_removals_suggest_replacements():
    code = "import numpy as np\na = np.float_(1)\nb = np.float64(1)\nc = np.NaN\nd = np.float(2)\n"
    findings = check_source(python_file(code), FROM_13)
    assert [(f.rule_id, f.location.line) for f in findings] == [("NP001", 2), ("NP001", 4), ("NP002", 5)]
    assert "`np.float64`" in findings[0].detail and "`np.nan`" in findings[1].detail


def test_numpy_bool_is_only_flagged_where_numpy_2_has_not_restored_it():
    code = "import numpy as np\nmask = np.bool(1)\n"
    assert rule_ids(python_file(code), FROM_13) == []
    to_16 = Transition(facts_for((13, 3)), facts_for((16, 4)))
    assert rule_ids(python_file(code), to_16) == ["NP003"]


def test_ansi_rules_in_sql_cells_become_informational_when_ansi_is_off():
    source = SourceFile("/Users/someone@example.com/nb", "python", "notebook", notebook(
        magic("%sql\nSELECT CAST(amount AS INT), TRY_CAST(code AS INT) FROM sales"),
    ))
    [finding] = check_source(source, FROM_13)
    assert finding.rule_id == "ANSI001" and finding.severity == Severity.MEDIUM
    [quiet] = check_source(source, FROM_13, ansi_disabled=True)
    assert quiet.severity == Severity.INFO and "ansi.enabled=false" in quiet.detail


def test_pyspark_cast_and_dbr_17_removals():
    code = (
        "from pyspark.sql import functions as F\n"
        "df = df.withColumn('n', F.col('n').cast('int'))\n"
        "df = df.withColumn('src', F.input_file_name())\n"
        "import pyspark.pandas as ps\n"
    )
    assert rule_ids(python_file(code)) == ["ANSI002", "SPK001", "PYS001"]


def test_scala_rules_apply_only_to_scala_cells():
    source = SourceFile("/Users/someone@example.com/nb", "python", "notebook", notebook(
        "values = items.to[List]",
        magic("%scala\nval names = rows.map(_.name).to[List]\nimport scala.collection.JavaConversions._"),
    ))
    findings = check_source(source, FROM_13)
    # .to[List] still compiles on Scala 2.13 through Factory, so only the JavaConversions import is flagged.
    assert [(f.rule_id, f.location.cell) for f in findings] == [("SC003", 2)]


def test_dataframe_append_uses_the_variable_name():
    code = "import pandas as pd\nsales_df = sales_df.append(more)\nresults.append(1)\n"
    assert rule_ids(python_file(code)) == ["PD002"]
    # Lists collected for pd.concat, the recommended replacement, are not DataFrames.
    lists = "import pandas as pd\ndfs.append(df)\nframes.append(df)\ndf_list.append(df)\nall_series.append(s)\n"
    assert [f.location.line for f in check_source(python_file(lists), FROM_13)] == [5]


def test_spark_weekofyear_function_is_not_the_removed_pandas_attribute():
    code = "import pandas as pd\ndf.withColumn('w', F.weekofyear('day'))\nweeks = pdf.index.weekofyear\n"
    assert [(f.rule_id, f.location.line) for f in check_source(python_file(code), FROM_13)] == [("PD008", 3)]


def test_pip_pins_are_found_in_notebooks_of_any_language():
    source = SourceFile("/Users/someone@example.com/report", "sql", "notebook", notebook(
        magic("%pip install pandas==1.5.3", "sql"), "SELECT 1",
        magic("%md\nPin it like this:\n%pip install numpy==1.0", "sql"), language="sql",
    ))
    assert [f.snippet for f in pin_findings(source, FROM_13)] == ["pandas==1.5.3"]


def test_auto_loader_rule_is_skipped_when_listing_mode_is_set():
    reader = "df = spark.readStream.format('cloudFiles').load(path)\n"
    assert "SPK002" in rule_ids(python_file(reader))
    configured = reader + "opts = {'cloudFiles.useIncrementalListing': 'auto'}\n"
    assert "SPK002" not in rule_ids(python_file(configured))


def test_occurrences_beyond_the_cap_are_summarized():
    code = "import pandas as pd\n" + "x.iteritems()\n" * (MAX_HITS_PER_RULE + 5)
    findings = check_source(python_file(code), FROM_13)
    assert len(findings) == MAX_HITS_PER_RULE + 1
    assert findings[-1].severity == Severity.INFO and findings[-1].title.startswith("5 more")


def test_shell_init_scripts_get_python_path_rule():
    script = SourceFile("dbfs:/init/setup.sh", "shell", "init_script",
                        "#!/bin/bash\n/databricks/python3/bin/python3.10 -m pip install x\n")
    assert rule_ids(script) == ["PY009"]


def _task(kind: str, **fields) -> Task:
    return Task(key="t1", type=kind, compute=Compute("job cluster 'main'", "job_cluster", "13.3.x-scala2.12"), **fields)


def test_task_types_that_cannot_be_read_are_findings_and_gaps():
    findings, gaps = check_task(_task("jar", detail="com.example.Main"), FROM_13)
    # The JAR's code isn't read, so an unverified build is a high-severity review item, not a blocker.
    assert findings[0].rule_id == "TSK001" and findings[0].severity == Severity.HIGH and "JAR" in gaps[0]
    findings, gaps = check_task(_task("wheel", detail="etl:main"), FROM_13)
    assert findings[0].rule_id == "TSK003" and "wheel etl:main" in gaps[0]
    _, gaps = check_task(_task("notebook", source=TaskSource("etl/main", "git", "notebook")), FROM_13)
    assert "Git repository" in gaps[0]
    _, gaps = check_task(Task("q", "sql_query", Compute("SQL warehouse w", "sql_warehouse")), FROM_13)
    assert "SQL warehouse" in gaps[0]


def test_compute_rules():
    compute = Compute(
        "job cluster 'main'", "job_cluster", "13.3.x-cpu-ml-scala2.12",
        spark_conf={
            "spark.sql.legacy.parquet.datetimeRebaseModeInWrite": "CORRECTED",
            "spark.sql.legacy.timeParserPolicy": "LEGACY",
            "spark.sql.ansi.enabled": "false",
        },
        spark_env_vars={"PYSPARK_PYTHON": "/databricks/python3/bin/python3.10"},
        init_scripts=[{"dbfs": {"destination": "dbfs:/init/setup.sh"}},
                      {"s3": {"destination": "s3://bucket/init.sh"}}],
        docker_image="registry.example.com/etl:1",
    )
    by_rule = {f.rule_id: f for f in check_compute(compute, FROM_13)}
    assert set(by_rule) == {"CMP003", "CMP004", "CMP006", "CMP007", "CMP008", "CMP009", "CMP010", "CMP011"}
    assert "spark.sql.parquet.datetimeRebaseModeInWrite" in by_rule["CMP006"].fix
    assert by_rule["CMP010"].location.resource == "job cluster 'main'"


def test_compute_without_a_runtime_is_flagged_as_unknown():
    [finding] = check_compute(Compute("task cluster", "new_cluster"), Transition(None, TARGET))
    assert finding.rule_id == "CMP001"


def test_library_rules():
    libraries = [
        {"maven": {"coordinates": "com.example:connector_2.12:1.0.0"}},
        {"jar": "dbfs:/jars/udfs_2.12-1.0.jar"},
        {"jar": "dbfs:/jars/plain.jar"},
        {"egg": "dbfs:/eggs/old.egg"},
        {"pypi": {"package": "pandas==1.5.3"}},
        {"pypi": {"package": "pyspark==3.4.1"}},
        {"pypi": {"package": "requests"}},
    ]
    findings = check_libraries(libraries, FROM_13, "task t1 libraries")
    assert [(f.rule_id, f.severity.label) for f in findings] == [
        ("LIB001", "blocker"), ("LIB002", "blocker"), ("LIB003", "high"),
        ("LIB004", "high"), ("PIN002", "high"), ("PIN001", "high"),
    ]
    assert findings[4].title == "pandas pinned below 2.0"


@pytest.mark.parametrize(
    "pin, transition, title",
    [
        ("numpy==1.24.4", FROM_13, "numpy pin predates Python 3.12 support"),
        ("numpy==1.26.4", FROM_13, "numpy pinned below 2.0"),
        ("numpy==1.26.4", FROM_16, "numpy pinned below 2.0"),
        ("pyarrow==8.0.0", FROM_13, "pyarrow pinned below 11.0"),
        ("scipy==1.9.1", FROM_13, "scipy pin predates Python 3.12 support"),
        ("scipy==1.9.1", FROM_16, None),
        ("pandas>=2.0", FROM_13, None),
    ],
)
def test_pin_rules(pin, transition, title):
    finding = check_requirement(parse_requirement(pin), transition, Location(resource="x"))
    assert (finding.title if finding else None) == title


def test_pins_for_python_versions_the_target_does_not_run_are_skipped():
    old_python_only = parse_requirement('pandas==1.5.3; python_version < "3.12"')
    newer_python_only = parse_requirement('pandas==1.5.3; python_version >= "3.12"')
    # 17.3 LTS runs Python 3.12, so the first pin is never installed there.
    assert check_requirement(old_python_only, FROM_13, Location(resource="x")) is None
    finding = check_requirement(newer_python_only, FROM_13, Location(resource="x"))
    assert finding.title == "pandas pinned below 2.0"


# --- Java 17, library builds and cluster settings (14.3 -> 16.4) ---------------

TO_164 = Transition(facts_for((14, 3)), facts_for((16, 4)))
STAY_164 = Transition(facts_for((16, 4)), facts_for((16, 4)))


def jar(name: str) -> dict:
    return {"jar": f"dbfs:/FileStore/libraries/{name}"}


def library_rules(libraries, transition=TO_164) -> list[str]:
    return [finding.rule_id for finding in check_libraries(libraries, transition, "cluster libraries")]


@pytest.mark.parametrize(
    "library, expected",
    [
        (jar("monitoring_1.0.0.dbr-14.3-lts.jar"), ["LIB006"]),
        (jar("monitoring_1.0.0.dbr-16.4-lts.jar"), ["LIB003"]),  # built for the target: only the Java note
        (jar("mssql-jdbc-11.2.2.jre8.jar"), ["LIB007"]),
        (jar("mssql-jdbc-12.8.1.jre11.jar"), ["LIB003"]),
        ({"maven": {"coordinates": "com.microsoft.sqlserver:mssql-jdbc:11.2.2.jre8"}}, ["LIB007"]),
        (jar("spark-excel_2.12-3.4.1_0.20.3.jar"), ["LIB008"]),
        (jar("spark-excel_2.12-3.5.1_0.20.4.jar"), ["LIB003"]),
        ({"maven": {"coordinates": "com.crealytics:spark-excel_2.12:3.4.1_0.20.3"}}, ["LIB008"]),
        (jar("log4j-core-2.17.2.jar"), ["LIB009"]),
        ({"maven": {"coordinates": "org.apache.logging.log4j:log4j-slf4j-impl:2.17.2"}}, ["LIB009"]),
        (jar("spark-xml_2.12-0.17.0.jar"), ["LIB010"]),
        (jar("azure-data-lake-store-sdk-2.3.9.jar"), ["LIB010"]),
        (jar("httpclient-4.5.14.jar"), ["LIB003"]),
        ({"maven": {"coordinates": "org.apache.httpcomponents:httpclient:4.5.14"}}, []),
    ],
)
def test_jvm_library_rules_for_14_3_to_16_4(library, expected):
    assert library_rules([library]) == expected


def test_jvm_library_rules_need_the_change_they_describe():
    # Already on 16.4: Java and logging don't change, but a 14.3 build or a Spark 3.4 build is still wrong.
    libraries = [jar("mssql-jdbc-11.2.2.jre8.jar"), jar("log4j-core-2.17.2.jar"), jar("spark-xml_2.12-0.17.0.jar"),
                 jar("monitoring_1.0.0.dbr-14.3-lts.jar"), jar("spark-excel_2.12-3.4.1_0.20.3.jar")]
    assert library_rules(libraries, STAY_164) == ["LIB006", "LIB008"]
    # 13.3 -> 14.3 stays on Java 8.
    to_143 = Transition(facts_for((13, 3)), facts_for((14, 3)))
    assert "LIB007" not in library_rules([jar("mssql-jdbc-11.2.2.jre8.jar")], to_143)


def test_slf4j_1_binding_is_called_out():
    [finding] = check_libraries([jar("log4j-slf4j-impl-2.17.2.jar")], TO_164, "x")
    assert "SLF4J 1.x" in finding.detail and "DBR 16.4 LTS" in finding.detail


def legacy_cluster(**overrides) -> Compute:
    settings = dict(
        spark_version="14.3.x-scala2.12",
        spark_conf={
            "spark.databricks.cluster.profile": "serverless",
            "spark.databricks.python.defaultPythonRepl": "pythonshell",
            "spark.driver.extraClassPath": "/dbfs/FileStore/logging-configs/",
            "spark.executor.extraJavaOptions": "-XX:+UseConcMarkSweepGC -XX:+PrintGCDateStamps -Xmx4g",
        },
        spark_env_vars={"PIP_FIND_LINKS": "file:///dbfs/FileStore/libraries", "PIP_NO_INDEX": "1"},
    )
    settings.update(overrides)
    return Compute("all-purpose cluster 'etl'", "existing_cluster", **settings)


def test_cluster_settings_for_14_3_to_16_4():
    by_rule = {finding.rule_id: finding for finding in check_compute(legacy_cluster(), TO_164)}
    assert set(by_rule) == {"CMP012", "CMP013", "CMP014", "CMP015"}
    assert by_rule["CMP012"].severity == Severity.HIGH and "cp312" in by_rule["CMP012"].detail
    assert "--python-version 3.12" in by_rule["CMP012"].fix
    assert "PrintGCDateStamps, UseConcMarkSweepGC" in by_rule["CMP014"].detail
    assert "pythonshell" in by_rule["CMP013"].snippet


def test_cluster_settings_negative_controls():
    # find-links without no-index falls back to PyPI: still reported, but medium.
    links_only = legacy_cluster(spark_env_vars={"PIP_FIND_LINKS": "file:///dbfs/libs"})
    [pip] = [f for f in check_compute(links_only, TO_164) if f.rule_id == "CMP012"]
    assert pip.severity == Severity.MEDIUM
    # Same Python, same Java and same runtime: none of these apply.
    assert [f.rule_id for f in check_compute(legacy_cluster(spark_version="16.4.x-scala2.12"), STAY_164)] == []
    modern = legacy_cluster(spark_conf={"spark.executor.extraJavaOptions": "-XX:+UseG1GC"}, spark_env_vars={})
    assert [f.rule_id for f in check_compute(modern, TO_164)] == []


def test_removed_java_ee_imports_in_scala():
    source = SourceFile("/Users/someone@example.com/u.scala", "scala", "file",
                        "import javax.xml.bind.DatatypeConverter\nimport java.util.Base64\n")
    assert rule_ids(source, TO_164) == ["SPK008"]
    assert rule_ids(source, STAY_164) == []
