from fakes import USER_HOME, FakeApi, magic, notebook

from dbr_assess.sources import (
    SourceCollector,
    SourceFile,
    find_references,
    origin_of,
    resolve_reference,
    split_cells,
)


def test_finds_the_files_a_notebook_pulls_in():
    text = notebook(
        magic('%run "./shared helpers"'),
        magic("%pip install -r ../requirements.txt /dbfs/wheels/etl-1.0-py3-none-any.whl requests"),
        'dbutils.notebook.run("./child", 60)\ndbutils.notebook.run(f"./{name}", 60)\n'
        '# dbutils.notebook.run("./commented_out", 60)',
        magic("%pip install -r $REQUIREMENTS"),
    )
    assert [(r.kind, r.target, r.cell, r.line) for r in find_references(text, "python")] == [
        ("notebook", "./shared helpers", 1, 1),
        ("requirements", "../requirements.txt", 2, 1),
        ("wheel", "/dbfs/wheels/etl-1.0-py3-none-any.whl", 2, 1),
        ("notebook", "./child", 3, 1),
        ("notebook", None, 3, 2),
        ("requirements", None, 4, 1),
    ]


def test_finds_run_magics_in_sql_notebooks():
    text = notebook("SELECT 1", magic("%run ./setup", "sql"), language="sql")
    assert [(r.kind, r.target) for r in find_references(text, "sql")] == [("notebook", "./setup")]


def test_resolves_references_against_the_referring_folder():
    assert resolve_reference("./helpers", "/Users/a/etl") == "/Users/a/etl/helpers"
    assert resolve_reference("../shared/config", "/Users/a/etl") == "/Users/a/shared/config"
    assert resolve_reference("/Shared/x", "/Users/a") == "/Shared/x"
    assert resolve_reference("dbfs:/FileStore/x.py", "/Users/a") == "dbfs:/FileStore/x.py"


def test_splits_a_python_notebook_into_language_cells():
    text = notebook(
        "import pandas as pd\ndf = pd.DataFrame()",
        magic("%sql\nSELECT CAST(x AS INT)\nFROM t"),
        magic("%md\n# Notes"),
        magic("%pip install pandas==1.5.3"),
    )
    cells = split_cells(text, "python")
    assert [(c.index, c.language) for c in cells] == [
        (1, "python"), (2, "sql"), (3, "markdown"), (4, "python"),
    ]
    sql = cells[1]
    # Line 1 is the %sql magic itself, as the notebook editor numbers it.
    assert [(line.cell_line, line.text) for line in sql.lines] == [
        (1, ""), (2, "SELECT CAST(x AS INT)"), (3, "FROM t"),
    ]
    assert text.split("\n")[sql.lines[1].number - 1] == "# MAGIC SELECT CAST(x AS INT)"
    assert cells[3].lines[0].text == "%pip install pandas==1.5.3"


def test_splits_sql_and_scala_notebooks():
    sql_cells = split_cells(notebook("SELECT 1", magic("%python\nimport os", "sql"), language="sql"), "sql")
    assert [c.language for c in sql_cells] == ["sql", "python"]
    scala_cells = split_cells(notebook("val x = 1", language="scala"), "scala")
    assert scala_cells[0].language == "scala" and scala_cells[0].lines[0].text == "val x = 1"


def test_plain_files_are_one_cell_numbered_by_file_line():
    cells = split_cells("import os\n\nprint(os.name)\n", "python")
    assert len(cells) == 1
    assert [(line.number, line.cell_line) for line in cells[0].lines] == [(1, 1), (2, 2), (3, 3)]


def test_origins():
    assert origin_of("dbfs:/FileStore/x.py") == "dbfs"
    assert origin_of("/dbfs/FileStore/x.py") == "dbfs"
    assert origin_of("/Volumes/c/s/v/x.py") == "volume"
    assert origin_of("s3://bucket/x.py") == "cloud"
    assert origin_of("/Workspace/Users/a/x.py") == "workspace"
    assert origin_of("src/x.py") == "relative"


