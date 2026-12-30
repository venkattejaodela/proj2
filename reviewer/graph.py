"""LangGraph nodes and per-review failure isolation."""

import logging
import re
from collections import defaultdict
from collections.abc import Callable
from typing import TypedDict

import httpx
from langgraph.graph import END, START, StateGraph

from . import prompts
from .config import Settings
from .diff import PatchError, chunk_file, size
from .llm import Meter, ModelError, ReviewModel
from .models import (
    Candidate, ChangeSet, ChangeSummary, Critique, DiffChunk, Failure,
    Findings, ReviewComment, ReviewReport, Severity,
)
from .retry import safe_error

LOG = logging.getLogger(__name__)
MODEL_FAILURES = (httpx.HTTPError, ModelError)
SEVERITY_ORDER = {value: index for index, value in enumerate(Severity)}
TEST_PATH = re.compile(r"(^|/)(tests?|specs?)(/|_)|[_.](test|spec)\.", re.IGNORECASE)


class State(TypedDict, total=False):
    source: Callable[[], ChangeSet]
    changes: ChangeSet
    chunks: list[DiffChunk]
    summaries: dict[str, ChangeSummary]
    overall_summary: ChangeSummary | None
    changed_test_context: list[dict]
    candidates: dict[str, list[Candidate]]
    comments: list[ReviewComment]
    failures: list[Failure]
    successful_passes: int
    meter: Meter
    report: ReviewReport


def record(failures: list[Failure], failure: Failure) -> None:
    LOG.warning("%s failed (file=%r chunk=%s): %s",
                failure.stage, failure.file_path, failure.chunk_id, failure.detail)
    failures.append(failure)


def clip(value: str, budget: int) -> str:
    low, high = 0, min(len(value), budget)
    while low < high:
        middle = (low + high + 1) // 2
        if size(value[:middle]) <= budget:
            low = middle
        else:
            high = middle - 1
    return value[:low]


