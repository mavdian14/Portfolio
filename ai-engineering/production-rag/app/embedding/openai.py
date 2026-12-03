"""OpenAI embeddings, via the official SDK.

`text-embedding-3-small` is natively 1536 dimensions but supports a `dimensions` parameter, which
is what lets this project keep one `vector(768)` column for every provider. The reduction is a
documented feature of the model family rather than a truncation performed here — truncating the
vector ourselves and re-normalising would be a different, worse thing.

The SDK is an optional extra (`pip install 'production-rag[openai]'`) and imported lazily, so the
service runs against the local embedder with none of it installed.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.embedding.base import BaseEmbedder, EmbeddingError


class OpenAIEmbedder(BaseEmbedder):
    def __init__(
        self,
        *,
        model: str = "text-embedding-3-small",
        dim: int = 768,
        api_key: str | None = None,
        timeout: float = 60.0,
        batch_size: int = 64,
    ) -> None:
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - depends on the environment
            raise EmbeddingError(
                "the openai package is not installed; "
                "install it with: pip install 'production-rag[openai]'"
            ) from exc

        self.dim = dim
        self.model_name = f"{model}@{dim}"
        self._model = model
        self._batch_size = batch_size
        # `max_retries` is left at the SDK default here, unlike the Month 1 LLM clients where it
        # was set to 0 to make retry behaviour visible. Embedding is a bulk operation driven by a
        # script rather than a request path, so the SDK's backoff is the right default and there
        # is no per-request latency budget to protect.
        self._client = AsyncOpenAI(api_key=api_key, timeout=timeout)

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            response = await self._client.embeddings.create(
                model=self._model,
                input=batch,
                dimensions=self.dim,
            )
            # The API does not promise ordering, but the SDK returns `index` on each item and
            # sorting on it is cheaper than being wrong about which vector belongs to which
            # chunk — a mistake that would corrupt the index silently.
            ordered = sorted(response.data, key=lambda item: item.index)
            vectors.extend([item.embedding for item in ordered])
        return self._validate(vectors, len(texts))

    async def aclose(self) -> None:
        await self._client.close()


__all__ = ["OpenAIEmbedder"]
