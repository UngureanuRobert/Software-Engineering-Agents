"""CI gate on the no-model benchmark runs: the harness must tell a correct change from no change, and the
deterministic review baseline must not regress.

    uv run python scripts/ci_gate.py --oracle oracle.json --noop noop.json --review review.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle", type=Path, required=True)
    parser.add_argument("--noop", type=Path, required=True)
    parser.add_argument("--review", type=Path)
    args = parser.parse_args()

    problems: list[str] = []
    oracle = load(args.oracle)["summary"]
    noop = load(args.noop)["summary"]
    if oracle["task_success_rate"] != 100.0:
        rate, unresolved = oracle["task_success_rate"], oracle.get("unresolved")
        problems.append(f"oracle must resolve every task, got {rate}% ({unresolved})")
    if oracle.get("missing_approvals") or oracle.get("unexpected_approval_requests"):
        problems.append("oracle: approval handling differs from the task definitions")
    resolved_by_noop = [r for r in load(args.noop)["results"] if r["resolved"] and r["expected_outcome"] == "resolved"]
    if resolved_by_noop:
        problems.append(f"noop 'resolved' tasks that need a change: {[r['task_id'] for r in resolved_by_noop]}")
    print(f"oracle {oracle['task_success_rate']}%  noop {noop['task_success_rate']}%")

    if args.review:
        review = load(args.review)["summary"]["deterministic"]
        print(f"review (deterministic): {json.dumps(review)}")
        if review["false_alarm_rate"] != 0.0:
            problems.append(f"deterministic review flags clean changes: false alarm rate {review['false_alarm_rate']}")
        if review["recall_by_category"].get("tests") != 1.0:
            problems.append("deterministic review no longer catches the weakened-test cases")

    for problem in problems:
        print(f"FAIL: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
