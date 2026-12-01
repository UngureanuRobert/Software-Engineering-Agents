"""The tool implementations. Read tools work on the workspace materialised at the node's checkpoint; write tools edit
it and turn the result into a new checkpoint commit; exec tools run typed commands in the sandbox on a checkpoint."""

from __future__ import annotations

import asyncio
import difflib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from pydantic import BaseModel, Field

from engineering_agents.analysis.junit import parse_junit
from engineering_agents.analysis.pyindex import RepoIndex, references
from engineering_agents.analysis.static import parse_format_check, parse_mypy, parse_ruff_json, relativize
from engineering_agents.repo.gitutil import GitError
from engineering_agents.repo.gitutil import apply_patch as git_apply
from engineering_agents.repo.store import StoreError
from engineering_agents.sandbox.base import REPORTS_DIR, Limits, SandboxRequest, SandboxResult
from engineering_agents.sandbox.commands import (
    JUNIT_PATH,
    CommandError,
    check_path,
    mypy_cmd,
    pytest_cmd,
    ruff_check_cmd,
    ruff_format_check_cmd,
)
from engineering_agents.tools.base import PolicyDenied, ToolContext, ToolOutput, canonical_path, tool
from engineering_agents.tools.policy import check_applied_changes

SKIP_PARTS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".engineering-agents-reports"}
TEXT_LIMIT = 400


def _sync(ctx: ToolContext) -> Path:
    ctx.workspace.sync(ctx.tree)
    return ctx.workspace.path


def _files(root: Path) -> dict[str, str]:
    out = {}
    for path in root.rglob("*"):
        # a symlink in the repository may point anywhere on the host: never follow it
        if not path.is_symlink() and path.is_file() and not (set(path.relative_to(root).parts) & SKIP_PARTS):
            try:
                out[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
    return out


def _index(ctx: ToolContext) -> RepoIndex:
    return RepoIndex(_files(_sync(ctx)))


def _checkpoint(ctx: ToolContext, message: str) -> str:
    return ctx.workspace.checkpoint(
        ctx.tree,
        f"{ctx.agent}: {message}\n\nengineering-agents-task: {ctx.task_id}\n"
        f"engineering-agents-node: {ctx.node_id}\nengineering-agents-step: {ctx.step}",
        author=ctx.agent,
    )


# ---- read --------------------------------------------------------------------------------------------------------


class ListDirArgs(BaseModel):
    path: str = Field(default=".", description="directory relative to the repository root")
    depth: int = Field(default=2, ge=1, le=6)


@tool("list_dir", "List files and directories (relative paths), up to a depth.", ListDirArgs, "read")
async def list_dir(ctx: ToolContext, args: ListDirArgs) -> ToolOutput:
    root = _sync(ctx)
    base = ctx.workspace.resolve_path(args.path) if args.path not in (".", "", "./") else root
    if not base.is_dir():
        return ToolOutput(ok=False, content=f"{args.path} is not a directory", error="not_found")
    lines = []
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(root)
        if set(rel.parts) & SKIP_PARTS or len(path.relative_to(base).parts) > args.depth:
            continue
        lines.append(rel.as_posix() + ("/" if path.is_dir() else ""))
    return ToolOutput(ok=True, content="\n".join(lines[:600]) or "(empty)", data={"count": len(lines)})


class ReadFileArgs(BaseModel):
    path: str
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)


@tool(
    "read_file",
    "Read a text file with line numbers (at most 400 lines per call; use start_line/end_line).",
    ReadFileArgs,
    "read",
)
async def read_file(ctx: ToolContext, args: ReadFileArgs) -> ToolOutput:
    _sync(ctx)
    path = ctx.workspace.resolve_path(args.path)
    if not path.is_file():
        return ToolOutput(ok=False, content=f"{args.path} does not exist", error="not_found")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    end = min(len(lines), args.end_line or args.start_line + TEXT_LIMIT - 1, args.start_line + TEXT_LIMIT - 1)
    body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(args.start_line, end + 1))
    more = f"\n... ({len(lines) - end} more lines)" if end < len(lines) else ""
    return ToolOutput(ok=True, content=f"{args.path} ({len(lines)} lines)\n{body}{more}", data={"lines": len(lines)})


class SearchArgs(BaseModel):
    pattern: str = Field(min_length=1, max_length=300)
    regex: bool = False
    glob: str | None = Field(default=None, description="e.g. '*.py' or 'app/**'")
    case_sensitive: bool = False
    max_results: int = Field(default=60, ge=1, le=300)


