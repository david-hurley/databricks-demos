"""Minimal pip requirement parsing: enough to tell which versions a pin allows."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

from .runtimes import compare_versions, version_tuple

_NAME = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?P<rest>.*)$")
_SPEC = re.compile(r"(?P<op>===|==|!=|<=|>=|~=|<|>)\s*(?P<version>[A-Za-z0-9.*+!_-]+)")
# pip options whose value is a separate token we must skip.
_OPTIONS_WITH_VALUE = {
    "-r", "--requirement", "-c", "--constraint", "-i", "--index-url", "--extra-index-url",
    "-f", "--find-links", "--trusted-host", "-t", "--target", "--prefix", "--root",
    "-e", "--editable", "--src", "--platform", "--python-version", "--implementation",
    "--abi", "--progress-bar", "--log", "--cache-dir",
}
_PIP_COMMAND = re.compile(
    r"(?:^|[\s;&|!%/])(?:pip3?|python3?(?:\.\d+)?\s+-m\s+pip)\s+install\s+(?P<args>.*)$"
)


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Requirement:
    name: str  # normalized: lower case, '-' separated
    specifiers: tuple[tuple[str, str], ...]
    text: str

    def upper_bound(self) -> tuple[tuple[int, ...], bool] | None:
        """Highest version the specifiers allow, as ``(version, inclusive)``."""
        bound = None
        for operator, version in self.specifiers:
            candidate = _upper(operator, version)
            if candidate is not None and (bound is None or _is_lower(candidate, bound)):
                bound = candidate
        return bound

    def excludes_at_least(self, threshold: str) -> bool:
        """True when no version at or above ``threshold`` satisfies this requirement."""
        bound = self.upper_bound()
        if bound is None:
            return False
        version, inclusive = bound
        order = compare_versions(version, version_tuple(threshold))
        return order < 0 or (order == 0 and not inclusive)


def _upper(operator: str, version: str) -> tuple[tuple[int, ...], bool] | None:
    release = version_tuple(version.rstrip(".*"))
    if not release:
        return None
    if operator in ("==", "===") and not version.endswith("*"):
        return release, True
    if operator == "==":  # wildcard, e.g. ==1.5.*
        return release[:-1] + (release[-1] + 1,), False
    if operator == "<":
        return release, False
    if operator == "<=":
        return release, True
    if operator == "~=" and len(release) >= 2:
        head = release[:-1]
        return head[:-1] + (head[-1] + 1,), False
    return None


def _is_lower(candidate, bound) -> bool:
    order = compare_versions(candidate[0], bound[0])
    return order < 0 or (order == 0 and not candidate[1] and bound[1])


def parse_requirement(text: str) -> Requirement | None:
    """A requirement like ``pandas==1.5.3``; None for paths, URLs and options."""
    cleaned = text.split(";", 1)[0].split("#", 1)[0].strip().strip("'\"").strip()
    if (
        not cleaned
        or cleaned.startswith(("-", ".", "/", "$"))
        or "://" in cleaned
        or cleaned.endswith((".whl", ".tar.gz", ".zip", ".egg"))
    ):
        return None
    match = _NAME.match(cleaned)
    if not match:
        return None
    rest = match["rest"].strip()
    specifiers = tuple((m["op"], m["version"]) for m in _SPEC.finditer(rest))
    if rest and not specifiers:
        return None  # something we don't model, e.g. "pkg @ https://..."
    return Requirement(normalize_name(match["name"]), specifiers, cleaned)


def requirements_from_pip_args(args: str) -> list[Requirement]:
    try:
        tokens = shlex.split(args, comments=True)
    except ValueError:
        tokens = args.split()
    requirements: list[Requirement] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if token in _OPTIONS_WITH_VALUE:
            skip_next = True
            continue
        if token.startswith("-"):
            continue
        requirement = parse_requirement(token)
        if requirement:
            requirements.append(requirement)
    return requirements


def pip_install_args(line: str) -> str | None:
    """The arguments of a ``pip install`` / ``%pip install`` command on this line."""
    match = _PIP_COMMAND.search(line)
    return match["args"] if match else None


def requirements_from_text(text: str) -> list[tuple[int, Requirement]]:
    """Requirements in a requirements.txt, with their 1-based line numbers."""
    found: list[tuple[int, Requirement]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        requirement = parse_requirement(line)
        if requirement:
            found.append((number, requirement))
    return found
