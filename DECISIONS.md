# Engineering decisions

## Line-aware chunking

GitHub's [PR file listing](https://docs.github.com/en/rest/pulls/pulls#list-pull-requests-files) and [commit endpoint](https://docs.github.com/en/rest/commits/commits#get-a-commit) provide per-file patches, rename metadata, and line totals. Parse both unified diff coordinates and verify patch contents before splitting. Each chunk fits a byte budget derived from the configured context limit. UTF-8 bytes are a conservative proxy for token counts on byte-based tokenizers. The model wrapper also checks the full message and schema size with room for the completion and one corrective message. Use the context limit for the configured endpoint and model.

Keep small hunks intact. Split larger hunks on source lines and attach original coordinates and fragment markers when one physical line exceeds the budget. This gives deterministic anchors and bounds every call. Adjacent summaries supply some cross-boundary context. A bug that depends on distant code or state can remain unverified with diff-only evidence.

Try to rebuild omitted or malformed text patches from pinned GitHub content. PR recovery uses the merge base and the head repository. Commit recovery uses the first parent, or an empty base for a root commit. Recovery caps each snapshot at 2 MB and bounds the line comparison size. GitHub listing caps, unavailable snapshots, non-UTF-8 files that require recovery, and unsupported source records appear as coverage gaps. Zero-line metadata changes and content with no changed text are listed in `skipped_files`. PRs that change during pagination require a new run because line anchors can shift.

## Noise reduction

Each pass must identify a concrete trigger, change, consequence, and actionable fix. Security findings require a supported trust boundary or control failure. Test findings require a specific regression case and evidence of a gap. A diff that happens to omit test files provides insufficient evidence by itself.

Local validation constrains category and line anchors before candidates reach the critic. Exact deduplication and a low-confidence filter reduce the candidate pool. The critic sees the affected source chunk, candidate evidence, and a bounded sample of test context. It approves candidate IDs, preserving original anchors and avoiding free-form rewriting. The finalizer removes exact duplicates again across chunks. Similar descriptions on different anchors can still survive when evidence spans different chunks.

The prompts and critic favor precision and have deterministic filter tests. The live benchmark needs a configured model to measure how that trade-off affects detection and false alarms.

## Retry and failure policies

Retry transient HTTP responses and network failures with exponential backoff and jitter. Honor server retry hints within a 60-second cap. A longer requested delay ends the unit of work with a visible failure. Permanent HTTP errors fail immediately. Malformed output or invalid anchors, categories and IDs receive bounded corrective retries with a fresh structured response. Provider-level strict schemas and local Pydantic validation both apply. The HTTP retry limit applies to each inference attempt independently.

Process one graph stage at a time and catch operational failures at file, chunk, or critic batch scope. A failed local summary leaves the review passes free to use the raw chunk. A failed critic batch contributes no unverified comments. Other chunks and batches still contribute findings. Logs and report failures carry the stage and affected scope. A downstream automation can use the CLI exit code to decide whether to accept a partial review.

## Cost and throughput

Reuse an HTTP connection pool for each API and send bounded source chunks. Local summaries inform all three passes, and an eight-way reduction supplies compact global context. Skip critic calls for empty or low-confidence-only candidate sets, and batch approved-ID decisions. Sequential requests make usage aggregation and rate-limit behavior predictable. Large reviews take longer and spend more in proportion to the reviewable chunks.

Count every model HTTP attempt, including transport retries and rejected model outputs. Sum usage reported by the provider and count attempts without usable usage separately. Estimate dollars from configured input and output rates only when usage is available for all attempts. This estimate uses the specified flat token rates.

## Factory return types

For an added Python expression such as `choose_backend().buffer`, follow an unambiguous local import, including aliases and imports inside functions. Prefer modules imported on changed lines within the three-module limit. Include short factory definitions and a bounded outline of sibling classes, methods and assignments in the evidence available to the model and critic. A class outline can be incomplete, especially with dynamic attributes or external bases. This evidence alone never emits a finding.

The lookup handles direct calls to imported names. It skips ambiguous aliases, indirect assignments and long factories. These limits constrain source reads and token use. A benchmark case used to design this change is a regression check in subsequent runs, not an independent measure of accuracy.
