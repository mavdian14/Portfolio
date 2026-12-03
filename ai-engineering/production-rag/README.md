# production-rag

**Ask a supply-chain policy question in plain language, get an answer with the passages it came from.**

Every answer cites its sources, and the retriever is measured rather than asserted.

> **Status: weeks 1–2 of 4 complete.** Ingestion and retrieval work end to end against a real
> corpus — 7 documents, 450 chunks, 662,816 characters, embedded and searchable. Answer generation
> and the retrieval evaluation arrive in weeks 3–4; see [`PLAN.md`](PLAN.md).
>
> **The deterministic test embedder is lexical and measurably weak — the gap against a real
> model is measured, not hidden.** See
> [The local embedder is a stand-in](#the-local-embedder-is-a-stand-in-and-the-gap-is-measured).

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
.venv/bin/python -m scripts.embed_corpus  # ~1s with the local embedder, no network

.venv/bin/uvicorn app.main:app --reload
```

Then:

```bash
curl localhost:8000/readyz | jq
curl "localhost:8000/documents?limit=3" | jq
curl localhost:8000/documents/<id> | jq '.chunks[0]'

curl -s localhost:8000/search -H 'content-type: application/json' \
  -d '{"query": "how do I assess the financial standing of a supplier?", "k": 3}' | jq
```

To use a real embedding model instead of the deterministic one:

```bash
EMBEDDING_PROVIDER=ollama .venv/bin/python -m scripts.embed_corpus   # nomic-embed-text, free
EMBEDDING_PROVIDER=openai .venv/bin/python -m scripts.embed_corpus   # text-embedding-3-small
```

Changing the provider re-embeds the corpus automatically — every chunk becomes eligible again,
because a chunk's vector is only usable by the model that produced it.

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
POST /documents                                    POST /search
      │                                                  │
┌─────▼──────┐                                    ┌──────▼───────┐
│  chunker   │                                    │  embedder    │
│ structural │                                    │  (provider)  │
└─────┬──────┘                                    └──────┬───────┘
      │                                                  │  vector
      ▼                                                  ▼
┌──────────────────────────────────────────────────────────────────┐
│  Postgres + pgvector                                             │
│  documents · chunks (+ HNSW index) · queries · retrieval_hits    │
└──────────────────────────────────────────────────────────────────┘
```

The embedder is behind an interface with three implementations — `local` (deterministic hashing,
no key and no network, what the tests use), `ollama` (`nomic-embed-text`, free and local) and
`openai` (`text-embedding-3-small` at `dimensions=768`). Adding a fourth is one module and one
branch in the factory.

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

## Embedding and retrieval

**What gets embedded is not what is stored.** The chunker deliberately keeps the heading path out
of `text`, and the embedder prepends it back on:

```
5. APPENDIX I: Standard Financial Ratios > Metric 4 - Net Debt + Net Pension Deficit/Surplus
to EBITDA Ratio

Incorporates an organisation's net pension deficit/surplus into Metric 3
```

Stored text stays exactly what the document said; this is the view used for retrieval. Keeping
them separate means the header strategy can change — or be dropped — without re-chunking, and it
keeps a citation's quoted text a faithful substring of its source.

**Retrieval filters by model, in the SQL.** `search_chunks` will not compare a query against
vectors produced by a different model:

```python
.where(Chunk.embedding_model == model_name)
```

Comparing vectors from two different models does not raise. It returns plausible neighbours from
the wrong region of the space, and the failure presents as *"the model is bad at answering"*
rather than *"the vectors are incomparable"*. `GET /readyz` reports `stale_embeddings` for the
same reason — it is the only warning you get.

**An empty result is not always an empty result.** A search that finds nothing because nothing
matched and a search that finds nothing because the corpus was never embedded look identical from
outside. `POST /search` distinguishes them and returns a `warning` naming what the index actually
holds.

**Every query is logged.** `queries` and `retrieval_hits` record what each search returned and in
what order, so *"why did it miss?"* is answerable after the fact rather than only during a live
debug. The response carries the `query_id`.

## The local embedder is a stand-in, and the gap is measured

The `local` embedder is **lexical**: signed feature hashing over word unigrams and bigrams. It
needs no key, no network and no spend, which is what makes the suite and CI runnable offline. It
is not semantic, and the difference is not theoretical.

Five questions asked of the same 450-chunk index, once embedded with `local-hash-v1-768` and once
with `nomic-embed-text@768` (Ollama, free and local). "Correct" means the top hit comes from the
document that should answer the question:

| Question | `local` (lexical) | `nomic-embed-text` (semantic) |
| --- | --- | --- |
| how do I assess the economic and financial standing of a supplier? | Sourcing Playbook — *partial* | ✅ **EFS guidance**, all three hits on monitoring |
| what are the options for improving supply chain resilience? | Critical Imports — *partial* | ✅ **Resilience Framework** — the document that lists the options |
| how should we handle ransomware risk in the supply chain? | ❌ **ransomware document absent** | ✅ **ransomware guidance**, all three hits |
| stockpiling and strategic reserves of critical components | ❌ insolvency planning | ✅ **Resilience Framework** |
| when should we consider onshoring production? | ❌ outsourcing pilots | ❌ outsourcing pilots |

**The lexical failure, precisely.** Asking `"ransomware"` alone ranks the ransomware document
**#1**. Asking the full question does not. Every term contributes equally to the cosine, so a
passage sharing four *common* terms (`supply`, `chain`, `risk`) outscores a passage containing one
*rare* term (`ransomware`). Absent IDF weighting, longer and more natural questions dilute
further — and it is the *natural* phrasing a user actually types.

**And the semantic failure, which is the more interesting one.** `nomic-embed-text` fixes three of
the four lexical misses, and misses the last one differently: it answers a question about
**onshoring** with passages about **outsourcing**. The two are neighbours in embedding space and
opposites in meaning. Semantic retrieval does not fail by returning unrelated text; it fails by
returning *plausibly related* text, at a lower confidence score (0.59 against 0.83 for the
questions it got right). That is harder to notice and harder to catch, which is the argument for
the retrieval evaluation in week 4.

**Not fixed here, deliberately.** The local embedder is a test stand-in, not the production path,
and *"add IDF weighting and see"* without a measurement is exactly the guessing this project
rejects. The defect is recorded with a named cause and a plausible fix — IDF, or hybrid BM25
fusion — both of which are §3's rejected alternatives and both of which now have a concrete
failure to justify them.

**The standing caveat, in Month 1's words.** A high score against the deterministic embedder would
prove the *harness* works, not that retrieval is good. Five questions is a demonstration, not an
evaluation; week 4 builds the evaluation.

## Decisions worth defending

| Decision | Alternative rejected | Why |
| --- | --- | --- |
| Embedding dimension fixed at **768** | OpenAI's default 1536 | One schema serves every provider: `nomic-embed-text` is natively 768, `text-embedding-3-small` supports `dimensions=768`, and the local embedder is written to 768. Pinning 1536 would make the free local provider unusable without a second column. |
| `embedding_model` recorded **per chunk** | Store a vector and hope | Swap the model and every stored vector silently becomes meaningless — queries still return *something*, just the wrong things. Recording it turns that into a `WHERE embedding_model <> $1`. |
| Ingestion idempotent on the **content hash** | Re-ingest and dedupe on title | Re-chunking an unchanged document becomes an explicit action (`--reset`) rather than a side effect of a deploy. |
| `/healthz` touches nothing | Check the database in both | A liveness probe that checks the database turns a brief database outage into a rolling restart of every healthy replica. Only `/readyz` touches it. |
| Migrations are a **release step** | Run them on app start | Every replica would race to apply the same revision. |
| Licence stored **on the row** | Keep it in a side file | The corpus is redistributed publicly; a citation should be able to state its own terms. |
| **HNSW** index, not IVFFlat | IVFFlat | IVFFlat clusters vectors at build time and needs a representative sample before it is any good — on a few hundred rows it is slower *and* less accurate than a sequential scan, and it degrades when data drifts from what it was built on. HNSW has no training step. |
| The heading path is prepended **at embed time**, not baked into `text` | Store the header inside the chunk | Keeps the stored text a faithful substring of the source and lets the header strategy change without re-chunking. |
| Search **warns** instead of returning a bare empty list | Return `[]` | "Nothing matched" and "nothing could have matched" look identical from outside and are different problems with different fixes. |
| Queries logged **by default** | Log behind a flag | It is the table that makes a bad answer diagnosable after the fact, and it costs a row next to the cost of an embedding call. |

## What week 1 does not do yet

Search, embedding and the evaluation are weeks 2–4. `POST /documents` stores text and structure; the
`embedding` column exists but is null on every row, and `/readyz` reports `embedded_chunks: 0` rather
than implying otherwise.

## Tests

```bash
.venv/bin/python -m pytest -q     # 92 passed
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
- **The HNSW index is checked, operator class included.** It is raw DDL rather than something
  `create_all` would produce, so nothing else in the suite would notice if it went missing — and a
  missing index does not fail, it just makes every search a sequential scan.
- **Vectors from another model are asserted to be *refused*.** The test simulates the silent
  corruption directly: the same embedder wearing a different name, so the arrays are the right width
  and comparing them would quietly return the wrong neighbours.

## Layout

```
app/
  config.py           every knob typed; nothing else reads os.environ
  domain/
    chunking.py       the structural splitter — the heart of week 1
    models.py         request/response schemas
  embedding/
    base.py           the provider interface + normalisation
    local.py          deterministic lexical hashing (tests and CI)
    openai.py         text-embedding-3-small at dimensions=768
    ollama.py         nomic-embed-text
  db/
    models.py         documents, chunks, queries, retrieval_hits
    repo.py           all SQL
    migrations/       0001_initial_schema, 0002_retrieval
  pipeline/
    ingest.py         markdown → chunks → rows
    embed.py          chunks → vectors (decides what text is embedded)
    retrieve.py       query → ranked chunks
  api/                documents, search, ops
corpus/
  sources.py          the manifest: source, licence, attribution
  fetch.py            fetch and convert to markdown
  ATTRIBUTION.md      generated
scripts/
  ingest_corpus.py    chunk and store the corpus
  embed_corpus.py     embed whatever needs it
evals/                week 4
tests/                92 tests
```
