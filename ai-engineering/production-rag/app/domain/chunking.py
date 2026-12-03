"""Structural chunking: split a policy document on its own structure.

The chunk is the unit of retrieval, of citation and of evaluation, so this module decides
whether the rest of the service can work at all. Three rules drive the design:

**Split on structure, not on length.** A policy document is already divided into numbered
sections and clauses. Fixed-size character windows cut across those divisions and produce
chunks that are individually meaningless — half a clause, half of the next one — and jointly
redundant. The smallest unit that means something on its own is a section.

**Aggregate bottom-up, and only split when a section is genuinely too big.** Emitting one chunk
per *leaf* heading sounds precise and is wrong on real documents. Government guidance nests five
and six levels deep — `### Metric 4` → `#### … ratio` → `##### Definition` — so a leaf-per-chunk
splitter turns a single metric into four fragments of 18 to 40 tokens each. Measured against the
corpus in `corpus/`, that produced 112 chunks under 100 tokens out of 519: a fifth of the index
made of fragments too short to retrieve well and too vague to cite. Instead a section whose whole
subtree fits the budget becomes one chunk; only a section that does not fit is divided, and then
its own text and each of its children are handled in turn.

**Carry the heading path.** A citation reading "5. Expedite and Freight > 5.3 Authority
thresholds" is one a planner can go and check. A bare paragraph is not. The path is stored
alongside the text rather than baked into it, so the text stays a faithful substring of the
document and the citation stays exactly reproducible.

The heading path is *not* prepended to `text`. It is the embedder's job to decide how much
context to put in front of a chunk before embedding it, and keeping the two separate means that
decision can change without re-chunking the corpus. This is also what makes short chunks
acceptable: a 25-token clause under a six-level path is retrievable because the path supplies the
subject the clause omits.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: `# Title` through `###### Title`. markdownify emits ATX headings, so setext underlines do
#: not appear — but a document that used them would simply not be split on them, which is a
#: degradation rather than a corruption.
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")

#: `- item`, `* item`, `+ item`, `1. item`, `1) item`.
LIST_ITEM_RE = re.compile(r"^([-*+]|\d+[.)])\s+")

#: Characters per token for English prose. See `estimate_tokens`.
CHARS_PER_TOKEN = 4

#: A section whose subtree exceeds this is divided; one that fits becomes a single chunk.
DEFAULT_MAX_TOKENS = 800

#: How many trailing paragraphs of one piece to repeat at the start of the next, when a single
#: section has to be divided. A clause spanning the split point is otherwise unreachable from
#: either side.
DEFAULT_OVERLAP_PARAGRAPHS = 1

#: Heading paths are joined with this.
PATH_SEPARATOR = " > "


@dataclass(frozen=True)
class Block:
    """One top-level unit of markdown: a heading, a paragraph, a list or a table."""

    kind: str  # "heading" | "paragraph" | "list" | "table"
    text: str
    level: int = 0  # heading level 1-6; 0 for everything else


@dataclass
class Section:
    """A heading and everything beneath it."""

    title: str
    level: int
    content: list[Block] = field(default_factory=list)
    children: list[Section] = field(default_factory=list)

    def subtree_blocks(self) -> list[Block]:
        """Every block in this section, in document order: its own text, then its children's."""
        out = list(self.content)
        for child in self.children:
            out.extend(child.subtree_blocks())
        return out

    def subtree_tokens(self) -> int:
        return sum(estimate_tokens(block.text) for block in self.subtree_blocks())


@dataclass(frozen=True)
class Chunk:
    """A retrievable, citable unit of a document."""

    ordinal: int
    heading_path: str
    text: str
    token_count: int


def estimate_tokens(text: str) -> int:
    """Approximate the token count of `text`.

    Deliberately an approximation. A real tokenizer would mean a heavyweight dependency just to
    size chunks, and a chunk budget only needs to be right to within a factor — 800 tokens
    means "about a page", not a number to be exact about.
    """
    return max(1, round(len(text) / CHARS_PER_TOKEN))


def parse_blocks(markdown: str) -> list[Block]:
    """Split markdown into blocks, classifying each one.

    A blank line ends a block. A heading line is always its own block even without a blank line
    after it, because heading structure is the thing this module exists to find.
    """
    blocks: list[Block] = []
    buffer: list[str] = []

    def flush() -> None:
        if not buffer:
            return
        text = "\n".join(buffer).rstrip()
        buffer.clear()
        if not text.strip():
            return
        stripped = [line.strip() for line in text.split("\n") if line.strip()]
        if all(line.startswith("|") for line in stripped):
            blocks.append(Block("table", text))
        elif all(LIST_ITEM_RE.match(line) for line in stripped):
            blocks.append(Block("list", text))
        else:
            blocks.append(Block("paragraph", text))

    for line in markdown.split("\n"):
        if not line.strip():
            flush()
            continue
        heading = HEADING_RE.match(line)
        if heading:
            flush()
            blocks.append(Block("heading", heading.group(2).strip(), len(heading.group(1))))
            continue
        buffer.append(line)
    flush()

    return blocks


