"""Single-worker, in-memory HTTP service for public GitHub reviews."""

import json
import logging
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from secrets import compare_digest
from threading import Lock
from pathlib import Path
from datetime import datetime, timezone
from typing import Callable, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .cli import github_client, model_client
from .cloud import Cloud
from .config import Settings
from .github import GitHubClient
from .graph import Reviewer
from .llm import OpenAIModel
from .models import ReviewReport
from .retry import RequestPacer, ReviewBudget, ReviewStopped, budget

LOG = logging.getLogger(__name__)
MAX_HISTORY = 20
REVIEW_SECONDS = 180


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repository: str = Field(pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_-]{0,38}/[a-zA-Z0-9_.-]{1,100}$")
    pr: int | None = Field(default=None, gt=0, le=2147483647)
    commit: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{40}$")

    @model_validator(mode="after")
    def validate_target(self):
        if self.repository.split("/")[1] in {".", ".."}:
            raise ValueError("Invalid repository name")
        if (self.pr is None) == (self.commit is None):
            raise ValueError("Supply exactly one PR number or full commit SHA")
        return self


class Job(BaseModel):
    stage: str | None = None
    requests_sent: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    storage_warning: str | None = None
    id: UUID
    target: Target
    status: Literal["running", "complete", "partial", "failed"]
    report: ReviewReport | None = None
    error: str | None = None


LIVE_BATCH_SIZE = 10


def restore_job(row: dict) -> Job:
    # JSON mode accepts serialized enum values while keeping strict field validation.
    job = Job.model_validate_json(json.dumps(row))
    if job.created_at.tzinfo is None:
        raise ValueError("Missing review timezone")
    return job


def live_settings(key: str) -> Settings:
    # No inherited provider URL, fallback credentials or private GitHub token.
    return Settings(
        llm_api_key=key, llm_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        llm_model="gemini-3.1-flash-lite", llm_reasoning_effort="low",
        llm_context_tokens=96000, llm_output_tokens=4500, llm_validation_attempts=2,
        http_attempts=2, http_timeout_seconds=45,
    )


def run_review(target: Target, key: str, pace: RequestPacer, progress: Callable[[str | None], None]) -> ReviewReport:
    settings = live_settings(key)
    with github_client(settings) as gh, model_client(settings) as llm:
        def track(request):
            pace(request)
            progress(None)

        llm.event_hooks["request"].append(track)
        api = GitHubClient(gh, settings.http_attempts)
        reviewer = Reviewer(OpenAIModel(llm, settings), settings, batched=True,
                            batch_size=LIVE_BATCH_SIZE, progress=progress)
        return reviewer.review(lambda: api.fetch(target.repository, pr=target.pr, commit=target.commit,
                                                  auto_python=True))


