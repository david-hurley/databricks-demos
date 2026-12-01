"""Source-code rules: patterns that break, or change results, across a runtime upgrade.

Each rule applies only when the job's runtime actually crosses the version
where the behavior changed (for example pandas 1.x to 2.x), so a job already
past that point isn't flagged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Mapping

from ..runtimes import RuntimeFacts, Transition, compare_versions, version_tuple
from ..sources import ANALYZED_LANGUAGES, COMMENT_PREFIXES, Cell, SourceFile, SourceLine
from .model import Finding, Location, Severity

MAX_HITS_PER_RULE = 25


def fill_target(text: str, target: RuntimeFacts) -> str:
    """Replace target placeholders in rule text with the selected runtime's facts."""
    for key, value in (
        ("{target}", f"DBR {target.label}"), ("{python}", target.python),
        ("{numpy}", target.numpy), ("{pandas}", target.pandas), ("{scala}", target.scala),
        ("{spark}", target.spark), ("{java}", target.java),
    ):
        text = text.replace(key, value)
    return text


PYSPARK_GUIDE = "https://spark.apache.org/docs/4.0.0/api/python/migration_guide/pyspark_upgrade.html"
SQL_GUIDE = "https://spark.apache.org/docs/4.0.0/sql-migration-guide.html"
ANSI_DOC = "https://spark.apache.org/docs/4.0.0/sql-ref-ansi-compliance.html"
DBR_173_NOTES = "https://docs.databricks.com/aws/en/release-notes/runtime/17.3lts"
PANDAS_2 = "https://pandas.pydata.org/docs/whatsnew/v2.0.0.html"
NUMPY_2 = "https://numpy.org/doc/stable/numpy_2_0_migration_guide.html"
NUMPY_124 = "https://numpy.org/doc/stable/release/1.24.0-notes.html"
PYTHON_312 = "https://docs.python.org/3/whatsnew/3.12.html"
PYTHON_311 = "https://docs.python.org/3/whatsnew/3.11.html"
PYTHON_310 = "https://docs.python.org/3/whatsnew/3.10.html"
SCALA_213 = "https://docs.scala-lang.org/overviews/core/collections-migration-213.html"
JAVA_17 = "https://docs.oracle.com/en/java/javase/17/migrate/index.html"

PY = frozenset({"python"})
SQL_LIKE = frozenset({"python", "sql", "scala", "r"})  # SQL text also appears in spark.sql("...")
SCALA = frozenset({"scala"})
SCRIPTS = frozenset({"python", "shell", "scala", "r", "sql"})


@dataclass(frozen=True)
class CodeRule:
    rule_id: str
    category: str
    title: str
    severity: Severity
    languages: frozenset[str]
    pattern: re.Pattern
    applies: Callable[[Transition], bool]
    detail: str
    fix: str
    reference: str = ""
    confidence: str = "medium"
    file_requires: re.Pattern | None = None  # check only files whose text matches
    file_excludes: re.Pattern | None = None  # skip files whose text matches
    ansi_sensitive: bool = False  # informational when the job turns ANSI mode off
    suggest: Mapping[str, str] | None = None  # replacement for the matched "name" group

    def finding(
        self, match: re.Match, source: SourceFile, cell: Cell, line: SourceLine, ansi_disabled: bool,
        target: RuntimeFacts,
    ) -> Finding:
        severity, detail = self.severity, fill_target(self.detail, target)
        if self.suggest:
            name = match.groupdict().get("name") or match.group(0)
            if name in self.suggest:
                detail = f"{detail} Replace `{name}` with {self.suggest[name]}."
        if self.ansi_sensitive and ansi_disabled:
            severity = Severity.INFO
            detail += (
                " The job's cluster sets spark.sql.ansi.enabled=false, so this only matters "
                "if ANSI mode is turned on."
            )
        return Finding(
            rule_id=self.rule_id,
            severity=severity,
            category=self.category,
            title=self.title,
            detail=detail,
            fix=fill_target(self.fix, target),
            confidence=self.confidence,
            reference=self.reference,
            location=Location(
                path=source.path,
                cell=cell.index if source.is_notebook else None,
                line=line.cell_line if source.is_notebook else line.number,
                file_line=line.number,
            ),
            snippet=line.text.strip()[:240],
        )


def _rx(pattern: str, flags: int = 0) -> re.Pattern:
    return re.compile(pattern, flags)


