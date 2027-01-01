"""Review a same-repository PR using only trusted base-branch code."""

import os
from html import escape

from .cli import github_client, model_client
from .config import Settings
from .github import GitHubClient
from .graph import Reviewer
from .llm import OpenAIModel
from .models import ReviewReport
from .retry import RequestPacer, retry_http

MARKER = "<!-- proj2-gemini-review:v1 -->"


def render(report: ReviewReport, head: str) -> str:
    lines = [
        MARKER, "## Gemini code review",
        f"**{report.status.upper()}** · {head[:12]} · {len(report.findings)} findings",
        f"{report.files_with_chunks} files reviewed · {len(report.skipped_files)} skipped · "
        f"{len(report.failures)} failures · {report.usage.requests} model requests",
    ]
    if report.status != "complete" or report.skipped_files:
        lines.append("Coverage is incomplete. Check the workflow run before merging.")
    elif not report.findings:
        lines.append("No findings in the reviewed changes.")
    for i, item in enumerate(report.findings):
        # Keep untrusted paths and suggestions out of Markdown and mentions.
        detail = (f"{item.file_path}:{item.line_number} ({item.line_side})\n"
                  f"{item.issue_summary}\nSuggested fix: {item.suggested_fix}")
        safe = escape(detail).replace("@", "&#64;").replace("\n", "&#10;").replace("\r", "")
        entry = f"**{item.severity.value} · {item.category.value}**\n<pre>{safe}</pre>"
        if sum(map(len, lines)) + len(entry) > 30000:
            lines.append(f"{len(report.findings) - i} further findings omitted due to comment size.")
            break
        lines.append(entry)
    return "\n\n".join(lines)


def publish(api: GitHubClient, root: str, number: int, head: str, report: ReviewReport) -> bool:
    path = f"{root}/issues/{number}/comments"
    page = 1
    while True:
        response = api.request(path, per_page=100, page=page)
        existing = next((c["id"] for c in response.json()
                         if c["user"]["login"] == "github-actions[bot]"
                         and (c["body"] or "").startswith(MARKER)), None)
        if existing or "next" not in response.links:
            break
        page += 1
    pr = api.request(f"{root}/pulls/{number}").json()
    if pr["state"] != "open" or pr["draft"] or pr["head"]["sha"] != head:
        return False
    payload = {"body": render(report, head)}
    if existing:
        retry_http(lambda: api.client.patch(
            f"{root}/issues/comments/{existing}", json=payload
        ).raise_for_status(), api.attempts)
    else:
        # A timeout after a successful POST must not create a duplicate.
        api.client.post(path, json=payload).raise_for_status()
    return True


def main() -> int:
    if not os.getenv("GEMINI_API_KEY", "").strip():
        raise SystemExit("Add GEMINI_API_KEY under Settings > Secrets and variables > Actions.")
    settings = Settings.from_env()
    repo = os.environ["GITHUB_REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    head = os.environ["PR_HEAD"]
    with github_client(settings) as gh, model_client(settings) as llm:
        llm.event_hooks["request"].append(RequestPacer(8))
        api = GitHubClient(gh, settings.http_attempts)
        pr = api.request(f"/repos/{repo}/pulls/{number}").json()
        if (pr["state"] != "open" or pr["draft"] or pr["base"]["ref"] != "main"
                or pr["user"]["type"] == "Bot" or pr["head"]["sha"] != head
                or (pr["head"]["repo"] or {}).get("full_name") != repo):
            print("Ineligible or superseded PR, skipping review.")
            return 0
        changes = api.fetch(repo, pr=number, auto_python=True)
        if changes.revision and changes.revision != head:
            print("Superseded revision, skipping review.")
            return 0
        report = Reviewer(OpenAIModel(llm, settings), settings, batched=True).review(changes)
        if not publish(api, f"/repos/{repo}", number, head, report):
            print("PR changed or closed, skipping publication.")
            return 0
        return 0 if report.status == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