def test_collector_follows_run_references_and_requirements_once():
    main = f"{USER_HOME}/etl/main"
    api = FakeApi(workspace={
        main: ("NOTEBOOK", "PYTHON", notebook(
            magic("%run ./helpers"),
            magic("%run ../shared/config"),
            magic(f"%pip install -r {USER_HOME}/etl/requirements.txt"),
            'dbutils.notebook.run(path_variable, 60)',
        )),
        f"{USER_HOME}/etl/helpers": ("NOTEBOOK", "PYTHON", notebook(magic("%run ./main"), "x = 1")),
        f"{USER_HOME}/shared/config": ("NOTEBOOK", "SQL", notebook("SELECT 1", language="sql")),
        f"{USER_HOME}/etl/requirements.txt": ("FILE", None, "pandas==1.5.3\n"),
    })
    collector = SourceCollector(api)
    collected = collector.collect(main, "workspace", "notebook")
    paths = [(f.path, f.kind, f.language) for f in collected.files]
    assert paths == [
        (main, "notebook", "python"),
        (f"{USER_HOME}/etl/helpers", "notebook", "python"),
        (f"{USER_HOME}/shared/config", "notebook", "sql"),
        (f"{USER_HOME}/etl/requirements.txt", "requirements", "text"),
    ]
    assert any("dynamic path" in gap for gap in collected.gaps)
    # A second job using the same notebook doesn't export it again.
    collector.collect(main, "workspace", "notebook")
    assert api.export_calls.count(main) == 1


def test_dbfs_falls_back_to_the_local_fuse_mount(tmp_path):
    # Mounted storage is readable at /dbfs on a cluster even when the DBFS API can't reach it.
    script = tmp_path / "mnt" / "etl" / "job.py"
    script.parent.mkdir(parents=True)
    script.write_text("import imp\n")
    collector = SourceCollector(FakeApi(), local_dbfs_root=str(tmp_path))
    loaded = collector.load("dbfs:/mnt/etl/job.py", "dbfs", "file")
    assert isinstance(loaded, SourceFile) and loaded.text == "import imp\n"
    assert "could not be read" in collector.load("dbfs:/mnt/etl/missing.py", "dbfs", "file")


def test_collector_reports_unreadable_sources_as_gaps():
    api = FakeApi(dbfs={"/scripts/job.py": "import distutils\n"})
    collector = SourceCollector(api, local_dbfs_root=None)
    dbfs_file = collector.load("dbfs:/scripts/job.py", "dbfs", "file")
    assert isinstance(dbfs_file, SourceFile) and dbfs_file.origin == "dbfs"
    assert "not found" in collector.load("/Users/missing", "workspace", "notebook")
    assert "volume" in collector.load("/Volumes/c/s/v/x.py", "volume", "file")
    assert "cloud storage" in collector.load("s3://bucket/x.py", "cloud", "file")


def test_dbfs_fallback_rejects_paths_that_escape_the_root(tmp_path):
    root = tmp_path / "dbfs"
    root.mkdir()
    (tmp_path / "secret.py").write_text("do not read")
    collector = SourceCollector(FakeApi(), local_dbfs_root=str(root))
    loaded = collector.load("dbfs:/../secret.py", "dbfs", "file")
    assert isinstance(loaded, str) and "can't contain '..'" in loaded


def test_truncated_source_is_reported_as_a_coverage_gap():
    path = f"{USER_HOME}/large.py"
    collector = SourceCollector(FakeApi(workspace={path: ("FILE", None, "abcdefgh")}), max_bytes=4)
    collected = collector.collect(path, "workspace", "file")
    assert collected.files[0].text == "abcd" and collected.files[0].truncated
    assert collected.gaps == [f"{path}: only the first 4 bytes were analyzed"]


def test_references_beyond_the_depth_limit_are_reported_as_a_coverage_gap():
    root = f"{USER_HOME}/chain"
    workspace = {}
    for index in range(4):
        path = f"{root}/n{index}"
        text = notebook(magic(f"%run ./n{index + 1}")) if index < 3 else notebook("print('done')")
        workspace[path] = ("NOTEBOOK", "PYTHON", text)
    collector = SourceCollector(FakeApi(workspace=workspace), max_depth=2)
    collected = collector.collect(f"{root}/n0", "workspace", "notebook")
    assert [source.path for source in collected.files] == [f"{root}/n0", f"{root}/n1", f"{root}/n2"]
    assert collected.gaps == [f"{root}/n2: references beyond depth 2 were not analyzed"]