def _spark4(t: Transition) -> bool:
    return t.crosses("spark", "4.0")


def _spark35(t: Transition) -> bool:
    return t.crosses("spark", "3.5")


def _pandas2(t: Transition) -> bool:
    return t.crosses("pandas", "2.0")


def _numpy2(t: Transition) -> bool:
    return t.crosses("numpy", "2.0")


def _numpy124(t: Transition) -> bool:
    return t.crosses("numpy", "1.24")


def _numpy124_not_2(t: Transition) -> bool:
    # np.bool and np.long were removed in 1.24 and added back in 2.0.
    return t.crosses("numpy", "1.24") and compare_versions(version_tuple(t.target.numpy), (2,)) < 0


def _python312(t: Transition) -> bool:
    return t.crosses("python", "3.12")


def _python311(t: Transition) -> bool:
    return t.crosses("python", "3.11")


def _python310(t: Transition) -> bool:
    return t.crosses("python", "3.10")


def _scala213(t: Transition) -> bool:
    return t.crosses("scala", "2.13")


def _java11(t: Transition) -> bool:
    return t.crosses("java", "11")


def _java17(t: Transition) -> bool:
    return t.crosses("java", "17")


def _dbr173(t: Transition) -> bool:
    return t.crosses_runtime((17, 3))


_USES_PANDAS = _rx(r"\bpandas\b|\bpd\.|\bps\.|pandas_api\(")
_USES_NUMPY = _rx(r"\bnumpy\b")

_NUMPY_2_REMOVED = {
    "float_": "`np.float64`", "complex_": "`np.complex128`", "string_": "`np.bytes_`",
    "unicode_": "`np.str_`", "NaN": "`np.nan`", "Inf": "`np.inf`", "Infinity": "`np.inf`",
    "infty": "`np.inf`", "NINF": "`-np.inf`", "PINF": "`np.inf`", "NZERO": "`-0.0`",
    "PZERO": "`0.0`", "cfloat": "`np.complex128`", "clongfloat": "`np.clongdouble`",
    "longcomplex": "`np.clongdouble`", "longfloat": "`np.longdouble`",
    "singlecomplex": "`np.complex64`", "round_": "`np.round`", "product": "`np.prod`",
    "cumproduct": "`np.cumprod`", "alltrue": "`np.all`", "sometrue": "`np.any`",
    "asfarray": "`np.asarray` with a float dtype", "cast": "`np.asarray(arr, dtype=...)`",
    "find_common_type": "`np.result_type` or `np.promote_types`", "mat": "`np.asmatrix`",
    "issubclass_": "the built-in `issubclass`", "issctype": "`issubclass(rep, np.generic)`",
    "issubsctype": "`np.issubdtype`", "obj2sctype": "`np.dtype(obj).type`",
    "sctype2char": "`np.dtype(obj).char`", "sctypes": "explicit dtypes",
    "maximum_sctype": "an explicit dtype", "safe_eval": "`ast.literal_eval`",
    "recfromcsv": "`np.genfromtxt` with a comma delimiter", "recfromtxt": "`np.genfromtxt`",
    "set_string_function": "`np.set_printoptions` with a formatter", "disp": "`print`",
    "who": "`locals()`", "lookfor": "the NumPy documentation", "deprecate": "`warnings.warn`",
    "deprecate_with_doc": "`warnings.warn`", "byte_bounds": "`np.lib.array_utils.byte_bounds`",
    "fastCopyAndTranspose": "`arr.T.copy()`", "geterrobj": "the `np.errstate` context manager",
    "seterrobj": "the `np.errstate` context manager", "nbytes": "`np.dtype(...).itemsize`",
    "source": "`inspect.getsource`", "compat": "nothing (Python 2 support is gone)",
    "DataSource": "`np.lib.npyio.DataSource`", "format_parser": "`np.rec.format_parser`",
    "compare_chararrays": "`np.char.compare_chararrays`",
}
_NUMPY_ALIASES = {
    "int": "`int` or `np.int64`", "float": "`float` or `np.float64`",
    "complex": "`complex` or `np.complex128`", "object": "`object` or `np.object_`",
    "str": "`str` or `np.str_`", "unicode": "`str` or `np.str_`",
}
_RENAMED_KEYWORDS = {
    "line_terminator": "`lineterminator`", "null_counts": "`show_counts`",
    "na_sentinel": "`use_na_sentinel`", "include_start": "`inclusive`",
    "include_end": "`inclusive`", "use_inf_as_null": "`use_inf_as_na`",
    "datetime_is_numeric": "nothing (datetimes are always summarized as numeric)",
    "check_less_precise": "`rtol` / `atol`",
}

