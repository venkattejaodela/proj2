"""Parse GitHub's per-file unified patches and preserve both diff coordinates."""

import json
import re
from collections.abc import Iterator

from .models import DiffChunk, DiffLine, FilePatch

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*$")


class PatchError(ValueError):
    pass


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def size(value: object) -> int:
    return len(json_text(value).encode("utf-8"))


def parse_patch(patch: str) -> Iterator[tuple[str, list[DiffLine]]]:
    header = None
    lines: list[DiffLine] = []
    old = new = old_left = new_left = 0
    rows = patch.split("\n")
    if rows[-1] == "":
        rows.pop()
    for row in rows:
        match = HUNK.fullmatch(row)
        if match:
            if header is not None:
                if old_left or new_left:
                    raise PatchError("Incomplete hunk")
                yield header, lines
            old_start, old_count, new_start, new_count = match.groups()
            old, new = int(old_start), int(new_start)
            old_left = int(old_count) if old_count is not None else 1
            new_left = int(new_count) if new_count is not None else 1
            header, lines = row.split(" @@", 1)[0] + " @@", []
            continue
        if row == r"\ No newline at end of file" and lines:
            lines[-1].no_newline = True
            continue
        if header is None or not row or row[0] not in " +-":
            raise PatchError("Unexpected unified diff record")
        kind = row[0]
        on_old, on_new = kind != "+", kind != "-"
        if (on_old and (old_left <= 0 or old <= 0)) or (on_new and (new_left <= 0 or new <= 0)):
            raise PatchError("Hunk coordinates disagree with its header")
        lines.append(DiffLine(
            kind=kind, old=old if on_old else None, new=new if on_new else None, text=row[1:]
        ))
        old, new = old + on_old, new + on_new
        old_left, new_left = old_left - on_old, new_left - on_new
    if header is None or old_left or new_left:
        raise PatchError("Missing or incomplete unified diff hunk")
    yield header, lines


def patch_counts(patch: str) -> tuple[int, int]:
    additions = deletions = 0
    for _, lines in parse_patch(patch):
        additions += sum(line.kind == "+" for line in lines)
        deletions += sum(line.kind == "-" for line in lines)
    return additions, deletions


def fragments(line: DiffLine, capacity: int) -> Iterator[tuple[DiffLine, int]]:
    if len(line.text) < capacity:
        weight = size(line.model_dump()) + 1
        if weight <= capacity:
            yield line, weight
            return
    length, start, part = len(line.text), 0, 1
    while start < length or part == 1:
        low, high = start, min(length, start + capacity)
        best = None
        while low <= high:
            end = (low + high) // 2
            piece = line.model_copy(update={
                "text": line.text[start:end], "fragment": part, "continues": end < length,
            })
            weight = size(piece.model_dump()) + 1
            if weight <= capacity:
                best = end, piece, weight
                low = end + 1
            else:
                high = end - 1
        if best is None or (best[0] == start and start < length):
            raise PatchError("Chunk budget cannot fit one source character with its coordinates")
        start, piece, weight = best
        yield piece, weight
        part += 1


def chunk_file(file: FilePatch, file_index: int, budget: int) -> list[DiffChunk]:
    result: list[DiffChunk] = []
    for hunk, lines in parse_patch(file.patch):
        chunk = DiffChunk(
            chunk_id="", file_path=file.file_path, previous_path=file.previous_path,
            status=file.status, hunk=hunk, lines=[],
        )
        # Reserve space for the generated chunk ID and line-list separators.
        capacity = budget - size(chunk.model_dump()) - 64
        if capacity < 128:
            raise PatchError("File metadata exceeds the chunk budget")
        pending, used = [], 0
        for line in lines:
            for piece, weight in fragments(line, capacity):
                if used + weight > capacity:
                    result.append(chunk.model_copy(update={
                        "chunk_id": f"{file_index}:{len(result)}", "lines": pending,
                    }))
                    pending, used = [], 0
                pending.append(piece)
                used += weight
        if pending:
            result.append(chunk.model_copy(update={
                "chunk_id": f"{file_index}:{len(result)}", "lines": pending,
            }))
    return result
