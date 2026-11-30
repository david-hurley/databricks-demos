import io
import json
import urllib.error

import pytest
from fake_workspace import serve
from fakes import FakeApi

from dbr_assess import api as api_module
from dbr_assess.api import ApiClient, ApiError, dbfs_api_path, workspace_api_path
from dbr_assess.llm import LlmReviewer, build_prompt, parse_findings, response_text
from dbr_assess.rules import Severity
from dbr_assess.runtimes import Transition, facts_for
from dbr_assess.sources import SourceFile


def test_parses_findings_from_fenced_json_and_skips_bad_items():
    text = "```json\n" + json.dumps({"findings": [
        {"title": "x", "severity": "BLOCKER", "cell": "2", "line": None, "confidence": "sure",
         "file": ["/a.py"]},
        {"severity": "high"},
        "not a finding",
    ]}) + "\n```"
    [finding] = parse_findings(text)
    assert finding.severity == Severity.BLOCKER and finding.location.cell == 2
    assert finding.confidence == "low" and finding.origin == "llm"
    assert finding.location.label() == "['/a.py'], cell 2"  # odd model output can't break sorting


def test_parse_findings_rejects_prose():
    with pytest.raises(ValueError):
        parse_findings("I could not find anything.")


def test_response_text_accepts_content_blocks():
    response = {"choices": [{"message": {"content": [{"type": "text", "text": '{"findings": []}'}]}}]}
    assert response_text(response) == '{"findings": []}'
    with pytest.raises(ValueError):
        response_text({"predictions": []})


def test_prompt_leaves_out_sources_over_the_budget():
    transition = Transition(facts_for((13, 3)), facts_for((17, 3)))
    small = SourceFile("/a.py", "python", "file", "print(1)\n")
    large = SourceFile("/b.py", "python", "file", "x = 1\n" * 500)
    prompt, omitted = build_prompt("job", transition, [small, large], [], ansi_disabled=False, max_chars=800)
    assert "/a.py" in prompt and "/b.py" not in prompt and omitted == ["/b.py"]
    assert "   1| print(1)" in prompt


def test_api_paths():
    assert workspace_api_path("/Workspace/Users/a/nb") == "/Users/a/nb"
    assert workspace_api_path("/Users/a/nb") == "/Users/a/nb"
    assert dbfs_api_path("dbfs:/x/y.py") == "/x/y.py"
    assert dbfs_api_path("/dbfs/x/y.py") == "/x/y.py"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(status: int, body: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.com", status, "error", {}, io.BytesIO(json.dumps(body).encode()))


def test_client_retries_transient_errors_and_encodes_booleans(monkeypatch):
    calls = []
    outcomes = [_http_error(503, {}), _Response(b'{"jobs": []}')]

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(api_module.urllib.request, "urlopen", fake_urlopen)
    client = ApiClient.from_token("example.com", "token", sleep=lambda _: None)
    assert list(client.list_jobs()) == []
    assert len(calls) == 2 and "expand_tasks=true" in calls[0]
    assert calls[0].startswith("https://example.com/api/2.1/jobs/list?")


def test_client_raises_api_errors_with_their_code(monkeypatch):
    def fake_urlopen(request, timeout):
        raise _http_error(403, {"error_code": "PERMISSION_DENIED", "message": "no access"})

    monkeypatch.setattr(api_module.urllib.request, "urlopen", fake_urlopen)
    client = ApiClient.from_token("https://example.com/", "token", sleep=lambda _: None)
    with pytest.raises(ApiError) as raised:
        client.get_job(1)
    assert raised.value.status == 403 and raised.value.short == "HTTP 403 PERMISSION_DENIED"


def test_endpoints_that_forward_to_an_external_provider_are_refused():
    external = {"state": {"ready": "READY"}, "config": {"served_entities": [
        {"name": "gpt", "external_model": {"provider": "openai", "name": "gpt-4o"}},
    ]}}
    hosted = {"state": {"ready": "READY"}, "config": {"served_entities": [
        {"name": "llama", "foundation_model": {"name": "llama"}},
    ]}}
    api = FakeApi(endpoints={"external": external, "hosted": hosted, "starting": {"state": {"ready": "NOT_READY"}}})
    assert "external model provider (openai)" in LlmReviewer(api, "external").check_available()
    assert LlmReviewer(api, "hosted").check_available() is None
    assert LlmReviewer(api, "starting").check_available() == "endpoint 'starting' is NOT_READY"


def test_legacy_external_model_configuration_is_refused():
    endpoint = {"state": {"ready": "READY"}, "config": {"served_models": [
        {"name": "gpt", "external_model": {"provider": "openai", "name": "gpt-4o"}},
    ]}}
    api = FakeApi(endpoints={"external": endpoint})
    assert "external model provider" in LlmReviewer(api, "external").check_available()


def test_client_refuses_writes_before_they_reach_the_workspace(monkeypatch):
    monkeypatch.setenv("no_proxy", "*")
    with serve(FakeApi()) as workspace:
        client = ApiClient.from_token(workspace.url, "token", sleep=lambda _: None)
        for path in (
            "/api/2.1/jobs/delete", "/api/2.1/jobs/runs/submit",
            "/api/2.0/workspace/delete", "/api/2.0/workspace/mkdirs",
            "/api/2.0/workspace/import", "/serving-endpoints/model/invocations",
            "/serving-endpoints/../api/2.1/jobs/delete/invocations",
        ):
            with pytest.raises(PermissionError, match="read-only"):
                client.post(path, {"job_id": 1})
    assert workspace.writes == []


def test_endpoint_invocations_require_explicit_opt_in(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return _Response(b'{"choices": []}')

    monkeypatch.setattr(api_module.urllib.request, "urlopen", fake_urlopen)
    client = ApiClient.from_token(
        "example.com", "token", allow_endpoint_invocations=True, sleep=lambda _: None
    )
    assert client.query_endpoint("model", {"messages": []}) == {"choices": []}
    assert len(calls) == 1


def test_endpoint_invocations_are_not_retried(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        raise _http_error(503, {})

    monkeypatch.setattr(api_module.urllib.request, "urlopen", fake_urlopen)
    client = ApiClient.from_token(
        "example.com", "token", retries=3, allow_endpoint_invocations=True, sleep=lambda _: None
    )
    with pytest.raises(ApiError) as raised:
        client.query_endpoint("model", {"messages": []})
    assert raised.value.status == 503 and len(calls) == 1


def test_client_retries_a_response_that_times_out_then_raises_an_api_error(monkeypatch):
    monkeypatch.setenv("no_proxy", "*")
    with serve(FakeApi(jobs=[{"job_id": 1, "settings": {}}]), delay=0.3) as workspace:
        client = ApiClient.from_token(workspace.url, "token", timeout=0.05, retries=1, sleep=lambda _: None)
        with pytest.raises(ApiError) as raised:
            client.get_job(1)
    assert raised.value.error_code == "CONNECTION_ERROR" and "timed out" in raised.value.message
    assert len(workspace.calls) == 2


def test_client_reports_a_body_that_is_not_json(monkeypatch):
    monkeypatch.setattr(api_module.urllib.request, "urlopen", lambda request, timeout: _Response(b"<html>"))
    with pytest.raises(ApiError) as raised:
        ApiClient.from_token("example.com", "token").get_job(1)
    assert raised.value.error_code == "INVALID_RESPONSE"
