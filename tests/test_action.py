import json

import httpx
import pytest

from reviewer.action import MARKER, main, publish, render
from reviewer.github import GitHubClient
from reviewer.models import Category, ReviewComment, ReviewReport, Severity, Usage


def report():
    return ReviewReport(target="a/b#1", revision="abc", status="complete", chunks_total=1,
                        files_with_chunks=1, skipped_files=[], findings=[], failures=[], usage=Usage())


@pytest.mark.parametrize("bot,sha,method", [(False, "abc", "POST"), (True, "abc", "PATCH"),
                                           (True, "def", None)])
def test_publish(bot, sha, method):
    writes = []

    def handle(request):
        if request.method != "GET":
            writes.append(request.method)
            suffix = "/issues/comments/42" if bot else "/issues/1/comments"
            assert request.url.path == "/repos/a/b" + suffix
            assert json.loads(request.content)["body"].startswith(MARKER)
            return httpx.Response(200)
        if request.url.path.endswith("/comments"):
            login = "github-actions[bot]" if bot else "someone"
            return httpx.Response(200, json=[{"id": 42, "user": {"login": login}, "body": MARKER}])
        return httpx.Response(200, json={"state": "open", "draft": False, "head": {"sha": sha}})

    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handle)) as client:
        assert publish(GitHubClient(client), "/repos/a/b", 1, "abc", report()) == bool(method)
    assert writes == ([method] if method else [])


def test_incomplete_and_untrusted_content():
    result = report()
    result.status = "partial"
    assert "No findings" not in render(result, "abc")
    item = ReviewComment(file_path="a.py", line_number=7, line_side="RIGHT",
                         category=Category.LOGIC, severity=Severity.HIGH,
                         issue_summary="</pre>@team", suggested_fix="check " * 90)
    result.findings = [item] * 100
    body = render(result, "abc")
    assert "a.py:7" in body and "incomplete" in body and "omitted" in body
    assert "@team" not in body and "&lt;/pre&gt;" in body


def test_no_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="GEMINI_API_KEY"):
        main()


@pytest.mark.parametrize("field,value", [
    ("draft", True), ("state", "closed"), ("base", {"ref": "other"}),
    ("user", {"type": "Bot"}), ("head", {"sha": "abc", "repo": {"full_name": "fork/b"}}),
    ("head", {"sha": "old", "repo": {"full_name": "a/b"}}),
])
def test_ineligible_pr_stops_before_review(monkeypatch, field, value):
    from reviewer import action

    pr = {"state": "open", "draft": False, "base": {"ref": "main"}, "user": {"type": "User"},
          "head": {"sha": "abc", "repo": {"full_name": "a/b"}}}
    pr[field] = value
    for key, setting in {"GEMINI_API_KEY": "placeholder", "GITHUB_REPOSITORY": "a/b",
                         "PR_NUMBER": "1", "PR_HEAD": "abc"}.items():
        monkeypatch.setenv(key, setting)
    monkeypatch.setattr(action, "github_client", lambda settings: httpx.Client())
    monkeypatch.setattr(action, "model_client", lambda settings: httpx.Client())
    monkeypatch.setattr(GitHubClient, "request", lambda self, path: httpx.Response(200, json=pr))
    monkeypatch.setattr(GitHubClient, "fetch", lambda *a, **kw: pytest.fail("unexpected diff"))
    assert main() == 0
