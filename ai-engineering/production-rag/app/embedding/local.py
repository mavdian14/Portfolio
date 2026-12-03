"""A deterministic, dependency-free embedder — signed feature hashing over word n-grams.

**What this is.** A bag-of-words model projected into a fixed-width vector by hashing each
feature into a bucket. Cosine similarity between two of its vectors reflects *lexical* overlap:
shared words and word pairs. It is a real, classical retrieval technique — it is essentially
TF hashing, a standard baseline — and it needs no API key, no network and no spend, which is what
makes the whole test suite and CI runnable offline.

**What this is not.** It is *not* semantic. It cannot know that "expedite" and "rush" are related,
or that "supplier distress" and "insolvency risk" describe the same thing. A query phrased in
vocabulary the document does not use will miss, no matter how obviously relevant the passage is.

**Why that distinction is written down here rather than in a README.** Month 1 shipped a
deterministic mock LLM that passed every test for four weeks while being wrong about the thing it
stood in for, because it derived its answers from a different source than the real component.
This embedder has the same hazard. A high offline retrieval score proves the *harness* works; it
does not prove retrieval is good. `evals/README.md` says so in the same words, and the eval
reports which provider produced its numbers.

**Why hashing rather than a vocabulary.** A vocabulary would need to be built from the corpus and
stored, which makes the embedder stateful and makes a vector depend on what else was ingested.
Hashing is stateless: the same text always produces the same vector, in any order, in any process.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence

from app.embedding.base import BaseEmbedder

#: Word tokens. Lowercased first, so `Supplier` and `supplier` hash identically — which is the
#: only normalisation this embedder does, and a deliberate limitation rather than an oversight.
TOKEN_RE = re.compile(r"[a-z0-9]+")

#: Hashed with blake2b, NOT Python's built-in `hash()`.
#:
#: `hash()` is randomised per process (PYTHONHASHSEED), so a vector built with it would differ
#: between two runs of the same code — meaning stored embeddings would silently stop matching
#: freshly-embedded queries after every restart. That is a genuinely nasty bug and it is why the
#: digest is taken from `hashlib`.
DIGEST_SIZE = 8


class LocalHashEmbedder(BaseEmbedder):
    """A deterministic lexical embedder. See the module docstring for what it does not do."""

    def __init__(self, dim: int = 768) -> None:
        self.dim = dim
        self.model_name = f"local-hash-v1-{dim}"

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._validate([self._vector(text) for text in texts], len(texts))

    # --- internals ------------------------------------------------------------------------

    @staticmethod
    def _features(tokens: Sequence[str]) -> Iterable[str]:
        """Unigrams and bigrams.

        Bigrams are what let the embedder tell "net debt" apart from a document that merely
        contains "net" and "debt" separately, which matters more than it sounds on policy text
        full of two-word terms of art.
        """
        yield from tokens
        for first, second in zip(tokens, tokens[1:], strict=False):
            yield f"{first} {second}"

    def _bucket(self, feature: str) -> tuple[int, float]:
        """Map a feature to a (bucket, sign) pair.

        The sign is what makes this work with a small `dim`. Every feature still collides with
        others, but a collision now *cancels* about as often as it reinforces, so collisions add
        noise of roughly zero mean instead of a systematic positive bias toward unrelated text.
        """
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=DIGEST_SIZE).digest()
        value = int.from_bytes(digest, "big")
        sign = 1.0 if value & 1 else -1.0
        return (value >> 1) % self.dim, sign

    def _vector(self, text: str) -> list[float]:
        tokens = TOKEN_RE.findall(text.lower())
        counts = Counter(self._features(tokens))

        vector = [0.0] * self.dim
        for feature, count in counts.items():
            index, sign = self._bucket(feature)
            # Sublinear term weighting: the tenth mention of a word says much less than the
            # second. Without this, a long chunk mentioning a common word often outranks a short
            # precise one, purely on length.
            vector[index] += sign * (1.0 + math.log(count))
        return vector


__all__ = ["LocalHashEmbedder"]