# The search without ripgrep. A separate process, so that a pathological regular expression from a model can be killed
# by the timeout instead of freezing every task of this worker. Lines keep their indentation: agents copy them.
SEARCH_TIMEOUT_S = 20
SEARCH_SCRIPT = r"""
import fnmatch, json, pathlib, re, sys
a = json.load(sys.stdin.buffer)
try:
    regex = re.compile(a["pattern"] if a["regex"] else re.escape(a["pattern"]), 0 if a["case_sensitive"] else re.I)
except re.error as exc:
    sys.exit(str(exc))
root, skip, glob, hits = pathlib.Path(a["root"]), set(a["skip"]), a["glob"], []
patterns = [glob, glob.replace("**/", "")] if glob else []
for path in sorted(root.rglob("*")):
    rel = path.relative_to(root)
    if path.is_symlink() or not path.is_file() or set(rel.parts) & skip:
        continue
    name = rel.as_posix()
    if patterns and not any(fnmatch.fnmatchcase(name, p) or fnmatch.fnmatchcase(rel.name, p) for p in patterns):
        continue
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        continue
    for number, line in enumerate(text.splitlines(), 1):
        if regex.search(line):
            hits.append(f"{name}:{number}:{line[:240]}")
sys.stdout.buffer.write(json.dumps(hits).encode())
"""


def _search_hit(line: str) -> str:
    """A ripgrep result with its path normalised; the matched code after it stays exactly as it is in the file."""
    path, separator, rest = line.partition(":")
    return path.removeprefix("./").removeprefix(".\\").replace("\\", "/") + separator + rest


@tool(
    "search_code", "Search the repository for a string or regex (ripgrep); returns path:line: text.", SearchArgs, "read"
)
async def search_code(ctx: ToolContext, args: SearchArgs) -> ToolOutput:
    root = _sync(ctx)
    rg = shutil.which("rg")
    hits: list[str] = []
    if rg:
        cmd = [
            rg,
            "--no-heading",
            "--line-number",
            "--color=never",
            "--max-columns=240",
            "--hidden",
            "--glob=!.git",
            f"--max-count={args.max_results}",
        ]
        if not args.regex:
            cmd.append("--fixed-strings")
        if not args.case_sensitive:
            cmd.append("--ignore-case")
        if args.glob:
            cmd.append(f"--glob={args.glob}")
        cmd += ["--", args.pattern, "."]
        proc = await asyncio.to_thread(
            subprocess.run, cmd, cwd=root, capture_output=True, text=True, timeout=60, check=False
        )
        if proc.returncode == 2 and not proc.stdout:  # 2: an error (invalid pattern or glob); with results: a file
            # could not be read, and the matches found are still valid
            return ToolOutput(ok=False, content=f"invalid search: {proc.stderr.strip()[:500]}", error="invalid_search")
        hits = [_search_hit(line) for line in proc.stdout.splitlines()]
    else:  # machines without ripgrep (the worker image has it)
        request = {**args.model_dump(), "root": str(root), "skip": sorted(SKIP_PARTS)}
        try:
            search = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-I", "-c", SEARCH_SCRIPT],
                input=json.dumps(request).encode(),
                capture_output=True,
                timeout=SEARCH_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            message = f"the search took more than {SEARCH_TIMEOUT_S} s; use a simpler pattern"
            return ToolOutput(ok=False, content=message, error="search_timeout")
        if search.returncode != 0:
            detail = search.stderr.decode("utf-8", "replace").strip()[-500:]
            return ToolOutput(ok=False, content=f"invalid search: {detail}", error="invalid_search")
        hits = json.loads(search.stdout)
    hits = sorted(hits)[: args.max_results]
    return ToolOutput(ok=True, content="\n".join(hits) or "no matches", data={"matches": len(hits)})


class SymbolArgs(BaseModel):
    name: str = Field(min_length=1, max_length=200, description="function/class name or dotted qualname")


@tool("find_symbol", "Find where a function, class, method or constant is defined (AST index).", SymbolArgs, "read")
async def find_symbol(ctx: ToolContext, args: SymbolArgs) -> ToolOutput:
    symbols = _index(ctx).find_symbol(args.name)
    lines = [f"{s.file}:{s.line}-{s.end_line} {s.kind} {s.qualname}: {s.signature}" for s in symbols]
    return ToolOutput(ok=True, content="\n".join(lines) or f"no definition of {args.name}")


