import json

import httpx

from reviewer.cli import model_client
from reviewer.config import Settings
from reviewer.graph import Reviewer
from reviewer.llm import InvalidCandidates, Meter, OpenAIModel
from reviewer.models import ChangeSet, ChangeSummary, FilePatch, Findings

FINDING = {
    "line_number": 4, "line_side": "RIGHT", "category": "logic_bug", "severity": "high",
    "issue_summary": "Empty input returns the wrong value.",
    "suggested_fix": "Return zero for an empty input.",
    "confidence": "high", "evidence": "The new branch returns minus one for empty inputs.",
}


def reply(value, *, finish_reason="stop"):
    return httpx.Response(200, json={
        "choices": [{"finish_reason": finish_reason, "message": {"content": json.dumps(value)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10},
    })


def test_transient_and_malformed_retries_are_metered(monkeypatch):
    monkeypatch.setattr("reviewer.retry.time.sleep", lambda _: None)
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.url.path == "/v1/chat/completions"
        assert body["response_format"]["json_schema"]["strict"]
        assert body["reasoning_effort"] == "low"
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        if len(calls) == 2:
            return reply({"findings": [dict(FINDING, line_number="4")]})
        assert "violated the schema" in body["messages"][0]["content"]
        return reply({"findings": [FINDING]})

    settings = Settings(llm_reasoning_effort="low")
    meter = Meter()
    with httpx.Client(
        base_url="https://provider.test/v1/", transport=httpx.MockTransport(handler),
    ) as client:
        result = OpenAIModel(client, settings).call("review", {}, Findings, meter)
    assert result.findings[0].line_number == 4
    assert (meter.requests, meter.input_tokens, meter.output_tokens, meter.unmetered) == (3, 200, 20, 1)


def test_length_retry_expands_gemini_output_budget_and_reduces_thinking():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return reply({}, finish_reason="length")
        return reply({"findings": []})

    settings = Settings(llm_model="gemini-3.1-flash-lite", llm_reasoning_effort="low")
    with httpx.Client(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        transport=httpx.MockTransport(handler),
    ) as client:
        result = OpenAIModel(client, settings).call("test", {}, Findings, Meter())
    assert result.findings == []
    assert calls[0]["reasoning_effort"] == "low"
    assert calls[1]["reasoning_effort"] == "minimal"
    assert calls[1]["max_completion_tokens"] > calls[0]["max_completion_tokens"]


def test_rejected_candidate_does_not_discard_valid_findings():
    def handler(request):
        return reply({"findings": [FINDING, dict(FINDING, line_number=99)]})

    def validate(result):
        result.findings = [finding for finding in result.findings if finding.line_number == 4]
        raise InvalidCandidates()

    meter = Meter()
    with httpx.Client(base_url="https://provider.test", transport=httpx.MockTransport(handler)) as client:
        result = OpenAIModel(client, Settings(llm_validation_attempts=2)).call(
            "Review", {}, Findings, meter, validate,
        )
    assert meter.requests == 2
    assert [finding.line_number for finding in result.findings] == [4]


def test_graph_continues_after_failed_stage_and_rejects_bad_anchors():
    calls = []

    def handler(request):
        body = json.loads(request.content)
        assert "reasoning_effort" not in body
        schema = body["response_format"]["json_schema"]["name"]
        instruction = body["messages"][0]["content"]
        calls.append(body)
        if schema == "ChangeSummary":
            return reply({"intent": "Handle empty input.", "scope": "Return value."})
        if schema == "Critique":
            candidates = json.loads(body["messages"][1]["content"])["candidates"]
            assert len(candidates) == 1
            return reply({"keep_ids": [0]})
        if "Allowed categories: security" in instruction:
            return httpx.Response(503)
        if "Allowed categories: missing_test" in instruction:
            return reply({"findings": []})
        if "Previous output was incomplete" not in instruction:
            return reply({"findings": [dict(FINDING, line_number=400)]})
        return reply({"findings": [FINDING, FINDING, dict(FINDING, confidence="low")]})

    file = FilePatch(file_path="a.py", patch="@@ -4 +4 @@\n-return 0\n+return -1")
    settings = Settings(http_attempts=1)
    with httpx.Client(
        base_url="https://provider.test/v1/", transport=httpx.MockTransport(handler),
    ) as client:
        result = Reviewer(OpenAIModel(client, settings), settings).review(
            ChangeSet(target="example", files=[file]),
        )
    assert result.status == "partial"
    assert [failure.stage for failure in result.failures] == ["security"]
    assert len(result.findings) == 1
    assert (result.findings[0].file_path, result.findings[0].line_number) == ("a.py", 4)
    assert len(calls) == 6


def test_critic_failure_preserves_other_chunk_and_summaries_roll_up():
    class Scripted:
        def call(self, instruction, data, schema, meter, validate=None):
            if schema is ChangeSummary:
                return schema(intent="Handle empty input.", scope="Return value.")
            if schema is Findings:
                return schema.model_validate_json(json.dumps({
                    "findings": [FINDING] if "Allowed categories: logic_bug" in instruction else [],
                }))
            if data["chunk"]["file_path"] == "a.py":
                request = httpx.Request("POST", "https://provider.test")
                httpx.Response(503, request=request).raise_for_status()
            return schema(keep_ids=[0])

    files = [
        FilePatch(file_path=path, patch="@@ -4 +4 @@\n-return 0\n+return -1") for path in ("a.py", "b.py")
    ]
    result = Reviewer(Scripted(), Settings()).review(ChangeSet(target="example", files=files))
    assert result.status == "partial"
    assert [comment.file_path for comment in result.findings] == ["b.py"]
    assert [(failure.stage, failure.file_path) for failure in result.failures] == [("critic", "a.py")]


def test_base_url_preserves_path_and_supports_anonymous_local_endpoint():
    with model_client(Settings(llm_base_url="http://localhost:8000/v1")) as client:
        request = client.build_request("POST", "chat/completions")
    assert str(request.url) == "http://localhost:8000/v1/chat/completions"
    assert "Authorization" not in request.headers


def test_gemini_key_is_used_when_openai_key_is_absent(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    assert Settings.from_env().llm_api_key.get_secret_value() == "gemini-test-key"


def test_quota_exhaustion_is_not_retried():
    response = httpx.Response(
        429,
        json={"error": {"type": "insufficient_quota", "code": "credit_balance_exhausted"}},
    )
    error = httpx.HTTPStatusError("quota", request=httpx.Request("POST", "https://provider.test"), response=response)
    from reviewer.retry import retry_delay
    assert retry_delay(error) is None


def test_provider_error_details_are_preserved_without_secrets():
    response = httpx.Response(
        404,
        json={"error": {"message": "Model is not available to this project", "code": "NOT_FOUND"}},
    )
    error = httpx.HTTPStatusError("missing", request=httpx.Request("POST", "https://provider.test"), response=response)
    from reviewer.retry import safe_error
    assert safe_error(error) == "HTTP 404: Model is not available to this project (NOT_FOUND)"


def test_critic_can_drop_unsubstantiated_candidates_from_a_complete_review():
    def handler(request):
        body = json.loads(request.content)
        schema = body["response_format"]["json_schema"]["name"]
        if schema == "ChangeSummary":
            return reply({"intent": "Change a return value.", "scope": "One branch."})
        if schema == "Critique":
            return reply({"keep_ids": []})
        instruction = body["messages"][0]["content"]
        return reply({"findings": [FINDING] if "Allowed categories: logic_bug" in instruction else []})

    file = FilePatch(file_path="a.py", patch="@@ -4 +4 @@\n-return 0\n+return -1")
    settings = Settings()
    with httpx.Client(
        base_url="https://provider.test/v1/", transport=httpx.MockTransport(handler),
    ) as client:
        result = Reviewer(OpenAIModel(client, settings), settings).review(
            ChangeSet(target="example", files=[file]),
        )
    assert result.status == "complete"
    assert not result.findings
    assert result.usage.requests == 5
