"""Deterministic scoring against reviewed historical bug labels and clean controls."""

import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from reviewer.models import Category, LineNumber, ReviewComment, ReviewReport, Side, StrictModel

CommitSHA = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]


class BugLabel(StrictModel):
    bug_id: str
    file_path: str
    line_side: Side
    line_start: LineNumber
    line_end: LineNumber
    categories: Annotated[list[Category], Field(min_length=1)]
    description: str
    evidence_patterns: Annotated[list[str], Field(min_length=1)]

    @model_validator(mode="after")
    def check_label(self) -> "BugLabel":
        if self.line_end < self.line_start:
            raise ValueError("Bug label line range is inverted")
        for pattern in self.evidence_patterns:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ValueError("Invalid bug label regular expression") from error
        return self

    def matches(self, finding: ReviewComment) -> bool:
        return (
            self.file_path == finding.file_path
            and self.line_side == finding.line_side
            and self.line_start <= finding.line_number <= self.line_end
            and finding.category in self.categories
            and all(re.search(pattern, finding.issue_summary, re.IGNORECASE)
                    for pattern in self.evidence_patterns)
        )


class Case(StrictModel):
    case_id: str
    repository: str
    commit_sha: CommitSHA
    snapshot: str
    kind: Literal["bug", "clean"]
    issue_url: str
    fix_sha: CommitSHA
    annotation: str
    bugs: list[BugLabel]

    @model_validator(mode="after")
    def check_case(self) -> "Case":
        if self.kind == "bug" and (not self.bugs or self.commit_sha == self.fix_sha):
            raise ValueError("Bug cases require labels and a distinct later fix commit")
        if self.kind == "clean" and self.bugs:
            raise ValueError("Clean controls must have no labeled bugs")
        if len({bug.bug_id for bug in self.bugs}) != len(self.bugs):
            raise ValueError("Bug IDs must be unique within a case")
        return self

    @property
    def target(self) -> str:
        return f"{self.repository}@{self.commit_sha}"


class CaseResult(StrictModel):
    case_id: str
    kind: Literal["bug", "clean"]
    status: Literal["complete", "partial", "failed"]
    detected_bug_ids: list[str]
    missed_bug_ids: list[str]
    false_positive_findings: int
    findings: list[ReviewComment]


class Metrics(StrictModel):
    known_bugs: int
    true_positives: int
    bug_catch_rate: float | None
    false_positives: int
    clean_cases: int
    resolved_clean_cases: int
    clean_cases_with_false_alarms: int
    false_alarm_rate: float | None
    complete_reviews: int
    partial_reviews: int
    failed_reviews: int
    cases: list[CaseResult]


def match_bugs(labels: list[BugLabel], findings: list[ReviewComment]) -> set[int]:
    edges = [
        [index for index, finding in enumerate(findings) if label.matches(finding)]
        for label in labels
    ]
    assignments: dict[int, int] = {}

    def assign(label: int, visited: set[int]) -> bool:
        for finding in edges[label]:
            if finding in visited:
                continue
            visited.add(finding)
            if finding not in assignments or assign(assignments[finding], visited):
                assignments[finding] = label
                return True
        return False

    for label in range(len(labels)):
        assign(label, set())
    return set(assignments.values())


def score(cases: list[Case], reports: dict[str, ReviewReport]) -> Metrics:
    if {case.case_id for case in cases} != reports.keys():
        raise ValueError("Reports must match dataset case IDs")
    results = []
    for case in cases:
        report = reports[case.case_id]
        if report.revision != case.commit_sha or report.target != case.target:
            raise ValueError(f"Report revision or target does not match case {case.case_id}")
        matched = match_bugs(case.bugs, report.findings)
        results.append(CaseResult(
            case_id=case.case_id, kind=case.kind, status=report.status,
            detected_bug_ids=[bug.bug_id for i, bug in enumerate(case.bugs) if i in matched],
            missed_bug_ids=[bug.bug_id for i, bug in enumerate(case.bugs) if i not in matched],
            false_positive_findings=len(report.findings) if case.kind == "clean" else 0,
            findings=report.findings,
        ))
    known = sum(len(case.bugs) for case in cases)
    caught = sum(len(result.detected_bug_ids) for result in results)
    clean = [result for result in results if result.kind == "clean"]
    alarms = sum(result.false_positive_findings > 0 for result in clean)
    resolved = sum(result.status == "complete" or result.false_positive_findings > 0 for result in clean)
    return Metrics(
        known_bugs=known, true_positives=caught, bug_catch_rate=caught / known if known else None,
        false_positives=sum(result.false_positive_findings for result in clean),
        clean_cases=len(clean), resolved_clean_cases=resolved, clean_cases_with_false_alarms=alarms,
        false_alarm_rate=alarms / resolved if resolved else None,
        complete_reviews=sum(result.status == "complete" for result in results),
        partial_reviews=sum(result.status == "partial" for result in results),
        failed_reviews=sum(result.status == "failed" for result in results), cases=results,
    )
