# production-rag

**Ask a supply-chain policy question in plain language, get an answer with the passages it came from.**

Every answer cites its sources, and the retriever is measured rather than asserted.

> **Status: week 1 of 4 complete.** Ingestion works end to end against a real corpus — 7 documents,
> 450 chunks, 662,816 characters — with the structural chunker, the schema and the document API in
> place. Search, embedding and the retrieval evaluation arrive in weeks 2–4; see [`PLAN.md`](PLAN.md).

---

## Why this exists

Month 1's [`exception-desk`](../exception-desk) decides *what to do about a supply-chain exception*.
It assumes the planner already knows the policy — when to escalate, who authorises air freight, how
to allocate scarce stock across two orders.

In practice that knowledge lives in a folder of guidance nobody reads. This is the retrieval layer
for that folder. It is deliberately **not** a chatbot over the internet: the corpus is a closed set
of real operational documents, and the only acceptable answer is one traceable to a passage in it.

The interesting problem is not generation. It is that **retrieval fails silently**. A retriever that
misses the governing clause returns a fluent, confident, wrong answer — and no fluency metric
notices. So retrieval quality is what gets measured here, and it is measured before anything is
generated on top of it.

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,corpus]"

createdb production_rag && createdb production_rag_test
.venv/bin/alembic upgrade head          # creates the vector extension and both tables

.venv/bin/python -m corpus.fetch        # fetch the documents (already committed; re-runnable)
.venv/bin/python -m scripts.ingest_corpus --reset

.venv/bin/uvicorn app.main:app --reload
```

Then:

```bash
curl localhost:8000/readyz | jq
curl "localhost:8000/documents?limit=3" | jq
curl localhost:8000/documents/<id> | jq '.chunks[0]'
```

Requires Postgres with the `vector` extension available. `docker-compose.yml` provides one on port
5433; on macOS, `brew install pgvector` covers a local install (for Postgres 14 or older, build it
against your `pg_config` — the bottle targets 18 and 19).

## The corpus, and why it is licensed the way it is

**Real documents, not synthetic ones.** A retriever evaluated against text its own author wrote is
evaluated against text shaped by the same assumptions as the retriever. Real documents bring real
awkwardness: heading depth that varies within a single file, tables that interrupt the reading
order, clauses that cross-reference each other by number, and vocabulary that does not match how
anyone would ask a question.

**Every document is redistributable, and the licence is recorded per document.** This corpus ships
in a public repository, so "we found it on the internet" is not good enough. [`corpus/ATTRIBUTION.md`](corpus/ATTRIBUTION.md)
carries the source, the licence and the required attribution statement for each one, and the licence
is stored on the `documents` row so a citation can state its own terms.

| Source | Licence | Basis |
| --- | --- | --- |
| UK government guidance (gov.uk) | **Open Government Licence v3.0** | Crown copyright. Worldwide, royalty-free, perpetual, permits adaptation and redistribution including commercially. Attribution required. |
| NIST Special Publications | **Not subject to copyright in the US** | Stated in the publications themselves: *"may be used by nongovernmental organizations on a voluntary basis and is not subject to copyright in the United States."* |

**Excluded, and worth knowing why.** Incoterms (ICC copyright, licensed per publication) and ISO
standards — the two most obvious choices for a supply-chain corpus, and neither can be
redistributed. Also excluded: NIST SP 800-53, because SP 800-161 already embeds the relevant control
selections and two overlapping sources would muddle the retrieval evaluation rather than enrich it.

One lesson recorded in `corpus/sources.py`: **the notice in the document itself beats the general
rule.** "US government work is public domain" has carve-outs — NIST among them — which is why the
notice inside the publication is the thing to read rather than the rule of thumb.

| Document | Chunks |
| --- | ---: |
| Global Supply Chains: A Foresight Report on Risk and Resilience | 127 |
| The Sourcing Playbook | 125 |
| Assessing and Monitoring the Economic and Financial Standing of Suppliers | 90 |
| Critical Imports and Supply Chains Strategy | 76 |
| Knowledge Assets in Procurement (Annex D) | 16 |
| Supply Chain Resilience Against Ransomware | 14 |
| DBT Supply Chains Resilience Framework | 2 |
| **Total** | **450** |

## Architecture

```
POST /documents                     GET /documents/{id}
      │                                     │
┌─────▼──────┐                      ┌───────▼────────┐
│  chunker   │                      │  Postgres      │
│ structural │─────────────────────►│  + pgvector    │
└────────────┘                      │  documents     │
                                    │  chunks        │
                                    └────────────────┘