class OutlineArgs(BaseModel):
    path: str


@tool("outline", "Classes, functions and signatures of a Python file with line numbers.", OutlineArgs, "read")
async def outline(ctx: ToolContext, args: OutlineArgs) -> ToolOutput:
    index = _index(ctx)
    info = index.files.get(args.path)
    if info is None:
        return ToolOutput(ok=False, content=f"{args.path} is not a Python file in the repository", error="not_found")
    if info.parse_error:
        return ToolOutput(ok=False, content=f"{args.path} does not parse: {info.parse_error}", error="syntax")
    lines = [f"{s.line:>5}  {'    ' * s.qualname.count('.')}{s.signature}" for s in info.symbols]
    imports = ", ".join(sorted(i for i in info.imports if "." not in i or i.count(".") < 3))[:600]
    return ToolOutput(ok=True, content=f"{args.path} (module {info.module})\nimports: {imports}\n" + "\n".join(lines))


@tool(
    "find_references", "Where a name is used (identifiers and attributes, not strings or comments).", SymbolArgs, "read"
)
async def find_references(ctx: ToolContext, args: SymbolArgs) -> ToolOutput:
    hits = references(_files(_sync(ctx)), args.name)
    return ToolOutput(ok=True, content="\n".join(f"{p}:{n}: {t}" for p, n, t in hits) or "no references")


class PathsArgs(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=30)


@tool(
    "related_tests", "Test files that import the given source files (directly or via other modules).", PathsArgs, "read"
)
async def related_tests(ctx: ToolContext, args: PathsArgs) -> ToolOutput:
    tests = _index(ctx).tests_for(args.paths)
    return ToolOutput(ok=True, content="\n".join(tests) or "no related tests found", data={"tests": tests})


class RankArgs(BaseModel):
    query: str = Field(min_length=3, max_length=4000, description="issue text or keywords")
    limit: int = Field(default=10, ge=1, le=30)


@tool(
    "rank_files",
    "Rank source files by lexical relevance to a text (paths, symbols, routes, content).",
    RankArgs,
    "read",
)
async def rank_files(ctx: ToolContext, args: RankArgs) -> ToolOutput:
    ranked = _index(ctx).rank(args.query, args.limit)
    return ToolOutput(
        ok=True,
        content="\n".join(f"{s:6.2f}  {p}  ({r})" for p, s, r in ranked) or "nothing relevant",
        data={"ranked": [p for p, _, _ in ranked]},
    )


class DiffArgs(BaseModel):
    paths: list[str] = Field(default_factory=list)
    stat: bool = False


@tool("git_diff", "The change so far, as a unified diff against the task's base commit.", DiffArgs, "read")
async def git_diff(ctx: ToolContext, args: DiffArgs) -> ToolOutput:
    if args.stat:
        git = ctx.store.git(ctx.repo)
        text = git.run("diff", "--stat", ctx.base_sha, ctx.tree)
    else:
        text = ctx.store.diff(ctx.repo, ctx.base_sha, ctx.tree, args.paths or None)
    return ToolOutput(ok=True, content=text or "no changes yet")


class LogArgs(BaseModel):
    limit: int = Field(default=15, ge=1, le=50)


@tool("git_log", "Commits leading to the current checkpoint.", LogArgs, "read")
async def git_log(ctx: ToolContext, args: LogArgs) -> ToolOutput:
    return ToolOutput(ok=True, content=ctx.store.log(ctx.repo, ctx.tree, args.limit))


# ---- write -------------------------------------------------------------------------------------------------------


CLOSEST_MAX_LINES = 5_000
CLOSEST_LINE_CHARS = 240


