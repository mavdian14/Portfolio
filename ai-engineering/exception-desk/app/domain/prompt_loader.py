"""Versioned prompt loading.

Prompts are files with the version in the filename, loaded by ``(name, version)``, and the
version string is recorded on every triage record and every ``llm_calls`` row.

Editing a prompt means adding a new file, never editing one in place. That is what makes it
possible to state, with data, that a prompt change helped: run the eval set against both
versions and compare.
"""

from __future__ import annotations

import string
from functools import lru_cache

from app.config import PROMPTS_DIR


class PromptNotFound(FileNotFoundError):
    """Raised when a prompt name/version pair has no file on disk."""


@lru_cache(maxsize=64)
def load_prompt(name: str, version: str) -> str:
    """Return the text of ``{name}.{version}.md``.

    Cached, because prompts are read on every triage and never change at runtime.
    """
    path = PROMPTS_DIR / f"{name}.{version}.md"
    if not path.is_file():
        available = sorted(p.stem for p in PROMPTS_DIR.glob("*.md"))
        raise PromptNotFound(
            f"prompt {name!r} version {version!r} not found at {path}. "
            f"Available: {', '.join(available) or 'none'}"
        )
    return path.read_text(encoding="utf-8").strip()


def available_prompts() -> list[str]:
    """Every prompt on disk, as ``name.version``. Used by /readyz and the tests."""
    return sorted(p.stem for p in PROMPTS_DIR.glob("*.md"))


def available_versions(name: str) -> list[str]:
    """Versions on disk for one prompt name, e.g. ``["v1", "v2"]``.

    Enumerating rather than hard-coding is what makes "switch the version and compare"
    possible: adding a file is the whole mechanism.
    """
    prefix = f"{name}."
    return sorted(p.stem[len(prefix) :] for p in PROMPTS_DIR.glob(f"{name}.*.md"))


def prompt_exists(name: str, version: str) -> bool:
    return (PROMPTS_DIR / f"{name}.{version}.md").is_file()


def render(name: str, version: str, **values: object) -> str:
    """Load a prompt and substitute ``{placeholders}``.

    Deliberately ``str.format`` and not a template engine: a prompt that needs logic
    belongs in code, not in a text file.

    A supplied value the template does **not** use is an error, not something to ignore.
    ``str.format`` drops extra keyword arguments silently, so an extraction template that had
    lost its ``{evidence}`` placeholder rendered perfectly while the tool results the model was
    told to rely on never reached it. Every numeric field came back 0 and severity fell to
    ``medium``, and it survived 200+ tests and a 100%-gated offline eval — because the mock
    reads its answers from the domain data rather than from the prompt, so it never needed the
    evidence to be there. Only a live model noticed, and only because it said so in its own
    rationale.
    """
    template = load_prompt(name, version)
    used = {field for _, field, _, _ in string.Formatter().parse(template) if field}
    unused = set(values) - used
    if unused:
        raise KeyError(
            f"prompt {name}.{version} does not use {sorted(unused)}; it uses {sorted(used)}. "
            "A placeholder dropped from the template leaves the supplied value silently unused."
        )
    try:
        return template.format(**values)
    except KeyError as exc:
        raise KeyError(
            f"prompt {name}.{version} expects a value for {exc}; got {sorted(values)}"
        ) from exc
