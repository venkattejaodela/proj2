import httpx

from reviewer.github import GitHubClient

HEAD = "a" * 40
BASE = "b" * 40
ENTRY = {"filename": "src/a.py", "status": "modified", "additions": 1, "deletions": 1}


def test_optional_import_not_found_does_not_drop_diff():
    def respond(request):
        if "/commits/" in request.url.path:
            return httpx.Response(200, json={"sha": HEAD, "parents": [], "files": [
                dict(ENTRY, filename="pkg/a.py", patch="@@ -1 +1 @@\n-old\n+Widget()")
            ]})
        assert request.url.params["ref"] == HEAD
        if request.url.path.endswith("/pkg/a.py"):
            return httpx.Response(200, text="from .widgets import Widget\nWidget()")
        assert request.url.path.endswith("/pkg/widgets.py")
        return httpx.Response(404, stream=httpx.ByteStream(b"missing"))

    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(respond)) as http:
        result = GitHubClient(http).fetch("org/repo", commit=HEAD, auto_python=True)
    assert not result.failures and list(result.source_context) == ["pkg/a.py"]


def test_recover_truncated_patch_from_pinned_snapshots():
    def handler(request):
        path, params = request.url.path, request.url.params
        if path.endswith("/commits/main"):
            return httpx.Response(200, json={
                "sha": HEAD, "parents": [{"sha": BASE}],
                "files": [dict(ENTRY, patch="@@ -1 +1 @@\n-old")],
            })
        assert path.endswith("/contents/src/a.py")
        return httpx.Response(200, text={BASE: "old\n", HEAD: "new\n"}[params["ref"]])

    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler)) as http:
        result = GitHubClient(http).fetch("org/repo", commit="main")
    assert result.revision == HEAD
    assert not result.failures
    assert "-old\n+new" in result.files[0].patch


def test_commit_paginates_with_pinned_sha_and_retains_first_page():
    def handler(request):
        if request.url.params["page"] == "1":
            assert request.url.path.endswith("/commits/main")
            return httpx.Response(
                200, headers={"Link": '<https://example.com/ignored>; rel="next"'},
                json={"sha": HEAD, "parents": [{"sha": BASE}],
                      "files": [dict(ENTRY, patch="@@ -1 +1 @@\n-old\n+new")]},
            )
        assert request.url.host == "api.github.com"
        assert request.url.path.endswith(f"/commits/{HEAD}")
        return httpx.Response(503)

    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler)) as http:
        result = GitHubClient(http, attempts=1).fetch("org/repo", commit="main")
    assert len(result.files) == 1
    assert "503" in result.failures[0].detail


def test_pr_diff_is_discarded_if_head_changes_during_pagination():
    revisions = iter([HEAD, "c" * 40])

    def handler(request):
        if request.url.path.endswith("/files"):
            return httpx.Response(200, json=[dict(ENTRY, patch="@@ -1 +1 @@\n-old\n+new")])
        return httpx.Response(200, json={
            "head": {"sha": next(revisions), "repo": {"full_name": "org/repo"}},
            "base": {"sha": BASE}, "changed_files": 1,
        })

    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler)) as http:
        result = GitHubClient(http).fetch("org/repo", pr=1)
    assert not result.files
    assert "changed during pagination" in result.failures[0].detail
