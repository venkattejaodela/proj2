"""Run one real commit through the dashboard pipeline and score it after inference."""
import argparse
import json
import os
import time
from pathlib import Path

from reviewer.api import REVIEW_SECONDS, Target, run_review
from reviewer.retry import RequestPacer, ReviewBudget, budget
from .run import load_cases
from .scoring import score


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=["pytest", "django"], default="pytest")
    filename = "django-live.json" if parser.parse_args().case == "django" else "sample.json"
    case = load_cases(Path(__file__).with_name(filename))[0]
    started = time.monotonic()
    token = budget.set(ReviewBudget(REVIEW_SECONDS))
    try:
        report = run_review(Target(repository=case.repository, commit=case.commit_sha),
                            os.environ["GEMINI_API_KEY"], RequestPacer(8),
                            lambda stage: print(stage or "Request", flush=True))
    finally:
        budget.reset(token)
    result = score([case], {case.case_id: report})
    summary = dict(revision=report.revision, status=report.status, elapsed=round(time.monotonic()-started, 1),
                   usage=report.usage.model_dump(), matched=result.cases[0].detected_bug_ids,
                   findings=[f.model_dump(mode="json") for f in report.findings],
                   failures=[f.stage for f in report.failures])
    print("LIVE_RESULT " + json.dumps(summary))
    return int(report.status != "complete" or not report.usage.input_tokens)


if __name__ == "__main__":
    raise SystemExit(main())
