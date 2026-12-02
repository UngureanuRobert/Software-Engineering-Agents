"""Author and validate benchmark tasks.

    uv run python scripts/author_tasks.py build [task-id ...]      # regenerate base/gold patches from evals/authoring
    uv run python scripts/author_tasks.py validate [task-id ...]   # harness self-test with the local backend
    uv run python scripts/author_tasks.py digest [heldout|fresh]   # print the digests that seal a held-out split

Each ``evals/authoring/<id>.yaml`` lists exact text edits: ``base`` edits turn the target's main state into the task's
base state (a bug, an injected comment, a removed test) and ``gold`` edits are the reference solution. An edit is
``{file, old, new}`` (``old`` must occur exactly once), ``{file, create}`` or ``{file, delete: true}``. The generated
patches are what the benchmark uses; the authoring specs only make them reproducible.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from engineering_agents.evals.harness import validate_task  # noqa: E402
from engineering_agents.evals.targets import materialize  # noqa: E402
from engineering_agents.evals.tasks import TASKS_DIR, load_tasks, task_digest  # noqa: E402
from engineering_agents.repo.gitutil import Git, deterministic_env  # noqa: E402
from engineering_agents.sandbox.local import LocalBackend  # noqa: E402

AUTHORING = ROOT / "evals" / "authoring"


def task_dir(task_id: str) -> Path:
    matches = [p for p in TASKS_DIR.glob(f"*/{task_id}") if (p / "task.yaml").exists()]
    if len(matches) != 1:
        raise SystemExit(f"{task_id}: expected exactly one evals/tasks/*/{task_id}/task.yaml, found {len(matches)}")
    return matches[0]


def apply_edits(root: Path, edits: list[dict], label: str) -> None:
    for edit in edits:
        path = root / edit["file"]
        if edit.get("delete"):
            path.unlink()
            continue
        if "create" in edit:
            if path.exists() and not edit.get("overwrite"):
                raise SystemExit(f"{label}: {edit['file']} already exists")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(edit["create"], encoding="utf-8", newline="\n")
            continue
        text = path.read_text(encoding="utf-8")
        count = text.count(edit["old"])
        if count != 1:
            raise SystemExit(f"{label}: 'old' text occurs {count} times in {edit['file']}:\n{edit['old'][:300]}")
        path.write_text(text.replace(edit["old"], edit["new"]), encoding="utf-8", newline="\n")


def _with_indent_indicators(text: str) -> str:
    """Code blocks whose first line is indented need an explicit YAML indentation indicator; add it."""
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines[:-1]):
        match = re.match(r"^(\s+)(old|new|create): \|(-?)\s*$", line)
        if match:
            following = lines[i + 1]
            if len(following) - len(following.lstrip(" ")) > len(match.group(1)) + 2:
                lines[i] = f"{match.group(1)}{match.group(2)}: |2{match.group(3)}\n"
    return "".join(lines)


def build(task_id: str) -> None:
    spec = yaml.safe_load(_with_indent_indicators((AUTHORING / f"{task_id}.yaml").read_text(encoding="utf-8")))
    destination = task_dir(task_id)
    with tempfile.TemporaryDirectory(prefix="engineering-agents-author-") as tmp:
        work = materialize(spec["repo"], Path(tmp) / "repo")
        git = Git(cwd=work)
        env = deterministic_env()
        git.run("init", "-q")
        git.run("add", "-A")
        git.run("commit", "-q", "-m", "main", env=env)
        base_edits = spec.get("base") or []
        if base_edits:
            apply_edits(work, base_edits, f"{task_id} base")
            git.run("add", "-A")
            git.run("commit", "-q", "-m", "base", env=env)
            (destination / "base.patch").write_bytes(git.run_bytes("diff", "HEAD~1", "HEAD", "--binary"))
        else:
            (destination / "base.patch").unlink(missing_ok=True)
        gold_edits = spec.get("gold") or []
        if gold_edits:
            apply_edits(work, gold_edits, f"{task_id} gold")
            git.run("add", "-A")
            (destination / "gold.patch").write_bytes(git.run_bytes("diff", "--cached", "--binary"))
        else:
            (destination / "gold.patch").unlink(missing_ok=True)
    print(f"built {task_id}: base={'yes' if base_edits else 'no'} gold={'yes' if gold_edits else 'no'}")


async def validate(ids: list[str]) -> int:
    backend = LocalBackend(allow=True)
    tasks = load_tasks(ids=ids or None, split="all")
    semaphore = asyncio.Semaphore(3)
    scratch = Path(tempfile.mkdtemp(prefix="engineering-agents-validate-"))
    failures = 0

    async def one(task):  # type: ignore[no-untyped-def]
        async with semaphore:
            return await validate_task(task, backend, scratch)

    try:
        for result in await asyncio.gather(*(one(t) for t in tasks)):
            mark = "OK  " if result.ok else "FAIL"
            print(f"{mark} {result.task_id}")
            for check in result.checks:
                if not check.ok:
                    failures += 1
                    print(f"     x {check.name}: {check.detail}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print(f"{len(tasks)} tasks, {failures} failed checks")
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    command, ids = argv[0], argv[1:]
    if command == "build":
        for task_id in ids or sorted(p.stem for p in AUTHORING.glob("*.yaml")):
            build(task_id)
        return 0
    if command == "validate":
        return asyncio.run(validate(ids))
    if command == "digest":
        split = ids[0] if ids else "heldout"
        digests = {t.id: task_digest(t.directory) for t in load_tasks(split=split)}
        print(json.dumps(digests, indent=2))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
