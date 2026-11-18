from __future__ import annotations

from typing import Any

import pytest

from engineering_agents.tools import impl  # noqa: F401  (registers the tools)
from engineering_agents.tools.base import REGISTRY, Scope, ToolContext, invoke
from engineering_agents.tools.policy import AGENT_TOOLS, patch_paths


@pytest.fixture
def ctx(make_repo, workspaces):
    store, base = make_repo()
    manager = workspaces(store)

    def _make(agent: str = "implementation", scope: Scope | None = None, tree: str | None = None) -> ToolContext:
        return ToolContext(
            task_id="t",
            node_id=f"n-{agent}",
            agent=agent,
            repo="sample",
            profile="sample",
            base_sha=base,
            tree=tree or base,
            step=1,
            store=store,
            workspace=manager.get("t", "sample", f"n-{agent}"),
            sandbox=None,
            scope=scope or Scope(files=["app/pricing.py"], dirs=["app"]),
            wheelhouse={"ledgerfmt": ["1.4.0", "2.0.0"], "fastapi": ["0.163.1"]},
        )

    return _make


async def call(ctx: ToolContext, tool: str, **args: Any):
    return await invoke(REGISTRY[tool], ctx, args)


async def test_read_tools(ctx) -> None:
    c = ctx("repo_analysis")
    listing = await call(c, "list_dir", path=".")
    assert "app/pricing.py" in listing.content
    read = await call(c, "read_file", path="app/pricing.py", start_line=4, end_line=5)
    assert "def tax" in read.content and read.content.count("\n") >= 2
    assert "app/pricing.py" in (await call(c, "find_symbol", name="tax")).content
    assert "tests/test_pricing.py" in (await call(c, "related_tests", paths=["app/pricing.py"])).content
    assert (await call(c, "search_code", pattern="rate_bps")).data["matches"] >= 1
    assert "app/routes.py" in (await call(c, "rank_files", query="the /auth/login endpoint")).content


async def test_edit_creates_checkpoint(ctx) -> None:
    c = ctx()
    out = await call(c, "replace_in_file", path="app/pricing.py", old="rate_bps / 10_000", new="rate_bps // 10_000")
    assert out.ok and out.changed and out.tree_out != c.base_sha
    assert "rate_bps // 10_000" in c.store.diff("sample", c.base_sha, out.tree_out)
    missing = await call(c, "replace_in_file", path="app/pricing.py", old="not there", new="x")
    assert not missing.ok and missing.error == "no_unique_match"


async def test_scope_is_enforced_by_the_router(ctx) -> None:
    impl_ctx = ctx("implementation")
    outside = await call(impl_ctx, "replace_in_file", path="app/routes.py", old="login", new="signin")
    assert outside.denied and "outside this subtask's file scope" in outside.content
    existing_test = await call(impl_ctx, "replace_in_file", path="tests/test_pricing.py", old="19", new="20")
    assert existing_test.denied
    created = await call(impl_ctx, "create_file", path="app/limits.py", content="X = 1\n")
    assert created.ok
    tests_ctx = ctx("test_engineer", Scope(tests_only=True))
    assert (await call(tests_ctx, "create_file", path="app/x.py", content="")).denied
    assert (await call(tests_ctx, "create_file", path="tests/test_new.py", content="def test_x():\n    pass\n")).ok
    reviewer = ctx("reviewer")
    assert (await call(reviewer, "replace_in_file", path="app/pricing.py", old="tax", new="tax")).denied
    single = ctx("engineer", Scope(unrestricted=True))
    assert (await call(single, "create_file", path=".github/workflows/x.yml", content="x")).denied
    assert (await call(single, "replace_in_file", path="requirements.txt", old="fastapi", new="flask")).denied


async def test_patch_tool_checks_every_path(ctx) -> None:
    patch = "--- a/app/routes.py\n+++ b/app/routes.py\n@@ -1 +1 @@\n-from fastapi import APIRouter\n+import x\n"
    assert patch_paths(patch) == ["app/routes.py"]
    assert (await call(ctx(), "apply_patch", patch=patch)).denied
    # git apply needs at least one line of context
    allowed = (
        "--- a/app/pricing.py\n+++ b/app/pricing.py\n@@ -1,2 +1,2 @@\n"
        "-from decimal import Decimal\n+import decimal\n \n"
    )
    out = await call(ctx(), "apply_patch", patch=allowed)
    assert out.ok, out.content


async def test_dependency_tool_uses_the_internal_index(ctx) -> None:
    c = ctx()
    denied = await call(c, "add_dependency", name="requests-toolbelt-pro", version="1.0")
    assert denied.denied and "internal package index" in denied.content
    ok = await call(c, "add_dependency", name="ledgerfmt", version="2.0.0")
    assert ok.ok
    assert "ledgerfmt==2.0.0" in (c.store.read_file("sample", ok.tree_out, "requirements.txt") or b"").decode()


async def test_invalid_arguments_and_unknown_paths(ctx) -> None:
    c = ctx("repo_analysis")
    bad = await call(c, "read_file", start_line=0)
    assert bad.error == "invalid_arguments"
    escape = await call(c, "read_file", path="../outside.txt")
    assert not escape.ok


def test_every_agent_tool_exists() -> None:
    for agent, tools in AGENT_TOOLS.items():
        assert tools <= set(REGISTRY), (agent, tools - set(REGISTRY))
    for spec in REGISTRY.values():
        schema = spec.schema()
        assert schema["name"] == spec.name and schema["parameters"]["type"] == "object"


