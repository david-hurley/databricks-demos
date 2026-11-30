"""Opt-in LLM review of job code through a model serving endpoint.

Explicit external-model endpoints are refused. Custom endpoints must still be
trusted: their model code, logging, and network behavior are outside this tool's
control. Queries can incur serving charges and are never retried automatically.
"""

from __future__ import annotations

import json
import re

from .api import ApiError
from .rules.model import Finding, Location, Severity
from .runtimes import Transition
from .sources import ANALYZED_LANGUAGES, SourceFile

MAX_KNOWN_FINDINGS = 150

SYSTEM_PROMPT = """You review Databricks job source code for a Databricks Runtime (DBR) upgrade.
You only read the code; nothing is run.

Report problems likely to make the code fail, or silently change its results, after the
upgrade the user describes. Focus on:
- ANSI SQL mode, on by default from Spark 4.0: invalid casts, division by zero, arithmetic
  overflow, invalid dates and out-of-range indexes now raise errors, and implicit type
  coercion on INSERT is stricter.
- Removed or changed APIs in PySpark 4.0, pandas 2, NumPy 2, Python 3.12 and Scala 2.13.
- pandas 2 behavior changes such as numeric_only defaulting to False in reductions.
- Library version conflicts and Databricks Runtime behavior changes.

Do not report style issues, bugs unrelated to the upgrade, or anything listed under
"Already detected". Report only what the code shows; when unsure, use confidence "low".

Respond with JSON only, no prose:
{"findings": [{"file": "<path exactly as given>", "cell": <cell number or null>,
"line": <line number shown in the listing, or null>,
"severity": "blocker|high|medium|low|info", "category": "<short-kebab-case>",
"title": "<one line>", "explanation": "<why it breaks on the target runtime>",
"fix": "<concrete change>", "confidence": "high|medium|low"}]}
Use {"findings": []} when nothing is found."""


class LlmReviewer:
    def __init__(self, api, endpoint: str, *, max_chars: int = 150_000, max_tokens: int = 4096):
        self._api = api
        self.endpoint = endpoint
        self._max_chars = max_chars
        self._max_tokens = max_tokens

    def check_available(self) -> str | None:
        """None when the endpoint can be used, otherwise the reason it can't."""
        try:
            endpoint = self._api.get_serving_endpoint(self.endpoint)
        except ApiError as error:
            return f"endpoint '{self.endpoint}' is not available ({error.short})"
        ready = (endpoint.get("state") or {}).get("ready")
        if ready and ready != "READY":
            return f"endpoint '{self.endpoint}' is {ready}"
        config = endpoint.get("config") or {}
        served = [
            *(config.get("served_entities") or []),
            *(config.get("served_models") or []),
        ]
        providers = [
            str(entity["external_model"].get("provider") or "unknown")
            for entity in served
            if isinstance(entity, dict) and isinstance(entity.get("external_model"), dict)
        ]
        if providers:
            return (
                f"endpoint '{self.endpoint}' forwards requests to an external model provider "
                f"({', '.join(providers)}), so job code would leave the workspace"
            )
        return None

    def review(
        self,
        job_name: str,
        transition: Transition,
        sources: list[SourceFile],
        known: list[Finding],
        *,
        ansi_disabled: bool = False,
    ) -> list[Finding]:
        prompt, omitted = build_prompt(
            job_name, transition, sources, known, ansi_disabled=ansi_disabled, max_chars=self._max_chars
        )
        response = self._api.query_endpoint(self.endpoint, {
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": self._max_tokens,
        })
        findings = parse_findings(response_text(response))
        if omitted:
            findings.append(Finding(
                "LLM000", Severity.INFO, "coverage", "Some code was too long for the LLM review",
                "Not sent: " + ", ".join(omitted), origin="llm", confidence="high",
            ))
        return findings


def build_prompt(
    job_name: str,
    transition: Transition,
    sources: list[SourceFile],
    known: list[Finding],
    *,
    ansi_disabled: bool,
    max_chars: int,
) -> tuple[str, list[str]]:
    """The user prompt, and the paths left out because of the size budget."""
    source_facts = transition.source.describe() if transition.source else "unknown runtime"
    header = [
        f"Job: {job_name}",
        f"Current runtime: {source_facts}",
        f"Target runtime: {transition.target.describe()}. ANSI mode is on by default.",
        f"The job's cluster turns ANSI mode off: {'yes' if ansi_disabled else 'no'}.",
        "",
        "Already detected (do not repeat):",
    ]
    for finding in known[:MAX_KNOWN_FINDINGS]:
        header.append(f"- {finding.rule_id} {finding.location.label()}: {finding.title}")
    if not known:
        header.append("- (none)")
    header += ["", "Code:"]
    parts = ["\n".join(header)]
    used = len(parts[0])
    omitted: list[str] = []
    for source in sources:
        listing = render_source(source)
        if not listing:
            continue
        if used + len(listing) > max_chars:
            omitted.append(source.path)
            continue
        parts.append(listing)
        used += len(listing)
    return "\n\n".join(parts), omitted


def render_source(source: SourceFile) -> str:
    lines = [f"### File: {source.path} ({source.language} {source.kind})"]
    has_code = False
    for cell in source.cells():
        if cell.language not in ANALYZED_LANGUAGES:
            continue
        if source.is_notebook:
            lines.append(f"--- cell {cell.index} ({cell.language}) ---")
        for line in cell.lines:
            number = line.cell_line if source.is_notebook else line.number
            lines.append(f"{number:>4}| {line.text}")
            has_code = has_code or bool(line.text.strip())
    return "\n".join(lines) if has_code else ""


def response_text(response: dict) -> str:
    """The assistant text from a chat-completions style response."""
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("unexpected response from the serving endpoint") from None
    if isinstance(content, list):  # content blocks
        content = "".join(
            block.get("text", "") for block in content if isinstance(block, dict)
        )
    return str(content)


def parse_findings(text: str) -> list[Finding]:
    payload = _extract_json(text)
    items = payload.get("findings", []) if isinstance(payload, dict) else payload
    findings: list[Finding] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        findings.append(Finding(
            rule_id="LLM",
            severity=Severity.from_label(item.get("severity"), Severity.MEDIUM),
            category=str(item.get("category") or "llm-review"),
            title=str(item["title"])[:200],
            detail=str(item.get("explanation") or ""),
            fix=str(item.get("fix") or ""),
            confidence=_confidence(item.get("confidence")),
            origin="llm",
            location=Location(
                path=str(item.get("file") or "") or None,
                cell=_int_or_none(item.get("cell")),
                line=_int_or_none(item.get("line")),
            ),
        ))
    return findings


def _extract_json(text: str):
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else text
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = candidate.find(opener), candidate.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(candidate[start:end + 1])
            except ValueError:
                continue
    raise ValueError("the serving endpoint did not return JSON findings")


def _confidence(value) -> str:
    text = str(value or "").lower()
    return text if text in ("high", "medium", "low") else "low"


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
