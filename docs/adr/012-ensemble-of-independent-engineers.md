# ADR-012: Ensemble mode: independent engineers, chosen by independent tests

**Status:** accepted (2026-12-02); implemented; measured on a GPU on two fresh held-out sets (2026-12-03 to 05)

## Context
Two runs with `qwen3-coder:30b` on one GPU (results in the README) showed where the graph mode loses tasks:
- On the development run, 9 of 24 tasks escalated. The hidden tests were run on every tree they produced: in 7 of
  the 9 the code was right. Validation rejected it because a test the Test Engineering agent had written without
  seeing the code expected something the issue never said (an error message, a rounding, a mock, an HTTP method), and
  the repair rounds never fixed the test. The tests that are meant to guard the code were blocking correct code.
- The repair rounds that followed burned the sandbox and call budgets: most graph failures stopped at a budget.
- The single agent, which writes its tests against its own code, resolved as many held-out tasks as graph (4/8 vs
  3/8 on the re-test) with a fifth of the model calls. It had no repair at all: two of its failures were a missing
  migration that one repair round would have fixed. Its one wrong delivery was a change its own tests could not catch.

A 30B model writes correct code more often than it writes correct tests blind, and its attempts at the same task
differ a lot from one run to the next (the same task failed in the smoke run and passed first time in the
development run).

## Decision
A fourth orchestration mode, `ensemble`, next to graph, linear and single (they stay as baselines):

1. Intake (with the clarification policy) and repository analysis, as in graph.
2. `candidates` engineers (default 3) resolve the issue **independently**, each from the base commit in its own lane:
   code and tests together, with the criteria, the decisions taken by the intake and the repository map. The first one
   runs at the configured temperature (greedy), the others sample (0.7, with a seed derived from the step, so a rerun
   samples the same way). At the same time the Test Engineering agent writes tests from the specification alone.
3. Each candidate is validated on its own (the whole visible suite, its own new tests must fail on the base, lint and
   types on changed lines, diff checks). While none passes, the two closest (fewest failures) are repaired, at most
   twice each, by their own engineer, who gets its diff and the failures.
4. The independent tests are run on the base and on every valid candidate (`cross_check`). They **rank** the
   candidates instead of blocking them: a test that passes on the base is ignored; one that fails on every valid
   candidate is *suspect* (on the development run such tests were the blockers); the others are *credible* — at
   least one independent implementation agrees with them. The candidate passing the most credible tests wins; ties
   go to the change that asks for no approval the intake did not foresee, then to fewer files, then to the first
   candidate (orchestrator/selection.py).
5. If the chosen change fails a credible test that another candidate passes, its engineer gets those tests once and
   decides, against the issue, whether its code or the test is wrong. If that repair breaks validation, the change
   as it was is kept.
6. Review and security review as in graph. Findings go back to the chosen candidate's engineer (twice at most); a
   rejection, or findings that cannot be fixed, move on to the next valid candidate. Approvals, the clean-environment
   validation and delivery are unchanged. The independent tests are not part of the delivered change; the pull
   request says how many of them the change passes.

A run on the laptop with a 3B model, before any GPU run, added three guards: an engineer of the first round (and the
test agent) cannot finish before it changed a file, an agent that repeats one identical call five times must give its
final answer, and a review that ends without a verdict is tried once more.

After the first fresh held-out run (5/8, the same as the single agent), two more rules: an engineer that changes
nothing for review findings sends its answer to the reviewers, and if they keep their findings the independent tests
decide (a change passing every credible one goes on as a draft with the findings marked as disputed); and an issue that
says a decision is not taken yet gets the intake to look at that sentence once more.

The benchmark scores every candidate with the hidden tests as well (`candidates` in the run file, analysis only), so
a failure can be traced to the candidates (none was right) or to the choice (a right one was there).

## Consequences
- Independent tests keep their value (catching a change whose own tests cannot see its mistake, as in the
  end-to-end scenario in tests/e2e/test_ensemble_e2e.py) without the cost seen on the development run (a wrong test
  blocking right code).
- More model calls run in parallel per task (3 engineers and the test agent): a task fills four of the server's
  slots, so fewer tasks run at once. The call and sandbox budgets per task need more room than graph's (about 480 calls
  and 250 sandbox runs instead of 320 and 150); the run file records the budgets used.
- Graph remains the documented design for teams with a stronger model; the benchmark compares the modes on the same
  tasks and model.
- Measured on 16 fresh held-out tasks: ensemble 11/16, single agent 10/16 (results in the README). The held-out set of the
  first two runs had been seen twice, so a third run on it would have been a re-test; two sets of eight new tasks
  (`evals/tasks/fresh` and `evals/tasks/fresh2`, each sealed before any run of the system on it) give the honest number.
