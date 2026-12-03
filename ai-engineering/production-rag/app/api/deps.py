"""Shared FastAPI dependencies."""

from __future__ import annotations

from functools import lru_cache

from app.embedding import make_embedder
from app.embedding.base import BaseEmbedder


@lru_cache
def get_embedder() -> BaseEmbedder:
    """The process-wide embedder.

    Cached because the providers hold an HTTP client with a connection pool, and building one per
    request would open and close a pool on every search. Tests call `get_embedder.cache_clear()`
    to swap in a different provider.
    """
    return make_embedder()


__all__ = ["get_embedder"]