```

Two rules carried over from Month 1 because they earned their place:

- **All SQL lives in `db/repo.py`.** Route handlers call functions; they do not build queries.
- **`pipeline/` imports without FastAPI**, so `evals/` and `scripts/` drive the same code the API
  does rather than a parallel path that drifts.

## The chunker

The chunk is the unit of retrieval, of citation and of evaluation, so this is where the project
lives or dies. Three rules, each of which was a correction to a simpler design:

**Split on structure, not on length.** Policy documents are already divided into numbered clauses.
Fixed-size character windows cut across those divisions and produce chunks that are individually
meaningless and jointly redundant.

**Aggregate bottom-up, and only split when a section is genuinely too big.** One chunk per *leaf*
heading sounds precise and is wrong on real documents. Government guidance nests five and six levels
deep — `### Metric 4` → `#### … ratio` → `##### Definition` — so leaf-per-chunk turned a single
metric into four fragments of 18 to 40 tokens. Measured on this corpus, that was **112 of 519 chunks
under 100 tokens**: a fifth of the index made of fragments too short to retrieve well and too vague
to cite. A section whose whole subtree fits the budget now becomes one chunk.

**Carry the heading path, and never let a container absorb its children.** A citation reading
*"5. Expedite and Freight > 5.3 Authority thresholds"* is one a planner can go and check. A section
with no text of its own is a pure container, and aggregating it would cite a child's text under the
container's name — so containers always pass the path down. Paths nest up to four deep here:

```
5. APPENDIX I: Standard Financial Ratios > Metric 3(B)* – Net Debt to EBITDA Ratio
  > Net Debt to EBITDA ratio = Net Debt / EBITDA > EBITDA:
```

Two more rules that are less obvious than they look:

- **A table is never split.** A table in two halves is worse than a table that overflows the budget:
  neither half means anything, and the header row exists in only one of them.
- **A single oversized paragraph is divided at sentence boundaries.** Packing only splits *between*
  blocks, so one long paragraph would otherwise sail through untouched and blow the embedding window.

The heading path is deliberately **not** prepended to the chunk text. The embedder decides how much
context to put in front of a chunk, and keeping the two separate means that decision can change
without re-chunking the corpus. It is also what makes short chunks acceptable: a 25-token clause
under a six-level path is retrievable because the path supplies the subject the clause omits.

## Decisions worth defending

| Decision | Alternative rejected | Why |
| --- | --- | --- |
| Embedding dimension fixed at **768** | OpenAI's default 1536 | One schema serves every provider: `nomic-embed-text` is natively 768, `text-embedding-3-small` supports `dimensions=768`, and the local embedder is written to 768. Pinning 1536 would make the free local provider unusable without a second column. |
| `embedding_model` recorded **per chunk** | Store a vector and hope | Swap the model and every stored vector silently becomes meaningless — queries still return *something*, just the wrong things. Recording it turns that into a `WHERE embedding_model <> $1`. |
| Ingestion idempotent on the **content hash** | Re-ingest and dedupe on title | Re-chunking an unchanged document becomes an explicit action (`--reset`) rather than a side effect of a deploy. |
| `/healthz` touches nothing | Check the database in both | A liveness probe that checks the database turns a brief database outage into a rolling restart of every healthy replica. Only `/readyz` touches it. |
| Migrations are a **release step** | Run them on app start | Every replica would race to apply the same revision. |
| Licence stored **on the row** | Keep it in a side file | The corpus is redistributed publicly; a citation should be able to state its own terms. |

## What week 1 does not do yet

Search, embedding and the evaluation are weeks 2–4. `POST /documents` stores text and structure; the
`embedding` column exists but is null on every row, and `/readyz` reports `embedded_chunks: 0` rather
than implying otherwise.

## Tests

```bash
.venv/bin/python -m pytest -q     # 58 passed
.venv/bin/ruff check app tests corpus
```

The suite runs offline — no API key, no network, no spend. Two things it covers deliberately:

- **The real corpus is the chunker's real test.** Every committed document must ingest, produce
  chunks that all carry a non-empty heading path, and produce nothing implausibly large. A document
  that ingests but collapses into one enormous chunk would pass a naive smoke test and fail at
  retrieval.
- **Migrations must apply *and* reverse from an empty database.** A migration that only runs forwards
  is a migration nobody has tested; the reverse is what catches a `downgrade` that drops a table but
  forgets an index.

## Layout

```
app/
  config.py          every knob typed; nothing else reads os.environ
  domain/
    chunking.py      the structural splitter — the heart of week 1
    models.py        request/response schemas
  db/
    models.py        documents, chunks
    repo.py          all SQL
    migrations/      0001_initial_schema
  pipeline/ingest.py markdown → chunks → rows (imports without FastAPI)
  api/               documents, ops
corpus/
  sources.py         the manifest: source, licence, attribution
  fetch.py           fetch and convert to markdown
  ATTRIBUTION.md     generated
evals/               week 4
tests/               58 tests
```
