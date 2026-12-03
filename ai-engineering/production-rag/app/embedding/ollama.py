"""Ollama embeddings, over plain HTTP.

No SDK: Ollama's `/api/embed` is a single POST with a JSON body, and adding a dependency to send
one request would be more code than the request itself.

`nomic-embed-text` is natively 768 dimensions, which is the width this project's schema declares —
so the free local provider needs no reduction and no second column. That is the reason the
dimension was chosen as 768 rather than OpenAI's default 1536.
"""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from app.embedding.base import BaseEmbedder, EmbeddingError


class OllamaEmbedder(BaseEmbedder):
    def __init__(
        self,
        *,
        model: str = "nomic-embed-text",
        base_url: str = "http://localhost:11434",
        dim: int = 768,
        timeout: float = 120.0,
        batch_size: int = 32,
    ) -> None:
        self.dim = dim
        self.model_name = f"{model}@{dim}"
        self._model = model
        self._batch_size = batch_size
        # A local model still takes real time on CPU, and a timeout that is generous for a
        # hosted API is not generous for a laptop running a model in the background.
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            try:
                response = await self._client.post(
                    "/api/embed", json={"model": self._model, "input": batch}
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise EmbeddingError(f"ollama request failed: {exc}") from exc

            embeddings = response.json().get("embeddings")
            if not embeddings:
                raise EmbeddingError(
                    f"ollama returned no embeddings for model {self._model!r}; "
                    f"is it pulled? try: ollama pull {self._model}"
                )
            vectors.extend(embeddings)
        return self._validate(vectors, len(texts))

    async def aclose(self) -> None:
        await self._client.aclose()


__all__ = ["OllamaEmbedder"]
