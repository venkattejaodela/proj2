"""LangGraph nodes and per-review failure isolation."""

import logging
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from itertools import islice
from typing import TypedDict, TypeVar

import httpx
from langgraph.graph import END, START, StateGraph

from . import prompts
from .config import Settings
from .context import ReviewContext
from .diff import PatchError, chunk_file, size
from .llm import InvalidCandidates, Meter, ModelError, ReviewModel, request_fits
from .models import (
    Candidate, ChangeSet, ChangeSummary, Critique, DiffChunk, Failure,
    Findings, ReviewComment, ReviewReport, Severity, StrictModel,
)
from .python_checks import check_python_sources, filter_relocated_import_claims
from .retry import safe_error

LOG = logging.getLogger(__name__)
MODEL_FAILURES = (httpx.HTTPError, ModelError)
SEVERITY_ORDER = {value: index for index, value in enumerate(Severity)}
TEST_PATH = re.compile(r"(^|/)(tests?|specs?)(/|_)|[_.](test|spec)\.", re.IGNORECASE)
T = TypeVar("T")


class ChunkSummary(ChangeSummary):
    chunk_id: str


class BatchSummaries(StrictModel):
    results: list[ChunkSummary]


class ChunkFindings(Findings):
    chunk_id: str


class BatchFindings(StrictModel):
    results: list[ChunkFindings]


