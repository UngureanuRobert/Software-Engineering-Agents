"""Setting aside the team's own disputed test: the policy in the supervisor and the activity on a real repository."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from engineering_agents.domain.models import (
    Failure,
    Intake,
    Mode,
    NodeKind,
    NodeResult,
    Outcome,
    Plan,
    StageResult,
    Subtask,
    TaskSpecInput,
    TaskState,
    ValidationReport,
)
from engineering_agents.engine.activities import Activities
from engineering_agents.engine.messages import SetAsideIn
from engineering_agents.orchestrator import supervisor as sv
from engineering_agents.repo.store import RepoStore, WorkspaceManager

NOW = datetime(2026, 11, 26, 12, tzinfo=UTC)
INTAKE = Intake(summary="s", criteria=[{"id": "AC1", "text": "works"}])  # type: ignore[list-item]
PLAN = Plan(
    subtasks=[
        Subtask(id="S1", goal="fix", files=["app/a.py"], criteria=["AC1"]),
        Subtask(id="T1", kind="tests", goal="tests", criteria=["AC1"]),
    ]
)
NEW = "tests/test_new.py::test_rounding[jpy]"


def failing(*nodeids: str, tree: str) -> dict[str, Any]:
    failures = [
        Failure(fingerprint=n, stage="suite", nodeid=n, file=n.split("::")[0], message="assert") for n in nodeids
    ]
    report = ValidationReport(
        tree=tree,
        kind="fast",
        ok=False,
        stages=[StageResult(name="s", ok=False)],
        failures=failures,
        failing_tests=list(nodeids),
    )
    return {"report": report.model_dump(mode="json")}


def new_state(mode: Mode = Mode.GRAPH) -> TaskState:
    state = TaskState(
        spec=TaskSpecInput(task_id="t", repo="r", issue="x" * 50, mode=mode),
        base_sha="base",
        head="base",
        repo_files=["app/a.py", "tests/test_a.py"],
        packages=["app"],
    )
    sv.start(state, NOW)
    return state


def drive(
    state: TaskState, command: Any, *, validate: Callable[[TaskState], dict[str, Any]], change: bool, stop: NodeKind
) -> Any:
    """Complete nodes until the supervisor asks for a node of kind ``stop`` or finishes. Implementation and test
    nodes change the tree when ``change`` is true."""
    outputs = {
        NodeKind.BASELINE: {"report": ValidationReport(tree="base", kind="baseline", ok=True).model_dump(mode="json")},
        NodeKind.INTAKE: {"intake": INTAKE.model_dump()},
        NodeKind.ANALYZE: {"repo_map": {"summary": "m"}},
        NodeKind.PLAN: {"plan": PLAN.model_dump()},
    }
    while isinstance(command, sv.RunNodes) and all(n.kind != stop for n in command.nodes):
        sv.mark_running(state, command.nodes, NOW)
        for node in command.nodes:
            tree = ""
            if node.kind in (NodeKind.IMPLEMENT, NodeKind.WRITE_TESTS):
                tree = f"tree-{node.id}" if change else state.head
            if node.kind == NodeKind.MERGE:
                tree = f"merged-{node.id}" if change else state.head
            out = validate(state) if node.kind == NodeKind.VALIDATE else outputs.get(node.kind, {})
            sv.apply(state, NodeResult(node_id=node.id, ok=True, tree_out=tree, output=out), NOW)
        command = sv.decide(state, NOW)
    return command


def test_one_new_test_failing_again_after_a_repair_is_set_aside() -> None:
    state = new_state()
    command = drive(
        state,
        sv.decide(state, NOW),
        validate=lambda s: failing(NEW, tree=s.head),
        change=True,
        stop=NodeKind.SET_ASIDE_TESTS,
    )
    assert isinstance(command, sv.RunNodes) and command.nodes[0].kind == NodeKind.SET_ASIDE_TESTS
    assert command.nodes[0].instructions == "tests/test_new.py::test_rounding"
    assert state.usage.repairs == 1 and state.test_failures["tests/test_new.py::test_rounding"] == 2
    # the test is taken out, the change is validated again and goes on to review
    node = command.nodes[0]
    sv.mark_running(state, [node], NOW)
    result = NodeResult(node_id=node.id, ok=True, tree_out="without-test", output={"set_aside": [node.instructions]})
    events = sv.apply(state, result, NOW)
    assert state.head == "without-test" and state.set_aside_tests == ["tests/test_new.py::test_rounding"]
    assert events[-1].type == "tests_set_aside"
    command = sv.decide(state, NOW)
    assert isinstance(command, sv.RunNodes) and command.nodes[0].kind == NodeKind.VALIDATE


def test_a_test_that_cannot_be_set_aside_goes_back_to_the_usual_routing() -> None:
    # a collection error, or a module that does not parse, has no function to take out: the task must not stop
    state = new_state()
    command = drive(
        state,
        sv.decide(state, NOW),
        validate=lambda s: failing(NEW, tree=s.head),
        change=True,
        stop=NodeKind.SET_ASIDE_TESTS,
    )
    node = command.nodes[0]
    sv.mark_running(state, [node], NOW)
    sv.apply(state, NodeResult(node_id=node.id, ok=False, error="the test could not be found in the change"), NOW)
    assert state.set_aside_failed == ["tests/test_new.py::test_rounding"] and state.set_aside_tests == []
    command = sv.decide(state, NOW)
    assert isinstance(command, sv.RunNodes)
    assert command.nodes[0].kind in (NodeKind.ANALYZE_FAILURE, NodeKind.IMPLEMENT, NodeKind.WRITE_TESTS, NodeKind.PLAN)
    report = ValidationReport.model_validate(failing(NEW, tree="t")["report"])
    assert sv._disputed_test(state, report, times=1) is None  # not tried again


def test_a_round_that_left_the_single_new_test_failing_sets_it_aside_at_once() -> None:
    state = new_state()
    first = drive(
        state, sv.decide(state, NOW), validate=lambda s: failing(NEW, tree=s.head), change=True, stop=NodeKind.IMPLEMENT
    )
    # the repair round that follows changes nothing
    command = drive(
        state, first, validate=lambda s: failing(NEW, tree=s.head), change=False, stop=NodeKind.SET_ASIDE_TESTS
    )
    assert isinstance(command, sv.RunNodes) and command.nodes[0].kind == NodeKind.SET_ASIDE_TESTS


def test_two_failing_tests_or_a_base_test_are_never_set_aside() -> None:
    two = new_state()
    command = drive(
        two,
        sv.decide(two, NOW),
        validate=lambda s: failing(NEW, "tests/test_new.py::test_other", tree=s.head),
        change=True,
        stop=NodeKind.SET_ASIDE_TESTS,
    )
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert NodeKind.SET_ASIDE_TESTS not in [n.kind for n in two.nodes]
    base = new_state()
    command = drive(
        base,
        sv.decide(base, NOW),
        validate=lambda s: failing("tests/test_a.py::test_old", tree=s.head),
        change=True,
        stop=NodeKind.SET_ASIDE_TESTS,
    )
    assert isinstance(command, sv.Finish) and NodeKind.SET_ASIDE_TESTS not in [n.kind for n in base.nodes]


def test_the_single_agent_and_the_limit_are_respected() -> None:
    state = new_state()
    state.set_aside_tests = ["a", "b"]
    command = drive(
        state,
        sv.decide(state, NOW),
        validate=lambda s: failing(NEW, tree=s.head),
        change=True,
        stop=NodeKind.SET_ASIDE_TESTS,
    )
    assert isinstance(command, sv.Finish)
    single = new_state(Mode.SINGLE)
    report = ValidationReport.model_validate(failing(NEW, tree="t")["report"])
    single.test_failures["tests/test_new.py::test_rounding"] = 5
    assert sv._disputed_test(single, report, times=1) is None


async def test_the_activity_removes_the_test_and_never_touches_base_tests(make_repo: Any, tmp_path: Any) -> None:
    store, base = make_repo({"app/a.py": "X = 1\n", "tests/test_a.py": "def test_old():\n    assert True\n"})
    workspaces = WorkspaceManager(store, tmp_path / "ws")
    workspace = workspaces.get("t", "sample", lane="team")
    async with workspace.lock:
        workspace.sync(base)
        (workspace.path / "tests" / "test_new.py").write_text(
            "def test_good():\n    assert True\n\n\ndef test_rounding():\n    assert 1624 == 1625\n", encoding="utf-8"
        )
        (workspace.path / "tests" / "test_only.py").write_text("def test_bad():\n    assert 0\n", encoding="utf-8")
        (workspace.path / "tests" / "test_broken.py").write_text("def test_x(:\n    pass\n", encoding="utf-8")
        tree = workspace.checkpoint(base, "team change", author="team")
    activities = Activities(SimpleNamespace(store=store, workspaces=workspaces))  # type: ignore[arg-type]
    out = await activities.set_aside_tests(
        SetAsideIn(
            task_id="t",
            repo="sample",
            base_sha=base,
            tree=tree,
            tests=[
                "tests/test_new.py::test_rounding",
                "tests/test_only.py::test_bad",
                "tests/test_a.py::test_old",
                "tests/test_broken.py::test_x",  # does not parse: left alone, not an error
            ],
        )
    )
    assert out.detail.splitlines() == ["tests/test_new.py::test_rounding", "tests/test_only.py::test_bad"]
    files = set(RepoStore.list_files(store, "sample", out.tree))
    assert "tests/test_only.py" not in files and "tests/test_a.py" in files  # emptied new file gone, base file kept
    text = (store.read_file("sample", out.tree, "tests/test_new.py") or b"").decode()
    assert "test_good" in text and "test_rounding" not in text