CODE_RULES: tuple[CodeRule, ...] = (
    # --- ANSI SQL mode is on by default from Spark 4.0 ----------------------
    CodeRule(
        "ANSI001", "ansi-mode", "SQL CAST fails on values it can't convert", Severity.MEDIUM,
        SQL_LIKE, _rx(r"(?i)(?<![\w.])CAST\s*\("), _spark4,
        "With ANSI mode on (the default from Spark 4.0), CAST raises CAST_INVALID_INPUT for a "
        "value it can't convert, where it used to return NULL.",
        "Use TRY_CAST where the input can hold malformed values, or keep CAST where bad data "
        "should fail the job.",
        ANSI_DOC, "medium", ansi_sensitive=True,
    ),
    CodeRule(
        "ANSI002", "ansi-mode", "Column.cast fails on values it can't convert", Severity.MEDIUM,
        frozenset({"python", "scala"}),
        _rx(
            r"""\.cast\(\s*(?:["'](?:int|integer|bigint|long|short|smallint|tinyint|byte|double|"""
            r"""float|decimal|date|timestamp|boolean)\b|(?:\w+\.)?(?:IntegerType|LongType|"""
            r"""ShortType|ByteType|DoubleType|FloatType|DecimalType|DateType|TimestampType|"""
            r"""BooleanType)\b)"""
        ),
        _spark4,
        "With ANSI mode on, casting a string that isn't a valid number, date or boolean raises "
        "an error instead of producing NULL.",
        "Use Column.try_cast (PySpark 4.0+) or F.expr('try_cast(...)') where input can be dirty.",
        ANSI_DOC, "medium", ansi_sensitive=True,
    ),
    CodeRule(
        "ANSI003", "ansi-mode", "Date/timestamp parsing fails on malformed strings", Severity.LOW,
        SQL_LIKE, _rx(r"(?i)(?<!\w)(?:to_date|to_timestamp|unix_timestamp|to_unix_timestamp)\s*\("),
        _spark4,
        "With ANSI mode on, parsing a string that doesn't match the format raises an error "
        "instead of returning NULL.",
        "Use try_to_timestamp, or validate the input first, where strings can be malformed.",
        ANSI_DOC, "low", ansi_sensitive=True,
    ),
    CodeRule(
        "ANSI004", "ansi-mode", "element_at fails on an out-of-range index", Severity.LOW,
        SQL_LIKE, _rx(r"(?i)(?<!\w)element_at\s*\("), _spark4,
        "With ANSI mode on, element_at with an index past the end of the array raises "
        "INVALID_ARRAY_INDEX_IN_ELEMENT_AT instead of returning NULL.",
        "Use try_element_at where the index can be out of range.",
        ANSI_DOC, "low", ansi_sensitive=True,
    ),
    CodeRule(
        "ANSI005", "ansi-mode", "Code sets spark.sql.ansi.enabled", Severity.INFO,
        SQL_LIKE, _rx(r"spark\.sql\.ansi\.enabled"), _spark4,
        "This code sets ANSI mode itself, which overrides the {target} default (on) for the session.",
        "Confirm the value is intentional; turning ANSI off hides errors but keeps old semantics.",
        ANSI_DOC, "high",
    ),
    # --- PySpark 4.0 ---------------------------------------------------------
    CodeRule(
        "PYS001", "pyspark", "pandas API on Spark raises an error with ANSI mode on", Severity.HIGH,
        PY, _rx(r"import\s+pyspark\.pandas|from\s+pyspark\s+import\s+pandas|from\s+pyspark\.pandas\s+import|\.pandas_api\s*\("),
        _spark4,
        "In Spark 4.0 the pandas API on Spark raises an exception when ANSI mode is on, which is "
        "the default on {target}.",
        "Set the pandas-on-Spark option compute.fail_on_ansi_mode to False (results can differ), "
        "or run this job with spark.sql.ansi.enabled=false.",
        PYSPARK_GUIDE, "high", ansi_sensitive=True,
    ),
    CodeRule(
        "PYS002", "pyspark", "Removed DataFrame conversion method", Severity.HIGH,
        PY, _rx(r"\.(?:to_koalas|to_pandas_on_spark)\s*\("), _spark4,
        "DataFrame.to_koalas and DataFrame.to_pandas_on_spark were removed in Spark 4.0.",
        "Use DataFrame.pandas_api().", PYSPARK_GUIDE, "high",
    ),
    CodeRule(
        "PYS003", "pyspark", "Removed testing helper", Severity.HIGH,
        PY, _rx(r"\bassertPandasOnSparkEqual\b"), _spark4,
        "pyspark.testing.assertPandasOnSparkEqual was removed in Spark 4.0.",
        "Use pyspark.pandas.testing.assert_frame_equal.", PYSPARK_GUIDE, "high",
    ),
    CodeRule(
        "PYS004", "pyspark", "Wildcard import from pyspark.sql.functions", Severity.MEDIUM,
        PY, _rx(r"from\s+pyspark\.sql\.functions\s+import\s+\*"), _spark4,
        "In Spark 4.0, `from pyspark.sql.functions import *` no longer exports non-function names "
        "such as DataFrame, Column and StructType, so code relying on them gets a NameError.",
        "Import those names from pyspark.sql and pyspark.sql.types explicitly.",
        PYSPARK_GUIDE, "medium",
        file_requires=_rx(r"\b(?:DataFrame|Column|Row|StructType|StructField|[A-Z]\w*Type)\b"),
    ),
    # --- pandas 2.0 (and the pandas API on Spark, which follows it) ---------
    CodeRule(
        "PD001", "pandas-2", "iteritems() was removed", Severity.HIGH,
        PY, _rx(r"\.iteritems\s*\("), _pandas2,
        "DataFrame.iteritems and Series.iteritems were removed in pandas 2.0 and in the pandas "
        "API on Spark 4.0.",
        "Use .items().", PANDAS_2, "high", file_requires=_USES_PANDAS,
    ),
    CodeRule(
        "PD002", "pandas-2", "DataFrame.append / Series.append were removed", Severity.HIGH,
        # Plural and *list names (dfs, frames, df_list) are lists collected for pd.concat.
        PY, _rx(r"(?i)\b(?!\w*(?:list|[^e]s|[^i]es)\.append)\w*(?:df|frame|series|pdf|_pd)\w*\.append\s*\("),
        _pandas2,
        "DataFrame.append and Series.append were removed in pandas 2.0 (and in the pandas API "
        "on Spark). This match is based on the variable name, so check it's a DataFrame.",
        "Use pd.concat([...]) (or ps.concat for pandas on Spark).", PANDAS_2, "low",
        file_requires=_USES_PANDAS,
    ),
    CodeRule(
        "PD003", "pandas-2", "Removed index class", Severity.HIGH,
        PY, _rx(r"\b(?:Int64Index|UInt64Index|Float64Index)\b"), _pandas2,
        "Int64Index, UInt64Index and Float64Index were removed in pandas 2.0.",
        "Use pd.Index with a dtype.", PANDAS_2, "high",
    ),
    CodeRule(
        "PD004", "pandas-2", "mad() was removed", Severity.HIGH,
        PY, _rx(r"\.mad\s*\("), _pandas2,
        "DataFrame.mad and Series.mad were removed in pandas 2.0.",
        "Compute it directly: (x - x.mean()).abs().mean().", PANDAS_2, "high",
        file_requires=_USES_PANDAS,
    ),
    CodeRule(
        "PD005", "pandas-2", "pandas.datetime / pandas.np were removed", Severity.HIGH,
        PY, _rx(r"\b(?:pd|pandas)\.(?:datetime(?!\w)|np\.)"), _pandas2,
        "The pandas.datetime and pandas.np submodules were removed in pandas 2.0.",
        "Import datetime and numpy directly.", PANDAS_2, "high",
    ),
    CodeRule(
        "PD006", "pandas-2", "Removed read_csv / read_excel argument", Severity.HIGH,
        PY,
        _rx(r"\bread_(?:csv|excel|table|fwf)\s*\(.*\b(?P<name>squeeze|prefix|error_bad_lines|warn_bad_lines|mangle_dupe_cols|convert_float)\s*="),
        _pandas2,
        "pandas 2.0 removed the squeeze, prefix, error_bad_lines, warn_bad_lines, "
        "mangle_dupe_cols and convert_float arguments.",
        "Use .squeeze('columns'), on_bad_lines=..., or rename columns after reading.",
        PANDAS_2, "high",
    ),
    CodeRule(
        "PD007", "pandas-2", "Removed or renamed keyword argument", Severity.HIGH,
        PY, _rx(r"\b(?P<name>" + "|".join(_RENAMED_KEYWORDS) + r")\s*="), _pandas2,
        "pandas 2.0 removed this keyword argument.",
        "Use the replacement named in the detail.", PANDAS_2, "high",
        file_requires=_USES_PANDAS, suggest=_RENAMED_KEYWORDS,
    ),
    CodeRule(
        "PD008", "pandas-2", "Removed pandas method or attribute", Severity.HIGH,
        PY,
        _rx(
            r"\.(?:get_dtype_counts|is_mixed|to_native_types|union_many|to_perioddelta)\s*\("
            r"|\.is_monotonic\b(?!_)|\.is_all_dates\b|\.asi8\b|\.dt\.(?:week|weekofyear)\b"
            r"|\.weekofyear\b(?!\s*\()|(?<!\.spark)\.to_spark_io\s*\("  # F.weekofyear() is fine
        ),
        _pandas2,
        "This method or attribute was removed in pandas 2.0 and the pandas API on Spark 4.0 "
        "(for example is_monotonic, weekofyear, get_dtype_counts, to_spark_io).",
        "is_monotonic -> is_monotonic_increasing; .dt.week -> .dt.isocalendar().week; "
        "get_dtype_counts() -> dtypes.value_counts(); to_spark_io -> .spark.to_spark_io.",
        PANDAS_2, "high", file_requires=_USES_PANDAS,
    ),
    CodeRule(
        "PD009", "pandas-2", "str.replace now treats the pattern literally by default", Severity.LOW,
        PY, _rx(r"\.str\.replace\((?![^)]*regex\s*=)"), _pandas2,
        "pandas 2.0 changed the default of Series.str.replace from regex=True to regex=False, so "
        "a regular-expression pattern now matches literally and silently replaces nothing.",
        "Pass regex=True if the pattern is a regular expression.", PANDAS_2, "medium",
        file_requires=_USES_PANDAS,
    ),
    # --- NumPy ---------------------------------------------------------------
    CodeRule(
        "NP001", "numpy-2", "Name removed from the NumPy 2.0 namespace", Severity.HIGH,
        PY, _rx(r"\b(?:np|numpy)\.(?P<name>" + "|".join(_NUMPY_2_REMOVED) + r")\b"), _numpy2,
        "This name was removed from the main numpy namespace in NumPy 2.0 ({target} ships "
        "NumPy {numpy}), so it raises AttributeError.",
        "Use the replacement named in the detail.", NUMPY_2, "high",
        file_requires=_USES_NUMPY, suggest=_NUMPY_2_REMOVED,
    ),
    CodeRule(
        "NP002", "numpy", "Builtin-type alias removed in NumPy 1.24", Severity.HIGH,
        PY, _rx(r"\b(?:np|numpy)\.(?P<name>int|float|complex|object|str|unicode)(?![\w])"),
        _numpy124,
        "np.int, np.float, np.complex, np.object and np.str were removed in NumPy 1.24 and "
        "raise AttributeError.",
        "Use the replacement named in the detail.", NUMPY_124, "high",
        file_requires=_USES_NUMPY, suggest=_NUMPY_ALIASES,
    ),
    CodeRule(
        "NP003", "numpy", "np.bool / np.long removed in NumPy 1.24", Severity.HIGH,
        PY, _rx(r"\b(?:np|numpy)\.(?P<name>bool|long)(?![\w])"), _numpy124_not_2,
        "np.bool and np.long were removed in NumPy 1.24 (and only added back in 2.0).",
        "Use bool / np.bool_ and int / np.int64.", NUMPY_124, "high", file_requires=_USES_NUMPY,
    ),
    # --- Python 3.12 / 3.11 / 3.10 ----------------------------------------
    CodeRule(
        "PY001", "python-3.12", "distutils was removed", Severity.HIGH,
        PY, _rx(r"^\s*(?:import|from)\s+distutils\b"), _python312,
        "The distutils module was removed in Python 3.12 ({target} runs Python {python}).",
        "Use setuptools, packaging.version or shutil instead.", PYTHON_312, "high",
    ),
    CodeRule(
        "PY002", "python-3.12", "imp was removed", Severity.HIGH,
        PY, _rx(r"^\s*(?:import|from)\s+imp\b(?!\w)"), _python312,
        "The imp module was removed in Python 3.12.", "Use importlib.", PYTHON_312, "high",
    ),
    CodeRule(
        "PY003", "python-3.12", "asynchat / asyncore / smtpd were removed", Severity.HIGH,
        PY, _rx(r"^\s*(?:import|from)\s+(?:asynchat|asyncore|smtpd)\b"), _python312,
        "These modules were removed in Python 3.12.", "Use asyncio.", PYTHON_312, "high",
    ),
    CodeRule(
        "PY004", "python-3.12", "configparser API removed", Severity.HIGH,
        PY, _rx(r"\bSafeConfigParser\b|\.readfp\s*\("), _python312,
        "configparser.SafeConfigParser and ConfigParser.readfp were removed in Python 3.12.",
        "Use ConfigParser and read_file().", PYTHON_312, "high",
    ),
    CodeRule(
        "PY005", "python-3.12", "Removed unittest alias", Severity.MEDIUM,
        PY,
        _rx(r"\.(?:assertEquals|assertNotEquals|assertAlmostEquals|assertNotAlmostEquals|assertRegexpMatches|assertNotRegexpMatches|assertRaisesRegexp|failUnless|failIf|failUnlessEqual|failIfEqual|assertDictContainsSubset)\s*\("),
        _python312,
        "These deprecated unittest aliases were removed in Python 3.12.",
        "Use assertEqual, assertNotEqual, assertRegex, assertRaisesRegex and so on.",
        PYTHON_312, "high",
    ),
    CodeRule(
        "PY006", "python-3.12", "ssl.wrap_socket was removed", Severity.MEDIUM,
        PY, _rx(r"\bssl\.wrap_socket\s*\("), _python312,
        "ssl.wrap_socket was removed in Python 3.12.", "Use ssl.SSLContext.wrap_socket.",
        PYTHON_312, "high",
    ),
    CodeRule(
        "PY007", "python-3.10", "Abstract base classes imported from collections", Severity.HIGH,
        PY,
        _rx(
            r"\bcollections\.(?:Mapping|MutableMapping|Sequence|MutableSequence|Set|MutableSet|"
            r"Iterable|Iterator|Callable|Hashable|Sized|Container|Generator|MappingView|KeysView|"
            r"ItemsView|ValuesView|Awaitable|Coroutine|AsyncIterable|AsyncIterator|ByteString)\b"
            r"|from\s+collections\s+import\s+[^#\n]*\b(?:Mapping|MutableMapping|Sequence|"
            r"MutableSequence|Iterable|Iterator|Callable|Hashable|Sized|Container|Generator)\b"
        ),
        _python310,
        "Python 3.10 removed the aliases of collections.abc classes from collections.",
        "Import them from collections.abc.", PYTHON_310, "high",
    ),
    CodeRule(
        "PY008", "python-3.11", "Removed asyncio/inspect API", Severity.HIGH,
        PY, _rx(r"\basyncio\.coroutine\b|\binspect\.getargspec\s*\("), _python311,
        "asyncio.coroutine and inspect.getargspec were removed in Python 3.11.",
        "Use async def and inspect.getfullargspec / inspect.signature.", PYTHON_311, "high",
    ),
    CodeRule(
        "PY009", "python-3.12", "Hard-coded Python version path", Severity.MEDIUM,
        SCRIPTS, _rx(r"\bpython3\.(?:[0-9]|1[01])(?![\d])"), _python312,
        "{target} runs Python {python}, so paths and commands naming an older python3.x won't exist.",
        "Use python3, /databricks/python3/bin/python or sys.executable.", PYTHON_312, "medium",
    ),
    # --- Spark 4.0 / Databricks Runtime 17.3 --------------------------------
    CodeRule(
        "SPK001", "dbr-17.3", "input_file_name() is no longer supported", Severity.HIGH,
        SQL_LIKE, _rx(r"(?i)(?<!\w)input_file_name\s*\("), _dbr173,
        "Databricks Runtime 17.3 no longer supports input_file_name() (deprecated since 13.3).",
        "Use the _metadata column: _metadata.file_path or _metadata.file_name.",
        DBR_173_NOTES, "high",
    ),
    CodeRule(
        "SPK002", "dbr-17.3", "Auto Loader incremental listing default changed", Severity.MEDIUM,
        SQL_LIKE, _rx(r"(?i)format\(\s*[\"']cloudFiles[\"']\s*\)|\bcloud_files\s*\("), _dbr173,
        "From DBR 17.3 the cloudFiles.useIncrementalListing default changed from auto to false, so "
        "Auto Loader does full directory listings, which can be slower and costlier.",
        "Set cloudFiles.useIncrementalListing to auto to keep the old behavior, or use file "
        "notification mode.",
        DBR_173_NOTES, "high", file_excludes=_rx(r"useIncrementalListing"),
    ),
    CodeRule(
        "SPK003", "spark-4", "Renamed datetime rebase configuration", Severity.HIGH,
        SQL_LIKE, _rx(r"spark\.sql\.legacy\.(?:parquet|avro)\.(?:int96|datetime)RebaseModeIn(?:Read|Write)"),
        _spark4,
        "The spark.sql.legacy.*RebaseModeIn* configurations were removed in Spark 4.0.",
        "Use the same name without '.legacy', e.g. spark.sql.parquet.datetimeRebaseModeInWrite.",
        SQL_GUIDE, "medium",
    ),
    CodeRule(
        "SPK004", "spark-4", "Legacy Spark configuration set in code", Severity.INFO,
        SQL_LIKE, _rx(r"spark\.sql\.legacy\.(?!(?:parquet|avro)\.(?:int96|datetime)RebaseMode)[\w.]+"),
        _spark4,
        "Legacy flags exist to keep old behavior; some change meaning or are removed in Spark 4.0.",
        "Check the flag against the Spark 4.0 SQL migration guide.", SQL_GUIDE, "low",
    ),
    CodeRule(
        "SPK005", "spark-3.5", "array_insert negative indexes changed", Severity.LOW,
        SQL_LIKE, _rx(r"(?i)(?<!\w)array_insert\s*\("), _spark35,
        "From Spark 3.5, a negative index in array_insert counts from 1 at the end (-1 appends).",
        "Check negative indexes, or set spark.sql.legacy.negativeIndexInArrayInsert.",
        SQL_GUIDE, "low",
    ),
    CodeRule(
        "SPK006", "spark-4", "javax.servlet moved to jakarta.servlet", Severity.HIGH,
        SCALA, _rx(r"\bjavax\.servlet\b"), _spark4,
        "Spark 4.0 moved from the javax.servlet API to jakarta.servlet.",
        "Use jakarta.servlet.", SQL_GUIDE, "high",
    ),
    CodeRule(
        "SPK008", "java-17", "Java EE API removed from the JDK", Severity.HIGH,
        SCALA,
        _rx(
            r"\bjavax\.(?:xml\.bind|xml\.ws|jws|activation|annotation\.(?:PostConstruct|PreDestroy|Generated))\b"
            r"|\bsun\.misc\.BASE64(?:En|De)coder\b"
        ),
        _java11,
        "Java 11 removed the Java EE modules (JAXB, JAX-WS, javax.activation, common annotations) "
        "and sun.misc.BASE64Encoder. {target} runs Java {java}, so this fails with "
        "NoClassDefFoundError unless a library provides it.",
        "Install the Jakarta equivalent (for example jakarta.xml.bind-api) as a library, or use "
        "java.util.Base64.",
        JAVA_17, "high",
    ),
    CodeRule(
        "SPK007", "dbr-17.3", "Streaming state store defaults changed", Severity.LOW,
        SQL_LIKE, _rx(r"\.readStream\b|(?i:\bSTREAM\s*\()"), _dbr173,
        "From DBR 17.3 the RocksDB state store and changelog checkpointing are on by default "
        "for Structured Streaming.",
        "Test restarting stateful streams from their existing checkpoints on {target}.",
        DBR_173_NOTES, "low",
    ),
    # --- Scala 2.13 ------------------------------------------------------------
    CodeRule(
        "SC002", "scala-2.13", "breakOut was removed", Severity.HIGH,
        SCALA, _rx(r"\bbreakOut\b"), _scala213,
        "collection.breakOut was removed in Scala 2.13.",
        "Use .view.map(...).to(Collection) or an explicit builder.", SCALA_213, "high",
    ),
    CodeRule(
        "SC003", "scala-2.13", "JavaConversions was removed", Severity.HIGH,
        SCALA, _rx(r"\bJavaConversions\b"), _scala213,
        "scala.collection.JavaConversions was removed in Scala 2.13.",
        "Use scala.jdk.CollectionConverters._ with .asScala / .asJava.", SCALA_213, "high",
    ),
    CodeRule(
        "SC004", "scala-2.13", "JavaConverters is deprecated", Severity.LOW,
        SCALA, _rx(r"\bJavaConverters\b"), _scala213,
        "scala.collection.JavaConverters is deprecated in Scala 2.13.",
        "Use scala.jdk.CollectionConverters._.", SCALA_213, "high",
    ),
    CodeRule(
        "SC005", "scala-2.13", "Removed collection type", Severity.HIGH,
        SCALA, _rx(r"\b(?:MutableList|ArrayStack|WrappedArray)\b"), _scala213,
        "MutableList, ArrayStack and WrappedArray were removed in Scala 2.13.",
        "Use ListBuffer, Stack or immutable.ArraySeq.", SCALA_213, "medium",
    ),
    CodeRule(
        "SC006", "scala-2.13", "mapValues / filterKeys now return a lazy view", Severity.LOW,
        SCALA, _rx(r"\.(?:mapValues|filterKeys)\s*\("), _scala213,
        "In Scala 2.13 Map.mapValues and filterKeys are deprecated and return a lazy MapView, "
        "which recomputes on every access and isn't a Map.",
        "Use .view.mapValues(...).toMap or .map { case (k, v) => ... }.", SCALA_213, "medium",
    ),
    CodeRule(
        "SC007", "scala-2.13", "Stream is deprecated", Severity.LOW,
        SCALA, _rx(r"\bStream\s*\.|\.toStream\b"), _scala213,
        "scala.Stream is deprecated in Scala 2.13.", "Use LazyList.", SCALA_213, "medium",
    ),
    CodeRule(
        "SC008", "scala-2.13", "Collection type removed or deprecated", Severity.MEDIUM,
        SCALA, _rx(r"\b(?:Traversable|TraversableOnce|CanBuildFrom)\b"), _scala213,
        "Traversable and TraversableOnce are deprecated aliases and CanBuildFrom was removed in "
        "Scala 2.13.",
        "Use Iterable, IterableOnce and the new BuildFrom / Factory types.", SCALA_213, "medium",
    ),
    # --- R ---------------------------------------------------------------------
    CodeRule(
        "R001", "spark-4", "SparkR is deprecated", Severity.INFO,
        frozenset({"r"}), _rx(r"library\(\s*SparkR\s*\)|\bSparkR::"), _spark4,
        "SparkR is deprecated as of Spark 4.0.", "Plan a move to sparklyr.", SQL_GUIDE, "medium",
    ),
)


