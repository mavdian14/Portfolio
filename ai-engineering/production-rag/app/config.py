"""Application settings.

Every environment variable the service reads is declared here and nowhere else, so the full set
of knobs is one file rather than a scatter of `os.environ` calls that only show up when something
is misconfigured in production.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

#: Embedding dimension, fixed at the schema level because pgvector needs a declared width for
#: an indexed column.
#:
#: 768 is chosen so one schema serves every provider:
#:
#:   * `ollama` with `nomic-embed-text` is natively 768.
#:   * `openai` with `text-embedding-3-small` supports a `dimensions` parameter, and 768 is a
#:     supported reduction.
#:   * the deterministic `local` embedder is written to 768.
#:
#: The alternative — pinning the schema to OpenAI's default 1536 — would make the free local
#: provider unusable without a second column, which defeats the point of having it.
EMBEDDING_DIM = 768


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "production-rag"
    version: str = "0.1.0"
    log_level: str = "INFO"

    # `postgresql+asyncpg://` — the async driver, so the API and the ingest path never block.
    #
    # No role is named: asyncpg defaults it to the OS user, which is what a Homebrew Postgres
    # expects and what a `postgres` role would break. Set DATABASE_URL explicitly in any
    # environment where that is not true.
    database_url: str = "postgresql+asyncpg://localhost:5432/production_rag"
    # Echo SQL. Off by default; on when you want to see what the retriever actually asked for.
    database_echo: bool = False

    # --- chunking -------------------------------------------------------------------------
    # A section whose subtree fits this budget becomes one chunk. See `domain/chunking.py`.
    chunk_max_tokens: int = 800
    # Trailing paragraphs repeated at the start of the next piece when a section must be split.
    chunk_overlap_paragraphs: int = 1

    # --- embedding -------------------------------------------------------------------------
    embedding_provider: Literal["local", "openai", "ollama"] = "local"
    # None means "whatever this provider's own default is" — see `embedding.DEFAULT_MODELS`.
    # A single global default cannot be right for three providers: defaulting to the local
    # model's name would mean selecting `openai` and asking for a model that does not exist.
    embedding_model: str | None = None
    embedding_dim: int = EMBEDDING_DIM
    embedding_batch_size: int = 64
    # Generous, because a local model on CPU is slow and a timeout tuned for a hosted API is
    # not generous for a laptop.
    embedding_timeout_s: float = 120.0
    ollama_base_url: str = "http://localhost:11434"

    # --- retrieval -------------------------------------------------------------------------
    search_default_k: int = 5
    search_max_k: int = 50
    # Record every query and its hits. On by default: this is the table that makes "why did it
    # miss?" answerable after the fact, and it is cheap next to the embedding call.
    log_queries: bool = True

    # --- ingest ---------------------------------------------------------------------------
    # A document longer than this is rejected rather than silently truncated. The largest
    # document in the corpus is ~250,000 characters, so the ceiling is generous on purpose.
    max_document_chars: int = 2_000_000

    @property
    def sync_database_url(self) -> str:
        """The same database over psycopg, for Alembic — which is synchronous."""
        return self.database_url.replace("+asyncpg", "+psycopg")


@lru_cache
def get_settings() -> Settings:
    """Settings are read once. Tests clear the cache when they need to change one."""
    return Settings()


__all__ = ["EMBEDDING_DIM", "Settings", "get_settings"]
