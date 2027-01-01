# Agentic Code Reviewer

Agentic Code Reviewer reads GitHub pull requests and commits and returns a line-numbered JSON review. Three specialized passes check for security issues, logic and error-handling bugs, and missing tests. A separate critic checks whether each candidate is supported by the diff.

## Automatic PR reviews

1. Create a key for a free-tier project in [Google AI Studio](https://aistudio.google.com/app/apikey). Keep billing disabled if you need to avoid charges. Only use this workflow for code you can send to Google. PR diffs and related source context go to Gemini.
2. Open [Actions secrets](https://github.com/venkattejaodela/proj2/settings/secrets/actions), choose **New repository secret**, name it `GEMINI_API_KEY`, paste the key and save. GitHub supplies the workflow token automatically.
3. Check that [Actions](https://github.com/venkattejaodela/proj2/actions) is enabled. Open a small, non-draft PR from a branch in this repository targeting `main`. Look for **Gemini PR review** and a summary comment on the PR. Push another commit to verify the same comment updates. Close the test PR without merging.

The [workflow](.github/workflows/review.yml) runs on open, reopen, new commits and ready-for-review events. It skips forks, bot authors and drafts. The secret-free Request Gemini review job triggers a privileged `workflow_run` on the default branch. It checks live PR metadata and consumes no artifacts from the PR job. Check both jobs under Actions. Never switch checkout to PR code or run PR scripts with these credentials. Permissions are limited to reading contents and writing PRs.

Gemini 3.1 Flash-Lite uses low reasoning, batched requests and eight requests per minute per run. Concurrent PRs share project quota. The 30-minute timeout can interrupt large reviews. Check the comment's commit ID before relying on it. Partial or failed reviews fail the job, while findings alone do not block it. If quota is exhausted, wait for it to reset and rerun the latest job from Actions.

### Live verification

On [test PR #1](https://github.com/venkattejaodela/proj2/pull/1), the [first successful review](https://github.com/venkattejaodela/proj2/actions/runs/53156277437) found division by zero on line 3 with six model requests. The security label overstated the evidence for this standalone function. After adding an empty-input guard and tests, the [second review](https://github.com/venkattejaodela/proj2/actions/runs/53156452197) used four requests, reported zero findings and updated the [same comment](https://github.com/venkattejaodela/proj2/pull/1#issuecomment-8283932274). Both reviews completed without skipped files or stage failures.

## Dashboard preview

Start the FastAPI server below and open [Review desk](http://127.0.0.1:8000/). Choose **Explore a saved review** for a read-only example without a Gemini key, Supabase account or model requests. The sample uses the first saved milestone report. Only the theme preference persists in browser storage. Switch between light and dark themes or pause the interactive line animation. Reduced-motion preferences are respected.

Sign in with the launcher token for local mode or use the optional [Supabase setup](supabase/README.md). Submit a public GitHub repository and PR number or full SHA. The dashboard refreshes while a review runs. Only reviews submitted through this API appear in history. GitHub Actions posts independently.

With Chrome installed, run `uv run --locked --extra api --extra test --with playwright python -m scripts.dashboard_smoke` to exercise preview, theme switching, login, PR and commit submission, finding details, history and logout against a temporary local server with saved findings.

## FastAPI backend

Dashboard and Actions reviews retrieve up to four changed Python files and three related modules at the exact reviewed revision. Import selection uses names in added lines and local package paths. The reviewer parses these files without executing them. Only selected source excerpts accompany the diff in model requests. The dashboard sends compact line arrays and omits redundant neighbor diffs when every chunk fits in a single specialist batch. Split retries retain their neighbor evidence.

To check the first pytest regression on demand, open Actions → Verify live dashboard review → Run workflow on main. This runs the dashboard review function directly with the repository Gemini secret and fresh public GitHub data. It uses model quota and prints a scored summary without saving anything to Supabase.

Dashboard jobs have a three-minute budget for starting GitHub and Gemini requests. **Stop review** requests early cancellation through `POST /reviews/{job_id}/stop`. Both interrupt pacing and retry waits. An in-flight request, local processing and saving to Supabase can finish after the cutoff. Interrupted jobs retain available findings and show partial or failed status. The CLI and GitHub Actions do not use this dashboard limit.

The dashboard groups up to ten chunks per model request within a 96,000-unit context budget using conservative UTF-8 byte estimates. Each specialist still runs independently. The API allows two transport attempts and two validation attempts, with smaller batches on validation failure. The CLI, Actions and benchmark defaults are unchanged. During a review the dashboard polls only the active job for its stage, elapsed time and model requests.

On the bundled `c8792bd` snapshot, a simulated model returning valid summaries and no findings needed 5 requests instead of 21 across the same 10 chunks. This measures request scheduling only. Live findings require critic calls, and retries or rate limits can increase duration. The larger dashboard batches have not been evaluated for detection accuracy on live Gemini.

From the repository root in Windows PowerShell, run these commands to explore the API without provider calls.

```powershell
uv sync --locked --extra api --extra test
powershell.exe -NoProfile -File .\start-api.ps1
```

Open [health](http://127.0.0.1:8000/health) or [Swagger UI](http://127.0.0.1:8000/docs). The launcher prints a temporary access token. Keep the console private. Stop the server with Ctrl+C. If local script execution is restricted, the equivalent docs-only command in a shell without provider keys is `.\.venv\Scripts\python.exe -m uvicorn reviewer.api:app`.

### Optional live review

1. Confirm billing is disabled on your Google AI Studio project. GitHub Actions secrets stay on GitHub. The API needs its own local environment value. Only submit public code you can send to Google.
2. Run `powershell.exe -NoProfile -File .\start-api.ps1 -Live` and enter your Gemini key at the masked prompt.
3. In Swagger UI choose **Authorize** and paste the temporary local token printed by the launcher. Never put the Gemini key in Swagger.
4. Choose **POST /reviews**, **Try it out**, replace the whole body with `{"repository":"venkattejaodela/proj2","pr":1}` and select **Execute**. Alternatively supply `commit` with a full 40-character SHA in place of `pr`. Each submission uses quota. The service reads GitHub anonymously and does not post comments.
5. Copy the returned `id` into **GET /reviews/{job_id}**. Poll until the status is `complete`, `partial` or `failed`. Inspect the report for findings, coverage, stage failures and usage. Polling does not call Gemini.

For other shells set `REVIEW_API_TOKEN` to a random secret of at least 32 characters and `GEMINI_API_KEY` for live use. Start with `uv run --locked --extra api python -m uvicorn reviewer.api:app --host 127.0.0.1 --port 8000`. Use the local token as a Bearer credential. Health is a liveness check only. Missing configuration returns 503 on submission. Invalid credentials return 401 when authentication is configured.

Run **one worker**. One job runs at a time, concurrent submissions return 429, and only the last 20 jobs are kept in process memory. In local mode restarting clears history and all holders of the token share access. Supabase mode authenticates one owner and stores finished jobs. Keep the server on localhost until deployment with HTTPS. Gemini 3.1 Flash-Lite runs at low effort with eight requests per minute per process. This pacing cannot guarantee free quota. The API and Actions share quota if using the same Google project.

Run the offline test suite with `uv run --locked --extra api --extra test python -m pytest -q`.

## Setup

Use Python 3.11 or newer. For a reproducible development environment, run `uv sync --locked --extra api --extra test` and prefix the following commands with `uv run`. A standard virtual environment also works.

```sh
python -m pip install -e ".[api,test]"
python -m pytest -q
```

Set `LLM_API_KEY` or `OPENAI_API_KEY` for the default hosted endpoint. Google AI Studio is also supported through its OpenAI-compatible endpoint. Set `GEMINI_API_KEY`, `LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/`, and a Gemini model available to your project. Set `GITHUB_TOKEN` for private repository access or higher GitHub rate limits. Give the token read access to pull requests and repository contents as needed.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `LLM_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible Chat Completions endpoint that supports strict `json_schema` and `max_completion_tokens` |
| `LLM_MODEL` | `gpt-5.4-mini` | Model identifier |
| `LLM_REASONING_EFFORT` | unset | Optional reasoning effort sent to the endpoint. Check which levels the selected model accepts |
| `LLM_CONTEXT_TOKENS` | `24000` | Request budget. Set it within the model's documented context window |
| `LLM_OUTPUT_TOKENS` | `3000` | Completion budget for each call |
| `LLM_INPUT_USD_PER_MILLION`, `LLM_OUTPUT_USD_PER_MILLION` | unset | Optional token prices for estimating per-review cost |
| `HTTP_ATTEMPTS` | `4` | Transport attempts per API request, including the first |
| `LLM_VALIDATION_ATTEMPTS` | `3` | Structured inference attempts, including the first |
| `HTTP_TIMEOUT_SECONDS` | `60` | HTTP timeout for connect, read, write and pool operations |

For a no-cost Google AI Studio attempt, create a key at [Google AI Studio](https://aistudio.google.com/app/apikey), then run the benchmark from PowerShell with the model shown as available in your AI Studio project:

```powershell
$secure = Read-Host 'Gemini API key' -AsSecureString
$env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', $secure).Password
$env:LLM_BASE_URL = 'https://generativelanguage.googleapis.com/v1beta/openai/'
$env:LLM_MODEL = 'gemini-3.1-flash-lite'
$env:LLM_REASONING_EFFORT = 'low'
code-review-eval evals/sample.json --batched --requests-per-minute 8 --checkpoint gemini.benchmark.sqlite --write-reports gemini-resumed-reports.json
```

Model availability and free-tier limits are project-specific. The older `gemini-2.5-flash-lite` model can return HTTP 404 for projects that are not eligible for it. Select an available Flash-Lite or Flash model in AI Studio and change `LLM_MODEL`. The reviewer records provider-reported usage when Gemini returns it. The evaluator saves each completed case atomically, so an interrupted free-tier run preserves the completed cases in the report file. Run the scorer after all cases finish.

`--batched` groups up to four chunks per summary or specialized review request. Groups shrink to fit the configured context budget. Each result must identify its source chunk and use valid line anchors. The critic can use adjacent hunks from the same file to check whether removed code has a replacement. The benchmark prints each case as it starts and emits metrics when the run finishes.

When a batch still fails model validation after corrective retries, the reviewer splits it and retries the smaller groups. `--checkpoint` saves each validated response and remembers rejected batches so a rerun can split them immediately. The evaluator pauses if a provider error persists after retries. After the provider is available again, rerun the same command with the same checkpoint and model settings. Choose a new checkpoint for an independent benchmark. Keep the database local because it contains model-generated analysis. Reported usage includes replayed calls from the checkpoint. Attempts that paused an earlier invocation before a response was saved are excluded.

An explicitly configured compatible endpoint can run without a bearer token. Review requests send changed source text and derived analysis to the configured model endpoint. The CLI reads GitHub data and writes the report locally.

## Run a review

```sh
code-review pytest-dev/pytest --pr 12368
code-review pytest-dev/pytest --commit 0dc036035107b213c9b73bf965cbd7356111b85a
```

Use `--context-file REPO_PATH` for a related Python file outside the diff. The reviewer fetches the file at the reviewed revision. The correctness pass and critic can use selected definitions, cleanup code, and nearby hunks as evidence. When the relevant changed and supporting files are available, the reviewer also checks Python test fixture binding and cached-instance cleanup directly in the syntax tree. These checks require a changed-line anchor and operate independently of the model critic.

Standard output is a Pydantic-validated JSON report. Each finding includes `file_path`, `line_number`, `line_side`, `category`, `severity`, `issue_summary`, and `suggested_fix`. Lines on `RIGHT` refer to added lines in the new version. Lines on `LEFT` refer to deleted lines in the old version. For renames, `file_path` is the current GitHub diff path. The report includes the reviewed SHA, chunk and file counts, skipped file paths, stage failures, and usage.

Exit codes are `0` for complete coverage of reviewable text, `2` for partial coverage, `3` when failures leave no completed analysis pass, and `64` for configuration or argument errors. Operational diagnostics go to standard error. Inspect `failures` and `skipped_files` even when `findings` is empty.

## Architecture

```mermaid
flowchart LR
    A[GitHub REST or offline snapshot] --> B[Ingest and chunk]
    B --> C[Summarize and combine]
    C --> D[Security pass]
    D --> E[Logic and error pass]
    E --> F[Test coverage pass]
    F --> G[Deduplicate and critique]
    G --> H[Validated review and coverage]
```

1. **Ingest.** Follow GitHub pagination, pin commit pages, and check the PR head and base across pagination. Validate each patch against its hunk headers and file totals. Recover missing text patches from bounded snapshots when possible.
2. **Understand.** Summarize each chunk and combine bounded groups into a review-level scope summary. Pass the overall and neighboring summaries downstream alongside the source chunk.
3. **Review.** Run each specialty against every chunk. Validate the response types, the stage's categories, and the changed-line anchors. Provide a bounded sample of changed test summaries as coverage context.
4. **Critique.** Remove exact duplicates and low-confidence candidates. Ask the critic to keep only evidence-backed candidate IDs and prefer one comment per root cause. Recheck the IDs locally.
5. **Compile.** Sort the surviving comments and report coverage gaps and usage. Failed chunks and critic batches are recorded independently so successful work remains available.

## Model and usage plan

Start the benchmark with `LLM_MODEL=gpt-5.4-mini` and `LLM_REASONING_EFFORT=low`. The CLI uses one model and effort setting for all model stages in a run. The stage-specific settings below are candidates to test after measuring that baseline. Effort and token usage are different. A low-effort pass can still use many input tokens when it reviews every chunk. [GPT-5.4 mini model reference](https://developers.openai.com/api/docs/models/gpt-5.4-mini).

| Stage | Model and effort | Expected usage and next step |
| --- | --- | --- |
| GitHub ingestion and chunking | No model | Zero model tokens. Measure file coverage and chunk counts. |
| Change understanding | GPT-5.4 mini, low | Short outputs across every chunk. Compare GPT-6 Luna for summaries after establishing the baseline. |
| Security review | GPT-5.4 mini, low initially | Reads every chunk. Try medium effort on difficult cases if the baseline misses verified defects. |
| Logic and error handling | GPT-5.4 mini, low initially | Reads every chunk. Try medium effort on known misses, especially lifecycle and cross-file problems. |
| Missing tests | GPT-5.4 mini, low | Reads every chunk and a bounded sample of changed test summaries. Monitor false alarms on clean controls. |
| Critic | GPT-5.4 mini, low initially | Runs on candidate batches only. Test medium effort against held-out controls if unsupported warnings survive. |
| Final report and benchmark scoring | No model | Zero additional model tokens. The report records requests, tokens, and estimated cost when rates are supplied. |

Reserve high effort for a focused comparison on difficult, labeled changes. Use the same diffs and scoring rules for each comparison and keep the configuration that improves measured quality at an acceptable cost. Check platform rates before estimating dollars. [GPT-6 Luna model reference](https://developers.openai.com/api/docs/models/gpt-6-luna), [OpenAI API pricing](https://developers.openai.com/api/docs/pricing).

```text
reviewer/
  cli.py, config.py       Entry point and environment settings
  github.py, diff.py      REST ingestion and line-aware chunking
  graph.py, prompts.py    LangGraph nodes and stage instructions
  models.py               Pydantic input, output and inference contracts
  llm.py, retry.py        Structured inference, retries and usage
evals/
  run.py, scoring.py      Local evaluation and metric calculation
  sample.json             Pinned bug labels and clean control
  snapshots/              Cached upstream GitHub diffs and license
tests/                    Diff, transport, graph and scorer tests
DECISIONS.md               Engineering trade-offs
```

## Benchmark

### Django #34878 — original miss and regression retest

After adding function-local import resolution and class hierarchy evidence, the [live retest](https://github.com/venkattejaodela/proj2/actions/runs/53169617143) reported the missing renderer attribute at line 42. The [saved finding](evals/django-live-retest.json) describes the correct AttributeError. Django's guarded lookup also accommodates custom implementations. The scoring rule was unchanged. This case informed the improvement, so the retest does not measure generalization to new repositories.

| Run | Caught | Elapsed | Requests | Reported tokens | Stage failures |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | 0/1 | 48.5 s | 7 | 13,436 | 0 |
| Retest | 1/1 | 49.4 s | 7 | 13,491 | 0 |

The unchanged dashboard pipeline **missed** [Django #34878](https://code.djangoproject.com/ticket/34878) on its first [live run](https://github.com/venkattejaodela/proj2/actions/runs/53169075675). The [label](evals/django-live.json) was pinned before inference and scored separately from the pytest dataset. The [result](evals/django-live-result.json) contains no findings and no stage failures.

| Model | Caught | Elapsed | Requests | Input tokens | Output tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gemini 3.1 Flash-Lite, low | 0/1 | 48.5 s | 7 | 12,439 | 997 |

The [changed line](https://github.com/django/django/blob/439242c5943e16dd5a3a68fadac76e5e723eb323/django/template/autoreload.py#L42) reads the default renderer's engine before checking its type. [TemplatesSetting](https://github.com/django/django/blob/439242c5943e16dd5a3a68fadac76e5e723eb323/django/forms/renderers.py#L103) lacks that attribute. The [upstream fix](https://github.com/django/django/commit/fe835c2355072fc2b7a0fbbc57d05477c7ee6ce9) uses a guarded lookup and adds a regression test. No clean control was run, so the false alarm rate is undefined.

To repeat, choose **django** in the manual Verify live dashboard review workflow. A green run indicates successful execution. Check the LIVE_RESULT matched list for detection. The live-only case has no offline snapshot.

### Live single-commit verification

The [Gemini 3.1 Flash-Lite run](https://github.com/venkattejaodela/proj2/actions/runs/53168291069) reviewed [pytest c8792bd](https://github.com/pytest-dev/pytest/commit/c8792bd0800b8ffc536a6ce251f9eb3075b5f5fa) in 41.6 seconds excluding runner setup. It completed with zero stage failures and one finding, a logic bug at `src/_pytest/python.py:855` matching [pytest-12065](https://github.com/pytest-dev/pytest/issues/12065). The Python source check independently detected this finding. The combined result does not establish that Gemini alone identified it.

| Same commit | Matched known bug | Requests | Reported tokens |
| --- | --- | ---: | ---: |
| Earlier dashboard report | No | 28 | 88,456 |
| Updated dashboard pipeline | Yes | 6 | 58,289 |

The new run reported 56,862 input and 1,427 output tokens. This comparison covers one known regression, with different execution environments and no clean control. It does not estimate a general catch rate or false alarm rate.

The sample uses two historical pytest regression-introducing commits and one paired fix as a clean control. The labels use a changed-line range, category, and multiple symptom patterns to distinguish the known bug from an unrelated warning on the same line. The clean label is scoped to the bundled diff and is subject to re-adjudication if a reviewer finds a valid issue. See the maintainer reports and snapshot license. [Static method regression](https://github.com/pytest-dev/pytest/issues/12065), [unittest retention regression](https://github.com/pytest-dev/pytest/issues/12367).

The two regression snapshots include the same three pytest implementation modules from their respective reviewed revisions. These files provide fixture binding and teardown evidence outside the changed lines. The reviewer selects excerpts from source identifiers and receives neither the ground-truth labels nor any files from a later fix commit when reviewing a bug case.

```sh
# Check snapshot provenance fields, patch syntax and label anchors offline.
code-review-eval evals/sample.json --validate-only

# Run the baseline against cached diffs, with no GitHub requests.
LLM_MODEL=gpt-5.4-mini LLM_REASONING_EFFORT=low code-review-eval evals/sample.json --write-reports reports.json

# Run the scorer entirely offline against saved reports.
code-review-eval evals/sample.json --reports reports.json

# Print the JSON Schema for dataset authors.
code-review-eval --schema
```

Datasets can be a JSON array or JSONL with one case per line. Each case names a pinned repository commit, a relative snapshot path, a historical issue and fix SHA, and its expected bugs or clean-control annotation. Snapshots use the `ChangeSet` model in `reviewer/models.py`. For additional cases, save `GitHubClient.fetch(repo, commit=sha).model_dump_json()` as a snapshot, then add labels referencing changed lines in that snapshot. Keep bug labels and fix descriptions out of model input. When tuning prompts, use a held-out set to measure whether lower noise preserves bug catch rate.

- **True positives** count distinct labeled bugs matched by a finding. **Bug catch rate** divides that count by all labeled bugs, including bugs missed in incomplete runs.
- **False positives** count warnings in clean controls. **False alarm rate** is the share of resolved clean controls with at least one warning. A clean case with an incomplete review and zero findings is unresolved. The report includes complete, partial, and failed review counts.
- The scorer assigns each finding to at most one bug. Evidence patterns are a transparent approximation of semantic equivalence. Inspect per-case findings when a correct claim uses unexpected wording, or when a clean control reveals a new defect.

| Run | Bug cases | True positives | Bug catch rate | Clean controls | False positives | False alarm rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Scripted scorer test | 2 | 1 | 50% | 1 | 1 | 100% |
| Gemini 3.1 Flash-Lite, low effort, partial | 2 | 0 | 0% | 1 | 2 | 100% |
| Gemini 3.1 Flash-Lite, low effort, batched, partial | 2 | 0 | 0% | 1 | 1 | 100% |
| Gemini 3.1 Flash-Lite, low effort, paced and checkpointed, complete | 2 | 0 | 0% | 1 | 1 | 100% |
| Gemini 3.1 Flash-Lite, expanded source context, complete | 2 | 0 | 0% | 1 | 0 | 0% |
| Offline replay of expanded-source Gemini responses with Python source checks | 2 | 2 | 100% | 1 | 0 | 0% |
| [Fresh Gemini 3.1 Flash-Lite with Python checks](evals/gemini-verified-reports.json) | 2 | 2 | 100% | 1 | 1 | 100% |
| [Same responses replayed after import fix](evals/gemini-verified-replay.json) | 2 | 2 | 100% | 1 | 0 | 0% |
| [Milestone 1, original live bug reviews plus fresh clean rerun](evals/gemini-milestone1-reports.json) | 2 | 2 | 100% | 1 | 0 | 0% |

All three milestone reviews completed. The Python checks detected the static method binding bug (`pytest-12065`) and retained test instance (`pytest-12367`). The first full live run used low reasoning and recorded 95 requests. It incorrectly flagged a removed `gc` import that had moved into a generated test module. The reviewer now checks for the import, its use and a pytest run in the same test before filtering that warning.

Replaying the original responses removed the warning and left both bug reports unchanged. A separate live review of the clean control with a new checkpoint also produced zero findings. The final row combines those two original bug reviews with that new control. These three cases guided development. The false alarm rate covers only one clean control and excludes six additional ungraded findings on the buggy revisions.

Reproduce the milestone scores offline with `python -m evals.run evals/sample.json --reports evals/gemini-milestone1-reports.json`.

The bundled live run used Gemini 3.1 Flash-Lite with low reasoning through Google AI Studio. All three cases completed as `partial` reviews because the free endpoint returned transient 503 responses, rate limits, read timeouts, and a small number of malformed outputs. The run made 121 requests, received 126,423 input tokens and 6,605 output tokens, and had 18 responses without provider usage metadata. Cost is therefore not estimated. The measured 0% bug catch rate and 100% false alarm rate describe this quota-constrained partial run, not a stable quality baseline. The full reports are stored in `evals/gemini-reports.json`.

The batched run used `--batched`, a 45-second HTTP timeout, up to three HTTP attempts, and up to two structured-output attempts. The benchmark recorded 59 requests, 132,115 reported input tokens, 6,256 reported output tokens, and 10 attempts without usage metadata. The separate structured-output probe is excluded. The two live runs used different retry settings. Across these observations the batched run used about 51% fewer requests and about 5% more reported input tokens. [Batched report](evals/gemini-batched-reports.json).

The earlier batched run recorded zero complete and three partial reviews after HTTP 429 and 503 errors and responses that failed validation. The scripted row verifies the scorer with deliberately supplied reports.

The paced and checkpointed run completed all three reviews with zero recorded stage failures. It used batches with automatic splitting, a limit of eight requests per minute, up to four HTTP attempts, up to two structured-output attempts, a 45-second HTTP timeout, and a 4,500-token completion limit. It recorded 68 requests, 139,675 reported input tokens, 6,506 reported output tokens, and 18 requests without usage metadata. Offline scoring reproduced the live metrics. The clean control received one warning, yielding a 100% false alarm rate for the single control. Neither of the two labeled bugs was detected. [Complete report](evals/gemini-resumed-reports.json).

The expanded-source run completed all three reviews and scored zero warnings on the single clean control. Both labeled bugs were still missed. The run started at low effort with the same pacing and retry settings. Corrective requests after truncation used minimal reasoning and could increase the completion limit to 8,000 tokens. Checkpointed usage was 107 requests, 223,956 reported input tokens, 10,964 reported output tokens, and 23 requests without usage metadata. Uncheckpointed attempts from earlier invocations are excluded. Offline scoring reproduced the live metrics. [Expanded-source report](evals/gemini-context-reports.json).

The [earlier offline replay](evals/gemini-python-checks-replay.json) applied the syntax-tree checks to saved expanded-source Gemini responses. It detected both labeled bugs and reported zero warnings on the clean control without making provider requests.
