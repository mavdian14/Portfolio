"""The embedding provider interface.

Every provider returns an L2-normalised vector of exactly `dim` floats. Normalising here rather
than at the call site matters: cosine distance is only cosine distance if both sides are treated
identically, and a provider that normalised and one that did not would compare incomparably
without erroring.

The interface is deliberately two methods rather than one. Several providers distinguish a
*document* embedding from a *query* embedding — some by a prefix, some by an `input_type`
parameter — and collapsing them into one call makes that distinction impossible to express.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Sequence


class EmbeddingError(RuntimeError):
    """A provider failed, or returned something that does not fit the contract."""


def l2_normalise(vector: Sequence[float]) -> list[float]:
    """Scale a vector to unit length.

    A zero vector is returned unchanged: it has no direction to preserve, and dividing by its
    norm would raise. Nothing downstream should produce one, but a provider that did would
    otherwise crash inside a query rather than at the point of the mistake.
    """
    norm = math.sqrt(sum(component * component for component in vector))
    if norm == 0.0:
        return list(vector)
    return [component / norm for component in vector]


class BaseEmbedder(ABC):
    """Turns text into vectors.

    `model_name` is not decoration. It is written onto every chunk that this embedder touches,
    and the retriever refuses to compare a query against vectors from a different model — see
    `pipeline/retrieve.py`. Swapping models without that check does not error; it silently
    returns plausible neighbours from the wrong region of the space.
    """

    #: Identifies the exact model, including any dimension reduction. Stored per chunk.
    model_name: str

    #: The width of every vector this embedder produces.
    dim: int

    @abstractmethod
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed texts for storage. Returns one vector per input, in order."""

    async def embed_query(self, text: str) -> list[float]:
        """Embed a search query.

        Defaults to `embed_documents`, which is correct for symmetric models. Providers with an
        asymmetric query/document distinction override this.
        """
        vectors = await self.embed_documents([text])
        return vectors[0]

    async def aclose(self) -> None:
        """Release any client resources. A no-op for providers that hold none."""
        return None

    def _validate(self, vectors: list[list[float]], expected: int) -> list[list[float]]:
        """Assert the provider honoured its contract, and normalise what it returned.

        A wrong dimension from a provider is the kind of failure that otherwise surfaces much
        later as a Postgres type error inside an insert, far from the cause.
        """
        if len(vectors) != expected:
            raise EmbeddingError(
                f"{self.model_name} returned {len(vectors)} vectors for {expected} inputs"
            )
        checked: list[list[float]] = []
        for vector in vectors:
            if len(vector) != self.dim:
                raise EmbeddingError(
                    f"{self.model_name} returned a {len(vector)}-dimension vector; "
                    f"the schema declares {self.dim}"
                )
            checked.append(l2_normalise(vector))
        return checked


__all__ = ["BaseEmbedder", "EmbeddingError", "l2_normalise"]
