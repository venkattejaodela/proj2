from pathlib import Path

from evals.run import REPORTS, load_cases, load_snapshot, main
from evals.scoring import score
from reviewer.models import Category, ReviewComment, ReviewReport, Severity, Usage

DATASET = Path(__file__).resolve().parents[1] / "evals" / "sample.json"


def sample_reports(cases):
    reports = {}
    for case in cases:
        snapshot = load_snapshot(DATASET.parent, case)
        findings = []
        if case.case_id == "pytest-xunit-staticmethod":
            findings.append(ReviewComment(
                file_path="src/_pytest/python.py", line_number=855, line_side="RIGHT",
                category=Category.LOGIC, severity=Severity.HIGH,
                issue_summary="A staticmethod reaches setup_method with a None instance.",
                suggested_fix="Preserve the class instance for hook resolution.",
            ))
        if case.kind == "clean":
            findings.append(ReviewComment(
                file_path="src/_pytest/unittest.py", line_number=226, line_side="RIGHT",
                category=Category.LOGIC, severity=Severity.LOW,
                issue_summary="Scripted false alarm used to verify scoring.",
                suggested_fix="No change needed.",
            ))
        reports[case.case_id] = ReviewReport(
            target=case.target, revision=case.commit_sha, status="complete",
            chunks_total=len(snapshot.files), files_with_chunks=len(snapshot.files),
            skipped_files=[], findings=findings, failures=[], usage=Usage(),
        )
    return reports


def test_offline_report_scoring_measures_bugs_and_clean_alarms(tmp_path, capsys):
    cases = load_cases(DATASET)
    reports = sample_reports(cases)
    path = tmp_path / "scripted.json"
    path.write_bytes(REPORTS.dump_json(reports))
    assert main([str(DATASET), "--reports", str(path)]) == 0
    output = capsys.readouterr().out
    assert '"bug_catch_rate": 0.5' in output
    assert '"false_alarm_rate": 1.0' in output
    metrics = score(cases, reports)
    assert metrics.true_positives == 1
    assert metrics.false_positives == 1


def test_incomplete_clean_report_does_not_count_as_a_clean_success():
    cases = load_cases(DATASET)
    reports = sample_reports(cases)
    key = "pytest-unittest-retention-fix"
    reports[key] = reports[key].model_copy(update={"status": "failed", "findings": []})
    metrics = score(cases, reports)
    assert metrics.resolved_clean_cases == 0
    assert metrics.false_alarm_rate is None
    assert metrics.failed_reviews == 1
