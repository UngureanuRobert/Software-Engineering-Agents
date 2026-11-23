# ADR-006: Validation independent of the model

**Status:** accepted

## Context
A model will happily report that its change works. Reviews by another model share the same blind spots.

## Decision
- A change is accepted only on executed evidence, by a deterministic pipeline (`engineering_agents.validation.pipeline`):
  syntax, targeted tests, the full suite, fail-to-pass (new tests must fail on the base commit and pass on the
  change), diff-aware lint and type check, diff checks (tampering with existing tests, protected paths, scope,
  dependency changes that need approval) and behavioural probes.
- Static checks are diff-aware and split by what they mean: correctness findings (syntax, undefined or redefined
  names, likely bugs, type errors) block; style findings (line length, import order, unused imports or loop
  variables, modernisations) are warnings passed to the reviewer and written into the PR. Decided after the first
  model runs: a correct, fully tested fix stayed undeliverable because of line length in a new test file.
- The final validation runs in a clean sandbox from the delivered tree.
- The benchmark scores with *hidden* tests the agents never see: they are added to the evaluation archive only,
  never to a workspace, a repository or an image (`tests/unit/test_catalog_and_scoring.py` checks it).
- Review and security agents still review — their verdict can block a delivery, never approve one on its own — and
  how well they review is measured separately (ADR-010, review benchmark).

A checker that crashes is a failure, not a clean result. Collection hooks in a `conftest.py` and changes to the
pytest configuration block delivery unless the issue asks for test changes. An approval covers a hash of the content
that was approved: if a repair changes it, a person decides again.

## Consequences
- "The model said so" is never a reason for an outcome; outcomes cite validation reports.
- The review benchmark showed what the deterministic layer alone catches (weakened tests) and what it cannot
  (logic errors, scope creep, missing criteria, most security issues), which is the job of the review agents.
