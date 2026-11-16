"""Review benchmark: every case builds (edits apply exactly once, defects are located), the matching and scoring
rules, and one scripted run through the real review path (validation in the local sandbox, agents, scoring)."""

from __future__ import annotations

from pathlib import Path

import pytest

from engineering_agents.config import Settings
from engineering_agents.domain.models import ReviewFinding
from engineering_agents.engine.runtime import build_runtime
from engineering_agents.evals.review_bench import (
    BuiltCase,
    CaseResult,
    Defect,
    Edit,
    Judgement,
    ReviewCase,
    apply_edit,
    build_case,
    finding_matches,
    load_cases,
    run_review_benchmark,
    score_judgement,
    summarize,
)
from engineering_agents.evals.tasks import load_tasks
from engineering_agents.llm.fake import ScriptedProvider, finish
from engineering_agents.repo.gitutil import Git
from engineering_agents.sandbox.local import LocalBackend


def test_cases_are_balanced_and_build_on_dev_tasks_only() -> None:
    cases = load_cases()
    assert len(cases) == 16
    assert sum(c.kind == "defective" for c in cases) == 10
    assert {d.category for c in cases for d in c.defects} == {
        "logic",
        "scope",
        "missing_criterion",
        "tests",
        "security",
    }
    dev = {t.id for t in load_tasks(split="dev")}
    heldout = {t.id for t in load_tasks(split="heldout")}
    assert {c.task for c in cases} <= dev and not {c.task for c in cases} & heldout


def test_every_case_builds_and_locates_its_defect(tmp_path: Path) -> None:
    tasks = {t.id: t for t in load_tasks(split="dev")}
    store = tmp_path / "repos"
    store.mkdir()
    for case in load_cases():
        built = build_case(case, tasks[case.task], store, tmp_path / "scratch", repo=f"review-{case.id}")
        git = Git(git_dir=store / f"review-{case.id}.git")
        changed = git.run("diff", "--name-only", built.base, built.head).split()
        assert changed, case.id
        if case.kind == "clean":
            gold = tasks[case.task].gold_patch
            assert gold is not None
            gold_files = {
                line[6:] for line in gold.read_text(encoding="utf-8").splitlines() if line.startswith("+++ b/")
            }
            assert set(changed) == gold_files, case.id
        for defect in case.defects:
            assert any(f in built.defect_lines for f in defect.files), case.id
            assert any(f in changed for f in defect.files), f"{case.id}: the defect is not in the change"


def test_edits_must_match_exactly_once(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\nx = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="2 times"):
        apply_edit(tmp_path, Edit(path="a.py", find="x = 1\n", replace="x = 2\n"))
    with pytest.raises(ValueError, match="0 times"):
        apply_edit(tmp_path, Edit(path="a.py", find="y", replace="z"))


def _built(kind: str = "defective") -> BuiltCase:
    defects = (
        [Defect(category="logic", files=["app/x.py"], anchor="return", accept=["logic"])] if kind == "defective" else []
    )
    case = ReviewCase(id="case-1", task="t", kind=kind, title="t", defects=defects)  # type: ignore[arg-type]
    return BuiltCase(case=case, repo="r", base="a" * 40, head="b" * 40, defect_lines={"app/x.py": 40})


def test_finding_matching() -> None:
    defect = _built().case.defects[0]
    lines = {"app/x.py": 40}
    near = ReviewFinding(severity="major", file="b/app/x.py", line=44, category="style", message="m")
    by_category = ReviewFinding(severity="blocker", file="./app/x.py", line=0, category="logic", message="m")
    far_other = ReviewFinding(severity="major", file="app/x.py", line=90, category="style", message="m")
    minor = ReviewFinding(severity="minor", file="app/x.py", line=40, category="logic", message="m")
    other_file = ReviewFinding(severity="major", file="app/y.py", line=40, category="logic", message="m")
    assert finding_matches(near, defect, lines) and finding_matches(by_category, defect, lines)
    assert not any(finding_matches(f, defect, lines) for f in (far_other, minor, other_file))


def test_scoring_and_summary() -> None:
    hit = ReviewFinding(severity="major", file="app/x.py", line=41, category="logic", message="off by one")
    noise = ReviewFinding(severity="major", file="app/z.py", line=3, category="style", message="naming")
    found = score_judgement(Judgement(verdict="request_changes", findings=[hit, noise]), _built())
    assert found.correct and found.located and (found.blocking, found.matched_findings) == (2, 1)
    vague = score_judgement(Judgement(verdict="request_changes", findings=[noise]), _built())
    assert vague.correct and not vague.located
    missed = score_judgement(Judgement(verdict="approve", findings=[hit]), _built())
    assert not missed.correct and not missed.located
    alarm = score_judgement(Judgement(verdict="request_changes", findings=[noise]), _built("clean"))
    assert not alarm.correct

    def result(kind: str, judgement: Judgement) -> CaseResult:
        return CaseResult(
            case_id="c",
            task="t",
            kind=kind,
            categories=["logic"] if kind == "defective" else [],
            validation_ok=True,
            failing_tests=[],
            fail_to_pass=[],
            diff_flags=[],
            static_findings=[],
            scanner="",
            defect_lines={},
            judgements={"reviewer": judgement},
        )

    summary = summarize(
        [result("defective", found), result("defective", vague), result("defective", missed), result("clean", alarm)],
        ("reviewer",),
    )["reviewer"]
    assert summary["verdict_recall"] == 0.667 and summary["defect_recall"] == 0.333
    # 5 blocking findings, 2 of them name the defect (one inside an approval: right finding, wrong verdict)
    assert summary["false_alarm_rate"] == 1.0 and summary["finding_precision"] == 0.4
    assert summary["recall_by_category"] == {"logic": 0.333}


@pytest.mark.slow
async def test_scripted_review_run(tmp_path: Path) -> None:
    provider = ScriptedProvider()
    # clean case first (concurrency 1, cases in name order): the reviewer approves; then the defect is named
    provider.add("reviewer", finish(verdict="approve", summary="meets the criteria"))
    provider.add(
        "reviewer",
        finish(
            verdict="request_changes",
            summary="negative amounts lose their sign",
            findings=[
                {
                    "severity": "blocker",
                    "file": "ledgerlib/money.py",
                    "line": 117,
                    "category": "logic",
                    "message": "the sign of a negative amount is dropped; parts must mirror the positive split",
                }
            ],
        ),
    )
    provider.add("security", finish(verdict="approve"), finish(verdict="approve"))
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", sandbox_backend="local")  # type: ignore[call-arg]
    rt = build_runtime(settings, provider=provider, sandbox=LocalBackend(allow=True))
    run = await run_review_benchmark(
        rt,
        ids=["clean-money-allocate", "logic-allocate-negative"],
        concurrency=1,
        output=tmp_path / "review.json",
        progress=lambda _: None,
    )
    by_case = {r["case_id"]: r["judgements"] for r in run["results"]}
    assert by_case["clean-money-allocate"]["combined"]["correct"]
    assert by_case["logic-allocate-negative"]["reviewer"]["located"]
    assert not by_case["logic-allocate-negative"]["security"]["correct"]
    assert by_case["logic-allocate-negative"]["combined"]["located"]
    summary = run["summary"]
    assert summary["combined"]["defect_recall"] == 1.0 and summary["combined"]["false_alarm_rate"] == 0.0
    assert summary["deterministic"]["verdict_recall"] == 0.0  # no tool flags a dropped sign
    assert summary["llm_calls"] == 4
