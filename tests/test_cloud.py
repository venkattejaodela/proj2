import httpx
import pytest
from fastapi.testclient import TestClient
from uuid import uuid4

from reviewer import api
from reviewer.models import Usage
import time


def wait(client, path):
    for _ in range(100):
        job = client.get(path).json()
        if job['status'] != 'running':
            return job
        time.sleep(.01)
    pytest.fail('job did not finish')


@pytest.fixture
def cloud(monkeypatch):
    owner = str(uuid4())
    monkeypatch.setenv("SUPABASE_OWNER_ID", owner)
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_example")
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    rows = []
    monkeypatch.setattr(api, "run_review", lambda *args: api.ReviewReport(
        target="a/b#1", revision=None, status="complete", chunks_total=1, files_with_chunks=1,
        skipped_files=[], findings=[], failures=[], usage=Usage()))

    def request(method, url, headers, **kwargs):
        assert headers["apikey"] == "sb_publishable_example"
        req = httpx.Request(method, url)
        if url.endswith("/auth/v1/user"):
            return httpx.Response(200, request=req, json={
                "id": owner if headers["Authorization"] == "Bearer valid" else str(uuid4())})
        assert headers["Authorization"] == "Bearer valid"
        if url.endswith("/rest/v1/rpc/check_review_history"):
            assert method == "POST" and kwargs["json"] == {}
            return httpx.Response(200, request=req, json=True)
        assert url.endswith("/rest/v1/review_history")
        if method == "POST":
            assert kwargs["json"]["owner_id"] == owner
            rows.append(kwargs["json"])
            return httpx.Response(201, request=req)
        assert kwargs["params"]["owner_id"] == "eq." + owner
        return httpx.Response(200, request=req, json=rows)

    monkeypatch.setattr(httpx, "request", request)
    return rows


def test_saved_findings_and_invalid_rows(cloud):
    import json
    from pathlib import Path

    sample = Path(api.__file__).with_name("web") / "sample.json"
    job = json.loads(sample.read_text(encoding="utf8"))
    job["id"] = str(uuid4())
    cloud.append({"job": job})
    with TestClient(api.create_app(), headers={"Authorization": "Bearer valid"}) as c:
        assert c.get("/reviews/" + job["id"]).json()["report"] == job["report"]
        cloud.insert(0, {"job": {"invalid": True}})
        response = c.get("/reviews")
        assert response.headers["X-Skipped-Reviews"] == "1"
        assert response.json()[0]["report"]["findings"] == job["report"]["findings"]
        assert c.get("/reviews/" + str(uuid4())).status_code == 502


def test_owner_and_history_after_restart(cloud):
    headers = {"Authorization": "Bearer valid"}
    with TestClient(api.create_app(), headers=headers) as c:
        assert c.get("/").status_code == 200
        assert c.get("/config").json() == {"key": "sb_publishable_example", "url": "https://example.supabase.co"}
        assert c.get("/reviews", headers={"Authorization": "Bearer wrong"}).status_code == 403
        path = c.post("/reviews", json={"repository": "a/b", "pr": 1}).headers["location"]
        job = wait(c, path)
        assert job["status"] == "complete"
        assert c.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 403
    with TestClient(api.create_app(), headers=headers) as c:
        assert c.get("/reviews").json() == [job]
        assert c.get(path).json() == job


def test_save_failure_keeps_report(cloud, monkeypatch):
    def fail(*args):
        raise RuntimeError("sensitive")
    monkeypatch.setattr(api.Cloud, "save", fail)
    with TestClient(api.create_app(), headers={"Authorization": "Bearer valid"}) as c:
        path = c.post("/reviews", json={"repository": "a/b", "pr": 1}).headers["location"]
        job = wait(c, path)
        assert job["report"] and "memory" in job["storage_warning"]
        assert not cloud


def test_reject_secret_key(cloud, monkeypatch):
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_secret_example")
    with pytest.raises(ValueError):
        api.create_app()


def test_probe_requires_owner_without_gemini(cloud, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    with TestClient(api.create_app()) as client:
        for token, expected in [("wrong", 403), ("valid", 200)]:
            response = client.post("/database/check", headers={"Authorization": "Bearer " + token})
            assert response.status_code == expected
        assert response.json() == {"verified": True}
        assert not cloud