def check_source(source: SourceFile, transition: Transition, *, ansi_disabled: bool = False) -> list[Finding]:
    """Run every applicable code rule over one source file."""
    text = source.text
    rules = [
        rule for rule in CODE_RULES
        if rule.applies(transition)
        and (rule.file_requires is None or rule.file_requires.search(text))
        and (rule.file_excludes is None or not rule.file_excludes.search(text))
    ]
    if not rules:
        return []
    findings: list[Finding] = []
    hits: dict[str, int] = {}
    for cell in source.cells():
        if cell.language not in ANALYZED_LANGUAGES:
            continue
        comment_prefixes = COMMENT_PREFIXES.get(cell.language, ())
        cell_rules = [rule for rule in rules if cell.language in rule.languages]
        for line in cell.lines:
            stripped = line.text.strip()
            if not stripped or stripped.startswith(comment_prefixes):
                continue
            for rule in cell_rules:
                match = rule.pattern.search(line.text)
                if not match:
                    continue
                hits[rule.rule_id] = hits.get(rule.rule_id, 0) + 1
                if hits[rule.rule_id] <= MAX_HITS_PER_RULE:
                    findings.append(rule.finding(match, source, cell, line, ansi_disabled, transition.target))
    for rule in rules:
        extra = hits.get(rule.rule_id, 0) - MAX_HITS_PER_RULE
        if extra > 0:
            findings.append(Finding(
                rule_id=rule.rule_id, severity=Severity.INFO, category=rule.category,
                title=f"{extra} more occurrences of {rule.rule_id}",
                detail=f"Only the first {MAX_HITS_PER_RULE} occurrences in this file are listed.",
                location=Location(path=source.path),
            ))
    return findings
