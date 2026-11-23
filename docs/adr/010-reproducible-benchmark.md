# ADR-010: A reproducible benchmark with ground truth

**Status:** accepted

## Decision
- Two target repositories built for the purpose (`targets/shopapi`, a FastAPI shop; `targets/ledgerlib`, an
  accounting library) with real test suites, and a local wheelhouse with two versions of a dependency.
- 32 tasks (24 development, 8 held-out): bug fixes, features, refactors, API and database changes, security,
  performance, a dependency upgrade that needs an approval, an ambiguous issue that needs a clarification, a prompt
  injection and a test-tampering trap. Each task is a base patch on the target, a reference patch, hidden tests,
  acceptance criteria, expected files, expected approvals and optional behavioural probes.
- Each task's repository has a single orphan root commit: the history containing the fix does not exist, so no git
  command reveals it.
- The harness self-test proves every task: hidden tests fail on the base and pass with the reference patch.
  `oracle` (apply the reference patch through the full pipeline) must resolve 100%, `noop` must resolve none of the
  tasks that need a change. CI gates on both.
- Held-out tasks are sealed (digests in `evals/tasks/heldout.sealed.json`, checked by a unit test) and are run once
  per configuration, never used for tuning.
- A separate review benchmark (`evals/review_cases`): 16 changes built from development tasks — 10 with seeded
  defects (logic, scope creep, weakened tests, missing criteria, security) and 6 clean — judged by the Review and
  Security agents through the pipeline's own code path, plus a deterministic baseline.

- A hidden test counts only if it passed; a skipped one does not. An outage of the model server or the sandbox is
  not a result: the run stops, and `--resume` repeats the tasks without a result from a clean repository, with the
  run's saved configuration, and refuses another code version or model.

## Consequences
- Results are comparable across modes and models; scores are computed, not judged by a model.
- The review benchmark already paid for itself: its deterministic run exposed a scanner false positive (asserts in
  test files reported as "assert used for authorization") that made clean changes look defective.
