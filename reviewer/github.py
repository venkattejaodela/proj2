"""Read paginated GitHub REST diffs and recover omitted text patches by SHA."""

import ast
import difflib
import re
from urllib.parse import quote

import httpx

from .diff import PatchError, parse_patch, patch_counts
from .models import ChangeSet, Failure, FilePatch
from .retry import retry_http, safe_error

REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SHA = re.compile(r"[a-f0-9]{40}", re.IGNORECASE)
PAGE_SIZE = 100
PR_FILE_CAP = 3000
COMMIT_FILE_CAP = 3000
MAX_BLOB_BYTES = 2_000_000
MAX_DIFF_LINE_PRODUCT = 20_000_000
API_ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, IndexError)


def rebuild_patch(before: str, after: str) -> str:
    # Git splits on LF, and the newline itself can be part of a change.
    old_lines = lf_lines(before)
    new_lines = lf_lines(after)
    if len(old_lines) * len(new_lines) > MAX_DIFF_LINE_PRODUCT:
        raise PatchError("Snapshot diff exceeds the local comparison limit")
    rows = []
    for row in difflib.unified_diff(old_lines, new_lines):
        rows.append(row.removesuffix("\n"))
        if not row.endswith("\n"):
            rows.append(r"\ No newline at end of file")
    return "\n".join(rows[2:])


def lf_lines(text: str) -> list[str]:
    *terminated, tail = text.split("\n")
    return [line + "\n" for line in terminated] + ([tail] if tail else [])


