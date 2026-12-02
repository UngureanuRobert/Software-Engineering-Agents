"""End to end, no model: two engineers resolve the coupon-limit task independently and both changes pass validation,
but only one is right. The independent tests, written from the specification, pick it, and the benchmark's hidden
tests confirm the delivery (and score both candidates for the analysis).

Engineer 1 (the greedy one) makes the limit stop one redemption too early; its own test only checks that the second
order is rejected, so it passes validation. Engineer 2 makes the real fix. The test agent writes one right test and
one with an expectation the issue never states; nobody passes the second one, so it does not count.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from engineering_agents.domain.models import Mode, Outcome
from engineering_agents.engine.local import LocalEngine
from engineering_agents.evals.runner import BenchConfig, LocalDriver, run_benchmark
from engineering_agents.evals.scripted import COUPON_TEST
from engineering_agents.llm.fake import ScriptedProvider, finish, respond
from engineering_agents.llm.types import LLMRequest, LLMResponse
from tests.e2e.test_local_engine import runtime_for

pytestmark = pytest.mark.slow

OWN_WEAK_TEST = """from __future__ import annotations


def test_second_order_is_rejected(client, admin_headers, auth_headers, make_product) -> None:
    coupon = {"code": "CAP", "percent_off": 5, "max_redemptions": 1}
    client.post("/coupons", json=coupon, headers=admin_headers)
    product = make_product(stock=5)
    payload = {"items": [{"product_id": product.id, "quantity": 1}], "coupon_code": "CAP"}
    client.post("/orders", json=payload, headers=auth_headers)
    assert client.post("/orders", json=payload, headers=auth_headers).status_code == 400
"""

INDEPENDENT_TESTS = """from __future__ import annotations


def coupon_order(client, admin_headers, auth_headers, make_product, code):
    client.post("/coupons", json={"code": code, "percent_off": 5, "max_redemptions": 1}, headers=admin_headers)
    product = make_product(stock=5)
    payload = {"items": [{"product_id": product.id, "quantity": 1}], "coupon_code": code}
    return lambda: client.post("/orders", json=payload, headers=auth_headers)


def test_the_limit_allows_exactly_max_redemptions(client, admin_headers, auth_headers, make_product) -> None:
    place = coupon_order(client, admin_headers, auth_headers, make_product, "SPEC1")
    assert place().status_code == 201
    second = place()
    assert second.status_code == 400
    assert second.json()["error"]["message"] == "coupon fully redeemed"


def test_the_rejection_message(client, admin_headers, auth_headers, make_product) -> None:
    place = coupon_order(client, admin_headers, auth_headers, make_product, "SPEC2")
    place()
    assert place().json()["error"]["message"] == "coupon used up"  # not what the issue says
"""


def _edit(old: str, new: str) -> LLMResponse:
    return respond("", [("replace_in_file", {"path": "app/services/coupons.py", "old": old, "new": new})])


BASE_CHECK = "coupon.redemptions > coupon.max_redemptions"
ENGINEERS: dict[float | None, list[LLMResponse]] = {
    None: [  # the greedy engineer: stops one redemption early, with a test that cannot tell
        _edit(BASE_CHECK, "coupon.redemptions >= coupon.max_redemptions - 1"),
        respond("", [("create_file", {"path": "tests/test_coupon_cap.py", "content": OWN_WEAK_TEST})]),
        finish(summary="the coupon limit is enforced", files_changed=["app/services/coupons.py"]),
    ],
    0.7: [  # the sampled engineer: the real fix and a regression test
        _edit(BASE_CHECK, "coupon.redemptions >= coupon.max_redemptions"),
        respond("", [("create_file", {"path": "tests/test_coupon_limit.py", "content": COUPON_TEST})]),
        respond("", [("run_tests", {"selection": ["tests/test_coupon_limit.py"]})]),
        finish(summary="the limit check stops at max_redemptions", files_changed=["app/services/coupons.py"]),
    ],
}


def engineers() -> Callable[[LLMRequest], LLMResponse]:
    """Both engineers share the agent name; each one is recognised by its temperature and follows its own script."""
    steps: dict[str, int] = {}

    def answer(request: LLMRequest) -> LLMResponse:
        node = request.metadata["node"]
        step = steps.get(node, 0)
        steps[node] = step + 1
        return ENGINEERS[request.temperature][step].model_copy(deep=True)

    return answer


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
    answer = engineers()
    provider.add("candidate", *[answer] * 7)
    provider.add(
        "test_engineer",
        respond("", [("create_file", {"path": "tests/test_coupon_spec.py", "content": INDEPENDENT_TESTS})]),
        finish(summary="tests for the redemption limit", test_files=["tests/test_coupon_spec.py"]),
    )
    provider.add(
        "reviewer",
        respond("", [("git_diff", {})]),
        finish(verdict="approve", summary="minimal fix with a regression test", criteria_met={"AC1": True}),
    )
    provider.add("security", finish(verdict="approve", summary="no security impact"))
    return provider


async def test_the_independent_tests_choose_the_right_change(tmp_path: Path) -> None:
    rt = runtime_for(tmp_path, scenario())
    config = BenchConfig(suite="all", ids=["shopapi-coupon-max-redemptions"], mode=Mode.ENSEMBLE, candidates=2)
    run = await run_benchmark(
        config,
        driver=LocalDriver(LocalEngine(rt), poll_s=0.2),
        store=rt.store,
        sandbox=rt.sandbox,
        output=tmp_path / "run.json",
        progress=lambda _: None,
    )
    result = run.results[0]
    assert result.outcome == Outcome.DELIVERED.value, result.outcome_reason
    assert result.resolved, result.hidden_failing  # the hidden tests pass on the delivered change
    assert (
        "tests/test_coupon_limit.py" in result.files_changed and "tests/test_coupon_spec.py" not in result.files_changed
    )
    by_lane = {c["lane"]: c for c in result.candidates}
    # both changes passed validation; only the chosen one passes the hidden tests
    assert by_lane["candidate-1"]["valid"] and by_lane["candidate-2"]["valid"]
    assert by_lane["candidate-2"]["chosen"] and not by_lane["candidate-1"]["chosen"]
    assert by_lane["candidate-2"]["hidden_passed"] == by_lane["candidate-2"]["hidden_total"] > 0
    assert by_lane["candidate-1"]["hidden_passed"] < by_lane["candidate-1"]["hidden_total"]
    # two independent tests fail on the base; the engineer-2 change passes the right one, nobody the wrong one
    assert (by_lane["candidate-2"]["independent_passed"], by_lane["candidate-2"]["independent_total"]) == (1, 2)
    assert by_lane["candidate-1"]["independent_passed"] == 0
    assert run.summary["some_candidate_resolves"] == 1
