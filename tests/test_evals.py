import json
from pathlib import Path

import httpx

from evals.run import REPORTS, load_cases, load_snapshot, main
from evals.scoring import score
from reviewer.config import Settings
from reviewer.context import ReviewContext
from reviewer.diff import chunk_file
from reviewer.graph import Reviewer
from reviewer.llm import OpenAIModel
from reviewer.models import Category, ChangeSummary, ReviewComment, ReviewReport, Severity, Usage
from reviewer.python_checks import check_python_sources

DATASET = Path(__file__).resolve().parents[1] / "evals" / "sample.json"


def test_pinned_context_includes_binding_cleanup_and_replacement_evidence():
    cases = load_cases(DATASET)
    requests = [
        (cases[0], "src/_pytest/python.py", 855, "FixtureRequest.instance", "__self__"),
        (cases[1], "src/_pytest/python.py", 1763, "TestCaseFunction.teardown", "self._obj = None"),
    ]
    for case, path, line, symbol, text in requests:
        snapshot = load_snapshot(DATASET.parent, case)
        chunks = [chunk for i, file in enumerate(snapshot.files) for chunk in chunk_file(file, i, 6000)]
        anchor = next(i for i, c in enumerate(chunks) if c.file_path == path and c.has_anchor("RIGHT", line))
        evidence = ReviewContext(chunks, snapshot.source_context).evidence(anchor)
        assert any(item.get("symbol") == symbol and text in item["source"] for item in evidence)

    snapshot = load_snapshot(DATASET.parent, cases[2])
    chunks = [chunk for i, file in enumerate(snapshot.files) for chunk in chunk_file(file, i, 6000)]
    anchor = next(i for i, c in enumerate(chunks) if c.file_path == "testing/test_unittest.py"
                  and c.has_anchor("RIGHT", 221))
    evidence = ReviewContext(chunks, snapshot.source_context).evidence(anchor)
    new_code = [line.text for line in chunks[anchor].lines if line.kind != "-"]
    new_code.extend(
        line for item in evidence for line in item.get("diff", "").splitlines()
        if not line.startswith("-")
    )
    assert any('assert not hasattr(obj, "an_expensive_obj")' in line for line in new_code)
    assert any("pytester.runpytest()" in line for line in new_code)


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


def test_live_context_finds_receiver_without_preloading_benchmark_sources():
    from reviewer.github import GitHubClient

    case = load_cases(DATASET)[0]
    changes = load_snapshot(DATASET.parent, case)
    sources = changes.source_context
    changes.source_context = {}
    chunks = [chunk for i, f in enumerate(changes.files) for chunk in chunk_file(f, i, 6000)]
    assert not check_python_sources(chunks, {})

    def respond(request):
        assert request.url.params["ref"] == case.commit_sha
        path = request.url.path.split("/contents/")[1]
        return httpx.Response(200, text=sources[path]) if path in sources else httpx.Response(404)

    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(respond)) as http:
        GitHubClient(http).python_context(changes, case.repository, case.commit_sha)
    assert "src/_pytest/fixtures.py" in changes.source_context
    assert any(case.bugs[0].matches(f) for f in check_python_sources(chunks, changes.source_context))


def test_python_source_checks_match_both_bugs_through_the_reviewer():
    class EmptyModel:
        def call(self, instruction, data, schema, meter, validate=None):
            if schema is ChangeSummary:
                return schema(intent="Review test fixtures.", scope="Changed fixture handling.")
            return schema(findings=[])

    cases = load_cases(DATASET)
    reviewer = Reviewer(EmptyModel(), Settings())
    reports = {
        case.case_id: reviewer.review(load_snapshot(DATASET.parent, case))
        for case in cases
    }
    metrics = score(cases, reports)
    assert metrics.complete_reviews == 3
    assert metrics.true_positives == 2
    assert metrics.false_positives == 0


def test_python_source_checks_respect_fixed_lookup_and_teardown():
    cases = load_cases(DATASET)
    fixes = [
        ("src/_pytest/fixtures.py", 'getattr(function, "__self__", None)', "self._pyfuncitem.instance"),
        ("src/_pytest/unittest.py", "self._obj = None", "self._obj = None\n        self._instance = None"),
    ]
    for case, (path, before, after) in zip(cases[:2], fixes, strict=True):
        changes = load_snapshot(DATASET.parent, case)
        chunks = [chunk for i, file in enumerate(changes.files) for chunk in chunk_file(file, i, 6000)]
        source = changes.source_context
        assert before in source[path]
        fixed = {**source, path: source[path].replace(before, after)}
        assert check_python_sources(chunks, source)
        assert check_python_sources(chunks, fixed) == []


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


def test_expired_budget_preserves_static_findings():
    from reviewer.retry import ReviewBudget, budget

    snapshot = load_snapshot(DATASET.parent, load_cases(DATASET)[0])
    settings = Settings()
    token = budget.set(ReviewBudget(0))
    try:
        def unexpected(request):
            raise AssertionError("unexpected call")

        with httpx.Client(transport=httpx.MockTransport(unexpected)) as client:
            report = Reviewer(OpenAIModel(client, settings), settings, batched=True).review(snapshot)
    finally:
        budget.reset(token)
    assert report.status != "complete" and report.usage.requests == 0
    assert any(f.line_number == 855 for f in report.findings)
    assert any("time limit" in f.detail for f in report.failures)


def test_batched_review_covers_the_same_chunks_with_fewer_requests():
    from reviewer.api import LIVE_BATCH_SIZE, live_settings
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
        live = live_settings("offline")
        fast = [Reviewer(OpenAIModel(client, live), live, batched=True, batch_size=LIVE_BATCH_SIZE)
                .review(snapshot) for snapshot in snapshots]
    for old, new in zip(batched, fast, strict=True):
        print(old.target, old.chunks_total, old.usage.requests, new.usage.requests)
        assert new.status == "complete"
        assert new.chunks_total == old.chunks_total
        assert new.findings == old.findings
        assert new.usage.requests < old.usage.requests
    for before, after in zip(original, batched, strict=True):
        assert after.status == before.status == "complete"
        assert after.chunks_total == before.chunks_total
        assert after.usage.requests < before.usage.requests
    assert sum(report.usage.requests for report in batched) < 0.6 * sum(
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

def test_generated_test_import_requires_local_import_and_execution():
    from reviewer.python_checks import filter_relocated_import_claims

    snapshot = load_snapshot(DATASET.parent, load_cases(DATASET)[2])
    file = next(f for f in snapshot.files if f.file_path == "testing/test_unittest.py")
    warning = ReviewComment(
        file_path=file.file_path, line_number=2, line_side="LEFT", category=Category.TEST,
        severity=Severity.MEDIUM, issue_summary="Removing import gc breaks the test.",
        suggested_fix="Restore the import.",
    )
    assert filter_relocated_import_claims([warning], [file]) == []
    for before, after in [
        ("+        import gc", "+        import other"),
        ("+    result = pytester.runpytest()", "+    result = pytester.noop()"),
        ("+    result = pytester.runpytest()", "+    result = pytester.runpytest(gc.DEBUG_STATS)"),
    ]:
        changed = file.model_copy(update={"patch": file.patch.replace(before, after)})
        assert filter_relocated_import_claims([warning], [changed]) == [warning]