def closest_region(text: str, old: str, *, min_ratio: float = 0.6) -> str:
    """The lines of ``text`` that look most like the start of ``old``, numbered, for a model whose ``old`` did not
    match (found on the development runs: edits failed again and again on text copied from memory)."""
    lines = text.splitlines()
    wanted = [line for line in old.splitlines() if line.strip()]
    if not lines or not wanted:
        return ""
    first = wanted[0].strip()[:CLOSEST_LINE_CHARS]
    best, best_score = -1, min_ratio
    matcher = difflib.SequenceMatcher(autojunk=False)
    matcher.set_seq2(first)
    for i, line in enumerate(lines[:CLOSEST_MAX_LINES]):
        matcher.set_seq1(line.strip()[:CLOSEST_LINE_CHARS])
        # the two quick upper bounds skip almost every line without the expensive comparison
        if matcher.real_quick_ratio() < best_score or matcher.quick_ratio() < best_score:
            continue
        score = matcher.ratio()
        if score > best_score or (best < 0 and score >= best_score):
            best, best_score = i, score
    if best < 0:
        return ""
    start, end = max(0, best - 1), min(len(lines), best + len(old.splitlines()) + 1)
    return "\n".join(f"{i + 1:>5}  {lines[i][:CLOSEST_LINE_CHARS]}" for i in range(start, end))[:2_000]


class ReplaceArgs(BaseModel):
    path: str
    old: str = Field(min_length=1, description="exact text to replace, including indentation")
    new: str = Field(description="replacement text")
    count: int = Field(default=1, ge=1, le=50, description="how many occurrences must exist and be replaced")


@tool(
    "replace_in_file",
    "Replace an exact piece of text in a file. `old` must occur exactly `count` times; include "
    "enough surrounding lines to make it unique. Prefer this over apply_patch for small edits.",
    ReplaceArgs,
    "write",
)
async def replace_in_file(ctx: ToolContext, args: ReplaceArgs) -> ToolOutput:
    _sync(ctx)
    path = ctx.workspace.resolve_path(args.path, for_write=True)
    if not path.is_file():
        return ToolOutput(ok=False, content=f"{args.path} does not exist (use create_file)", error="not_found")
    with path.open(encoding="utf-8", newline="") as handle:  # keep the file's own line endings
        text = handle.read()
    old, new = args.old, args.new
    if "\r\n" in text:  # the model sees and writes plain newlines
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        if "\r\n" not in old:
            old = old.replace("\n", "\r\n")
    found = text.count(old)
    if found != args.count:
        hint = ""
        if found == 0:
            stripped = args.old.strip()
            if stripped and stripped in text:
                hint = " (the text exists with different leading/trailing whitespace; copy it exactly from read_file)"
            else:
                region = await asyncio.to_thread(closest_region, text, args.old)
                if region:
                    hint = f". The closest text in the file (line numbers are not part of it):\n{region}"
        return ToolOutput(
            ok=False,
            content=f"`old` occurs {found} times in {args.path}, expected {args.count}{hint}",
            error="no_unique_match",
        )
    path.write_text(text.replace(old, new), encoding="utf-8", newline="")
    tree = _checkpoint(ctx, f"edit {args.path}")
    diff = ctx.store.diff(ctx.repo, ctx.tree, tree, [args.path], context=2)
    return ToolOutput(ok=True, content=f"edited {args.path}\n{diff[-3000:]}", changed=tree != ctx.tree, tree_out=tree)


class PatchArgs(BaseModel):
    patch: str = Field(min_length=10, description="unified diff with a/ b/ prefixes, relative to the repository root")


@tool(
    "apply_patch",
    "Apply a unified diff (several files at once). Fails without changing anything if a hunk does not apply.",
    PatchArgs,
    "write",
)
async def apply_patch(ctx: ToolContext, args: PatchArgs) -> ToolOutput:
    root = _sync(ctx)
    data = args.patch if args.patch.endswith("\n") else args.patch + "\n"
    try:
        git_apply(root, data.encode())
    except GitError as exc:
        return ToolOutput(ok=False, content=f"patch does not apply: {exc.stderr[:1500]}", error="patch_failed")
    try:
        changes = ctx.workspace.changes()
        check_applied_changes(ctx, changes)
        linked = [p for status, p in changes if "D" not in status and (root / p).is_symlink()]
        if linked:
            raise PolicyDenied(f"a patch may not create symbolic links ({', '.join(linked)})")
    except PolicyDenied:
        ctx.workspace.sync(ctx.tree)  # nothing of a refused patch stays in the working tree
        raise
    tree = _checkpoint(ctx, "apply patch")
    return ToolOutput(ok=True, content="patch applied", changed=tree != ctx.tree, tree_out=tree)


class CreateArgs(BaseModel):
    path: str
    content: str
    overwrite: bool = False