def fingerprint(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\w+", text.casefold()))


class Reviewer:
    def __init__(self, model: ReviewModel, settings: Settings):
        self.model = model
        self.settings = settings
        self.chunk_budget = min(6000, settings.llm_context_tokens - settings.llm_output_tokens - 7000)
        graph = StateGraph(State)
        graph.add_node("ingest", self._ingest)
        graph.add_node("understand", self._understand)
        graph.add_node("security", self._pass_node("security"))
        graph.add_node("correctness", self._pass_node("correctness"))
        graph.add_node("tests", self._pass_node("tests"))
        graph.add_node("critic", self._critic)
        graph.add_node("finalize", self._finalize)
        for upstream, downstream in zip(
            (START, "ingest", "understand", "security", "correctness", "tests", "critic", "finalize"),
            ("ingest", "understand", "security", "correctness", "tests", "critic", "finalize", END),
        ):
            graph.add_edge(upstream, downstream)
        self.graph = graph.compile()

    def review(self, source: ChangeSet | Callable[[], ChangeSet]) -> ReviewReport:
        load = (lambda: source) if isinstance(source, ChangeSet) else source
        return self.graph.invoke({"source": load, "meter": Meter()})["report"]

    def _ingest(self, state: State) -> dict:
        changes = state["source"]()
        failures: list[Failure] = []
        for failure in changes.failures:
            record(failures, failure)
        chunks = []
        for index, file in enumerate(changes.files):
            try:
                chunks.extend(chunk_file(file, index, self.chunk_budget))
            except PatchError:
                record(failures, Failure(
                    stage="chunking", file_path=file.file_path,
                    detail="Invalid patch or source metadata exceeded the chunk budget",
                ))
        return {"changes": changes, "chunks": chunks, "failures": failures}

    def _understand(self, state: State) -> dict:
        summaries = {}
        failures = list(state["failures"])
        test_context = []
        test_size = 0
        observations = []
        for chunk in state["chunks"]:
            try:
                summary = self.model.call(
                    prompts.SUMMARY, {"chunk": chunk.model_dump()}, ChangeSummary, state["meter"],
                )
                summaries[chunk.chunk_id] = summary
                observations.append({
                    "path": clip(chunk.file_path, 110),
                    "intent": clip(summary.intent, 170), "scope": clip(summary.scope, 170),
                })
            except MODEL_FAILURES as error:
                self._record_model(failures, "understand", chunk, error)
                summary = None
            if TEST_PATH.search(chunk.file_path) and summary:
                entry = {"path": clip(chunk.file_path, 150), "scope": clip(summary.scope, 200)}
                weight = size(entry) + 1
                if test_size + weight <= 900:
                    test_context.append(entry)
                    test_size += weight
        overall = (
            next(iter(summaries.values())) if len(summaries) == 1
            else self._rollup(observations, state["meter"], failures)
        )
        return {"summaries": summaries, "overall_summary": overall,
                "changed_test_context": test_context, "failures": failures}

    def _rollup(self, observations: list[dict], meter: Meter, failures: list[Failure]) -> ChangeSummary | None:
        latest = None
        while len(observations) > 1:
            reduced = []
            for start in range(0, len(observations), 8):
                group = observations[start:start + 8]
                try:
                    latest = self.model.call(prompts.ROLLUP, {"observations": group}, ChangeSummary, meter)
                    reduced.append({"intent": clip(latest.intent, 170), "scope": clip(latest.scope, 170)})
                except MODEL_FAILURES as error:
                    self._record_model(failures, "understand_rollup", None, error)
            observations = reduced
        return latest if observations else None

    def _pass_node(self, stage: str) -> Callable[[State], dict]:
        allowed, focus = prompts.PASSES[stage]
        instruction = f"{prompts.REVIEW} {focus} Allowed categories: {', '.join(allowed)}."

        def run(state: State) -> dict:
            failures = list(state["failures"])
            candidates = defaultdict(list, {
                key: list(value) for key, value in state.get("candidates", {}).items()
            })
            successes = state.get("successful_passes", 0)
            chunks = state["chunks"]
            for index, chunk in enumerate(chunks):
                def validate(result: Findings) -> None:
                    for finding in result.findings:
                        if finding.category not in allowed or not chunk.has_anchor(
                            finding.line_side, finding.line_number
                        ):
                            raise ValueError("Finding category or anchor is outside the requested scope")

                context = []
                for neighbor in chunks[max(0, index - 1):index + 2]:
                    summary = state["summaries"].get(neighbor.chunk_id)
                    if neighbor.file_path == chunk.file_path and summary:
                        context.append({
                            "chunk_id": neighbor.chunk_id, "intent": clip(summary.intent, 150),
                            "scope": clip(summary.scope, 150),
                        })
                data = {"chunk": chunk.model_dump(), "local_change_context": context}
                overall = state["overall_summary"]
                if overall:
                    data["overall_change_context"] = {
                        "intent": clip(overall.intent, 160), "scope": clip(overall.scope, 160),
                    }
                if stage == "tests":
                    data["sample_of_changed_test_summaries"] = state["changed_test_context"]
                try:
                    result = self.model.call(instruction, data, Findings, state["meter"], validate)
                    candidates[chunk.chunk_id].extend(result.findings)
                    successes += 1
                except MODEL_FAILURES as error:
                    self._record_model(failures, stage, chunk, error)
            return {"candidates": dict(candidates), "successful_passes": successes, "failures": failures}
        return run

    def _critic(self, state: State) -> dict:
        comments = []
        failures = list(state["failures"])
        for chunk in state["chunks"]:
            unique = {}
            for candidate in state["candidates"].get(chunk.chunk_id, []):
                if candidate.confidence == "low":
                    continue
                key = candidate.line_side, candidate.line_number, fingerprint(candidate.issue_summary)
                previous = unique.get(key)
                if previous is None or previous.confidence == "medium":
                    unique[key] = candidate
            # Compare later batches against previously accepted claims from this same chunk.
            approved_context: list[dict] = []
            candidates = list(unique.values())
            for start in range(0, len(candidates), 4):
                batch = candidates[start:start + 4]
                items = [
                    {"id": index, "line_number": item.line_number, "line_side": item.line_side,
                     "category": item.category, "issue_summary": clip(item.issue_summary, 190),
                     "evidence": clip(item.evidence, 150), "suggested_fix": clip(item.suggested_fix, 150)}
                    for index, item in enumerate(batch)
                ]

                def validate(result: Critique) -> None:
                    if len(set(result.keep_ids)) != len(result.keep_ids) or any(
                        not 0 <= index < len(batch) for index in result.keep_ids
                    ):
                        raise ValueError("Critic returned duplicate or unknown IDs")

                try:
                    result = self.model.call(
                        prompts.CRITIC + " Drop duplicates of the already accepted claims.",
                        {"chunk": chunk.model_dump(), "candidates": items,
                         "already_accepted": approved_context[-3:],
                         "sample_of_changed_test_summaries": state["changed_test_context"]},
                        Critique, state["meter"], validate,
                    )
                except MODEL_FAILURES as error:
                    self._record_model(failures, "critic", chunk, error)
                    continue
                for index in result.keep_ids:
                    item = batch[index]
                    approved_context.append({
                        "line": item.line_number, "summary": clip(item.issue_summary, 140)
                    })
                    comments.append(ReviewComment(
                        file_path=chunk.file_path,
                        **item.model_dump(exclude={"confidence", "evidence"}),
                    ))
        return {"comments": comments, "failures": failures}

    def _finalize(self, state: State) -> dict:
        changes = state["changes"]
        failures = state["failures"]
        status = "complete"
        if failures:
            status = "partial" if state["successful_passes"] else "failed"
        unique = {}
        for comment in state["comments"]:
            key = (comment.file_path, comment.line_side, comment.line_number,
                   fingerprint(comment.issue_summary))
            unique.setdefault(key, comment)
        comments = sorted(unique.values(), key=lambda comment: (
            comment.file_path, comment.line_side, comment.line_number,
            SEVERITY_ORDER[comment.severity], comment.category, comment.issue_summary,
        ))
        return {"report": ReviewReport(
            target=changes.target, revision=changes.revision, status=status,
            chunks_total=len(state["chunks"]), files_with_chunks=len({c.file_path for c in state["chunks"]}),
            skipped_files=changes.skipped_files, findings=comments, failures=failures,
            usage=state["meter"].report(self.settings),
        )}

    @staticmethod
    def _record_model(failures: list[Failure], stage: str, chunk: DiffChunk | None, error: Exception) -> None:
        record(failures, Failure(
            stage=stage, file_path=chunk.file_path if chunk else None,
            chunk_id=chunk.chunk_id if chunk else None,
            detail=str(error) if isinstance(error, ModelError) else safe_error(error),
        ))
