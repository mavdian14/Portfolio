"""Tests for the embedding providers.

The local embedder is the one that runs in CI, so it gets the attention. These tests assert what
it *is* — a lexical model — rather than what a semantic one would do, because a test that
asserted semantic behaviour would pass only by accident and would be the first thing to break
when the real provider is wired in.
"""

from __future__ import annotations

import math

import pytest

from app.embedding import DEFAULT_MODELS, make_embedder
from app.embedding.base import BaseEmbedder, EmbeddingError, l2_normalise
from app.embedding.local import LocalHashEmbedder

DIM = 768


def cosine(a: list[float], b: list[float]) -> float:
    """Both vectors are unit length, so the dot product *is* the cosine similarity."""
    return sum(x * y for x, y in zip(a, b, strict=True))


@pytest.fixture
def embedder() -> LocalHashEmbedder:
    return LocalHashEmbedder(dim=DIM)


# --- contract -------------------------------------------------------------------------------


async def test_dimension_and_normalisation(embedder: LocalHashEmbedder):
    vectors = await embedder.embed_documents(["expedited freight requires approval"])
    assert len(vectors) == 1
    assert len(vectors[0]) == DIM
    assert math.isclose(math.sqrt(sum(c * c for c in vectors[0])), 1.0, rel_tol=1e-9)


async def test_one_vector_per_input_in_order(embedder: LocalHashEmbedder):
    texts = ["alpha beta", "gamma delta", "epsilon zeta"]
    vectors = await embedder.embed_documents(texts)
    assert len(vectors) == len(texts)
    # Each vector must be the one for its own text, not a neighbour's — a mis-ordered batch
    # would corrupt the index silently.
    for text, vector in zip(texts, vectors, strict=True):
        single = (await embedder.embed_documents([text]))[0]
        assert vector == pytest.approx(single)


async def test_embedding_is_deterministic_across_instances():
    """Two embedders must agree, or stored vectors stop matching freshly-embedded queries.

    This is the test that would catch a switch to Python's built-in `hash()`, which is salted
    per process and would make every vector differ between runs.
    """
    first = await LocalHashEmbedder(dim=DIM).embed_documents(["supplier financial standing"])
    second = await LocalHashEmbedder(dim=DIM).embed_documents(["supplier financial standing"])
    assert first == second


async def test_empty_and_punctuation_only_text_does_not_crash(embedder: LocalHashEmbedder):
    vectors = await embedder.embed_documents(["", "   ", "!!! ??? ..."])
    assert len(vectors) == 3
    # A zero vector has no direction, and is returned unchanged rather than dividing by zero.
    assert all(len(v) == DIM for v in vectors)


async def test_model_name_includes_the_dimension(embedder: LocalHashEmbedder):
    """The dimension is part of the identity: a 768-wide vector and a 1536-wide one from the
    "same" model are not comparable, and the name is what the retriever filters on."""
    assert "768" in embedder.model_name


async def test_embed_query_matches_embed_documents(embedder: LocalHashEmbedder):
    """For a symmetric model the two must agree, or a query would never match its own document."""
    text = "who can authorise air freight"
    query = await embedder.embed_query(text)
    document = (await embedder.embed_documents([text]))[0]
    assert query == pytest.approx(document)


# --- lexical behaviour ----------------------------------------------------------------------


async def test_shared_vocabulary_scores_higher_than_unrelated_text(embedder: LocalHashEmbedder):
    """What this embedder is for. It is lexical, and this asserts lexical behaviour."""
    query = await embedder.embed_query("air freight authorisation threshold")
    related = (
        await embedder.embed_documents(
            ["Air freight above the threshold requires authorisation from the manager."]
        )
    )[0]
    unrelated = (
        await embedder.embed_documents(
            ["Strategic reserves of components may be held where lead time varies."]
        )
    )[0]
    assert cosine(query, related) > cosine(query, unrelated)


async def test_identical_text_scores_one(embedder: LocalHashEmbedder):
    text = "supplier financial standing assessment"
    vector = (await embedder.embed_documents([text]))[0]
    assert cosine(vector, vector) == pytest.approx(1.0)


async def test_bigrams_distinguish_word_order(embedder: LocalHashEmbedder):
    """ "net debt" and "debt net" share every unigram, so only the bigrams separate them. On
    policy text full of two-word terms of art, that matters."""
    forward = (await embedder.embed_documents(["net debt ratio"]))[0]
    reversed_words = (await embedder.embed_documents(["debt net ratio"]))[0]
    assert cosine(forward, reversed_words) < 0.99


async def test_case_is_normalised(embedder: LocalHashEmbedder):
    lower = (await embedder.embed_documents(["expedited freight"]))[0]
    upper = (await embedder.embed_documents(["EXPEDITED FREIGHT"]))[0]
    assert lower == pytest.approx(upper)


async def test_repeated_words_do_not_dominate(embedder: LocalHashEmbedder):
    """Sublinear term weighting: the tenth mention of a word says much less than the second.
    Without it, a long repetitive chunk outranks a short precise one purely on length."""
    once = (await embedder.embed_documents(["freight authority threshold"]))[0]
    repeated = (await embedder.embed_documents(["freight " * 40 + "authority threshold"]))[0]
    assert cosine(once, repeated) > 0.5


# --- the base class contract ----------------------------------------------------------------


class _WrongDimension(BaseEmbedder):
    model_name = "wrong-dim"
    dim = DIM

    async def embed_documents(self, texts):
        # Calls `_validate` exactly as a real provider does — a double that skipped it would not
        # exercise the contract these tests exist to check.
        return self._validate([[0.1, 0.2] for _ in texts], len(texts))


class _WrongCount(BaseEmbedder):
    model_name = "wrong-count"
    dim = DIM

    async def embed_documents(self, texts):
        return self._validate([[0.1] * DIM], len(texts))


async def test_a_provider_returning_the_wrong_dimension_is_rejected():
    """Otherwise this surfaces much later as a Postgres type error inside an insert, far from
    the cause."""
    with pytest.raises(EmbeddingError, match="dimension"):
        await _WrongDimension().embed_documents(["a", "b"])


async def test_a_provider_returning_the_wrong_number_of_vectors_is_rejected():
    with pytest.raises(EmbeddingError, match="vectors"):
        await _WrongCount().embed_documents(["a", "b"])


def test_l2_normalise_handles_a_zero_vector():
    """No direction to preserve, and dividing by the norm would raise."""
    assert l2_normalise([0.0, 0.0, 0.0]) == [0.0, 0.0, 0.0]


def test_l2_normalise_scales_to_unit_length():
    result = l2_normalise([3.0, 4.0])
    assert result == pytest.approx([0.6, 0.8])


# --- factory --------------------------------------------------------------------------------


def test_factory_returns_the_local_embedder_by_default():
    embedder = make_embedder()
    assert isinstance(embedder, LocalHashEmbedder)
    assert embedder.dim == DIM


def test_every_provider_has_a_default_model():
    """A single global model default cannot be right for three providers — defaulting to the
    local model's name would mean selecting `openai` and asking for a model that does not exist."""
    assert set(DEFAULT_MODELS) == {"local", "openai", "ollama"}