@tool("create_file", "Create a new file (directories are created as needed).", CreateArgs, "write")
async def create_file(ctx: ToolContext, args: CreateArgs) -> ToolOutput:
    _sync(ctx)
    path = ctx.workspace.resolve_path(args.path, for_write=True)
    existed = path.exists()
    if existed and not args.overwrite:
        return ToolOutput(ok=False, content=f"{args.path} already exists (use replace_in_file)", error="exists")
    if existed and args.overwrite and ctx.scope.tests_only is False and not ctx.scope.unrestricted:
        if canonical_path(args.path) not in ctx.scope.files:
            raise PolicyDenied(f"overwriting {args.path} needs it in the file scope")
    path.parent.mkdir(parents=True, exist_ok=True)
    content = args.content if args.content.endswith("\n") else args.content + "\n"
    path.write_text(content, encoding="utf-8", newline="\n")
    tree = _checkpoint(ctx, f"create {args.path}")
    if tree == ctx.tree and not existed:
        path.unlink(missing_ok=True)
        return ToolOutput(
            ok=False,
            content=f"{args.path} matches the repository's .gitignore, so it would not be part of the change",
            error="ignored",
        )
    summary = f"created {args.path} ({content.count(chr(10))} lines)"
    return ToolOutput(ok=True, content=summary, changed=tree != ctx.tree, tree_out=tree)


class DeleteArgs(BaseModel):
    path: str


@tool("delete_file", "Delete a file.", DeleteArgs, "write")
async def delete_file(ctx: ToolContext, args: DeleteArgs) -> ToolOutput:
    _sync(ctx)
    path = ctx.workspace.resolve_path(args.path, for_write=True)
    if not path.is_file():
        return ToolOutput(ok=False, content=f"{args.path} does not exist", error="not_found")
    path.unlink()
    tree = _checkpoint(ctx, f"delete {args.path}")
    return ToolOutput(ok=True, content=f"deleted {args.path}", changed=True, tree_out=tree)


