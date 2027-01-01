"""Single-owner Supabase Auth and PostgREST access with the user's own JWT."""

import os
import re
from dataclasses import dataclass
from uuid import UUID

import httpx
from fastapi import HTTPException


@dataclass(frozen=True)
class Cloud:
    url: str
    publishable: str
    owner: UUID

    @classmethod
    def configured(cls):
        url, key, owner = (os.getenv("SUPABASE_" + name, "").strip() for name in
                           ("URL", "PUBLISHABLE_KEY", "OWNER_ID"))
        if not any((url, key, owner)):
            return None
        if not re.fullmatch(r"https://[a-z0-9-]+\.supabase\.co/?", url) or not key.startswith("sb_publishable_"):
            raise ValueError("Set the Supabase project URL and sb_publishable_ key")
        return cls(url.rstrip("/"), key, UUID(owner))

    def request(self, jwt: str, method: str, path: str, **options):
        try:
            response = httpx.request(method, self.url + path, timeout=10, headers={
                "apikey": self.publishable, "Authorization": "Bearer " + jwt,
            }, **options)
            if response.status_code == 401:
                raise HTTPException(401, "Session expired. Sign in again.")
            response.raise_for_status()
            return response.json() if response.content else None
        except (ValueError, httpx.HTTPError):
            raise HTTPException(503, "Supabase unavailable. Check project settings and migration.") from None

    def verify(self, jwt: str):
        user = self.request(jwt, "GET", "/auth/v1/user")
        if not isinstance(user, dict) or user.get("id") != str(self.owner):
            raise HTTPException(403, "This account cannot use this reviewer")

    def save(self, jwt: str, job: dict):
        self.request(jwt, "POST", "/rest/v1/review_history", json={
            "id": job["id"], "owner_id": str(self.owner), "job": job,
        })

    def check(self, jwt: str):
        result = self.request(jwt, "POST", "/rest/v1/rpc/check_review_history", json={})
        if result is not True:
            raise HTTPException(503, "Supabase could not verify review history")

    def history(self, jwt: str, limit: int, job_id: UUID | None = None):
        params = {"select": "job", "order": "created_at.desc", "limit": str(limit),
                  "owner_id": f"eq.{self.owner}"}
        if job_id:
            params["id"] = f"eq.{job_id}"
        return [row["job"] for row in self.request(jwt, "GET", "/rest/v1/review_history", params=params)]
