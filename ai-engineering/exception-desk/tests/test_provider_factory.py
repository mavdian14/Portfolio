"""The provider factory.

Adding a provider means adding a module and one branch in `make_client` — that is the whole
argument for the package existing. These tests pin what those branches are responsible for
passing through.

The reason this file exists: a setting that is *silently not forwarded* is worse than one that
does not exist. The code looks configurable and is not, and the failure surfaces later as a
mystery on a slow machine rather than as an error at startup.
"""

from __future__ import annotations

import pytest

from app.config import Settings
from app.llm import make_client


def _settings(**overrides: object) -> Settings:
    """Settings with placeholder keys.

    These tests construct clients and never call them, so a real credential must not be
    involved — and `Settings()` would otherwise read whatever is in `.env`.
    """
    settings = Settings()
    settings.anthropic_api_key = "test-anthropic-key"
    settings.openai_api_key = "test-openai-key"
    for name, value in overrides.items():
        setattr(settings, name, value)
    return settings


@pytest.mark.parametrize(
    ("provider", "sdk"),
    [("anthropic", "anthropic"), ("openai", "openai"), ("ollama", "openai")],
)
def test_the_configured_timeout_reaches_every_client(provider: str, sdk: str) -> None:
    """Regression: the ollama branch did not pass a timeout at all.

    The client then fell back to its own default, so `REQUEST_TIMEOUT_S` silently did nothing
    for that provider. It presented as `APITimeoutError` after 22 minutes, on a machine where
    the model was simply slower than the hard-coded default allowed for.
    """
    pytest.importorskip(sdk)
    settings = _settings(request_timeout_s=11.0, ollama_timeout_s=22.0)
    expected = 22.0 if provider == "ollama" else 11.0
    assert make_client(provider, settings=settings).timeout == expected


def test_local_inference_gets_a_longer_budget_than_hosted() -> None:
    """An 8B model on a laptop generates on the order of 10 tokens/second, so one call with a
    1024-token completion budget can run past two minutes. The hosted default would cut it off
    mid-generation."""
    pytest.importorskip("openai")
    settings = _settings()
    assert settings.ollama_timeout_s > settings.request_timeout_s
    assert make_client("ollama", settings=settings).timeout == settings.ollama_timeout_s


def test_the_ollama_base_url_is_passed_through() -> None:
    pytest.importorskip("openai")
    settings = _settings(ollama_base_url="http://localhost:9999/v1")
    assert make_client("ollama", settings=settings).base_url == "http://localhost:9999/v1"


def test_a_missing_key_fails_at_construction_not_at_the_first_call() -> None:
    """A message that says what to do beats an authentication error thirty seconds later."""
    settings = _settings(anthropic_api_key="")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        make_client("anthropic", settings=settings)


def test_a_missing_openai_key_fails_at_construction() -> None:
    settings = _settings(openai_api_key="")
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        make_client("openai", settings=settings)


def test_an_unknown_provider_is_rejected_rather_than_defaulted() -> None:
    """Silently falling back to the mock would turn a typo in `LLM_PROVIDER` into an eval that
    reports the harness's score as if it were the model's."""
    with pytest.raises(ValueError, match="unknown provider"):
        make_client("gemini", settings=_settings())  # type: ignore[arg-type]


def test_the_mock_needs_no_sdk_and_no_key() -> None:
    """The offline path has to work on a machine with neither SDK installed and no credential
    set — that is what CI relies on."""
    settings = _settings(anthropic_api_key="", openai_api_key="")
    client = make_client("mock", settings=settings)
    assert client.provider == "mock"