def validate_batch_ids(results: list, items: list[dict]) -> None:
    ids = [result.chunk_id for result in results]
    if len(ids) != len(items) or set(ids) != {item["chunk"]["chunk_id"] for item in items}:
        raise ValueError("Return exactly one result per input chunk ID")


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
    context: ReviewContext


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
    def __init__(self, model: ReviewModel, settings: Settings, *, batched: bool = False,
                 batch_size: int = 4, progress: Callable[[str], None] | None = None):
        self.model = model
        self.settings = settings
        self.batched = batched
        if not 1 <= batch_size <= 12:
            raise ValueError("Batch size must be between 1 and 12")
        self.batch_size = batch_size if batched else 1
        self.progress = progress or (lambda stage: None)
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
        return {"changes": changes, "chunks": chunks, "failures": failures,
                "context": ReviewContext(chunks, changes.source_context)}

    def _understand(self, state: State) -> dict:
        self.progress("Understanding changes")
        summaries = {}
        failures = list(state["failures"])
        test_context = []
        test_size = 0
        observations = []
        chunks = state["chunks"]
        instruction = prompts.SUMMARY + " Return one summary per chunk with its chunk_id."
        items = ({"chunk": self._payload(chunk)} for chunk in chunks)

        def summarize(start: int, batch: list[dict]) -> dict[str, ChangeSummary]:
            if len(batch) == 1:
                return {chunks[start].chunk_id: self.model.call(
                    prompts.SUMMARY, batch[0], ChangeSummary, state["meter"],
                )}
            result = self.model.call(
                instruction, {"items": batch}, BatchSummaries, state["meter"],
                lambda result: validate_batch_ids(result.results, batch),
            )
            return {entry.chunk_id: entry for entry in result.results}

        for start, batch in self._batches(items, instruction, BatchSummaries):
            for start, batch, result, error in self._recover_batch(start, batch, summarize):
                if error is None:
                    summaries.update(result)
                    continue
                for chunk in chunks[start:start + len(batch)]:
                    self._record_model(failures, "understand", chunk, error)
        for chunk in chunks:
            summary = summaries.get(chunk.chunk_id)
            if summary:
                observations.append({
                    "path": clip(chunk.file_path, 110),
                    "intent": clip(summary.intent, 170), "scope": clip(summary.scope, 170),
                })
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
            width = 8
            if self.batch_size > 4 and len(observations) <= 64 and request_fits(
                self.settings, prompts.ROLLUP, {"observations": observations}, ChangeSummary
            ):
                width = len(observations)
            for start in range(0, len(observations), width):
                group = observations[start:start + width]
                try:
                    latest = self.model.call(prompts.ROLLUP, {"observations": group}, ChangeSummary, meter)
                    reduced.append({"intent": clip(latest.intent, 170), "scope": clip(latest.scope, 170)})
                except MODEL_FAILURES as error:
                    self._record_model(failures, "understand_rollup", None, error)
            observations = reduced
        return latest if observations else None

    def _payload(self, chunk: DiffChunk) -> dict:
        # Omit only default fragment metadata. Preserve coordinates and all source text.
        if self.batch_size <= 4:
            return chunk.model_dump()
        data = chunk.model_dump(exclude={"lines"})
        data["line_format"] = "kind, old, new, text, optional fragment metadata"
        data["lines"] = [
            [line.kind, line.old, line.new, line.text] + ([line.model_dump(
                exclude={"kind", "old", "new", "text"}, exclude_defaults=True
            )] if line.fragment != 1 or line.continues or line.no_newline else [])
            for line in chunk.lines
        ]
        return data

    def _batches(
        self, items: Iterable[dict], instruction: str, schema: type[StrictModel],
    ) -> Iterator[tuple[int, list[dict]]]:
        limit = self.batch_size
        remaining = iter(items)
        pending: list[dict] = []
        start = 0
        while True:
            pending.extend(islice(remaining, limit - len(pending)))
            if not pending:
                return
            count = len(pending)
            while count > 1 and not request_fits(
                self.settings, instruction, {"items": pending[:count]}, schema
            ):
                count -= 1
            yield start, pending[:count]
            pending = pending[count:]
            start += count

    def _recover_batch(
        self, start: int, batch: list[dict], run: Callable[[int, list[dict]], T],
    ) -> Iterator[tuple[int, list[dict], T | None, Exception | None]]:
        try:
            result = run(start, batch)
        except MODEL_FAILURES as error:
            if len(batch) > 1 and isinstance(error, ModelError):
                middle = len(batch) // 2
                LOG.info("Splitting a batch of %d chunks after model validation failed", len(batch))
                yield from self._recover_batch(start, batch[:middle], run)
                yield from self._recover_batch(start + middle, batch[middle:], run)
            else:
                yield start, batch, None, error
        else:
            yield start, batch, result, None

    def _pass_node(self, stage: str) -> Callable[[State], dict]:
        allowed, focus = prompts.PASSES[stage]
        instruction = f"{prompts.REVIEW} {focus} Allowed categories: {', '.join(allowed)}."
        batch_instruction = instruction + (
            " Return one result per input chunk with its chunk_id, including empty findings lists. "
            "Use other chunks for context. Anchor each finding to a changed line in its own chunk. "
            "For '+' lines use the new number and RIGHT. For '-' lines use the old number and LEFT."
        )
        if stage in {"correctness", "tests"}:
            instruction += " Use supporting_context for source evidence outside the anchor chunk."
            batch_instruction += " Use supporting_context for source evidence outside the anchor chunk."

        def run(state: State) -> dict:
            self.progress({"security": "Checking security", "correctness": "Checking logic and errors",
                           "tests": "Checking test coverage"}[stage])
            failures = list(state["failures"])
            candidates = defaultdict(list, {
                key: list(value) for key, value in state.get("candidates", {}).items()
            })
            successes = state.get("successful_passes", 0)
            chunks = state["chunks"]

            def filter_findings(result: Findings, chunk: DiffChunk) -> bool:
                valid = [
                    finding for finding in result.findings
                    if finding.category in allowed and chunk.has_anchor(finding.line_side, finding.line_number)
                ]
                removed = len(valid) != len(result.findings)
                result.findings = valid
                return removed

            def review_inputs() -> Iterator[dict]:
                for index, chunk in enumerate(chunks):
                    context = []
                    for neighbor in chunks[max(0, index - 1):index + 2]:
                        summary = state["summaries"].get(neighbor.chunk_id)
                        if neighbor.file_path == chunk.file_path and summary:
                            context.append({
                                "chunk_id": neighbor.chunk_id, "intent": clip(summary.intent, 150),
                                "scope": clip(summary.scope, 150),
                            })
                    data = {"chunk": self._payload(chunk), "local_change_context": context}
                    overall = state["overall_summary"]
                    if overall:
                        data["overall_change_context"] = {
                            "intent": clip(overall.intent, 160), "scope": clip(overall.scope, 160),
                        }
                    if stage == "tests":
                        data["sample_of_changed_test_summaries"] = state["changed_test_context"]
                    if stage in {"correctness", "tests"}:
                        self._attach_context(data, state, index, instruction, Findings)
                    yield data

            def review_batch(start: int, batch: list[dict]) -> dict[str, list[Candidate]]:
                batch_chunks = {chunk.chunk_id: chunk for chunk in chunks[start:start + len(batch)]}

                def validate_batch(result: BatchFindings) -> None:
                    validate_batch_ids(result.results, batch)
                    removed = [filter_findings(entry, batch_chunks[entry.chunk_id]) for entry in result.results]
                    if any(removed):
                        raise InvalidCandidates()

                if len(batch) == 1:
                    chunk = chunks[start]

                    def validate_single(result: Findings) -> None:
                        if filter_findings(result, chunk):
                            raise InvalidCandidates()

                    result = self.model.call(
                        instruction, batch[0], Findings, state["meter"], validate_single,
                    )
                    return {chunk.chunk_id: result.findings}
                items = batch
                if self.batch_size > 4 and len(batch) == len(chunks):
                    # All neighboring hunks are already in this request. On split retry,
                    # the original items still contain the missing neighbors.
                    items = [{**item, "supporting_context": [
                        evidence for evidence in item.get("supporting_context", []) if "diff" not in evidence
                    ]} for item in batch]
                response = self.model.call(
                    batch_instruction, {"items": items}, BatchFindings, state["meter"], validate_batch,
                )
                return {entry.chunk_id: entry.findings for entry in response.results}

            for start, batch in self._batches(review_inputs(), batch_instruction, BatchFindings):
                for start, batch, result, error in self._recover_batch(start, batch, review_batch):
                    if error is None:
                        for chunk_id, findings in result.items():
                            candidates[chunk_id].extend(findings)
                        successes += len(batch)
                    else:
                        for chunk in chunks[start:start + len(batch)]:
                            self._record_model(failures, stage, chunk, error)
            return {"candidates": dict(candidates), "successful_passes": successes, "failures": failures}
        return run

    def _attach_context(self, data: dict, state: State, index: int, instruction: str, schema: type[StrictModel]) -> None:
        included = []
        for item in state["context"].evidence(index):
            trial = included + [item]
            if request_fits(self.settings, instruction, {**data, "supporting_context": trial}, schema):
                included = trial
        if included:
            data["supporting_context"] = included

    def _critic(self, state: State) -> dict:
        self.progress("Verifying findings")
        comments = []
        failures = list(state["failures"])
        chunks = state["chunks"]
        for position, chunk in enumerate(chunks):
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
                    instruction = prompts.CRITIC + " Drop duplicates of the already accepted claims."
                    data = {"chunk": self._payload(chunk), "candidates": items,
                            "already_accepted": approved_context[-3:],
                            "sample_of_changed_test_summaries": state["changed_test_context"]}
                    self._attach_context(data, state, position, instruction, Critique)
                    result = self.model.call(
                        instruction, data, Critique, state["meter"], validate,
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
        source_findings = check_python_sources(state["chunks"], changes.source_context)
        reviewed_findings = filter_relocated_import_claims(state["comments"], changes.files)
        for comment in source_findings + reviewed_findings:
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