class GitHubClient:
    def __init__(self, client: httpx.Client, attempts: int = 4):
        self.client = client
        self.attempts = attempts

    def request(self, path: str, **params: str | int) -> httpx.Response:
        return retry_http(
            lambda: self.client.get(path, params=params).raise_for_status(), self.attempts
        )

    def blob(self, repo: str, ref: str, path: str) -> str:
        def load() -> str:
            with self.client.stream(
                "GET", f"/repos/{repo}/contents/{quote(path, safe='/')}",
                params={"ref": ref}, headers={"Accept": "application/vnd.github.raw+json"},
            ) as response:
                response.raise_for_status()
                data = bytearray()
                for block in response.iter_bytes(chunk_size=65536):
                    data.extend(block)
                    if len(data) > MAX_BLOB_BYTES:
                        raise PatchError("Snapshot exceeds the local byte limit")
            if b"\0" in data:
                raise PatchError("Snapshot contains binary data")
            return data.decode("utf-8")
        return retry_http(load, self.attempts)

    def fetch(
        self, repo: str, *, pr: int | None = None, commit: str | None = None,
        context_paths: tuple[str, ...] = (), auto_python: bool = False,
    ) -> ChangeSet:
        if not REPO.fullmatch(repo) or any(part in {".", ".."} for part in repo.split("/")):
            raise ValueError("Expected repository in owner/name format")
        if (pr is None) == (commit is None) or (pr is not None and pr < 1):
            raise ValueError("Choose one positive PR number or commit ref")
        if commit in {".", ".."}:
            raise ValueError("Invalid commit ref")
        if any(
            not path.endswith(".py") or "\\" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            for path in context_paths
        ):
            raise ValueError("Context files must be repository-relative Python paths")

        root = f"/repos/{repo}"
        target = f"{repo}#{pr}" if pr is not None else f"{repo}@{commit}"
        changes = ChangeSet(target=target, files=[])

        def fail(detail: str, path: str | None = None) -> None:
            changes.failures.append(Failure(stage="ingestion", detail=detail, file_path=path))

        entries: dict[str, dict] = {}
        listing_path = f"{root}/pulls/{pr}/files" if pr is not None else f"{root}/commits/{quote(commit or '', safe='')}"
        base = head = None
        head_repo = repo
        expected = None
        try:
            if pr is not None:
                pr_path = f"{root}/pulls/{pr}"
                metadata = self.request(pr_path).json()
                base, head = metadata["base"]["sha"], metadata["head"]["sha"]
                head_repo = (metadata["head"]["repo"] or {}).get("full_name") or repo
                expected = metadata["changed_files"]
                changes.revision = head
            cap = PR_FILE_CAP if pr is not None else COMMIT_FILE_CAP
            for page in range(1, cap // PAGE_SIZE + 1):
                response = self.request(listing_path, per_page=PAGE_SIZE, page=page)
                payload = response.json()
                if pr is None:
                    if page == 1:
                        head = payload["sha"]
                        base = payload["parents"][0]["sha"] if payload["parents"] else None
                        if not SHA.fullmatch(head):
                            raise ValueError("Invalid commit SHA from GitHub")
                        changes.revision = head
                        listing_path = f"{root}/commits/{head}"
                    elif payload["sha"] != head:
                        raise ValueError("Commit did not match the pinned SHA")
                    payload = payload["files"]
                for entry in payload:
                    path = entry["filename"]
                    if path in entries:
                        fail("Duplicate path in paginated GitHub response", path)
                    entries[path] = entry
                if "next" not in response.links:
                    break
            if expected is not None and len(entries) != expected:
                fail(f"GitHub listed {len(entries)} of {expected} changed files")
            elif expected is None and len(entries) >= cap:
                fail("Commit reached the GitHub file cap. Additional files may be unavailable.")
        except API_ERRORS as error:
            fail(f"File listing stopped ({safe_error(error)})")

        if pr is not None and entries:
            try:
                current = self.request(pr_path).json()
                if (current["base"]["sha"], current["head"]["sha"]) != (base, head):
                    fail("PR changed during pagination. Rerun against the current revision.")
                    return changes
            except API_ERRORS as error:
                fail(f"Could not verify the PR revision ({safe_error(error)})")
                return changes

        merge_base = None
        merge_base_attempted = False
        for path, entry in entries.items():
            try:
                patch = entry.get("patch")
                counts = entry["additions"], entry["deletions"]
                status = entry["status"]
                previous = entry.get("previous_filename")
                if patch:
                    try:
                        if patch_counts(patch) != counts:
                            patch = None
                    except PatchError:
                        patch = None
                if not patch:
                    if counts == (0, 0) and status in {"renamed", "copied", "modified"}:
                        changes.skipped_files.append(path)
                        continue
                    if pr is not None:
                        if not merge_base_attempted:
                            merge_base_attempted = True
                            compare = self.request(f"{root}/compare/{base}...{head}", per_page=1)
                            merge_base = compare.json()["merge_base_commit"]["sha"]
                        if merge_base is None:
                            raise PatchError("PR merge base unavailable")
                    old_ref = merge_base if pr is not None else base
                    before = self.blob(repo, old_ref, previous or path) if old_ref and status != "added" else ""
                    after = self.blob(head_repo, head, path) if head and status != "removed" else ""
                    patch = rebuild_patch(before, after)
                    if not patch:
                        if counts != (0, 0):
                            raise PatchError("Snapshots did not reproduce the reported changes")
                        changes.skipped_files.append(path)
                        continue
                changes.files.append(FilePatch(
                    file_path=path, previous_path=previous, status=status, patch=patch
                ))
            except API_ERRORS as error:
                fail(f"Text patch unavailable ({safe_error(error)})", path)
        if head and changes.files:
            if auto_python:
                self.python_context(changes, head_repo, head)
            for path in dict.fromkeys(context_paths):
                try:
                    changes.source_context[path] = self.blob(head_repo, head, path)
                except API_ERRORS as error:
                    fail(f"Requested source context unavailable ({safe_error(error)})", path)
        return changes

    def python_context(self, changes: ChangeSet, repo: str, revision: str) -> None:
        """Bound source reads and follow only same-package imports used in the diff."""
        files = [f for f in changes.files if f.file_path.endswith(".py") and f.status != "removed"]
        files.sort(key=lambda f: -len(f.patch))
        names = set(re.findall(r"\b\w+\b", "\n".join(
            line for f in files[:4] for line in f.patch.splitlines() if line.startswith("+")
        )))
        paths = {f.file_path for f in files}
        related: dict[str, int] = {}

        def load(path: str, optional: bool = False):
            try:
                source = self.blob(repo, revision, path)
            except API_ERRORS as exc:
                if optional and isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
                    return
                changes.failures.append(Failure(stage="context", file_path=path,
                                                detail=f"Source unavailable ({safe_error(exc)})"))
                return
            changes.source_context[path] = source
            if optional:
                return
            try:
                tree = ast.parse(source)
            except (SyntaxError, ValueError, RecursionError):
                return
            parts = path.split("/")[:-1]
            for stmt in ast.walk(tree):
                if not isinstance(stmt, ast.ImportFrom) or not stmt.module or not parts:
                    continue
                if not any((alias.asname or alias.name) in names for alias in stmt.names):
                    continue
                module = stmt.module.split(".")
                if stmt.level and stmt.level <= len(parts):
                    prefix = parts[:len(parts) - stmt.level + 1]
                elif not stmt.level and module[0] in parts:
                    if len(module) == 1:
                        continue
                    prefix = parts[:parts.index(module[0])]
                else:
                    continue
                candidate = "/".join(prefix + module) + ".py"
                # Prioritize imports introduced in the patch, including lazy imports.
                priority = 0 if stmt.lineno in added_lines.get(path, ()) else 1
                related[candidate] = min(priority, related.get(candidate, priority))

        added_lines = {}
        for file in files[:4]:
            try:
                added_lines[file.file_path] = {
                    line.new for _, lines in parse_patch(file.patch) for line in lines if line.kind == "+"
                }
            except PatchError:
                continue
            load(file.file_path)
        for path in sorted(related.keys() - paths, key=lambda p: (related[p], p))[:3]:
            load(path, optional=True)
