import pytest

from dbr_assess.requirements import (
    parse_requirement,
    pip_install_args,
    requirements_from_pip_args,
    requirements_from_text,
)
from dbr_assess.runtimes import (
    LTS_RUNTIMES,
    Transition,
    facts_for,
    parse_runtime_key,
    parse_target,
)


@pytest.mark.parametrize(
    "raw, version, scala, label",
    [
        ("13.3.x-scala2.12", (13, 3), "2.12", "13.3"),
        ("14.3.x-cpu-ml-scala2.12", (14, 3), "2.12", "14.3 ML"),
        ("15.4.x-photon-scala2.12", (15, 4), "2.12", "15.4 Photon"),
        ("16.4.x-scala2.13", (16, 4), "2.13", "16.4"),
        ("18.x-aarch64-cpu-ml-scala2.13", (18, 0), "2.13", "18.0 ML"),
    ],
)
def test_parses_runtime_keys(raw, version, scala, label):
    key = parse_runtime_key(raw)
    assert (key.version, key.scala, key.label) == (version, scala, label)


def test_unrecognized_key_has_no_version():
    assert parse_runtime_key("custom:my-image").version is None
    assert parse_runtime_key(None).label == "unknown"


@pytest.mark.parametrize("text", ["17.3", "17.3 LTS", "DBR 17.3", "17.3.x-scala2.13"])
def test_parses_targets(text):
    assert parse_target(text) == (17, 3)


def test_rejects_non_version_target():
    with pytest.raises(ValueError):
        parse_target("latest")


def test_non_lts_versions_borrow_the_nearest_lts_and_are_unverified():
    facts = facts_for((15, 1))
    assert facts.python == LTS_RUNTIMES[(15, 4)].python
    assert not facts.verified and "15.4 LTS" in facts.note


def test_scala_213_image_of_16_4_keeps_its_scala_version():
    assert facts_for((16, 4), scala="2.13").scala == "2.13"


def test_transition_crossings():
    target = facts_for((17, 3))
    from_13 = Transition(facts_for((13, 3)), target)
    from_16 = Transition(facts_for((16, 4)), target)
    unknown = Transition(None, target)
    assert from_13.crosses("spark", "4.0") and from_16.crosses("spark", "4.0")
    assert from_13.crosses("python", "3.12") and not from_16.crosses("python", "3.12")
    assert from_13.crosses("numpy", "1.24") and not from_16.crosses("numpy", "1.24")
    assert from_16.crosses("numpy", "2.0") and from_16.crosses("pandas", "2.0")
    assert unknown.crosses("python", "3.12") and not unknown.crosses("python", "3.13")
    assert from_13.crosses_runtime((17, 3)) and not Transition(target, target).crosses_runtime((17, 3))


@pytest.mark.parametrize(
    "text, threshold, excluded",
    [
        ("pandas==1.5.3", "2.0", True),
        ("pandas<2", "2.0", True),
        ("pandas<=2.0", "2.0", False),
        ("pandas>=1.3", "2.0", False),
        ("pandas~=1.5", "2.0", True),
        ("pandas~=1.5.2", "1.6", True),
        ("pandas==1.5.*", "2.0", True),
        ("pandas>=1.0,<2.1", "2.0", False),
        ("numpy==1.26.4", "1.26", False),
        ("numpy<1.26", "1.26", True),
        ("numpy", "2.0", False),
    ],
)
def test_pins_that_exclude_a_threshold(text, threshold, excluded):
    assert parse_requirement(text).excludes_at_least(threshold) is excluded


@pytest.mark.parametrize(
    "text, name",
    [("Pandas<2", "pandas"), ("scikit_learn>=1.0", "scikit-learn"), ("requests[socks]==2.0", "requests")],
)
def test_normalizes_names(text, name):
    assert parse_requirement(text).name == name


@pytest.mark.parametrize(
    "text", ["pkg @ https://example.com/pkg.whl", "/dbfs/libs/x.whl", "-r reqs.txt", "./local", ""]
)
def test_ignores_paths_urls_and_options(text):
    assert parse_requirement(text) is None


def test_pip_args_skip_options_and_their_values():
    args = "--quiet pandas==1.5.3 'numpy<1.24' -r reqs.txt --index-url https://example.com/simple scipy"
    assert [r.name for r in requirements_from_pip_args(args)] == ["pandas", "numpy", "scipy"]


@pytest.mark.parametrize(
    "line, args",
    [
        ("%pip install pandas==1.5.3", "pandas==1.5.3"),
        ("!pip install -q numpy<2", "-q numpy<2"),
        ("/databricks/python/bin/pip install pyarrow==8.0.0", "pyarrow==8.0.0"),
        ("python3.10 -m pip install scipy==1.9.1", "scipy==1.9.1"),
        ("print('pip')", None),
    ],
)
def test_finds_pip_install_commands(line, args):
    assert pip_install_args(line) == args


@pytest.mark.parametrize(
    "text, python, applies",
    [
        ('pandas==1.5.3; python_version < "3.12"', "3.12.3", False),
        ('pandas==1.5.3; python_version < "3.12"', "3.10.12", True),
        ("pandas==1.5.3; python_version >= '3.12'", "3.12.3", True),
        ('numpy<1.26; python_full_version < "3.12.3"', "3.12.3", False),
        ('numpy<1.26; python_full_version < "3.12.3"', "3.12.2", True),
        ('numpy<1.26; python_version == "3.*"', "3.12.3", True),
        ('numpy<1.26; python_version != "3.12"', "3.12.3", False),
        ('numpy<1.26; python_version == "3.12.*"', "3.12.3", True),
        ('scipy==1.9.1; "3.10" > python_version', "3.12.3", False),
        ('pandas==1.5.3; python_version ~= "3.10"', "3.12.3", True),
        ('pandas==1.5.3; python_version ~= "3.10"', "3.9.5", False),
        ('pandas==1.5.3; python_version < "3.12" and sys_platform == "linux"', "3.12.3", False),
        ('pandas==1.5.3; python_version >= "3.12" or extra == "dev"', "3.12.3", True),
        ('pandas==1.5.3; (python_version < "3.12" or python_version < "3.11") and python_version > "3.9"',
         "3.12.3", False),
        ('pandas==1.5.3; sys_platform == "win32"', "3.12.3", True),
        ('pandas==1.5.3; python_version <', "3.12.3", True),
        ('pandas==1.5.3; python_version < "abc"', "3.12.3", True),
        ('pandas==1.5.3; python_version < "3.12"', None, True),
    ],
)
def test_environment_markers_are_evaluated_for_the_target_python(text, python, applies):
    assert parse_requirement(text).applies_to_python(python) is applies


def test_markers_do_not_change_the_requirement_itself():
    requirement = parse_requirement('pandas[sql]==1.5.3; python_version < "3.12"  # old')
    assert requirement.name == "pandas" and requirement.specifiers == (("==", "1.5.3"),)
    assert requirement.markers == 'python_version < "3.12"'


def test_requirements_file_lines_keep_their_numbers():
    text = "# pinned for the old runtime\npandas==1.4.4\n\n--extra-index-url https://example.com\nnumpy<1.22  # old\n"
    assert [(number, r.name) for number, r in requirements_from_text(text)] == [(2, "pandas"), (5, "numpy")]