async def test_format_files_fixes_in_the_sandbox_and_reports_the_rest(ctx, tmp_path) -> None:
    # found on the first GPU run: a local model spent its whole step budget fixing long lines one edit at a time
    from engineering_agents.sandbox.local import LocalBackend

    c = ctx("test_engineer", scope=Scope(tests_only=True))
    c.sandbox = LocalBackend(allow=True)
    messy = (
        "import os\nimport sys\n\n\ndef test_x():\n    values=[1,2,3]\n    for i in range(3): pass\n"
        "    assert values==[1,2,3]\n"
    )
    created = await call(c, "create_file", path="tests/test_messy.py", content=messy)
    c.tree = created.tree_out
    out = await call(c, "format_files", paths=["tests/test_messy.py"])
    assert out.ok and out.changed, out.content
    fixed = (c.workspace.path / "tests" / "test_messy.py").read_text(encoding="utf-8")
    assert "import os" not in fixed and "values = [1, 2, 3]" in fixed  # unused imports removed, code formatted
    # the test engineer may not reformat application code
    assert (await call(c, "format_files", paths=["app/pricing.py"])).denied


async def test_scratch_files_and_existing_tests(ctx) -> None:
    # found on the development runs: implementation agents wrote scratch test files to try their change, could not
    # remove them, and a broken one failed validation
    impl_ctx = ctx("implementation")
    scratch = await call(impl_ctx, "create_file", path="tests/test_scratch.py", content="def test_x():\n    pass\n")
    assert scratch.denied and "run_python" in scratch.content
    assert (await call(impl_ctx, "create_file", path="test_repro.py", content="x = 1\n")).denied
    # a file this task created inside the subtask's area may be edited and removed again
    created = await call(impl_ctx, "create_file", path="app/limits.py", content="X = 1\n")
    impl_ctx.tree = created.tree_out
    edited = await call(impl_ctx, "replace_in_file", path="app/limits.py", old="X = 1", new="X = 2")
    assert edited.ok, edited.content
    impl_ctx.tree = edited.tree_out
    assert (await call(impl_ctx, "delete_file", path="app/limits.py")).ok
    # the test agent may clean up its own debug files, never delete an existing test
    tests_ctx = ctx("test_engineer", Scope(tests_only=True))
    debug = await call(tests_ctx, "create_file", path="tests/test_debug.py", content="def test_d():\n    pass\n")
    tests_ctx.tree = debug.tree_out
    assert (await call(tests_ctx, "delete_file", path="tests/test_debug.py")).ok
    existing = await call(tests_ctx, "delete_file", path="tests/test_pricing.py")
    assert existing.denied and "existing test file" in existing.content
    # not even the single agent (the deletion would fail validation later anyway; now it learns at once), and not
    # through a patch either
    single = ctx("engineer", Scope(unrestricted=True))
    assert (await call(single, "delete_file", path="tests/test_pricing.py")).denied
    removal = "--- a/tests/test_pricing.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-from app.pricing import tax\n"
    via_patch = await call(single, "apply_patch", patch=removal)
    assert via_patch.denied and "existing test file" in via_patch.content


async def test_run_python_tries_code_without_keeping_anything(ctx) -> None:
    from engineering_agents.sandbox.local import LocalBackend

    c = ctx("implementation")
    c.sandbox = LocalBackend(allow=True)
    code = (
        "from pathlib import Path\nfrom app.pricing import tax\n"
        "Path('scratch.txt').write_text('x')\nprint('tax', tax)\n"
    )
    out = await call(c, "run_python", code=code)
    assert out.ok and out.content.startswith("exit code 0") and "tax <function tax" in out.content, out.content
    assert out.sandbox_runs == 1 and not out.tree_out and not out.changed
    assert not (c.workspace.path / "scratch.txt").exists()
    failing = await call(c, "run_python", code="raise SystemExit('boom')")
    assert not failing.ok and "exit code 1" in failing.content and "boom" in failing.content
    assert (await call(c, "run_python", code="print(1)\x00")).error == "invalid_arguments"
    assert (await call(ctx("reviewer"), "run_python", code="print(1)")).denied


async def test_a_missed_edit_shows_the_closest_text(ctx) -> None:
    # found on the development runs: edits failed again and again on text the model recalled slightly wrong
    from engineering_agents.tools.impl import closest_region

    c = ctx()
    out = await call(c, "replace_in_file", path="app/pricing.py", old="def tax(amount, rate):", new="x")
    assert out.error == "no_unique_match" and "closest text" in out.content and "def tax(" in out.content
    assert closest_region("a = 1\nb = 2\n", "something else entirely") == ""
    assert closest_region("x = 1\ndef tax(amount_cents: int):\n    pass\n", "def tax(amount):").splitlines()[1] == (
        "    2  def tax(amount_cents: int):"
    )


async def test_a_selection_without_tests_is_explained(ctx) -> None:
    # found on the development runs: selections that matched no test (pytest exit code 5), tried again and again
    from engineering_agents.sandbox.base import SandboxResult
    from engineering_agents.sandbox.commands import JUNIT_PATH

    class NoTests:
        async def run(self, request):  # type: ignore[no-untyped-def]
            junit = b'<?xml version="1.0"?><testsuites><testsuite tests="0"/></testsuites>'
            return SandboxResult(exit_code=5, stdout="", stderr="", duration_s=0.1, collected={JUNIT_PATH: junit})

    c = ctx("implementation")
    c.sandbox = NoTests()  # type: ignore[assignment]
    out = await call(c, "run_tests", selection=["tests/test_pricing.py"], keyword="nothing_matches_this")
    assert not out.ok and "exit code 5" in out.content and "no test was collected" in out.content
