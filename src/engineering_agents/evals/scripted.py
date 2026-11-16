"""Scripted agent behaviour for deterministic end-to-end scenarios (no model): the CI tests and the demo without a GPU.

``coupon_repair_scenario`` drives the full graph on the coupon-limit task: intake, analysis, plan, a first
implementation that misses the bug, tests written in parallel, validation failing, the Failure Analysis agent
classifying it, a targeted repair, review approval, clean-environment validation and delivery.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from engineering_agents.llm.fake import ScriptedProvider, finish, respond
from engineering_agents.llm.types import LLMRequest, LLMResponse, Provider

COUPON_TEST = """from __future__ import annotations


def test_limit_reached(client, admin_headers, auth_headers, make_product) -> None:
    coupon = {"code": "ONCE", "percent_off": 5, "max_redemptions": 1}
    client.post("/coupons", json=coupon, headers=admin_headers)
    product = make_product(stock=5)
    payload = {"items": [{"product_id": product.id, "quantity": 1}], "coupon_code": "ONCE"}
    assert client.post("/orders", json=payload, headers=auth_headers).status_code == 201
    second = client.post("/orders", json=payload, headers=auth_headers)
    assert second.status_code == 400
    assert second.json()["error"]["message"] == "coupon fully redeemed"
"""


def _classify(request: LLMRequest) -> LLMResponse:
    text = "\n".join(m.content for m in request.messages)
    fingerprints = sorted(set(re.findall(r"fingerprint ([0-9a-f]{12})", text)))
    return finish(
        verdicts=[
            {
                "fingerprint": fp,
                "classification": "code_defect",
                "reason": "validate_coupon still lets the redemption count reach max_redemptions + 1",
            }
            for fp in fingerprints
        ],
        summary="the implementation did not change the limit check",
    )


def coupon_repair_scenario() -> ScriptedProvider:
    provider = ScriptedProvider()
    provider.add(
        "intake",
        finish(
            summary="Coupons must not be redeemed more than max_redemptions times",
            task_kind="bug_fix",
            criteria=[
                {
                    "id": "AC1",
                    "text": "a coupon with max_redemptions=N is accepted exactly N times; the next "
                    "order is rejected with 'coupon fully redeemed'",
                    "kind": "behaviour",
                }
            ],
        ),
    )
    provider.add(
        "repo_analysis",
        respond("", [("rank_files", {"query": "coupon max_redemptions redeemed"})]),
        finish(
            summary="the limit check lives in validate_coupon",
            candidates=[
                {"path": "app/services/coupons.py", "reason": "validate_coupon compares redemptions", "score": 1.0}
            ],
            related_tests=["tests/test_coupons.py"],
            conventions=["errors are AppError subclasses"],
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
    # first attempt: touches the right file but misses the comparison
    provider.add(
        "implementation",
        respond("", [("read_file", {"path": "app/services/coupons.py", "start_line": 1, "end_line": 60})]),
        respond(
            "",
            [
                (
                    "replace_in_file",
                    {
                        "path": "app/services/coupons.py",
                        "old": "def normalize_code(code: str) -> str:\n",
                        "new": "def normalize_code(code: str) -> str:\n    # codes are case-insensitive\n",
                    },
                )
            ],
        ),
        finish(summary="normalised coupon codes", files_changed=["app/services/coupons.py"]),
    )
    provider.add(
        "test_engineer",
        respond("", [("create_file", {"path": "tests/test_coupon_limit.py", "content": COUPON_TEST})]),
        finish(
            summary="regression test for the redemption limit",
            test_files=["tests/test_coupon_limit.py"],
            criteria_map={"AC1": ["tests/test_coupon_limit.py::test_limit_reached"]},
        ),
    )
    provider.add("failure_analysis", _classify)
    # the repair
    provider.add(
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
        respond("", [("run_tests", {"selection": ["tests/test_coupon_limit.py"]})]),
        finish(summary="the limit check now stops at max_redemptions", files_changed=["app/services/coupons.py"]),
    )
    provider.add(
        "reviewer",
        respond("", [("git_diff", {})]),
        finish(verdict="approve", summary="minimal fix with a regression test", criteria_met={"AC1": True}),
    )
    return provider


class PerTaskScenario(Provider):
    """A fresh copy of a scripted scenario for every task (the no-model demo can run it more than once)."""

    name = "fake"

    def __init__(self, factory: Callable[[], ScriptedProvider] = coupon_repair_scenario) -> None:
        self.factory = factory
        self.scenarios: dict[str, ScriptedProvider] = {}

    async def complete(self, request: LLMRequest) -> LLMResponse:
        task = str(request.metadata.get("task", ""))
        if task not in self.scenarios:
            self.scenarios[task] = self.factory()
        return await self.scenarios[task].complete(request)
