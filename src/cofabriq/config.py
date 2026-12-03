"""Typed settings loaded from environment variables and `.env`."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    postgres_dsn: str = "postgresql://cofabriq:cofabriq@localhost:5433/cofabriq"
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr = SecretStr("cofabriq-dev")
    raw_dir: Path = Path("data/raw")
    extracted_path: Path = Path("data/extracted.json")
    openai_api_key: SecretStr | None = None
    issues_dir: Path = Path("data/issues")
    tickets_dir: Path = Path("data/tickets")  # the dev's local tickets (L1, L2, ...)
    verdicts_dir: Path = Path("data/verdicts")
    rerank_dir: Path = Path("data/rerank")
    readiness_dir: Path = Path("data/readiness")
    targets_dir: Path = Path("targets")
    target_repo: str | None = None
    github_token: SecretStr | None = None
    # opt-in: no GITHUB_TOKEN, use `gh auth token` (cofabriq warns: it can write)
    github_token_from_gh: bool = False
    github_write_token: SecretStr | None = None  # `run --apply` only
    issue_comments: int = 10
    # triage: one more LLM call picks the verdict's 10 candidates from the
    # vector top 50 (docs/evals.md: better retrieval, a mixed verdict; on,
    # since a human reads the candidates and decides)
    rerank_candidates: bool = True
    anthropic_api_key: SecretStr | None = None  # the coding agent
    # opt-in: the dev's own runs on their Claude plan (`claude setup-token`)
    agent_auth: Literal["api", "subscription"] = "api"
    claude_code_oauth_token: SecretStr | None = None
    agent_model: str = "claude-opus-5-5"
    agent_effort: str = "medium"
    # the target's CLAUDE.md as the agent's system prompt; off only for an
    # ablation (what the agent finds without the target's own notes)
    agent_target_rules: bool = True
    # the kill switch: no agent starts while this file exists, and one
    # run (all its agents together) stops at this budget
    stop_file: Path = Path("data/STOP")
    run_budget_usd: float = 3.0
    clones_dir: Path = Path("data/clones")
    refine_dir: Path = Path("data/refine")
    # worktrees of the core loop, outside this repo: the eval answer keys
    # live in it (playground/, evals/), one `../..` from a worktree inside;
    # under $HOME, which podman's VM shares on macOS (`WORK_DIR` moves it)
    work_dir: Path = Path.home() / ".cache" / "cofabriq" / "work"
    runs_dir: Path = Path("data/runs")  # one JSON per `cofabriq run`
    lessons_dir: Path = Path("data/lessons")  # rejections, proposed rules
    human_dir: Path = Path("data/human")  # `eval human`: the PR set, the timings
    trace_dir: Path = Path("data/traces")  # each flow's steps, for the viewer
    onboard_dir: Path = Path("data/onboard")  # `eval repo-add`: proposals, scores
    real_dir: Path = Path("data/real")  # `eval real-proof` / `eval real` results
    # traces (off when unset): an OTLP/HTTP base URL and its headers, under
    # OpenTelemetry's own names (compose's Jaeger: http://localhost:4318)
    otel_exporter_otlp_endpoint: str | None = None
    otel_exporter_otlp_headers: SecretStr | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
