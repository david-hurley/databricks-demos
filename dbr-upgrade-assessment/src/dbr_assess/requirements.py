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
_MARKER_TOKEN = re.compile(
    r"\s*(?:(?P<paren>[()])"
    r"|(?P<string>'[^']*'|\"[^\"]*\")"
    r"|(?P<op>===|==|!=|~=|<=|>=|<|>|not\s+in\b|in\b)"
    r"|(?P<word>and\b|or\b)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_.]*))"
)
_VERSION_LITERAL = re.compile(r"\d+(?:\.\d+)*")
_REVERSED_OPERATORS = {"<": ">", ">": "<", "<=": ">=", ">=": "<=", "==": "==", "!=": "!=", "===": "==="}


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Requirement:
    name: str  # normalized: lower case, '-' separated
    specifiers: tuple[tuple[str, str], ...]
    text: str
    markers: str = ""  # PEP 508 environment markers after ';', empty when there are none

    def applies_to_python(self, python_version: str | None) -> bool:
        """False only when the environment markers are known to exclude this Python."""
        return marker_applies(self.markers, python_version)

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


def python_environment(python_version: str | None) -> dict[str, tuple[int, ...]]:
    """The marker variables a Python release fixes, e.g. ``3.12.3`` -> python_version ``(3, 12)``."""
    release = version_tuple(python_version)
    if len(release) < 2:
        return {}
    return {"python_version": release[:2], "python_full_version": release}


def marker_applies(markers: str, python_version: str | None) -> bool:
    """Whether a PEP 508 marker can hold for this Python; unknown variables and syntax keep it."""
    if not markers.strip():
        return True
    try:
        result = _MarkerParser(_marker_tokens(markers), python_environment(python_version)).parse()
    except ValueError:
        return True
    return result is not False


def _marker_tokens(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    position = 0
    text = text.strip()
    while position < len(text):
        match = _MARKER_TOKEN.match(text, position)
        if not match:
            raise ValueError(f"unsupported marker syntax: {text!r}")
        kind = match.lastgroup
        value = match[kind]
        if kind == "string":
            value = value[1:-1]
        elif kind == "op":
            value = re.sub(r"\s+", " ", value)
        tokens.append((kind, value))
        position = match.end()
    return tokens


class _MarkerParser:
    """Evaluates a marker to True, False, or None when it can't be decided from the environment."""

    def __init__(self, tokens: list[tuple[str, str]], environment: dict[str, tuple[int, ...]]):
        self._tokens = tokens
        self._environment = environment
        self._position = 0

    def parse(self) -> bool | None:
        result = self._or()
        if self._position != len(self._tokens):
            raise ValueError("unexpected marker token")
        return result

    def _peek(self) -> tuple[str, str] | None:
        return self._tokens[self._position] if self._position < len(self._tokens) else None

    def _take(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise ValueError("marker ends early")
        self._position += 1
        return token

    def _or(self) -> bool | None:
        result = self._and()
        while self._peek() == ("word", "or"):
            self._take()
            right = self._and()
            if result is True or right is True:
                result = True
            elif result is False and right is False:
                result = False
            else:
                result = None
        return result

    def _and(self) -> bool | None:
        result = self._atom()
        while self._peek() == ("word", "and"):
            self._take()
            right = self._atom()
            if result is False or right is False:
                result = False
            elif result is True and right is True:
                result = True
            else:
                result = None
        return result

    def _atom(self) -> bool | None:
        if self._peek() == ("paren", "("):
            self._take()
            result = self._or()
            if self._take() != ("paren", ")"):
                raise ValueError("unbalanced marker parentheses")
            return result
        left = self._operand()
        kind, operator = self._take()
        if kind != "op":
            raise ValueError("expected a marker operator")
        return _compare_marker(left, operator, self._operand(), self._environment)

    def _operand(self) -> tuple[str, str]:
        kind, value = self._take()
        if kind not in ("name", "string"):
            raise ValueError("expected a marker variable or string")
        return kind, value


def _compare_marker(
    left: tuple[str, str], operator: str, right: tuple[str, str],
    environment: dict[str, tuple[int, ...]],
) -> bool | None:
    if left[0] == "name" and right[0] == "string":
        variable, literal = left[1], right[1]
    elif left[0] == "string" and right[0] == "name":
        variable, literal = right[1], left[1]
        if operator not in _REVERSED_OPERATORS:
            return None
        operator = _REVERSED_OPERATORS[operator]
    else:
        return None
    if variable not in environment:
        return None
    return _compare_version(environment[variable], operator, literal)


def _compare_version(actual: tuple[int, ...], operator: str, literal: str) -> bool | None:
    literal = literal.strip()
    if operator == "===":
        return ".".join(map(str, actual)) == literal
    if literal.endswith(".*") and operator in ("==", "!="):
        prefix = version_tuple(literal[:-2])
        if not prefix or not _VERSION_LITERAL.fullmatch(literal[:-2]):
            return None
        matches = actual[:len(prefix)] == prefix
        return matches if operator == "==" else not matches
    if not _VERSION_LITERAL.fullmatch(literal):
        return None
    target = version_tuple(literal)
    if operator == "~=":
        if len(target) < 2:
            return None
        prefix = target[:-1]
        return compare_versions(actual, target) >= 0 and actual[:len(prefix)] == prefix
    order = compare_versions(actual, target)
    comparisons = {
        "<": order < 0, "<=": order <= 0, ">": order > 0,
        ">=": order >= 0, "==": order == 0, "!=": order != 0,
    }
    return comparisons.get(operator)


def parse_requirement(text: str) -> Requirement | None:
    """A requirement like ``pandas==1.5.3``; None for paths, URLs and options."""
    head, _, markers = text.split("#", 1)[0].partition(";")
    cleaned = head.strip().strip("'\"").strip()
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
    return Requirement(normalize_name(match["name"]), specifiers, cleaned, markers.strip())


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
