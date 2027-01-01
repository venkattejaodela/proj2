import time
from threading import Event
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from reviewer import api
from reviewer.models import ReviewReport, Usage

TARGET = {"repository": "owner/project", "pr": 1}
SHA = "a" * 40


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REVIEW_API_TOKEN", "x" * 40)
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    with TestClient(api.create_app(), headers={"Authorization": "Bearer " + "x" * 40}) as client:
        yield client


def wait(client, path):
    for _ in range(200):
        response = client.get(path)
        assert response.status_code == 200
        if response.json()["status"] != "running":
            return response.json()
        time.sleep(0.01)
    pytest.fail("Job did not finish")


def test_auth(client, monkeypatch):
    assert client.get("/health").json() == {"status": "ok"}
    assert "/reviews" in client.get("/openapi.json").json()["paths"]
    assert client.get(f"/reviews/{uuid4()}").status_code == 404
    monkeypatch.delenv("GEMINI_API_KEY")
    assert client.post("/reviews", json=TARGET).status_code == 503
    client.headers.clear()
    assert client.post("/reviews", json=TARGET).status_code == 401
    assert client.get(f"/reviews/{uuid4()}").status_code == 401
    monkeypatch.delenv("REVIEW_API_TOKEN")
    assert client.post("/reviews", json=TARGET).status_code == 503


@pytest.mark.parametrize("change", [
    {"pr": None}, {"pr": True}, {"commit": SHA}, {"pr": 0}, {"pr": None, "commit": "main"},
    {"repository": "x/.."}, {"repository": "https://example.org"}, {"endpoint": "other"},
])
def test_validation(client, change):
    assert client.post("/reviews", json=TARGET | change).status_code == 422


@pytest.mark.parametrize("status", ["complete", "partial", "failed"])
def test_job(client, monkeypatch, status):
    release = Event()
    ready = Event()

    def review(target, key, pace, progress):
        progress("Checking security")
        progress(None)
        ready.set()
        assert target.pr == 1 and key == "fake"
        assert release.wait(5)
        return ReviewReport(target="owner/project#1", revision=SHA, status=status, chunks_total=1,
                            files_with_chunks=1, skipped_files=[], findings=[], failures=[], usage=Usage())

    monkeypatch.setattr(api, "run_review", review)
    response = client.post("/reviews", json=TARGET)
    assert response.status_code == 202
    assert ready.wait(3)
    running = client.get(response.headers["location"]).json()
    assert running["stage"] == "Checking security" and running["requests_sent"] == 1
    assert client.post("/reviews", json=TARGET).status_code == 429
    release.set()
    assert wait(client, response.headers["location"])["report"]["status"] == status


def test_worker_error(client, monkeypatch):
    def fail(*args):
        raise RuntimeError("private details")

    monkeypatch.setattr(api, "run_review", fail)
    path = client.post("/reviews", json=TARGET).headers["location"]
    job = wait(client, path)
    assert job["status"] == "failed" and "private details" not in str(job)


@pytest.mark.parametrize("cancel", [True, False])
def test_review_budget(client, monkeypatch, cancel):
    from reviewer.retry import retry_http, ReviewStopped

    monkeypatch.setattr(api, "REVIEW_SECONDS", 180 if cancel else 0)
    ready = Event()

    def review(*args):
        ready.set()
        with pytest.raises(ReviewStopped):
            api.budget.get().check(10)
        with pytest.raises(ReviewStopped):
            retry_http(lambda: pytest.fail("request after deadline"), 2)
        return ReviewReport(target="a/b#1", revision=SHA, status="complete", chunks_total=1,
                            files_with_chunks=1, skipped_files=[], findings=[], failures=[], usage=Usage())

    monkeypatch.setattr(api, "run_review", review)
    path = client.post("/reviews", json=TARGET).headers["location"]
    assert ready.wait(3)
    if cancel:
        assert client.post(path + "/stop").status_code == 200
    result = wait(client, path)
    assert result["status"] == result["report"]["status"] == "partial"
    assert result["error"] == ("Stopped by user" if cancel else "Review time limit reached")


def test_commit_ingestion(client, monkeypatch):
    def send(request):
        assert str(request.url).startswith(f"https://api.github.com/repos/owner/project/commits/{SHA}")
        assert "authorization" not in request.headers
        return httpx.Response(200, request=request, json={"sha": SHA, "files": [], "parents": []})

    monkeypatch.setenv("GITHUB_TOKEN", "private")
    original = api.github_client

    def github(settings):
        with original(settings) as gh:
            return httpx.Client(base_url=gh.base_url, headers=gh.headers, transport=httpx.MockTransport(send))

    monkeypatch.setattr(api, "github_client", github)
    path = client.post("/reviews", json={"repository": "owner/project", "commit": SHA}).headers["location"]
    assert wait(client, path)["report"]["revision"] == SHA
