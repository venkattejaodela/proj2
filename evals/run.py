"""Evaluate pinned local diffs or score saved reports without network access."""

import argparse
import json
import sqlite3
import sys
from contextlib import ExitStack, closing
from pathlib import Path

import httpx
from pydantic import TypeAdapter

from reviewer.cli import configure_logging, emit_json, model_client
from reviewer.config import Settings
from reviewer.diff import PatchError, parse_patch
from reviewer.graph import Reviewer
from reviewer.llm import OpenAIModel
from reviewer.models import ChangeSet, ReviewReport

from reviewer.retry import RequestPacer

from .checkpoint import BenchmarkPaused, CheckpointModel
from .scoring import Case, score

CASE_LIST = TypeAdapter(list[Case])
REPORTS = TypeAdapter(dict[str, ReviewReport])


def load_cases(dataset: Path) -> list[Case]:
    content = dataset.read_text(encoding="utf-8")
    if dataset.suffix == ".jsonl":
        cases = [Case.model_validate_json(line) for line in content.splitlines() if line.strip()]
    else:
        cases = CASE_LIST.validate_json(content)
    if not cases or len({case.case_id for case in cases}) != len(cases):
        raise ValueError("Expected a nonempty dataset with unique case IDs")
    return cases


def load_snapshot(root: Path, case: Case) -> ChangeSet:
    snapshot = (root / case.snapshot).resolve()
    if not snapshot.is_relative_to(root.resolve()):
        raise ValueError(f"Snapshot for {case.case_id} leaves the dataset directory")
    changes = ChangeSet.model_validate_json(snapshot.read_bytes())
    if changes.revision != case.commit_sha or changes.target != case.target or changes.failures:
        raise ValueError(f"Snapshot identity or ingestion coverage is invalid for {case.case_id}")
    anchors = {}
    for file in changes.files:
        if file.file_path in anchors:
            raise ValueError(f"Duplicate snapshot path in {case.case_id}")
        anchors[file.file_path] = {
            ("RIGHT", line.new) if line.kind == "+" else ("LEFT", line.old)
            for _, lines in parse_patch(file.patch) for line in lines if line.kind != " "
        }
    if not anchors or not all(
        any(side == bug.line_side and bug.line_start <= line <= bug.line_end
            for side, line in anchors.get(bug.file_path, set()))
        for bug in case.bugs
    ):
        raise ValueError(f"Snapshot has no changed lines for at least one label in {case.case_id}")
    return changes


def save_reports(path: Path, reports: dict[str, ReviewReport]) -> None:
    """Persist completed cases atomically so an interrupted free-tier run keeps progress."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(REPORTS.dump_json(reports, indent=2) + b"\n")
    temporary.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, nargs="?")
    parser.add_argument("--reports", type=Path, help="Score saved reports without model or GitHub access")
    parser.add_argument("--write-reports", type=Path, help="Save full reports from a model run")
    parser.add_argument("--batched", action="store_true", help="Group benchmark chunks to reduce model calls")
    parser.add_argument("--checkpoint", type=Path, help="Save and reuse model responses in a local SQLite file")
    parser.add_argument("--requests-per-minute", type=int, help="Space out provider requests, including retries")
    parser.add_argument("--validate-only", action="store_true", help="Validate local snapshots and labels")
    parser.add_argument("--schema", action="store_true", help="Print JSON Schema for a dataset array")
    args = parser.parse_args(argv)
    if args.schema:
        emit_json(json.dumps(CASE_LIST.json_schema(), indent=2))
        return 0
    if args.dataset is None:
        parser.error("dataset is required unless --schema is used")
    if (args.reports and args.write_reports) or (args.validate_only and (args.reports or args.write_reports)):
        parser.error("choose offline scoring, validation, or a model run")
    if (args.batched or args.checkpoint or args.requests_per_minute is not None) and (args.reports or args.validate_only):
        parser.error("batching, checkpoints and pacing require a model run")
    if args.requests_per_minute is not None and args.requests_per_minute < 1:
        parser.error("--requests-per-minute must be positive")
    if args.checkpoint and any(
        args.checkpoint.resolve() == path.resolve() for path in (args.dataset, args.write_reports) if path
    ):
        parser.error("the checkpoint must be separate from the dataset and report")
    configure_logging()
    try:
        cases = load_cases(args.dataset)
        snapshots = {case.case_id: load_snapshot(args.dataset.parent, case) for case in cases}
        if args.validate_only:
            emit_json(json.dumps({"cases_validated": len(cases), "diffs_loaded": len(snapshots)}))
            return 0
        if args.reports:
            reports = REPORTS.validate_json(args.reports.read_bytes())
        else:
            settings = Settings.from_env()
            with ExitStack() as stack:
                client = stack.enter_context(model_client(settings))
                if args.requests_per_minute:
                    client.event_hooks["request"].append(RequestPacer(args.requests_per_minute))
                model = OpenAIModel(client, settings)
                if args.checkpoint:
                    database = stack.enter_context(closing(sqlite3.connect(args.checkpoint)))
                    model = CheckpointModel(model, database, settings)
                reviewer = Reviewer(model, settings, batched=args.batched)
                reports = {}
                for index, (key, value) in enumerate(snapshots.items(), start=1):
                    print(f"Reviewing case {index}/{len(snapshots)} ({key})", file=sys.stderr, flush=True)
                    reports[key] = reviewer.review(value)
                    if args.write_reports:
                        save_reports(args.write_reports, reports)
        metrics = score(cases, reports)
    except KeyboardInterrupt:
        print("Evaluation interrupted. Any saved cases are in the report file.", file=sys.stderr)
        return 130
    except BenchmarkPaused as error:
        print(f"Evaluation paused ({error}). Rerun with the same checkpoint to continue.", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, ValueError, PatchError, httpx.InvalidURL) as error:
        print(f"Evaluation error: {str(error).splitlines()[0]}", file=sys.stderr)
        return 1
    emit_json(metrics.model_dump_json(indent=2))
    return 2 if metrics.partial_reviews or metrics.failed_reviews else 0


if __name__ == "__main__":
    raise SystemExit(main())
