"""Configuration from environment variables (prefix ``ENGINEERING_AGENTS_``); see .env.example."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Budgets(BaseSettings):
    """Default per-task budgets; a task may override them at creation."""

    model_config = SettingsConfigDict(env_prefix="ENGINEERING_AGENTS_BUDGET_", env_file=".env", extra="ignore")

    wall_clock_s: int = 45 * 60
    agent_steps: int = 30
    llm_calls: int = 160
    tokens: int = 2_500_000
    tool_calls: int = 400
    sandbox_runs: int = 60
    repairs: int = 5
    review_rounds: int = 3
    plan_revisions: int = 2


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ENGINEERING_AGENTS_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"

    # state
    database_url: str = Field(default="", description="empty: the compose database on localhost:5434")
    db_password: str = Field(default="engineering-agents", description="used only to build the default database_url")
    data_dir: Path = ROOT / ".agents"
    repo_store_url: str = Field(default="", description="empty: <data_dir>/repos on a shared filesystem")
    artifact_dir: Path | None = None

    # execution engine
    engine: Literal["local", "temporal"] = "local"
    store: Literal["files", "postgres"] = "files"
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    queue_workflows: str = "engineering-agents-workflows"
    queue_agents: str = "engineering-agents-agents"
    queue_sandbox: str = "engineering-agents-sandbox"
    worker_name: str = "worker"

    # sandbox
    sandbox_backend: Literal["docker", "kubernetes", "local"] = "docker"
    sandbox_image_prefix: str = "engineering-agents-sandbox"
    sandbox_cpus: float = 1.0
    sandbox_memory_mb: int = 1024
    sandbox_pids: int = 256
    sandbox_concurrency: int = 3
    sandbox_namespace: str = "engineering-agents-sandbox"
    sandbox_registry: str = Field(default="", description="Kubernetes: registry prefix of the sandbox images")
    sandbox_image_tag: str = Field(default="latest", description="Kubernetes: tag of the sandbox images")
    sandbox_pull_policy: Literal["IfNotPresent", "Always", "Never"] = "IfNotPresent"
    sandbox_read_only_root: bool = True

    # LLM
    llm_provider: Literal["openai_compat", "fake"] = "openai_compat"
    model_strong: str = "qwen3-coder:30b"
    model_fast: str = "qwen3-coder:30b"
    openai_base_url: str = "http://localhost:11434/v1"
    openai_api_key: str = "ollama"
    openai_reasoning_effort: str = ""
    openai_tool_mode: Literal["native", "json"] = "native"
    llm_timeout_s: float = 300.0
    llm_max_output_tokens: int = 8_192
    llm_context_tokens: int = Field(
        default=0, description="the model's context window; 0: 65536 (keep it equal to the server's window)"
    )
    llm_temperature: float = 0.0
    llm_sample_temperature: float = Field(
        default=0.7, description="ensemble mode: every engineer but the first samples at this temperature"
    )
    candidates: int = Field(default=3, ge=1, le=5, description="ensemble mode: engineers working independently")
    llm_max_concurrency: int = Field(
        default=0,
        description="model calls in flight from this process; set it to the server's parallel slots (0: no limit)",
    )
    gpu_cost_per_hour: float = 0.0
    cassette_mode: Literal["off", "record", "replay"] = "off"
    cassette_dir: Path = ROOT / "evals" / "cassettes"

    # orchestration
    default_mode: Literal["graph", "linear", "single"] = "graph"
    approval_timeout_s: int = 24 * 3600
    clarification_timeout_s: int = 24 * 3600
    demo_inject_fault: bool = False

    # API
    api_keys: str = Field(default="", description="comma separated key:role pairs; roles viewer, operator, admin")
    cors_origins: str = "http://localhost:5173"
    api_metrics_public: bool = Field(
        default=True, description="serve /metrics on the API port; off where the API port is internet-facing"
    )
    dashboard_dir: Path = ROOT / "dashboard" / "dist"
    import_roots: str = Field(
        default="", description="comma separated directories the API may import repositories from (default targets/)"
    )

    # delivery
    github_token: str = ""
    github_repository: str = ""
    github_enabled: bool = False

    # observability
    otel_endpoint: str = Field(default="", description="OTLP gRPC endpoint, e.g. http://tempo:4317; empty: no tracing")
    metrics_port: int = Field(default=0, description="workers: serve Prometheus metrics on this port (0: off)")
    log_level: str = "INFO"
    log_json: bool = True

    budgets: Budgets = Field(default_factory=Budgets)

    @model_validator(mode="after")
    def _default_database_url(self) -> Settings:
        if not self.database_url:
            self.database_url = f"postgresql://engineering-agents:{self.db_password}@localhost:5434/engineering-agents"
        return self

    @property
    def repos_dir(self) -> Path:
        return self.data_dir / "repos"

    @property
    def workspaces_dir(self) -> Path:
        return self.data_dir / "workspaces" / self.worker_name

    @property
    def artifacts_dir(self) -> Path:
        return self.artifact_dir or self.data_dir / "artifacts"

    def context_budget(self) -> int:
        """Tokens a request may use: the window minus the reply and a margin."""
        window = self.llm_context_tokens or 65_536
        return max(8_000, window - self.llm_max_output_tokens - 2_000)

    def allowed_import_roots(self) -> list[Path]:
        roots = [Path(p.strip()) for p in self.import_roots.split(",") if p.strip()]
        return [r.resolve() for r in roots] or [(ROOT / "targets").resolve()]

    def role_keys(self) -> dict[str, str]:
        keys: dict[str, str] = {}
        for item in filter(None, (p.strip() for p in self.api_keys.split(","))):
            key, _, role = item.partition(":")
            if role in ("viewer", "operator", "admin") and key:
                keys[key] = role
        return keys


@lru_cache
def get_settings() -> Settings:
    return Settings()
