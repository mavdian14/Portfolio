"""The embedder factory.

One branch per provider, and the model name defaulted per provider rather than globally — a
single `embedding_model` default cannot be right for all three, and defaulting it to the local
model's name would mean selecting `openai` and silently asking for a model that does not exist.
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.embedding.base import BaseEmbedder, EmbeddingError
from app.embedding.local import LocalHashEmbedder

#: Each provider's default model, used when `EMBEDDING_MODEL` is unset.
DEFAULT_MODELS: dict[str, str] = {
    "local": "local-hash-v1",
    "openai": "text-embedding-3-small",
    "ollama": "nomic-embed-text",
}


def make_embedder(settings: Settings | None = None) -> BaseEmbedder:
    settings = settings or get_settings()
    provider = settings.embedding_provider
    model = settings.embedding_model or DEFAULT_MODELS.get(provider, "")

    if provider == "local":
        return LocalHashEmbedder(dim=settings.embedding_dim)

    if provider == "openai":
        # Imported here rather than at module scope so that selecting the local provider never
        # touches the OpenAI package — the whole point of the extra being optional.
        from app.embedding.openai import OpenAIEmbedder

        return OpenAIEmbedder(
            model=model,
            dim=settings.embedding_dim,
            timeout=settings.embedding_timeout_s,
            batch_size=settings.embedding_batch_size,
        )

    if provider == "ollama":
        from app.embedding.ollama import OllamaEmbedder

        return OllamaEmbedder(
            model=model,
            base_url=settings.ollama_base_url,
            dim=settings.embedding_dim,
            timeout=settings.embedding_timeout_s,
            batch_size=settings.embedding_batch_size,
        )

    raise EmbeddingError(f"unknown embedding provider: {provider!r}")


__all__ = ["DEFAULT_MODELS", "make_embedder"]
