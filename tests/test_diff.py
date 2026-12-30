import pytest

from reviewer.diff import PatchError, chunk_file, parse_patch, patch_counts, size
from reviewer.github import rebuild_patch
from reviewer.models import FilePatch


def test_hunk_coordinates_and_rename():
    file = FilePatch(
        file_path="new.py", previous_path="old.py", status="renamed",
        patch="@@ -9,2 +20,2 @@ context\n same\n-old\n+new\n@@ -50 +61,0 @@\n-gone",
    )
    first, second = chunk_file(file, 0, 1000)
    assert first.previous_path == "old.py"
    assert first.has_anchor("LEFT", 10)
    assert first.has_anchor("RIGHT", 21)
    assert not first.has_anchor("RIGHT", 20)
    assert second.has_anchor("LEFT", 50)
    assert patch_counts(file.patch) == (1, 2)


def test_unicode_and_long_line_are_lossless_under_budget():
    source = '\t"\\😀' * 5000
    chunks = chunk_file(FilePatch(file_path="x.py", patch=f"@@ -0,0 +1 @@\n+{source}"), 700, 400)
    assert len(chunks) > 10
    assert all(size(chunk.model_dump()) <= 400 for chunk in chunks)
    lines = [line for chunk in chunks for line in chunk.lines]
    assert "".join(line.text for line in lines) == source
    assert all(line.new == 1 for line in lines)
    assert [line.fragment for line in lines] == list(range(1, len(lines) + 1))
    assert all(line.continues for line in lines[:-1])
    assert not lines[-1].continues


@pytest.mark.parametrize("patch", ["@@ -1 +1 @@\n-old", "@@ -0 +1 @@\n-old\n+new", "bad"])
def test_broken_patches_cannot_pass_as_complete(patch):
    with pytest.raises(PatchError):
        patch_counts(patch)


def test_snapshot_diff_preserves_crlf_and_missing_final_newline():
    patch = rebuild_patch("a\r\nold", "a\r\nnew\n")
    (_, lines), = list(parse_patch(patch))
    assert [(line.kind, line.text, line.no_newline) for line in lines] == [
        (" ", "a\r", False), ("-", "old", True), ("+", "new", False),
    ]
