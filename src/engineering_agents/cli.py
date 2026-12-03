"""Software Engineering Agents command line: benchmark, ad-hoc tasks, sandbox images, workers, API, database."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import typer

from engineering_agents.config import ROOT, Settings, get_settings
from engineering_agents.domain.models import BudgetLimits, Mode, TaskSpecInput

app = typer.Typer(no_args_is_help=True, help="Software Engineering Agents - autonomous software engineering team")
bench = typer.Typer(no_args_is_help=True, help="Benchmark: harness self-test, runs, reports")
task_cli = typer.Typer(no_args_is_help=True, help="Run a single task")
sandbox_cli = typer.Typer(no_args_is_help=True, help="Sandbox images")
repo_cli = typer.Typer(no_args_is_help=True, help="Repository store")
llm_cli = typer.Typer(no_args_is_help=True, help="Model endpoint")
app.add_typer(bench, name="bench")
app.add_typer(task_cli, name="task")
app.add_typer(sandbox_cli, name="sandbox")
app.add_typer(repo_cli, name="repo")
app.add_typer(llm_cli, name="llm")


def _settings(backend: str | None) -> Settings:
    settings = get_settings()
    if backend:
        settings = settings.model_copy(update={"sandbox_backend": backend})
    return settings


def _code_version() -> str:
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True)
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "src", "evals/tasks", "evals/review_cases", "targets", "sandbox"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
    except OSError:
        return ""
    return head.stdout.strip() + ("+dirty" if dirty.stdout.strip() else "")


def _backend(settings: Settings):
    if settings.sandbox_backend == "local":
        from engineering_agents.sandbox.local import LocalBackend

        return LocalBackend(allow=True)
    from engineering_agents.sandbox.factory import make_backend

    return make_backend(settings)


@bench.command("validate")
def bench_validate(
    ids: list[str] = typer.Argument(None, help="task ids (default: all)"),
    split: str = typer.Option("all", help="dev | heldout | fresh | fresh2 | all"),
    backend: str = typer.Option(None, help="docker | local | kubernetes"),
    concurrency: int = typer.Option(3),
) -> None:
    """Harness self-test: on every task the hidden tests fail on the base and pass with the reference patch."""
    from engineering_agents.evals.harness import validate_task
    from engineering_agents.evals.tasks import load_tasks

    settings = _settings(backend)
    sandbox = _backend(settings)
    tasks = load_tasks(split=split, ids=ids or None)

    async def main() -> int:
        semaphore = asyncio.Semaphore(concurrency)
        scratch = Path(tempfile.mkdtemp(prefix="engineering-agents-validate-"))

        async def one(task):
            async with semaphore:
                return await validate_task(task, sandbox, scratch)

        failed = 0
        try:
            for result in await asyncio.gather(*(one(t) for t in tasks)):
                typer.echo(f"{'OK  ' if result.ok else 'FAIL'} {result.task_id}")
                for check in result.checks:
                    if not check.ok:
                        failed += 1
                        typer.echo(f"     x {check.name}: {check.detail}")
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        typer.echo(f"{len(tasks)} tasks, {failed} failed checks")
        return 1 if failed else 0

    raise typer.Exit(asyncio.run(main()))


@bench.command("run")
def bench_run(
    mode: Mode = typer.Option(Mode.GRAPH, help="graph | ensemble | linear | single | oracle | noop"),
    suite: str = typer.Option("dev", help="dev | heldout | fresh | fresh2 | all"),
    candidates: int = typer.Option(None, help="ensemble mode: engineers per task (default: the setting, 3)"),
    ids: list[str] = typer.Option(None, "--id", help="run only these task ids"),
    runs: int = typer.Option(1, help="runs per task (LLM modes are not deterministic)"),
    concurrency: int = typer.Option(1),
    engine: str = typer.Option("local", help="local | temporal"),
    label: str = typer.Option("", help="suffix for the run id, e.g. the model name"),
    backend: str = typer.Option(None, help="sandbox backend override"),
    resume: str = typer.Option(None, help="resume an interrupted run id"),
    output: Path = typer.Option(None, help="results file (default evals/reports/runs/<run-id>.json)"),
    max_hours: float = typer.Option(
        None, help="stop after this many hours (tasks in flight are cancelled; --resume repeats them)"
    ),
) -> None:
    """Run the benchmark and evaluate every delivered patch with the hidden tests."""
    from engineering_agents.engine.runtime import build_runtime
    from engineering_agents.evals.runner import BenchConfig, BenchRun, LocalDriver, TaskDriver, run_benchmark, run_path

    if resume:  # the run's own mode and engine, whatever the flags say
        saved = BenchRun.model_validate_json((output or run_path(resume)).read_text(encoding="utf-8"))
        mode, engine = saved.config.mode, saved.config.engine
    settings = _settings(backend)
    sandbox = _backend(settings)
    config = BenchConfig(
        suite=suite,
        ids=ids or [],
        mode=mode,
        runs=runs,
        concurrency=concurrency,
        engine=engine,
        label=label,
        provider=settings.llm_provider,
        model_strong=settings.model_strong if mode not in (Mode.ORACLE, Mode.NOOP) else "",
        model_fast=settings.model_fast if mode not in (Mode.ORACLE, Mode.NOOP) else "",
        budgets=BudgetLimits(**settings.budgets.model_dump()),
        code_version=_code_version(),
        candidates=candidates or settings.candidates,
        sample_temperature=settings.llm_sample_temperature,
    )
    if mode in (Mode.ORACLE, Mode.NOOP):
        from engineering_agents.llm.fake import ScriptedProvider

        runtime = build_runtime(settings, provider=ScriptedProvider(), sandbox=sandbox)
    else:
        runtime = build_runtime(settings, sandbox=sandbox)

    async def main() -> None:
        if engine == "temporal":
            from engineering_agents.engine.temporal.client import TemporalDriver
            from engineering_agents.observability.setup import configure_tracing

            configure_tracing(
                settings, "engineering-agents-bench"
            )  # the workflow spans get their root (StartWorkflow) here

            driver: TaskDriver = await TemporalDriver.connect(settings)
        else:
            from engineering_agents.engine.local import LocalEngine

            driver = LocalDriver(LocalEngine(runtime))
        run = await run_benchmark(
            config,
            driver=driver,
            store=runtime.store,
            sandbox=sandbox,
            resume=resume,
            output=output,
            progress=typer.echo,
            max_hours=max_hours,
            price_per_hour=settings.gpu_cost_per_hour,
        )
        typer.echo(json.dumps({k: v for k, v in run.summary.items() if k != "unresolved"}, indent=2))
        typer.echo(f"results: {output or run_path(run.run_id)}")
        if settings.store == "postgres":
            from engineering_agents.store.postgres import PostgresStore

            pg = PostgresStore(settings.database_url, max_size=1)
            pg.save_benchmark(run.model_dump(mode="json"), "finished" if run.finished_at else "interrupted")
            pg.close()
        if run.interrupted:
            typer.echo(f"INTERRUPTED: {run.interrupted}")
            typer.echo(f"fix it, then: engineering-agents bench run --resume {run.run_id}")
            raise typer.Exit(3)

    asyncio.run(main())


@bench.command("intake")
def bench_intake(
    ids: list[str] = typer.Option(None, "--id", help="run only these development tasks"),
    concurrency: int = typer.Option(1),
    label: str = typer.Option("", help="suffix for the run id, e.g. the model name"),
) -> None:
    """Run only the intake agent on the development tasks: does it ask for a clarification exactly when needed?"""
    from engineering_agents.engine.runtime import build_runtime
    from engineering_agents.evals.intake_bench import run_intake_check

    settings = _settings(None)
    runtime = build_runtime(settings, with_sandbox=False)
    run = asyncio.run(
        run_intake_check(
            runtime,
            ids=ids or [],
            concurrency=concurrency,
            label=label,
            model=settings.model_strong,
            code_version=_code_version(),
            progress=typer.echo,
        )
    )
    typer.echo(json.dumps(run.summary, indent=2))
    typer.echo(f"results: evals/reports/runs/{run.run_id}.json")


@bench.command("report")
def bench_report(
    files: list[Path] = typer.Argument(..., help="run result files to compare"),
    readme: str = typer.Option(None, help="update README.md between <!-- MARKER:BEGIN/END --> markers"),
) -> None:
    from engineering_agents.evals.reports import compare, load, update_readme

    table = compare(load(files))
    typer.echo(table)
    if readme:
        update_readme(ROOT / "README.md", readme, table)


@bench.command("review")
def bench_review(
    ids: list[str] = typer.Option(None, "--id", help="run only these review cases"),
    judges: str = typer.Option(
        "reviewer,security,combined,deterministic", help="comma list; 'deterministic' alone needs no model"
    ),
    backend: str = typer.Option(None, help="sandbox backend override"),
    concurrency: int = typer.Option(2),
    label: str = typer.Option(""),
    output: Path = typer.Option(None, help="results file (default evals/reports/runs/<run-id>.json)"),
) -> None:
    """Review benchmark: changes with seeded defects (and clean ones) judged by the Review and Security agents."""
    from engineering_agents.engine.runtime import build_runtime
    from engineering_agents.evals.review_bench import run_review_benchmark

    chosen = tuple(j.strip() for j in judges.split(",") if j.strip())
    settings = _settings(backend)
    if set(chosen) <= {"deterministic"}:
        from engineering_agents.llm.fake import ScriptedProvider

        runtime = build_runtime(settings, provider=ScriptedProvider(), sandbox=_backend(settings))
    else:
        runtime = build_runtime(settings, sandbox=_backend(settings))
    run = asyncio.run(
        run_review_benchmark(
            runtime,
            ids=ids or None,
            judges=chosen,
            label=label,
            concurrency=concurrency,
            output=output,
            progress=typer.echo,
        )
    )
    typer.echo(json.dumps(run["summary"], indent=2))


@task_cli.command("run")
def task_run(
    repo: str = typer.Option(..., help="repository name in the store (see `engineering-agents repo register`)"),
    issue: str = typer.Option(None, help="issue text"),
    issue_file: Path = typer.Option(None, help="file with the issue text"),
    base: str = typer.Option("main"),
    mode: Mode = typer.Option(Mode.GRAPH),
    profile: str = typer.Option("", help="sandbox profile (default: the repository name)"),
    auto_approve: bool = typer.Option(False, help="approve every approval request (local experiments only)"),
    demo_fault: bool = typer.Option(False, help="inject a visible fault into the first implementation (demo)"),
) -> None:
    """Run one task on the local engine and print the outcome and the PR draft."""
    from engineering_agents.engine.local import LocalEngine
    from engineering_agents.engine.runtime import build_runtime

    text = issue or (issue_file.read_text(encoding="utf-8") if issue_file else "")
    if len(text.strip()) < 10:
        raise typer.BadParameter("give the issue with --issue or --issue-file")
    settings = get_settings()
    runtime = build_runtime(settings)
    engine = LocalEngine(runtime)
    task_id = f"task-{hashlib.sha256(text.encode()).hexdigest()[:8]}"  # the same issue keeps its id across runs
    spec = TaskSpecInput(
        task_id=task_id,
        repo=repo,
        base_ref=base,
        issue=text,
        mode=mode,
        profile=profile,
        demo_inject_fault=demo_fault,
        budgets=BudgetLimits(**settings.budgets.model_dump()),
        candidates=settings.candidates,
        sample_temperature=settings.llm_sample_temperature,
    )

    async def main() -> None:
        job = engine.start(spec)
        while not job.done():
            await asyncio.sleep(1)
            state = getattr(runtime.events, "latest", {}).get(task_id) or {}
            for approval in state.get("approvals", []):
                if approval["status"] == "pending" and auto_approve:
                    engine.approve(task_id, approval["id"], by="cli", reason="--auto-approve")
            if state.get("status") == "awaiting_clarification":
                typer.echo("Questions:\n- " + "\n- ".join((state.get("intake") or {}).get("questions", [])))
                answer = typer.prompt("Answer (empty to stop)", default="")
                if answer:
                    engine.answer(task_id, answer)
                else:
                    engine.decline_clarification(task_id)
        result = job.result()
        typer.echo(f"outcome: {result.outcome} — {result.outcome_reason}")
        if result.delivery:
            typer.echo(f"branch {result.delivery.branch} ({result.delivery.commit[:10]})")
            typer.echo(runtime.artifacts.get(result.delivery.pr_body_artifact).decode())

    asyncio.run(main())


@repo_cli.command("register")
def repo_register(name: str, source: str) -> None:
    """Import a repository (local path or git URL) into the store."""
    from engineering_agents.repo.store import RepoStore

    head = RepoStore(get_settings().repos_dir).register(name, source)
    typer.echo(f"{name}: {head}")


@sandbox_cli.command("build")
def sandbox_build(profile: list[str] = typer.Option(["shopapi", "ledgerlib"])) -> None:
    """Build the sandbox images (one per target repository profile)."""
    settings = get_settings()
    for name in profile:
        tag = f"{settings.sandbox_image_prefix}-{name}:latest"
        typer.echo(f"building {tag}")
        subprocess.run(
            ["docker", "build", "-f", "sandbox/images/Dockerfile", "--build-arg", f"PROFILE={name}", "-t", tag, "."],
            cwd=ROOT,
            check=True,
        )


@llm_cli.command("check")
def llm_check() -> None:
    """Check the configured model endpoint: it answers, calls a tool with valid arguments, and how fast."""
    from engineering_agents.llm.check import check_provider
    from engineering_agents.llm.factory import make_provider

    settings = get_settings()
    typer.echo(f"provider={settings.llm_provider} strong={settings.model_strong} fast={settings.model_fast}")
    if settings.llm_provider == "openai_compat":
        typer.echo(f"endpoint={settings.openai_base_url} tool_mode={settings.openai_tool_mode}")
    results = asyncio.run(check_provider(make_provider(settings)))
    for result in results:
        typer.echo(result.line())
    if settings.llm_provider == "openai_compat" and settings.openai_tool_mode == "native":
        if any(r.answered and not r.tool_call for r in results):
            typer.echo(
                "hint: the model answered without a native tool call; try ENGINEERING_AGENTS_OPENAI_TOOL_MODE=json"
            )
    raise typer.Exit(0 if all(r.ok for r in results) else 1)


@app.command("worker")
def worker(queues: str = typer.Option("all", help="all, or a comma list of workflows, agents, sandbox")) -> None:
    """Run a Temporal worker."""
    from engineering_agents.engine.temporal.worker import run_worker

    asyncio.run(run_worker(get_settings(), queues))


@app.command("api")
def api(host: str = "0.0.0.0", port: int = 8000) -> None:  # noqa: S104 - container entrypoint
    """Run the control API."""
    import uvicorn

    from engineering_agents.observability.setup import configure_logging

    configure_logging(get_settings())
    uvicorn.run(
        "engineering_agents.api.app:create_app", factory=True, host=host, port=port, proxy_headers=True, log_config=None
    )


@app.command("demo")
def demo(
    port: int = typer.Option(8000),
    backend: str = typer.Option("local", help="sandbox backend: local (no Docker) or docker"),
) -> None:
    """No-model demo: API + dashboard on the local engine; every task replays the scripted coupon-limit scenario
    (intake, analysis, plan, parallel implementation and tests, a failing validation, triage, a targeted repair,
    review, clean-environment validation, delivery). Open http://localhost:<port>."""
    import uvicorn

    from engineering_agents.api.app import create_app
    from engineering_agents.engine.runtime import build_runtime
    from engineering_agents.evals.scripted import PerTaskScenario
    from engineering_agents.evals.targets import build_task_repository
    from engineering_agents.evals.tasks import load_tasks

    settings = get_settings().model_copy(
        update={
            "engine": "local",
            "store": "files",
            "llm_provider": "fake",
            "sandbox_backend": backend,
            "data_dir": ROOT / ".agents" / "demo",
            "api_keys": "",
            "env": "dev",
        }
    )
    runtime = build_runtime(settings, provider=PerTaskScenario(), sandbox=_backend(settings))
    task = load_tasks(ids=["shopapi-coupon-max-redemptions"], split="dev")[0]
    if not runtime.store.exists(task.id):
        scratch = Path(tempfile.mkdtemp(prefix="engineering-agents-demo-"))
        build_task_repository(task, runtime.store.root, scratch)
        shutil.rmtree(scratch, ignore_errors=True)
    typer.echo(f"demo repository: {task.id} - issue: {task.title}")
    typer.echo(f"dashboard: http://localhost:{port}  (no authentication: local demo only)")
    uvicorn.run(create_app(settings, runtime=runtime), host="127.0.0.1", port=port)


@app.command("migrate")
def migrate() -> None:
    """Apply the PostgreSQL migrations."""
    from engineering_agents.store.postgres import PostgresStore

    applied = PostgresStore(get_settings().database_url).migrate()
    typer.echo(f"applied: {', '.join(applied) or 'nothing new'}")


if __name__ == "__main__":
    app()
