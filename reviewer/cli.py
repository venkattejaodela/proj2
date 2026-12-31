"""Command line entry point for read-only GitHub reviews."""

import argparse
import logging
import sys
from contextlib import ExitStack

import httpx

from .config import Settings
from .github import GitHubClient
from .graph import Reviewer
from .llm import OpenAIModel


def model_client(settings: Settings) -> httpx.Client:
    headers = {}
    if settings.llm_api_key and settings.llm_api_key.get_secret_value():
        headers["Authorization"] = f"Bearer {settings.llm_api_key.get_secret_value()}"
    elif httpx.URL(settings.llm_base_url).host == "api.openai.com":
        raise ValueError("Set LLM_API_KEY or OPENAI_API_KEY for the OpenAI endpoint")
    return httpx.Client(
        base_url=settings.llm_base_url.rstrip("/") + "/", headers=headers,
        timeout=settings.http_timeout_seconds,
    )


def github_client(settings: Settings) -> httpx.Client:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token.get_secret_value()}"
    return httpx.Client(
        base_url="https://api.github.com", headers=headers, timeout=settings.http_timeout_seconds,
    )


def emit_json(payload: str) -> None:
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write((payload + "\n").encode("utf-8"))
    else:
        print(payload)


def configure_logging() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", metavar="OWNER/REPO")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--pr", type=int, metavar="NUMBER")
    target.add_argument("--commit", metavar="SHA_OR_REF")
    parser.add_argument(
        "--context-file", action="append", default=[], metavar="REPO_PATH",
        help="Include related Python source from the same pinned revision. Repeat to add files.",
    )
    args = parser.parse_args(argv)
    configure_logging()
    try:
        settings = Settings.from_env()
        with ExitStack() as stack:
            github_http = stack.enter_context(github_client(settings))
            model_http = stack.enter_context(model_client(settings))
            github = GitHubClient(github_http, settings.http_attempts)
            report = Reviewer(OpenAIModel(model_http, settings), settings).review(
                lambda: github.fetch(
                    args.repository, pr=args.pr, commit=args.commit, context_paths=tuple(args.context_file),
                )
            )
    except (ValueError, httpx.InvalidURL) as error:
        print(f"Configuration or argument error ({type(error).__name__}): "
              f"{str(error).splitlines()[0]}", file=sys.stderr)
        return 64
    emit_json(report.model_dump_json(indent=2))
    return {"complete": 0, "partial": 2, "failed": 3}[report.status]


if __name__ == "__main__":
    raise SystemExit(main())