class DependencyArgs(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
    version: str = Field(pattern=r"^[0-9][0-9A-Za-z.+!-]{0,40}$")


@tool(
    "add_dependency",
    "Add or change a pinned dependency (requirements.txt and the pyproject range). Only versions "
    "available in the internal package index can be used; dependency changes need a maintainer's approval before "
    "delivery.",
    DependencyArgs,
    "write",
)
async def add_dependency(ctx: ToolContext, args: DependencyArgs) -> ToolOutput:
    name = args.name.lower().replace("_", "-")
    available = ctx.wheelhouse.get(name, [])
    if args.version not in available:
        listed = ", ".join(available) or "none"
        raise PolicyDenied(f"{name}=={args.version} is not in the internal package index (available: {listed})")
    _sync(ctx)
    req = ctx.workspace.resolve_path("requirements.txt", for_write=True)
    lines = req.read_text(encoding="utf-8").splitlines() if req.exists() else []
    pattern = re.compile(rf"^{re.escape(name)}\s*(==|>=|<=|~=|$)", re.IGNORECASE)
    replaced = False
    for i, line in enumerate(lines):
        if pattern.match(line.strip().replace("_", "-")):
            lines[i] = f"{name}=={args.version}"
            replaced = True
    if not replaced:
        lines.append(f"{name}=={args.version}")
    req.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    pyproject = ctx.workspace.resolve_path("pyproject.toml", for_write=True)
    if pyproject.exists():
        text = pyproject.read_text(encoding="utf-8")
        major = args.version.split(".")[0]
        new_spec = f'"{name}>={".".join(args.version.split(".")[:2])},<{int(major) + 1}"' if major.isdigit() else None
        block = re.search(r"(?ms)^dependencies\s*=\s*\[(.*?)\]", text)
        if new_spec and block:  # only the dependency list, and only this exact package name
            spelled = "[-_.]".join(re.escape(part) for part in re.split(r"[-_.]", name))
            entry = re.compile(rf'"{spelled}(?![A-Za-z0-9._-])[^"]*"', re.IGNORECASE)
            body = block.group(1)
            updated = entry.sub(lambda _: new_spec, body)
            if updated == body:
                updated = f"{new_spec}, {body}"
            text = text[: block.start(1)] + updated + text[block.end(1) :]
        pyproject.write_text(text, encoding="utf-8", newline="\n")
    tree = _checkpoint(ctx, f"pin {name}=={args.version}")
    return ToolOutput(
        ok=True,
        content=f"{name}=={args.version} pinned in requirements.txt (needs approval)",
        changed=True,
        tree_out=tree,
    )


# ---- exec --------------------------------------------------------------------------------------------------------


async def _sandbox(
    ctx: ToolContext, argv: list[str], *, collect: list[str] | None = None, timeout: int = 180
) -> SandboxResult:
    if ctx.sandbox is None:
        raise StoreError("no sandbox is configured for this worker")
    archive = ctx.store.archive(ctx.repo, ctx.tree)
    request = SandboxRequest(
        profile=ctx.profile,
        argv=argv,
        archive=archive,
        collect=collect or [],
        limits=Limits(timeout_s=timeout),
        label=f"{ctx.task_id}/{ctx.node_id}",
    )
    return await ctx.sandbox.run(request)


class TestsArgs(BaseModel):
    __test__ = False
    selection: list[str] = Field(
        default_factory=list, max_length=40, description="test files or node ids; empty runs the whole suite"
    )
    keyword: str | None = Field(default=None, description="pytest -k expression (words, and/or/not)")


@tool(
    "run_tests",
    "Run pytest in the sandbox on the current checkpoint. Returns a summary and the failures.",
    TestsArgs,
    "exec",
)
async def run_tests(ctx: ToolContext, args: TestsArgs) -> ToolOutput:
    try:
        argv = pytest_cmd(args.selection, keyword=args.keyword)
    except CommandError as exc:
        return ToolOutput(ok=False, content=str(exc), error="invalid_arguments")
    result = await _sandbox(ctx, argv, collect=[JUNIT_PATH], timeout=180 if args.selection else 300)
    report = parse_junit(result.collected.get(JUNIT_PATH))
    lines = [
        f"exit code {result.exit_code}; {report.summary()}"
        + ("; TIMED OUT" if result.timed_out else "")
        + ("; OUT OF MEMORY" if result.oom_killed else "")
    ]
    if result.exit_code == 5:
        # found on the development runs: agents ran selections that matched no test (36 times) and tried again
        lines.append(
            "no test was collected: check the file path or node id (tests live under tests/, files named "
            "test_*.py) and the -k expression"
        )
    for case in report.failing()[:8]:
        lines.append(f"\nFAILED {case.nodeid}: {case.message[:300]}\n{case.text[-1200:]}")
    if report.parse_error:
        lines.append(f"\n{report.parse_error}\n--- output ---\n{(result.stdout + result.stderr)[-3000:]}")
    return ToolOutput(
        ok=result.exit_code == 0,
        content="\n".join(lines),
        sandbox_runs=1,
        sandbox_seconds=result.duration_s,
        data={"passed": report.passed, "failed": report.failed, "failing": sorted(report.failing_ids())},
        transient=result.timed_out or result.oom_killed,
    )


class LintArgs(BaseModel):
    paths: list[str] = Field(default_factory=lambda: ["."])


@tool("run_lint", "ruff check and ruff format --check in the sandbox.", LintArgs, "exec")
async def run_lint(ctx: ToolContext, args: LintArgs) -> ToolOutput:
    check = await _sandbox(ctx, ruff_check_cmd(args.paths))
    fmt = await _sandbox(ctx, ruff_format_check_cmd(args.paths))
    findings = relativize(parse_ruff_json(check.stdout), check.workdir) + parse_format_check(fmt.stdout)
    text = "\n".join(f.render() for f in findings[:80]) or "no lint or format findings"
    limited = check.timed_out or fmt.timed_out or check.oom_killed or fmt.oom_killed
    crashed = limited or check.exit_code != 0 or fmt.exit_code not in (0, 1)  # ruff format --check: 1 = would reformat
    if crashed:
        text = f"ruff did not finish: {(check.stderr + fmt.stderr)[-800:] or 'time or memory limit'}"
    return ToolOutput(
        ok=not findings and not crashed,
        content=text,
        sandbox_runs=2,
        sandbox_seconds=check.duration_s + fmt.duration_s,
        transient=limited,
    )


class FormatArgs(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=20, description="the Python files you changed")


# Runs in the sandbox: ruff's safe fixes and the formatter on the given files (with the repository's own ruff
# configuration), copies the results where the backend collects them, then prints what is still left as JSON.
FORMAT_SCRIPT = """
import pathlib, shutil, subprocess, sys
paths = sys.argv[1:]
subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache", "--fix", "--exit-zero", "--quiet", *paths])
subprocess.run([sys.executable, "-m", "ruff", "format", "--no-cache", "--quiet", *paths])
for p in paths:
    dest = pathlib.Path(".engineering-agents-reports/fixed") / p
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(p, dest)
subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format=json", "--exit-zero", *paths])
"""


@tool(
    "format_files",
    "Format Python files and apply ruff's safe fixes (imports, unused imports, quotes, ...) in the sandbox; the files "
    "are updated in place. Returns the findings that still need a manual fix. Use it before run_lint.",
    FormatArgs,
    "write",
)
async def format_files(ctx: ToolContext, args: FormatArgs) -> ToolOutput:
    _sync(ctx)
    paths = [canonical_path(p) for p in args.paths if p.endswith(".py")]
    if not paths:
        return ToolOutput(ok=False, content="give the Python files to format (.py)", error="no_files")
    for rel in paths:
        if not ctx.workspace.resolve_path(rel, for_write=True).is_file():
            return ToolOutput(ok=False, content=f"{rel} does not exist", error="not_found")
    collect = [f"{REPORTS_DIR}/fixed/{p}" for p in paths]
    result = await _sandbox(ctx, ["python", "-c", FORMAT_SCRIPT, *map(check_path, paths)], collect=collect)
    changed = []
    for rel, name in zip(paths, collect, strict=True):
        data = result.collected.get(name)
        if data is None:
            continue
        target = ctx.workspace.resolve_path(rel, for_write=True)
        if target.read_bytes() != data:
            target.write_bytes(data)
            changed.append(rel)
    tree = _checkpoint(ctx, "format " + ", ".join(changed)) if changed else ctx.tree
    remaining = relativize(parse_ruff_json(result.stdout), result.workdir)
    text = (f"formatted {', '.join(changed)}" if changed else "nothing to change") + "\n"
    text += "\n".join(f.render() for f in remaining[:60]) or "no lint findings left"
    return ToolOutput(
        ok=result.exit_code == 0 and len(result.collected) == len(paths),
        content=text,
        changed=bool(changed),
        tree_out=tree,
        sandbox_runs=1,
        sandbox_seconds=result.duration_s,
        transient=result.timed_out or result.oom_killed,
    )


class PythonArgs(BaseModel):
    code: str = Field(
        min_length=1,
        max_length=8_000,
        description="Python source to run from the repository root (its packages are importable); print what you "
        "want to see",
    )


@tool(
    "run_python",
    "Run a short Python snippet in the sandbox against the current checkpoint, e.g. to reproduce the bug or try the "
    "changed function on a few inputs. No network; nothing it writes is kept. Returns the exit code and the output. "
    "Use it instead of creating scratch files.",
    PythonArgs,
    "exec",
)
async def run_python(ctx: ToolContext, args: PythonArgs) -> ToolOutput:
    if "\x00" in args.code:
        return ToolOutput(ok=False, content="the code contains a NUL character", error="invalid_arguments")
    result = await _sandbox(ctx, ["python", "-c", args.code], timeout=60)
    status = f"exit code {result.exit_code}" + ("; TIMED OUT after 60 s" if result.timed_out else "")
    status += "; OUT OF MEMORY" if result.oom_killed else ""
    output = (result.stdout + ("\n" if result.stdout and result.stderr else "") + result.stderr).strip()
    if len(output) > 6_000:
        output = f"... [{len(output) - 6_000} characters omitted] ...\n{output[-6_000:]}"
    return ToolOutput(
        ok=result.ok,
        content=f"{status}\n{output or '(no output)'}",
        sandbox_runs=1,
        sandbox_seconds=result.duration_s,
        transient=result.timed_out or result.oom_killed,
    )


class NoArgs(BaseModel):
    pass


@tool("run_typecheck", "mypy in the sandbox.", NoArgs, "exec")
async def run_typecheck(ctx: ToolContext, args: NoArgs) -> ToolOutput:
    result = await _sandbox(ctx, mypy_cmd())
    findings = parse_mypy(result.stdout)
    crashed = result.timed_out or result.oom_killed or result.exit_code not in (0, 1)  # mypy: 1 = type errors found
    text = "\n".join(f.render() for f in findings[:80]) or "no type errors"
    if crashed:
        text = f"mypy did not finish (exit code {result.exit_code}): {(result.stdout + result.stderr)[-800:]}"
    return ToolOutput(
        ok=not findings and not crashed,
        content=text,
        sandbox_runs=1,
        sandbox_seconds=result.duration_s,
        transient=crashed,
    )