def authorize(credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
    token = os.getenv("REVIEW_API_TOKEN", "").strip()
    if len(token) < 32:
        raise HTTPException(503, "Set REVIEW_API_TOKEN to at least 32 random characters")
    if not credentials or not compare_digest(credentials.credentials.encode(), token.encode()):
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"})


def create_app() -> FastAPI:
    cloud = Cloud.configured()
    jobs: OrderedDict[UUID, Job] = OrderedDict()
    controls: dict[UUID, ReviewBudget] = {}
    lock = Lock()
    pace = RequestPacer(8)

    @asynccontextmanager
    async def lifespan(app):
        with ThreadPoolExecutor(max_workers=1) as pool:
            app.state.pool = pool
            try:
                yield
            finally:
                with lock:
                    for control in controls.values():
                        control.cancel.set()

    app = FastAPI(title="Agentic Code Reviewer", lifespan=lifespan)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/config")
    def config():
        return {"url": cloud.url, "key": cloud.publishable} if cloud else {}

    def access(credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
        if not cloud:
            authorize(credentials)
            return ""
        if not credentials:
            raise HTTPException(401, "Sign in to continue")
        cloud.verify(credentials.credentials)
        return credentials.credentials

    @app.post("/database/check")
    def check_database(jwt: str = Depends(access)):
        """Check owner read/write access without retaining a review or calling Gemini."""
        if not cloud:
            raise HTTPException(503, "Supabase is not configured")
        cloud.check(jwt)
        return {"verified": True}

    def execute(job: Job, key: str, jwt: str, control: ReviewBudget):
        def progress(stage: str | None):
            with lock:
                current = jobs[job.id]
                if control.cancel.is_set() and stage:
                    return
                update = {"stage": stage} if stage else {"requests_sent": current.requests_sent + 1}
                jobs[job.id] = current.model_copy(update=update)

        context = budget.set(control)
        try:
            report = run_review(job.target, key, pace, progress)
            result = Job(id=job.id, target=job.target, status=report.status, report=report,
                         requests_sent=report.usage.requests)
        except Exception as exc:
            LOG.error("Review %s failed (%s)", job.id, type(exc).__name__)
            result = Job(id=job.id, target=job.target, status="failed", error="Review failed")
        finally:
            budget.reset(context)
        with lock:
            controls.pop(job.id, None)
            result.requests_sent = jobs[job.id].requests_sent
        try:
            control.check()
        except ReviewStopped as exc:
            result.error = str(exc)
            result.status = "partial" if result.report and result.report.status != "failed" else "failed"
            if result.report:
                result.report.status = result.status
        result.created_at = job.created_at
        if cloud:
            progress("Saving review")
            try:
                cloud.save(jwt, result.model_dump(mode="json"))
            except Exception as exc:
                LOG.warning("Storage unavailable for %s (%s)", job.id, type(exc).__name__)
                result.storage_warning = "Cloud save failed. This review is available in memory only."
        with lock:
            jobs[job.id] = result

    @app.post("/reviews", status_code=202)
    def submit(target: Target, response: Response, jwt: str = Depends(access)) -> Job:
        """Start a public GitHub review. Poll the Location URL for results."""
        key = os.getenv("GEMINI_API_KEY", "").strip()
        if not key:
            raise HTTPException(503, "GEMINI_API_KEY is missing")
        with lock:
            if any(job.status == "running" for job in jobs.values()):
                raise HTTPException(429, "Review in progress", headers={"Retry-After": "15"})
            job = Job(id=uuid4(), target=target, status="running", stage="Fetching GitHub diff")
            control = ReviewBudget(REVIEW_SECONDS)
            app.state.pool.submit(execute, job, key, jwt, control)
            controls[job.id] = control
            jobs[job.id] = job
            if len(jobs) > MAX_HISTORY:
                jobs.popitem(last=False)
        response.headers["Location"] = f"/reviews/{job.id}"
        return job

    @app.post("/reviews/{job_id}/stop", dependencies=[Depends(access)])
    def stop(job_id: UUID) -> Job:
        with lock:
            if job_id not in jobs:
                raise HTTPException(404, "Unknown review")
            if job_id in controls:
                controls[job_id].cancel.set()
                jobs[job_id] = jobs[job_id].model_copy(update={"stage": "Stopping"})
            return jobs[job_id]

    @app.get("/reviews")
    def history(response: Response, jwt: str = Depends(access)) -> list[Job]:
        response.headers["Cache-Control"] = "no-store"
        with lock:
            recent = dict(jobs)
        if cloud:
            skipped = 0
            for row in cloud.history(jwt, MAX_HISTORY):
                try:
                    saved = restore_job(row)
                except (ValueError, TypeError):
                    skipped += 1
                    continue
                recent.setdefault(saved.id, saved)
            if skipped:
                LOG.warning("Could not decode %d saved reviews", skipped)
                response.headers["X-Skipped-Reviews"] = str(skipped)
        return sorted(recent.values(), key=lambda j: j.created_at, reverse=True)[:MAX_HISTORY]

    @app.get("/reviews/{job_id}")
    def result(job_id: UUID, response: Response, jwt: str = Depends(access)) -> Job:
        response.headers["Cache-Control"] = "no-store"
        with lock:
            if job_id in jobs:
                return jobs[job_id]
        if cloud:
            rows = cloud.history(jwt, 1, job_id)
            if rows:
                try:
                    return restore_job(rows[0])
                except (ValueError, TypeError):
                    raise HTTPException(502, "Saved review could not be decoded") from None
        raise HTTPException(404, "Unknown or expired review")

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("web"), html=True), name="dashboard")
    return app


app = create_app()
