import json
from pathlib import Path

import httpx

from evals.run import REPORTS, load_cases, load_snapshot, main
from evals.scoring import score
from reviewer.config import Settings
from reviewer.graph import Reviewer
from reviewer.llm import OpenAIModel
from reviewer.models import Category, ReviewComment, ReviewReport, Severity, Usage

DATASET = Path(__file__).resolve().parents[1] / "evals" / "sample.json"


def sample_reports(cases):
    reports = {}
    for case in cases:
        snapshot = load_snapshot(DATASET.parent, case)
        findings = []
        if case.case_id == "pytest-xunit-staticmethod":
            findings.append(ReviewComment(
                file_path="src/_pytest/python.py", line_number=855, line_side="RIGHT",
                category=Category.LOGIC, severity=Severity.HIGH,
                issue_summary="A staticmethod reaches setup_method with a None instance.",
                suggested_fix="Preserve the class instance for hook resolution.",
            ))
        if case.kind == "clean":
            findings.append(ReviewComment(
                file_path="src/_pytest/unittest.py", line_number=226, line_side="RIGHT",
                category=Category.LOGIC, severity=Severity.LOW,
                issue_summary="Scripted false alarm used to verify scoring.",
                suggested_fix="No change needed.",
            ))
        reports[case.case_id] = ReviewReport(
            target=case.target, revision=case.commit_sha, status="complete",
            chunks_total=len(snapshot.files), files_with_chunks=len(snapshot.files),
            skipped_files=[], findings=findings, failures=[], usage=Usage(),
        )
    return reports


def test_offline_report_scoring_measures_bugs_and_clean_alarms(tmp_path, capsys):
    cases = load_cases(DATASET)
    reports = sample_reports(cases)
    path = tmp_path / "scripted.json"
    path.write_bytes(REPORTS.dump_json(reports))
    assert main([str(DATASET), "--reports", str(path)]) == 0
    output = capsys.readouterr().out
    assert '"bug_catch_rate": 0.5' in output
    assert '"false_alarm_rate": 1.0' in output
    metrics = score(cases, reports)
    assert metrics.true_positives == 1
    assert metrics.false_positives == 1


def test_incomplete_clean_report_does_not_count_as_a_clean_success():
    cases = load_cases(DATASET)
    reports = sample_reports(cases)
    key = "pytest-unittest-retention-fix"
    reports[key] = reports[key].model_copy(update={"status": "failed", "findings": []})
    metrics = score(cases, reports)
    assert metrics.resolved_clean_cases == 0
    assert metrics.false_alarm_rate is None
    assert metrics.failed_reviews == 1


def test_batched_review_covers_the_same_chunks_with_fewer_requests():
    summary = {"intent": "Change fixture handling.", "scope": "Fixture lifecycle."}

    def respond(request):
        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        data = json.loads(body["messages"][1]["content"])
        response = {"findings": []} if name == "Findings" else summary
        if name in {"BatchSummaries", "BatchFindings"}:
            entry = summary if name == "BatchSummaries" else {"findings": []}
            response = {
                "results": [{"chunk_id": item["chunk"]["chunk_id"], **entry} for item in data["items"]]
            }
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        })

    settings = Settings()
    cases = load_cases(DATASET)
    snapshots = [load_snapshot(DATASET.parent, case) for case in cases]
    with httpx.Client(base_url="https://provider.test", transport=httpx.MockTransport(respond)) as client:
        model = OpenAIModel(client, settings)
        original = [Reviewer(model, settings).review(snapshot) for snapshot in snapshots]
        batched = [Reviewer(model, settings, batched=True).review(snapshot) for snapshot in snapshots]
    for before, after in zip(original, batched, strict=True):
        assert after.status == before.status == "complete"
        assert after.chunks_total == before.chunks_total
        assert after.usage.requests < before.usage.requests
    assert sum(report.usage.requests for report in batched) < 0.5 * sum(
        report.usage.requests for report in original
    )


def test_quota_resume_and_invalid_batches_complete_all_cases(monkeypatch, tmp_path, capsys):
    requests = []
    fail_with_quota = True

    def respond(request):
        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        data = json.loads(body["messages"][1]["content"])
        requests.append((name, data))
        if fail_with_quota and len(requests) == 2:
            return httpx.Response(429)
        summary = {"intent": "Change handling.", "scope": "Fixture lifecycle."}
        if name == "BatchSummaries":
            result = {"results": [
                {"chunk_id": item["chunk"]["chunk_id"], **summary} for item in data["items"]
            ]}
        elif name == "BatchFindings":
            result = {"results": []}
        elif name == "Findings":
            result = {"findings": []}
        else:
            result = summary
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        })

    monkeypatch.setattr("evals.run.model_client", lambda settings: httpx.Client(
        base_url="https://provider.test", transport=httpx.MockTransport(respond),
    ))
    monkeypatch.setenv("HTTP_ATTEMPTS", "1")
    monkeypatch.setenv("LLM_VALIDATION_ATTEMPTS", "1")
    output = tmp_path / "report.json"
    args = [str(DATASET), "--batched", "--checkpoint", str(tmp_path / "cache.sqlite"),
            "--write-reports", str(output)]
    assert main(args) == 2
    assert "HTTP 429" in capsys.readouterr().err
    first_request, blocked_request = requests
    fail_with_quota = False
    assert main(args) == 0
    assert requests[2] == blocked_request
    assert first_request not in requests[2:]
    assert {report.status for report in REPORTS.validate_json(output.read_bytes()).values()} == {"complete"}
