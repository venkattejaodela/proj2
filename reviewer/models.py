"""Shared input, output, and model-response contracts."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=700)]
LineNumber = Annotated[int, Field(gt=0)]
Side = Literal["LEFT", "RIGHT"]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Category(StrEnum):
    SECURITY = "security"
    LOGIC = "logic_bug"
    ERROR = "error_handling"
    TEST = "missing_test"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class FilePatch(StrictModel):
    file_path: str
    previous_path: str | None = None
    status: str = "modified"
    patch: str


class DiffLine(StrictModel):
    kind: Literal["+", "-", " "]
    old: LineNumber | None
    new: LineNumber | None
    text: str
    fragment: int = 1
    continues: bool = False
    no_newline: bool = False


class DiffChunk(StrictModel):
    chunk_id: str
    file_path: str
    previous_path: str | None
    status: str
    hunk: str
    lines: list[DiffLine]

    def has_anchor(self, side: Side, number: int) -> bool:
        return any(
            (line.kind == "+" and side == "RIGHT" and line.new == number)
            or (line.kind == "-" and side == "LEFT" and line.old == number)
            for line in self.lines
        )


class Failure(StrictModel):
    stage: str
    detail: str
    file_path: str | None = None
    chunk_id: str | None = None


class ChangeSet(StrictModel):
    target: str
    revision: str | None = None
    files: list[FilePatch]
    failures: list[Failure] = Field(default_factory=list)
    skipped_files: list[str] = Field(default_factory=list)
    source_context: dict[str, str] = Field(default_factory=dict)


class ChangeSummary(StrictModel):
    intent: ShortText
    scope: ShortText


class ReviewComment(StrictModel):
    file_path: Annotated[str, StringConstraints(min_length=1)]
    line_number: LineNumber
    line_side: Side
    category: Category
    severity: Severity
    issue_summary: ShortText
    suggested_fix: ShortText


class Candidate(StrictModel):
    line_number: LineNumber
    line_side: Side
    category: Category
    severity: Severity
    issue_summary: ShortText
    suggested_fix: ShortText
    confidence: Literal["high", "medium", "low"]
    evidence: ShortText


class Findings(StrictModel):
    findings: list[Candidate]


class Critique(StrictModel):
    keep_ids: list[int]


class Usage(StrictModel):
    requests: int = 0
    responses_without_usage: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float | None = None


class ReviewReport(StrictModel):
    target: str
    revision: str | None
    status: Literal["complete", "partial", "failed"]
    chunks_total: int
    files_with_chunks: int
    skipped_files: list[str]
    findings: list[ReviewComment]
    failures: list[Failure]
    usage: Usage
