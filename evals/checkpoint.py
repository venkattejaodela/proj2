"""Persist validated model calls so a benchmark can span quota windows."""

import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict
from hashlib import sha256

import httpx

from reviewer.config import Settings
from reviewer.diff import json_text
from reviewer.llm import GUARD, T, Meter, ModelError, ReviewModel


class BenchmarkPaused(RuntimeError):
    pass


class RequestPacer:
    def __init__(self, requests_per_minute: int):
        self.interval = 60 / requests_per_minute
        self.next_request = 0.0

    def __call__(self, request: httpx.Request) -> None:
        delay = self.next_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_request = time.monotonic() + self.interval


class CheckpointModel:
    def __init__(self, model: ReviewModel, database: sqlite3.Connection, settings: Settings):
        self.model = model
        self.database = database
        self.config = (
            settings.llm_base_url, settings.llm_model, settings.llm_reasoning_effort,
            settings.llm_output_tokens, settings.llm_validation_attempts, GUARD,
        )
        database.execute(
            "CREATE TABLE IF NOT EXISTS responses "
            "(key TEXT PRIMARY KEY, result TEXT, usage TEXT NOT NULL)"
        )

    def call(
        self, instruction: str, data: dict, schema: type[T], meter: Meter,
        validate: Callable[[T], None] | None = None,
    ) -> T:
        key = sha256(json_text([
            self.config, instruction, data, schema.model_json_schema(),
        ]).encode("utf-8")).hexdigest()
        row = self.database.execute(
            "SELECT result, usage FROM responses WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            usage = Meter()
            try:
                result = self.model.call(instruction, data, schema, usage, validate)
            except httpx.HTTPStatusError as error:
                raise BenchmarkPaused(f"provider returned HTTP {error.response.status_code}") from error
            except httpx.HTTPError as error:
                raise BenchmarkPaused(f"provider request failed ({type(error).__name__})") from error
            except ModelError as error:
                if len(data.get("items", [])) <= 1:
                    raise BenchmarkPaused(str(error)) from error
                self._save(key, None, asdict(usage))
                self._add_usage(meter, asdict(usage))
                raise
            self._save(key, result.model_dump_json(), asdict(usage))
            self._add_usage(meter, asdict(usage))
            return result

        payload, usage_json = row
        self._add_usage(meter, json.loads(usage_json))
        if payload is None:
            raise ModelError("Saved batch failed validation and will be split")
        result = schema.model_validate_json(payload)
        if validate is not None:
            validate(result)
        return result

    def _save(self, key: str, payload: str | None, usage: dict) -> None:
        with self.database:
            self.database.execute(
                "INSERT OR REPLACE INTO responses VALUES (?, ?, ?)",
                (key, payload, json_text(usage)),
            )

    @staticmethod
    def _add_usage(meter: Meter, usage: dict) -> None:
        for field, amount in usage.items():
            setattr(meter, field, getattr(meter, field) + amount)
