"""Databricks Runtime keys and the component versions each LTS release ships.

Versions come from each runtime's release notes ("System environment" and
"Installed Python libraries"). 10.4 LTS values are approximate because its
notes are archived. ML runtimes ship a different library set, so facts for an
ML key are marked unverified.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

# <major>[.<minor>].x-[<flavor>-]scala<version>, e.g. 13.3.x-scala2.12,
# 14.3.x-cpu-ml-scala2.12, 15.4.x-photon-scala2.12, 18.x-aarch64-cpu-ml-scala2.13
_KEY = re.compile(
    r"^(?P<major>\d+)(?:\.(?P<minor>\d+))?\.x-"
    r"(?:(?P<flavor>[a-z0-9-]+?)-)?scala(?P<scala>\d+\.\d+)$"
)
_VERSION_TEXT = re.compile(r"(?P<major>\d+)(?:\.(?P<minor>\d+))?")


def version_tuple(text: str | None) -> tuple[int, ...]:
    """Leading numeric release segments: ``'1.5.3rc1'`` -> ``(1, 5, 3)``."""
    parts: list[int] = []
    for segment in (text or "").split("."):
        match = re.match(r"\d+", segment)
        if not match:
            break
        parts.append(int(match.group()))
        if match.end() != len(segment):
            break
    return tuple(parts)


def compare_versions(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    """-1, 0 or 1, treating missing trailing segments as zero."""
    width = max(len(left), len(right))
    padded_left = left + (0,) * (width - len(left))
    padded_right = right + (0,) * (width - len(right))
    return (padded_left > padded_right) - (padded_left < padded_right)


@dataclass(frozen=True)
class RuntimeFacts:
    """Component versions of one Databricks Runtime."""

    version: tuple[int, int]
    label: str
    spark: str
    python: str
    scala: str
    java: str
    pandas: str
    numpy: str
    pyarrow: str
    verified: bool = True
    note: str = ""

    def describe(self) -> str:
        return (
            f"DBR {self.label}: Spark {self.spark}, Python {self.python}, Scala {self.scala}, "
            f"Java {self.java}, pandas {self.pandas}, NumPy {self.numpy}, PyArrow {self.pyarrow}"
            + (f" ({self.note})" if self.note else "")
        )


def _lts(major, minor, spark, python, scala, java, pandas, numpy, pyarrow, verified=True):
    return RuntimeFacts(
        (major, minor), f"{major}.{minor} LTS", spark, python, scala, java,
        pandas, numpy, pyarrow, verified,
        "" if verified else "approximate versions",
    )


LTS_RUNTIMES: dict[tuple[int, int], RuntimeFacts] = {
    facts.version: facts
    for facts in (
        _lts(10, 4, "3.2.1", "3.8.10", "2.12", "8", "1.2.4", "1.20.1", "4.0.0", verified=False),
        _lts(11, 3, "3.3.0", "3.9.21", "2.12", "8", "1.3.4", "1.20.3", "7.0.0"),
        _lts(12, 2, "3.3.2", "3.9.21", "2.12", "8", "1.4.2", "1.21.5", "7.0.0"),
        _lts(13, 3, "3.4.1", "3.10.12", "2.12", "8", "1.4.4", "1.21.5", "8.0.0"),
        _lts(14, 3, "3.5.0", "3.10.12", "2.12", "8", "1.5.3", "1.23.5", "8.0.0"),
        _lts(15, 4, "3.5.0", "3.11.11", "2.12", "8", "1.5.3", "1.23.5", "14.0.1"),
        _lts(16, 4, "3.5.2", "3.12.3", "2.12", "17", "1.5.3", "1.26.4", "15.0.2"),
        _lts(17, 3, "4.0.0", "3.12.3", "2.13", "17", "2.2.3", "2.1.3", "19.0.1"),
    )
}


@dataclass(frozen=True)
class RuntimeKey:
    """A parsed cluster ``spark_version`` key."""

    raw: str
    version: tuple[int, int] | None
    flavor: str | None
    scala: str | None

    @property
    def is_ml(self) -> bool:
        return bool(self.flavor) and "ml" in self.flavor.split("-")

    @property
    def is_photon(self) -> bool:
        return bool(self.flavor) and "photon" in self.flavor.split("-")

    @property
    def label(self) -> str:
        if self.version is None:
            return self.raw or "unknown"
        extras = [name for name, present in (("ML", self.is_ml), ("Photon", self.is_photon)) if present]
        return " ".join([f"{self.version[0]}.{self.version[1]}", *extras])


def parse_runtime_key(raw: str | None) -> RuntimeKey:
    text = (raw or "").strip()
    match = _KEY.match(text)
    if not match:
        return RuntimeKey(text, None, None, None)
    version = (int(match["major"]), int(match["minor"] or 0))
    return RuntimeKey(text, version, match["flavor"], match["scala"])


def parse_target(text: str) -> tuple[int, int]:
    """``'17.3'``, ``'17.3 LTS'`` or ``'17.3.x-scala2.13'`` -> ``(17, 3)``."""
    key = parse_runtime_key(text)
    if key.version:
        return key.version
    match = _VERSION_TEXT.search(text or "")
    if not match:
        raise ValueError(f"not a Databricks Runtime version: {text!r}")
    return int(match["major"]), int(match["minor"] or 0)


def facts_for(
    version: tuple[int, int], *, scala: str | None = None, is_ml: bool = False
) -> RuntimeFacts:
    """Facts for a runtime: exact for known LTS releases, the nearest LTS otherwise."""
    facts = LTS_RUNTIMES.get(version)
    if facts is None:
        nearest = min(
            LTS_RUNTIMES,
            key=lambda known: abs((known[0] * 100 + known[1]) - (version[0] * 100 + version[1])),
        )
        facts = replace(
            LTS_RUNTIMES[nearest],
            version=version,
            label=f"{version[0]}.{version[1]}",
            verified=False,
            note=f"versions approximated from {LTS_RUNTIMES[nearest].label}",
        )
    if scala and scala != facts.scala:
        facts = replace(facts, scala=scala)
    if is_ml:
        facts = replace(
            facts,
            label=f"{facts.label} ML",
            verified=False,
            note="ML runtime; library versions taken from the standard runtime",
        )
    return facts


def facts_for_key(key: RuntimeKey) -> RuntimeFacts | None:
    if key.version is None:
        return None
    return facts_for(key.version, scala=key.scala, is_ml=key.is_ml)


@dataclass(frozen=True)
class Transition:
    """A move from a job's current runtime to the target runtime."""

    source: RuntimeFacts | None  # None when the job's current runtime is unknown
    target: RuntimeFacts

    def crosses(self, component: str, threshold: str) -> bool:
        """True when ``component`` goes from below ``threshold`` to at least it.

        An unknown source runtime counts as below every threshold, so rules
        err on the side of reporting.
        """
        limit = version_tuple(threshold)
        if compare_versions(version_tuple(getattr(self.target, component)), limit) < 0:
            return False
        if self.source is None:
            return True
        return compare_versions(version_tuple(getattr(self.source, component)), limit) < 0

    def crosses_runtime(self, version: tuple[int, int]) -> bool:
        if self.target.version < version:
            return False
        return self.source is None or self.source.version < version

    @property
    def source_label(self) -> str:
        return f"DBR {self.source.label}" if self.source else "an unknown runtime"
