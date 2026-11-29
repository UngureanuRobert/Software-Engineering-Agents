"""End to end, no model: a correct fix blocked by one wrong test of the team's own is delivered after the orchestrator
sets that test aside, and the benchmark's hidden tests confirm the delivery.

The situation of 7 of the 9 escalated development tasks of the 30B run: the implementation is right, the Test
Engineering agent wrote a test with a wrong expectation, and its repair round changes nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from engineering_agents.domain.models import Mode, Outcome
from engineering_agents.evals.scripted import COUPON_TEST
from engineering_agents.llm.fake import ScriptedProvider, finish, respond
from engineering_agents.llm.types import LLMRequest, LLMResponse
from tests.e2e.test_local_engine import bench

pytestmark = pytest.mark.slow

WRONG_TEST = """

def test_limit_message(client, admin_headers, auth_headers, make_product) -> None:
    coupon = {"code": "TWICE", "percent_off": 5, "max_redemptions": 1}
    client.post("/coupons", json=coupon, headers=admin_headers)
    product = make_product(stock=5)
    payload = {"items": [{"product_id": product.id, "quantity": 1}], "coupon_code": "TWICE"}
    client.post("/orders", json=payload, headers=auth_headers)
    second = client.post("/orders", json=payload, headers=auth_headers)
    assert second.json()["error"]["message"] == "coupon used up"  # a wrong expectation
"""


def _test_defect(request: LLMRequest) -> LLMResponse:
    text = "\n".join(m.content for m in request.messages)
    fingerprints = sorted(set(re.findall(r"fingerprint ([0-9a-f]{12})", text)))
    return finish(
        verdicts=[
            {"fingerprint": fp, "classification": "test_defect", "reason": "the test expects another message"}
            for fp in fingerprints
        ],
        summary="the new test expects a message the issue never mentions",
    )


def scenario() -> ScriptedProvider:
    provider = ScriptedProvider()
    provider.add(
        "intake",
        finish(
            summary="Coupons must not be redeemed more than max_redemptions times",
            task_kind="bug_fix",
            criteria=[
                {
                    "id": "AC1",
                    "text": "a coupon with max_redemptions=N is accepted exactly N times; the next order is rejected "
                    "with 'coupon fully redeemed'",
                    "kind": "behaviour",
                }
            ],
        ),
    )
    provider.add(
        "repo_analysis",
        finish(
            summary="the limit check lives in validate_coupon",
            candidates=[{"path": "app/services/coupons.py", "reason": "validate_coupon", "score": 1.0}],
            related_tests=["tests/test_coupons.py"],
        ),
    )
    provider.add(
        "supervisor",
        finish(
            rationale="one-line fix plus a regression test",
            subtasks=[
                {
                    "id": "S1",
                    "kind": "implement",
                    "goal": "fix the redemption limit check",
                    "files": ["app/services/coupons.py"],
                    "criteria": ["AC1"],
                },
                {"id": "T1", "kind": "tests", "goal": "regression test for the limit", "criteria": ["AC1"]},
            ],
        ),
    )
    provider.add(  # the right fix at once
        "implementation",
        respond(
            "",
            [
                (
                    "replace_in_file",
                    {
                        "path": "app/services/coupons.py",
                        "old": "coupon.redemptions > coupon.max_redemptions",
                        "new": "coupon.redemptions >= coupon.max_redemptions",
                    },
                )
            ],
        ),
        finish(summary="the limit check now stops at max_redemptions", files_changed=["app/services/coupons.py"]),
    )
    provider.add(  # one good test, one with a wrong expectation
        "test_engineer",
        respond("", [("create_file", {"path": "tests/test_coupon_limit.py", "content": COUPON_TEST + WRONG_TEST})]),
        finish(
            summary="regression tests for the redemption limit",
            test_files=["tests/test_coupon_limit.py"],
            criteria_map={"AC1": ["tests/test_coupon_limit.py::test_limit_reached"]},
        ),
    )
    provider.add("failure_analysis", _test_defect)
    provider.add(  # the repair round of the tests changes nothing: the agent keeps its expectation
        "test_engineer",
        finish(summary="the test matches my reading of the issue", test_files=["tests/test_coupon_limit.py"]),
    )
    provider.add(
        "reviewer",
        respond("", [("git_diff", {})]),
        finish(verdict="approve", summary="minimal fix with a regression test", criteria_met={"AC1": True}),
    )
    return provider


async def test_a_wrong_test_of_the_team_is_set_aside_and_the_right_fix_is_delivered(tmp_path: Path) -> None:
    run = await bench(tmp_path, Mode.GRAPH, ["shopapi-coupon-max-redemptions"], scenario())
    result = run.results[0]
    assert result.outcome == Outcome.DELIVERED.value, result.outcome_reason
    assert result.resolved, result.hidden_failing  # the benchmark's hidden tests pass on the delivery
    assert result.repairs == 1 and result.fail_to_pass >= 1
    events = (tmp_path / "data").rglob("events.jsonl")
    log = "\n".join(path.read_text(encoding="utf-8") for path in events)
    assert '"tests_set_aside"' in log and "tests/test_coupon_limit.py::test_limit_message" in log
