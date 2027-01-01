"""Stage instructions, tuned to require an introduced, consequential defect."""

from .models import Category

SUMMARY = (
    "Summarize what behavior changed, what callers or data it affects, and note uncertainty. "
    "Describe observable changes only. Keep each field under 180 characters."
)
ROLLUP = (
    "Combine these observations into the overall intent and scope of the change. Preserve "
    "important cross-file behavior and uncertainty. Keep each field under 180 characters."
)
REVIEW = (
    "Report only consequential issues introduced by this diff. For each finding name the "
    "trigger, the changed behavior, and the concrete consequence. Cite a changed line: "
    "RIGHT uses new coordinates on + lines; LEFT uses old coordinates on - lines. "
    "Use the chunk and summaries as evidence. Summaries are hints, not proof. Give a targeted "
    "fix, keep each field concise, and return an empty findings list if evidence is insufficient. "
    "Ignore formatting, naming, refactors and pre-existing problems. Low severity requires a real impact."
)
PASSES = {
    "security": (
        (Category.SECURITY,),
        "Check violated authorization or trust boundaries, sensitive data exposure and unsafe input handling. "
        "Require an evidenced source, missing control and reachable security consequence.",
    ),
    "correctness": (
        (Category.LOGIC, Category.ERROR),
        "Check wrong outputs, state changes, lifecycle, boundary conditions and missing recovery. "
        "For a configurable factory, compare concrete implementations and their inherited members. "
        "A property supplied by a mixin may be absent on a sibling implementation. Check whether "
        "a direct lookup could raise AttributeError before any type check. Name the affected "
        "implementation and attribute. Class outlines are partial; do not assume all members are listed. "
        "Trace changed object lookups back to their actual runtime receiver and check ordinary methods "
        "alongside static and class methods when binding differs. For new instance fields or caches, trace "
        "ownership through subclass cleanup and check whether teardown clears every strong reference. "
        "Identify the concrete trigger and consequence in the issue summary. Respect existing guards and invariants.",
    ),
    "tests": (
        (Category.TEST,),
        "Identify a specific meaningful newly changed behavior with a realistic regression path "
        "that warrants an unrepresented test. Inspect any changed-test context. The absence of "
        "a test file in the diff does not establish lack of coverage. If relevant coverage could "
        "exist and the diff provides no positive evidence of a gap, return an empty list. Trace helper "
        "calls and generated test bodies, including assertions inside strings executed by a test runner. "
        "If the evidence shows a runtime defect, leave that report to the correctness pass.",
    ),
}
CRITIC = (
    "For configurable factories, check the factory source and class hierarchy. A concrete "
    "alternative missing a mixin can establish a trigger even when the default works. "
    "Keep only candidate IDs for independently supported, actionable defects or specific coverage gaps "
    "introduced by this change. Verify the anchor, exact trigger, actual consequence, and supporting "
    "lines. Reject speculative conditions, unsupported claims about external code, pre-existing issues, "
    "style, and tests the change already covers. For test claims, require a concrete regression case "
    "and positive evidence of a coverage gap. Before approving any removal claim, trace the replacement "
    "on the new side across the chunk and supporting context. A test body embedded in a string can "
    "assert the same behavior as a deleted outer assertion when that body is executed. "
    "Keep one ID per root cause, favoring the clearest "
    "anchor and fix. Return an empty keep_ids list if none survive."
)
