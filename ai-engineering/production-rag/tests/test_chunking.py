"""Tests for the structural chunker.

These are the most important tests in week 1: the chunker decides what a citation points at, and
a bug here is invisible until retrieval quality is measured, at which point it looks like a
modelling problem rather than a splitting one.
"""

from __future__ import annotations

from app.domain.chunking import (
    build_sections,
    chunk_markdown,
    estimate_tokens,
    parse_blocks,
)

# --- parsing ------------------------------------------------------------------------------


def test_parse_blocks_classifies_headings_paragraphs_lists_and_tables():
    blocks = parse_blocks(
        "# Title\n\nA paragraph.\n\n- one\n- two\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n"
    )
    assert [(b.kind, b.level) for b in blocks] == [
        ("heading", 1),
        ("paragraph", 0),
        ("list", 0),
        ("table", 0),
    ]


def test_heading_without_a_blank_line_after_it_is_still_a_heading():
    """markdownify usually emits a blank line, but not always — and a heading swallowed into a
    paragraph takes its whole subtree's structure with it."""
    blocks = parse_blocks("## Section\ncontent straight after\n")
    assert [b.kind for b in blocks] == ["heading", "paragraph"]
    assert blocks[0].text == "Section"


def test_deeper_list_markers_and_ordered_lists_are_recognised():
    blocks = parse_blocks("1. first\n2. second\n\n* third\n")
    assert all(b.kind == "list" for b in blocks)


# --- section tree -------------------------------------------------------------------------


def test_a_heading_closes_every_section_at_its_level_or_deeper():
    """The `>=` rule. A `##` following a `####` is a sibling of the earlier `##`, not a child of
    the `####` — get this wrong and the heading paths become nonsense."""
    markdown = "## A\ntext a\n\n### A1\ntext a1\n\n#### A1a\ntext a1a\n\n## B\ntext b\n"
    roots = build_sections(parse_blocks(markdown), "Doc")
    assert [r.title for r in roots] == ["A", "B"]
    assert [c.title for c in roots[0].children] == ["A1"]
    assert [c.title for c in roots[0].children[0].children] == ["A1a"]
    assert roots[1].children == []


def test_content_before_the_first_heading_is_attributed_to_the_document_title():
    """A landing page with no title heading of its own still has to produce a citable chunk."""
    chunks = chunk_markdown("Just some text.\n\nMore text.\n", document_title="My Doc")
    assert len(chunks) == 1
    assert chunks[0].heading_path == "My Doc"
    assert "Just some text." in chunks[0].text


# --- heading paths ------------------------------------------------------------------------


def test_heading_path_joins_the_whole_ancestor_chain():
    markdown = (
        "# Expedite\n## 5.3 Authority thresholds\nAir freight above $5,000 requires approval.\n"
    )
    chunks = chunk_markdown(markdown, document_title="Doc")
    assert len(chunks) == 1
    assert chunks[0].heading_path == "Expedite > 5.3 Authority thresholds"


def test_a_contentless_container_does_not_absorb_its_child_s_identity():
    """`## Parent` immediately followed by `### Child` has no text of its own, so aggregating
    would cite the child's text under the container's name. The child keeps its own path, and
    the container produces no chunk — an empty one would be pure noise in the index."""
    chunks = chunk_markdown("## Parent\n### Child\ntext\n", document_title="Doc")
    assert len(chunks) == 1
    assert chunks[0].heading_path == "Parent > Child"


def test_a_section_with_text_of_its_own_still_aggregates_its_children():
    """The complement of the rule above: a section that contributes text is the right unit for
    its whole subtree, so a metric with sub-headings stays one retrievable chunk."""
    markdown = (
        "## Metric 4\nIt incorporates the pension deficit.\n\n"
        "### Definition\nNet Debt = overdrafts.\n"
    )
    chunks = chunk_markdown(markdown, document_title="Doc")
    assert len(chunks) == 1
    assert chunks[0].heading_path == "Metric 4"
    assert "Net Debt = overdrafts." in chunks[0].text


# --- aggregation --------------------------------------------------------------------------


def test_a_small_subtree_is_emitted_as_one_chunk():
    """The fix for leaf-per-chunk fragmentation: a section whose whole subtree fits the budget
    is one chunk, so a metric with four sub-headings does not become four 20-token fragments."""
    markdown = (
        "## Metric 4\n"
        "Incorporates the net pension deficit.\n"
        "\n"
        "### Definition\n"
        "Net Debt = overdrafts + loans.\n"
        "\n"
        "### Calculation\n"
        "Divide by EBITDA.\n"
    )
    chunks = chunk_markdown(markdown, document_title="Doc")
    assert len(chunks) == 1
    assert chunks[0].heading_path == "Metric 4"
    assert "Incorporates the net pension deficit." in chunks[0].text
    assert "Divide by EBITDA." in chunks[0].text