def build_sections(blocks: list[Block], document_title: str) -> list[Section]:
    """Turn a flat block stream into a tree of sections.

    Content before the first heading becomes a section titled `document_title`, which is what a
    document with no title heading of its own — a landing page, say — needs.

    A heading closes every section at its level or deeper. Popping to `>=` is what makes a `##`
    following a `####` a sibling of the earlier `##` rather than a child of the `####`; getting
    this wrong is the most common way a structural splitter silently produces nonsense.
    """
    roots: list[Section] = []
    stack: list[Section] = []

    def append(section: Section) -> None:
        (stack[-1].children if stack else roots).append(section)

    for block in blocks:
        if block.kind == "heading":
            while stack and stack[-1].level >= block.level:
                stack.pop()
            section = Section(title=block.text, level=block.level)
            append(section)
            stack.append(section)
            continue

        if stack:
            stack[-1].content.append(block)
        else:
            # Preamble, before any heading at all.
            if not roots or roots[-1].title != document_title or roots[-1].level != 0:
                roots.append(Section(title=document_title, level=0))
            roots[-1].content.append(block)

    return roots


#: Sentence boundaries, for dividing a single paragraph that exceeds the budget on its own.
#: Deliberately simple: an abbreviation followed by a space will over-split, which costs a
#: slightly shorter chunk and never a corrupted one.
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _divide_block(block: Block, max_tokens: int) -> list[Block]:
    """Divide a single over-budget block at sentence boundaries.

    Packing only splits *between* blocks, so one paragraph longer than the budget would sail
    through untouched and blow the embedding window. Splitting it at sentences is the smallest
    unit that still reads as prose.

    Tables are returned whole. A table split across two chunks is worse than a table that
    overflows the budget: neither half means anything, and the header row exists in only one.
    """
    if block.kind == "table" or estimate_tokens(block.text) <= max_tokens:
        return [block]

    pieces: list[Block] = []
    current: list[str] = []
    current_tokens = 0

    for sentence in SENTENCE_RE.split(block.text):
        sentence_tokens = estimate_tokens(sentence)
        if current and current_tokens + sentence_tokens > max_tokens:
            pieces.append(Block(block.kind, " ".join(current), block.level))
            current, current_tokens = [], 0
        current.append(sentence)
        current_tokens += sentence_tokens

    if current:
        pieces.append(Block(block.kind, " ".join(current), block.level))
    return pieces or [block]


def _split_oversized(
    blocks: list[Block], max_tokens: int, overlap_paragraphs: int
) -> list[list[Block]]:
    """Pack blocks into groups no larger than `max_tokens`, repeating the tail as overlap.

    A block too large to fit is divided first (see `_divide_block`); anything still oversized
    afterwards is a table, and is emitted whole.
    """
    expanded: list[Block] = []
    for block in blocks:
        expanded.extend(_divide_block(block, max_tokens))

    groups: list[list[Block]] = []
    current: list[Block] = []
    current_tokens = 0

    for block in expanded:
        block_tokens = estimate_tokens(block.text)
        if current and current_tokens + block_tokens > max_tokens:
            groups.append(current)
            current = current[-overlap_paragraphs:] if overlap_paragraphs > 0 else []
            current_tokens = sum(estimate_tokens(b.text) for b in current)
        current.append(block)
        current_tokens += block_tokens

    if current:
        groups.append(current)
    return groups


def chunk_markdown(
    markdown: str,
    *,
    document_title: str,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_paragraphs: int = DEFAULT_OVERLAP_PARAGRAPHS,
) -> list[Chunk]:
    """Split `markdown` into citable chunks.

    A section is emitted as a single chunk when its whole subtree fits `max_tokens`. Otherwise
    the section's own text is emitted, then each child is considered the same way — so the
    output is a partition of the document at whatever depth the budget allows, rather than a
    partition at a fixed depth.
    """
    chunks: list[Chunk] = []

    def emit(heading_path: str, blocks: list[Block]) -> None:
        for group in _split_oversized(blocks, max_tokens, overlap_paragraphs):
            text = "\n\n".join(block.text for block in group).strip()
            if not text:
                continue
            chunks.append(
                Chunk(
                    ordinal=len(chunks),
                    heading_path=heading_path,
                    text=text,
                    token_count=estimate_tokens(text),
                )
            )

    def walk(section: Section, ancestors: tuple[str, ...]) -> None:
        path = (*ancestors, section.title)
        heading_path = PATH_SEPARATOR.join(p for p in path if p)

        if not section.children:
            emit(heading_path, section.content)
            return

        # Aggregate only a section that has text of its own. A section with no direct content
        # is a pure container — `## Appendix I` immediately followed by `### Metric 1` — and
        # absorbing its children would cite their text under the container's name, losing the
        # specificity that makes a citation checkable.
        if section.content and section.subtree_tokens() <= max_tokens:
            emit(heading_path, section.subtree_blocks())
            return

        # Too big to keep together: the section's own text stays with the section, and each
        # child is reconsidered against the budget on its own terms.
        if section.content:
            emit(heading_path, section.content)
        for child in section.children:
            walk(child, path)

    for root in build_sections(parse_blocks(markdown), document_title):
        walk(root, ())

    return chunks


__all__ = [
    "Block",
    "Chunk",
    "Section",
    "build_sections",
    "chunk_markdown",
    "estimate_tokens",
    "parse_blocks",
]
