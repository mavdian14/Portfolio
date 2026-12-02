"""Typed configuration. Every knob the service reads is declared here exactly once.

Nothing else in the codebase touches ``os.environ``.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

Provider = Literal["mock", "anthropic", "openai", "ollama"]

PACKAGE_ROOT = Path(__file__).resolve().parent
PROMPTS_DIR = PACKAGE_ROOT / "domain" / "prompts"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # -- database ----------------------------------------------------------
    database_url: str = (
        "postgresql+asyncpg://exception_desk:exception_desk@localhost:5432/exception_desk"
    )

    # -- llm ---------------------------------------------------------------
    # `mock` is the default on purpose: the test suite and CI must never spend money,
    # and a developer cloning the repo should get a working service with no keys.
    llm_provider: Provider = "mock"

    anthropic_api_key: str = ""
    #: `claude-sonnet-4-5` was retired on 2026-11-30 and every call to it now 404s. The model
    #: id is a moving target, so it lives in configuration rather than in code, and
    #: `python -m evals.run --provider anthropic --case t01` is the cheapest way to find out
    #: it has moved again.
    anthropic_model: str = "claude-sonnet-5-5"

    openai_api_key: str = ""
    openai_model: str = "gpt-5.6-terra"

    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "qwen3:8b"

    request_timeout_s: float = 60.0
    #: Local inference is a different latency regime: an 8B model on a laptop generates on the
    #: order of 10 tokens/second, so one call with a 1024-token completion budget can run past
    #: two minutes and a tool-loop round with a large prompt past four. Separate from
    #: `request_timeout_s` so raising it does not loosen the hosted clients.
    ollama_timeout_s: float = 300.0

    # -- pipeline ----------------------------------------------------------
    #: v3 measured +5.5 points over v2 on 55 cases against gpt-5.6-terra (README). v2 stays on
    #: disk as the baseline it was measured against.
    prompt_version: str = "v3"
    max_tokens_per_record: int = 2048
    max_tool_rounds: int = 4
    repair_attempts: int = 2

    # -- worker ------------------------------------------------------------
    #: How many jobs one worker holds in flight. Concurrency is the point of the async
    #: pipeline: while one job waits on the provider, the others make progress.
    worker_concurrency: int = 4
    #: How long to sleep when the queue is empty.
    worker_poll_interval_s: float = 1.0
    #: A job still `running` after this long was abandoned by a worker that died.
    worker_stale_after_s: int = 300
    #: Attempts before a job is failed for good, regardless of retryability.
    job_max_attempts: int = 5

    # -- streaming ---------------------------------------------------------
    #: How often the SSE endpoint re-reads the record. Polling is the honest week-3
    #: implementation: triage runs in a *different process*, so the API has nothing to
    #: subscribe to without new infrastructure (LISTEN/NOTIFY, Redis, or a broker).
    stream_poll_interval_s: float = 0.5
    #: A hard cap on how long one stream stays open, so an abandoned browser tab cannot
    #: poll the database forever.
    stream_max_seconds: float = 120.0
    #: Comment heartbeat cadence, so an idle stream is not closed by an intermediary.
    stream_heartbeat_s: float = 10.0

    # -- review ------------------------------------------------------------
    #: Who a decision is attributed to when the caller sends no X-Reviewer header.
    default_reviewer: str = "demo-reviewer"

    # -- demo-key guardrails ------------------------------------------------
    #: Hard ceiling on tokens (input + output) the service will spend in a UTC day, summed
    #: across every key. Zero disables it. The deploy sets this small on purpose.
    daily_token_cap: int = 200_000
    #: Request ceiling applied to keys minted without an explicit one.
    default_requests_per_minute: int = 30

    # -- evals ---------------------------------------------------------------
    #: Where `evals/run.py` writes results. The harness is a CLI; the API only reads the
    #: newest file, and this path is the entire coupling between them.
    evals_results_dir: str = "evals/results"

    # -- service -----------------------------------------------------------
    log_level: str = "INFO"
    #: Off by default so the README's curl examples work against a fresh clone. Turned on
    #: in the deployed environment — a public endpoint with no key is somebody else's bill.
    #: Keys themselves live in the `api_keys` table (see `scripts/mint_key.py`), not here:
    #: a shared secret in an environment variable cannot be rate-limited per caller.
    enforce_api_key: bool = False

    @property
    def model_for_provider(self) -> str:
        """The model id that goes with ``llm_provider``."""
        return {
            "anthropic": self.anthropic_model,
            "openai": self.openai_model,
            "ollama": self.ollama_model,
            "mock": f"mock-{self.llm_provider}",
        }[self.llm_provider]


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings. Cached so the .env file is parsed once."""
    return Settings()