def test_a_large_subtree_is_divided_and_the_parent_text_stays_with_the_parent():
    markdown = (
        "## Big\n"
        "Parent preamble.\n"
        "\n"
        "### One\n" + ("alpha " * 400) + "\n\n### Two\n" + ("beta " * 400) + "\n"
    )
    chunks = chunk_markdown(markdown, document_title="Doc", max_tokens=200)
    paths = [c.heading_path for c in chunks]
    assert "Big" in paths
    assert "Big > One" in paths
    assert "Big > Two" in paths
    assert chunks[paths.index("Big")].text == "Parent preamble."


def test_a_single_oversized_paragraph_is_divided_at_sentence_boundaries():
    """Packing only splits between blocks, so one paragraph longer than the budget would sail
    through untouched and blow the embedding window."""
    paragraph = " ".join(
        f"This is sentence number {i} of a very long paragraph." for i in range(120)
    )
    chunks = chunk_markdown(f"## S\n\n{paragraph}\n", document_title="Doc", max_tokens=100)
    assert len(chunks) > 1
    # The last piece can exceed the budget only by the overlap it carries.
    assert max(c.token_count for c in chunks) < 300
    # Every piece must still read as prose, not as a word-soup cut mid-sentence.
    assert all(c.text.rstrip().endswith(".") for c in chunks)


# --- tables -------------------------------------------------------------------------------


def test_a_table_is_never_split_across_chunks():
    """A table split in half is worse than a table that overflows the budget: neither half means
    anything, and the header row exists in only one of them."""
    header = "| Metric | Definition |\n| --- | --- |\n"
    rows = "".join(
        f"| M{i} | a fairly long definition of metric number {i} indeed |\n" for i in range(40)
    )
    markdown = f"## Ratios\n\n{header}{rows}"
    chunks = chunk_markdown(markdown, document_title="Doc", max_tokens=120)
    assert len(chunks) == 1
    table_chunks = [c for c in chunks if c.text.strip().startswith("|")]
    assert len(table_chunks) == 1
    assert table_chunks[0].text.count("| --- |") == 1


# --- overlap ------------------------------------------------------------------------------


def test_a_split_section_repeats_its_last_paragraph_as_overlap():
    """A clause spanning the split point is otherwise unreachable from either side."""
    markdown = (
        "## S\n"
        + "\n\n".join(f"Paragraph number {i} with enough words to matter." for i in range(12))
        + "\n"
    )
    chunks = chunk_markdown(markdown, document_title="Doc", max_tokens=40, overlap_paragraphs=1)
    assert len(chunks) >= 3
    first_last = chunks[0].text.split("\n\n")[-1]
    assert first_last in chunks[1].text


def test_overlap_can_be_disabled():
    markdown = (
        "## S\n"
        + "\n\n".join(f"Paragraph number {i} with enough words to matter." for i in range(12))
        + "\n"
    )
    chunks = chunk_markdown(markdown, document_title="Doc", max_tokens=40, overlap_paragraphs=0)
    first_last = chunks[0].text.split("\n\n")[-1]
    assert first_last not in chunks[1].text


# --- invariants ---------------------------------------------------------------------------


def test_ordinals_are_sequential_from_zero():
    markdown = "# A\ntext\n\n# B\ntext\n\n# C\ntext\n"
    chunks = chunk_markdown(markdown, document_title="Doc")
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_every_chunk_has_a_heading_path_and_non_empty_text():
    markdown = "# Title\nintro\n\n## A\nsome text\n\n### A1\nmore text\n\n## B\nfinal text\n"
    for chunk in chunk_markdown(markdown, document_title="Doc"):
        assert chunk.heading_path
        assert chunk.text.strip()
        assert chunk.token_count > 0


def test_empty_and_heading_only_documents_produce_no_chunks():
    assert chunk_markdown("", document_title="Doc") == []
    assert chunk_markdown("   \n\n  \n", document_title="Doc") == []
    assert chunk_markdown("# Only a heading\n", document_title="Doc") == []


def test_estimate_tokens_is_roughly_four_characters_per_token():
    assert estimate_tokens("a" * 400) == 100
    assert estimate_tokens("") == 1


def test_chunking_is_deterministic():
    """Re-ingesting an unchanged document must produce identical chunks, or the content-hash
    idempotence check is meaningless."""
    markdown = "# A\none\n\n## B\ntwo\n\n### C\nthree\n"
    first = chunk_markdown(markdown, document_title="Doc")
    second = chunk_markdown(markdown, document_title="Doc")
    assert [(c.ordinal, c.heading_path, c.text) for c in first] == [
        (c.ordinal, c.heading_path, c.text) for c in second
    ]
