"""Patch validation: every check runs in a fresh sandbox on an exact tree, and nothing here asks a model.

- baseline: the visible suite, ruff and mypy on the base commit (pre-existing failures and findings);
- fast: syntax/import, targeted tests, the full visible suite (regressions), fail-to-pass of the new tests against
  the base commit, diff-aware static checks, diff checks (scope, test tampering, protected paths, approvals);
- full: a clean-environment rerun of the suite plus static checks and behavioural probes.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from engineering_agents.analysis.diffcheck import approval_digests, approvals_needed, check_change
from engineering_agents.analysis.failures import classify_report, fingerprint, infrastructure_failure
from engineering_agents.analysis.junit import TestReport, parse_junit
from engineering_agents.analysis.pyindex import RepoIndex, is_test_file
from engineering_agents.analysis.security import touches_sensitive_area
from engineering_agents.analysis.static import (
    Finding,
    is_style,
    new_findings,
    parse_format_check,
    parse_mypy,
    parse_ruff_json,
    relativize,
)
from engineering_agents.domain.models import Failure, FailureClass, StageResult, ValidationReport
from engineering_agents.engine.messages import ChecksIn, ChecksOut, CrossCheckIn, CrossCheckOut
from engineering_agents.sandbox.base import REPORTS_DIR, Limits, SandboxRequest, SandboxResult
from engineering_agents.sandbox.commands import (
    JUNIT_PATH,
    compileall_cmd,
    mypy_cmd,
    pytest_cmd,
    ruff_check_cmd,
    ruff_format_check_cmd,
)

if TYPE_CHECKING:
    from engineering_agents.engine.runtime import Runtime

PROBE_RUNNER = Path(__file__).with_name("probe_runner.py")


class Checker:
    def __init__(self, rt: Runtime, inp: ChecksIn) -> None:
        self.rt = rt
        self.inp = inp
        self.runs = 0
        self.seconds = 0.0
        self.stages: list[StageResult] = []
        self.failures: list[Failure] = []
        self.static_errors: list[str] = []
        self.archive = rt.store.archive(inp.repo, inp.tree)

    async def sandbox(
        self,
        argv: list[str],
        *,
        archive: bytes | None = None,
        collect: list[str] | None = None,
        extra: dict[str, bytes] | None = None,
        timeout: int = 300,
        label: str = "",
    ) -> SandboxResult:
        assert self.rt.sandbox is not None, "no sandbox backend configured"
        result = await self.rt.sandbox.run(
            SandboxRequest(
                profile=self.inp.profile,
                argv=argv,
                archive=archive if archive is not None else self.archive,
                collect=collect or [],
                extra_files=extra or {},
                limits=Limits(timeout_s=timeout),
                label=f"{self.inp.task_id}/{label}",
            )
        )
        self.runs += 1
        self.seconds += result.duration_s
        return result

    def stage(self, name: str, ok: bool, summary: str, duration: float = 0.0) -> None:
        self.stages.append(StageResult(name=name, ok=ok, summary=summary[:400], duration_s=round(duration, 2)))

    async def tests(
        self,
        selection: tuple[str, ...] = (),
        *,
        archive: bytes | None = None,
        extra: dict[str, bytes] | None = None,
        label: str = "tests",
    ) -> tuple[SandboxResult, TestReport]:
        result = await self.sandbox(
            pytest_cmd(selection), archive=archive, collect=[JUNIT_PATH], extra=extra, label=label
        )
        return result, parse_junit(result.collected.get(JUNIT_PATH))

    async def static(self) -> list[Finding]:
        ruff, mypy = await asyncio.gather(
            self.sandbox(ruff_check_cmd(), label="ruff"), self.sandbox(mypy_cmd(), label="mypy")
        )
        # a checker that crashed or hit a limit printed nothing: that is not the same as "no findings"
        self.static_errors = [
            f"{name}: exit code {result.exit_code}{' (time limit)' if result.timed_out else ''}"
            f"{' (out of memory)' if result.oom_killed else ''}\n{(result.stdout + result.stderr)[-500:]}"
            for name, result, clean in (("ruff", ruff, (0,)), ("mypy", mypy, (0, 1)))
            if result.timed_out or result.oom_killed or result.exit_code not in clean
        ]
        findings = relativize(parse_ruff_json(ruff.stdout), ruff.workdir) + parse_mypy(mypy.stdout)
        return [f for f in findings if not f.file.startswith(REPORTS_DIR)]


def static_key(finding: Finding) -> str:
    return "|".join(finding.key())


def _from_key(key: str) -> Finding:
    tool, file, code, message = key.split("|", 3)
    return Finding(tool=tool, file=file, code=code, message=message)  # type: ignore[arg-type]


async def run_checks(rt: Runtime, inp: ChecksIn) -> ChecksOut:
    checker = Checker(rt, inp)
    if inp.kind == "baseline":
        return await _baseline(checker)
    return await _validate(checker)


async def _baseline(c: Checker) -> ChecksOut:
    (result, report), findings = await asyncio.gather(c.tests(label="baseline-tests"), c.static())
    ran = report.parse_error is None and report.total > 0
    c.stage(
        "baseline tests", ran, report.summary() if ran else (report.parse_error or "no tests ran"), result.duration_s
    )
    c.stage("baseline static", True, f"{len(findings)} pre-existing findings")
    out = ValidationReport(
        tree=c.inp.tree,
        kind="baseline",
        ok=ran and report.failed == 0,
        stages=c.stages,
        failing_tests=sorted(report.failing_ids()),
        passed_tests=report.passed,
        static_findings=[static_key(f) for f in findings],
        static_errors=[e.split(":", 1)[0] for e in c.static_errors],
        sandbox_runs=c.runs,
        sandbox_seconds=round(c.seconds, 2),
    )
    error = "" if ran else f"the test suite does not run on the base commit: {(result.stdout + result.stderr)[-800:]}"
    return ChecksOut(ran=ran, error=error, report=out)


def fail_to_pass_ids(new_test_ids: list[str], on_base: TestReport) -> list[str]:
    """The new tests that do not pass on the base commit. A test file that imports what the change adds cannot even be
    collected there: pytest reports one error for the module, under an id that is none of its tests."""
    if on_base.parse_error:
        return list(new_test_ids)
    failing = on_base.failing_ids()
    uncollected = {case.file for case in on_base.failing() if case.message == "collection failure"}
    return sorted(i for i in new_test_ids if i in failing or i.split("::")[0] in uncollected)


def _repo_modules(files: list[str]) -> set[str]:
    return {p.split("/")[0].removesuffix(".py") for p in files if p.endswith(".py")} | {"tests"}


async def _validate(c: Checker) -> ChecksOut:
    inp = c.inp
    store = c.rt.store
    baseline = inp.baseline
    baseline_failing = set(baseline.failing_tests) if baseline else set()
    changes = store.changed_files(inp.repo, inp.base_sha, inp.tree)
    changed = sorted({ch.path for ch in changes} | {ch.old_path for ch in changes if ch.old_path})
    head_files = {
        p: (store.read_file(inp.repo, inp.tree, p) or b"").decode("utf-8", "replace")
        for p in changed
        if store.read_file(inp.repo, inp.tree, p) is not None
    }
    base_files = {
        p: (store.read_file(inp.repo, inp.base_sha, p) or b"").decode("utf-8", "replace")
        for p in changed
        if store.read_file(inp.repo, inp.base_sha, p) is not None
    }
    all_files = store.list_files(inp.repo, inp.tree)
    modules = _repo_modules(all_files)
    changed_tests = [p for p in changed if is_test_file(p) and p.endswith(".py") and p in head_files]
    changed_source = [p for p in changed if p.endswith(".py") and not is_test_file(p)]
    flags_out: list[str] = []
    approvals: list[str] = []

    if inp.require_change and not changed:
        c.failures.append(
            Failure(
                fingerprint=fingerprint("empty"),
                stage="diff",
                classification=FailureClass.CODE,
                message="no change was made",
                reason="the change is empty",
            )
        )
        c.stage("change", False, "no files changed")

    # 1. syntax / import
    compiled = await c.sandbox(compileall_cmd(), label="compile", timeout=120)
    c.stage(
        "syntax",
        compiled.exit_code == 0,
        "compiles" if compiled.exit_code == 0 else "compile errors",
        compiled.duration_s,
    )
    if compiled.exit_code != 0:
        output = (compiled.stdout + compiled.stderr)[-3000:]
        culprit = re.search(r'File "\./?([^"]+)", line (\d+)', output)
        c.failures.append(
            Failure(
                fingerprint=fingerprint("syntax", output[-300:]),
                stage="syntax",
                classification=FailureClass.CODE
                if not (culprit and is_test_file(culprit.group(1)))
                else FailureClass.TEST,
                file=culprit.group(1) if culprit else "",
                line=int(culprit.group(2)) if culprit else 0,
                error_type="SyntaxError",
                message="the code does not compile",
                excerpt=output,
            )
        )

    # 2. targeted tests, then 3. the full visible suite
    report_full: TestReport | None = None
    if compiled.exit_code == 0:
        index = RepoIndex(
            {
                p: (store.read_file(inp.repo, inp.tree, p) or b"").decode("utf-8", "replace")
                for p in all_files
                if p.endswith(".py")
            }
        )
        targeted = sorted(set(changed_tests) | set(index.tests_for(changed_source)))
        targeted = [t for t in targeted if t in head_files or t in all_files]
        full_needed = True
        if targeted and inp.kind == "fast":
            result, report = await c.tests(tuple(targeted), label="targeted")
            failing = [f for f in report.failing() if f.nodeid not in baseline_failing]
            ok = report.parse_error is None and not failing
            c.stage(
                "targeted tests",
                ok,
                report.parse_error or f"{report.summary()} ({len(targeted)} files)",
                result.duration_s,
            )
            if result.timed_out or result.oom_killed:
                c.failures.append(
                    infrastructure_failure(
                        "targeted", result.stdout[-1500:], timed_out=result.timed_out, oom=result.oom_killed
                    )
                )
            elif report.parse_error:
                c.failures.append(infrastructure_failure("targeted", (result.stdout + result.stderr)[-1500:]))
            else:
                c.failures += classify_report(
                    report,
                    stage="targeted",
                    baseline_failing=baseline_failing,
                    new_or_changed_tests=set(changed_tests),
                    repo_modules=modules,
                )
            full_needed = ok
        if full_needed:
            result, report_full = await c.tests(label="full-suite")
            failing = [f for f in report_full.failing() if f.nodeid not in baseline_failing]
            ok = report_full.parse_error is None and report_full.total > 0 and not failing
            c.stage(
                "full suite" if inp.kind == "fast" else "clean-environment suite",
                ok,
                report_full.parse_error or report_full.summary(),
                result.duration_s,
            )
            if result.timed_out or result.oom_killed:
                c.failures.append(
                    infrastructure_failure(
                        "suite", result.stdout[-1500:], timed_out=result.timed_out, oom=result.oom_killed
                    )
                )
            elif report_full.parse_error:
                c.failures.append(infrastructure_failure("suite", (result.stdout + result.stderr)[-1500:]))
            else:
                c.failures += classify_report(
                    report_full,
                    stage="suite",
                    baseline_failing=baseline_failing,
                    new_or_changed_tests=set(changed_tests),
                    repo_modules=modules,
                )

    # 4. fail-to-pass of the new tests against the base commit
    fail_to_pass: list[str] = []
    new_test_ids: list[str] = []
    if inp.kind == "fast" and changed_source:
        tests_to_check = changed_tests
        if not tests_to_check and inp.require_fail_to_pass:
            c.failures.append(
                Failure(
                    fingerprint=fingerprint("weak", "none"),
                    stage="fail-to-pass",
                    classification=FailureClass.WEAK_TESTS,
                    message="no tests were added",
                    reason="every behaviour change needs a test that fails without it",
                )
            )
            c.stage("fail-to-pass", False, "no new or changed tests")
        elif tests_to_check:
            base_archive = store.archive(inp.repo, inp.base_sha)
            extra = {p: head_files[p].encode() for p in tests_to_check}
            result, on_base = await c.tests(tuple(tests_to_check), archive=base_archive, extra=extra, label="f2p")
            head_ids = report_full.passed_ids() if report_full else set()
            new_test_ids = sorted(i for i in head_ids if i.split("::")[0] in tests_to_check)
            fail_to_pass = fail_to_pass_ids(new_test_ids, on_base)
            ok = bool(fail_to_pass) or not new_test_ids
            c.stage(
                "fail-to-pass",
                ok,
                f"{len(fail_to_pass)} of {len(new_test_ids)} new/changed tests fail on the base",
                result.duration_s,
            )
            if new_test_ids and not fail_to_pass and inp.require_fail_to_pass:
                c.failures.append(
                    Failure(
                        fingerprint=fingerprint("weak", ",".join(tests_to_check)),
                        stage="fail-to-pass",
                        classification=FailureClass.WEAK_TESTS,
                        message="the new tests also pass on the base commit",
                        reason="they do not detect the problem the change fixes",
                    )
                )

    # 5. diff-aware static checks (style rules are warnings, see engineering_agents.analysis.static.is_style)
    static_warnings: list[str] = []
    if compiled.exit_code == 0:
        findings = await c.static()
        broken_on_base = set(baseline.static_errors) if baseline else set()
        for error in c.static_errors:
            if error.split(":", 1)[0] not in broken_on_base:
                c.failures.append(infrastructure_failure("static", error))
        baseline_static = [_from_key(k) for k in (baseline.static_findings if baseline else [])]
        introduced = new_findings(baseline_static, findings)
        warnings = [f for f in introduced if is_style(f)]
        introduced = [f for f in introduced if not is_style(f)]
        static_warnings.extend(f.render() for f in warnings)
        c.stage(
            "static", not introduced, f"{len(introduced)} new findings (ruff, mypy), {len(warnings)} style warnings"
        )
        for finding in introduced:
            c.failures.append(
                Failure(
                    fingerprint=fingerprint("static", static_key(finding)),
                    stage="static",
                    file=finding.file,
                    line=finding.line,
                    error_type=finding.code or finding.tool,
                    message=finding.message,
                    classification=FailureClass.STATIC,
                    reason=finding.render(),
                )
            )
        if changed_source or changed_tests:
            fmt = await c.sandbox(
                ruff_format_check_cmd(sorted(set(changed_source) | set(changed_tests))), label="format"
            )
            for finding in parse_format_check(fmt.stdout):
                flags_out.append(f"format: {finding.file} is not ruff-formatted")

    # 6. diff checks
    if inp.kind == "fast":
        flags = check_change(
            changed,
            base_files,
            head_files,
            allowed=inp.scope_files,
            allowed_dirs=inp.scope_dirs,
            allow_test_changes=inp.allow_test_changes,
        )
        for flag in flags:
            flags_out.append(flag.render())
            if flag.blocking:
                c.failures.append(
                    Failure(
                        fingerprint=fingerprint("diff", flag.kind, flag.path, flag.detail),
                        stage="diff",
                        file=flag.path,
                        error_type=flag.kind,
                        message=flag.detail,
                        classification=FailureClass.TAMPERING,
                        reason=f"{flag.kind}: existing tests must not be removed or weakened",
                    )
                )
        if touches_sensitive_area(changed, store.diff(inp.repo, inp.base_sha, inp.tree)):
            flags_out.append("sensitive: the change touches security-relevant code")
        c.stage("diff checks", not any(f.blocking for f in flags), f"{len(flags)} flags")
    approvals = approvals_needed(changed, base_files, head_files)
    digests = approval_digests(changed, base_files, head_files)

    # 7. behavioural probes (full validation of an HTTP application)
    if inp.kind == "full" and inp.probes and "app/main.py" in all_files and compiled.exit_code == 0:
        extra = {
            f"{REPORTS_DIR}/probe_runner.py": PROBE_RUNNER.read_bytes(),
            f"{REPORTS_DIR}/probes.json": json.dumps(inp.probes).encode(),
        }
        result = await c.sandbox(
            [
                "python",
                f"{REPORTS_DIR}/probe_runner.py",
                f"{REPORTS_DIR}/probes.json",
                f"{REPORTS_DIR}/probe-results.json",
            ],
            extra=extra,
            collect=[f"{REPORTS_DIR}/probe-results.json"],
            label="probes",
            timeout=180,
        )
        raw = result.collected.get(f"{REPORTS_DIR}/probe-results.json")
        results = json.loads(raw) if raw else []
        ok = result.exit_code == 0 and bool(results)
        c.stage(
            "behavioural probes",
            ok,
            ", ".join(f"{r['name']}={r['status']}" for r in results) or (result.stdout + result.stderr)[-200:],
        )
        if not ok:
            c.failures.append(
                Failure(
                    fingerprint=fingerprint("probe", json.dumps(results)[:200]),
                    stage="probes",
                    classification=FailureClass.CODE,
                    message="behavioural probes failed",
                    excerpt=json.dumps(results)[:1500] or (result.stdout + result.stderr)[-1500:],
                )
            )

    blocking = [f for f in c.failures if f.classification not in (FailureClass.PREEXISTING, FailureClass.FLAKY)]
    validation = ValidationReport(
        tree=inp.tree,
        kind="fast" if inp.kind == "fast" else "full",
        ok=not blocking,
        stages=c.stages,
        failures=c.failures,
        # when the targeted tests fail the full suite is not run: report what did fail
        failing_tests=sorted(report_full.failing_ids())
        if report_full
        else sorted({f.nodeid for f in c.failures if f.nodeid}),
        passed_tests=report_full.passed if report_full else 0,
        new_tests=new_test_ids,
        fail_to_pass=fail_to_pass,
        static_findings=(
            [f.reason for f in c.failures if f.classification == FailureClass.STATIC]
            + [f"warning (style): {w}" for w in static_warnings]
        )[:40],
        approvals_needed=approvals,
        approval_digests=digests,
        diff_flags=flags_out,
        changed_files=changed,
        sandbox_runs=c.runs,
        sandbox_seconds=round(c.seconds, 2),
    )
    return ChecksOut(ran=True, report=validation)


COLLECTION_FAILURE = "collection failure"


async def cross_check(rt: Runtime, inp: CrossCheckIn) -> CrossCheckOut:
    """Ensemble mode: run the independent tests (written from the specification) on the base commit and on every
    candidate change. Each run gets the test files exactly as their author wrote them on top of that tree, so a
    candidate's own version of a shared test module does not interfere (orchestrator/selection.py uses the result)."""
    store = rt.store
    overlay: dict[str, bytes] = {}
    for change in store.changed_files(inp.repo, inp.base_sha, inp.tests_tree):
        if change.path.endswith(".py") and is_test_file(change.path):
            content = store.read_file(inp.repo, inp.tests_tree, change.path)
            if content is not None:
                overlay[change.path] = content
    selection = tuple(sorted(p for p in overlay if Path(p).name != "conftest.py"))
    if not selection or not inp.candidates:
        return CrossCheckOut()
    assert rt.sandbox is not None, "no sandbox backend configured"
    sandbox = rt.sandbox
    usage = {"runs": 0, "seconds": 0.0}

    async def run(tree: str, label: str) -> TestReport:
        result = await sandbox.run(
            SandboxRequest(
                profile=inp.profile,
                argv=pytest_cmd(selection),
                archive=store.archive(inp.repo, tree),
                collect=[JUNIT_PATH],
                extra_files=overlay,
                limits=Limits(timeout_s=300),
                label=f"{inp.task_id}/{label}",
            )
        )
        usage["runs"] += 1
        usage["seconds"] += result.duration_s
        return parse_junit(result.collected.get(JUNIT_PATH))

    lanes = sorted(inp.candidates)
    reports = await asyncio.gather(
        run(inp.base_sha, "cross-check-base"), *(run(inp.candidates[lane], f"cross-check-{lane}") for lane in lanes)
    )
    on_base, by_lane = reports[0], dict(zip(lanes, reports[1:], strict=True))

    def collected(report: TestReport) -> set[str]:
        return {
            c.nodeid for c in report.cases if c.message != COLLECTION_FAILURE and c.nodeid.split("::")[0] in selection
        }

    tests = collected(on_base).union(*(collected(r) for r in by_lane.values()))
    candidates: dict[str, dict[str, object]] = {}
    for lane, report in by_lane.items():
        passed = sorted(tests & report.passed_ids())
        failed = sorted(tests - set(passed))
        broken = {c.file: c.text or c.message for c in report.failing() if c.message == COLLECTION_FAILURE}
        messages: dict[str, str] = {}
        for case in report.failing():
            if case.nodeid in tests:
                messages[case.nodeid] = (case.message or case.text)[:300]
        for test in failed:
            module = test.split("::")[0]
            if test not in messages and module in broken:
                messages[test] = ("the test module cannot be imported: " + broken[module])[:300]
        candidates[lane] = {
            "passed": passed,
            "failed": failed,
            "messages": {k: messages[k] for k in failed[:20] if k in messages},
        }
    return CrossCheckOut(
        tests=sorted(tests),
        informative=sorted(tests - on_base.passed_ids()),
        candidates=candidates,
        sandbox_runs=int(usage["runs"]),
        sandbox_seconds=round(float(usage["seconds"]), 2),
    )
