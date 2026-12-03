# production-rag — an evidence-backed retrieval service for supply-chain policy

> Ask a policy question in plain language, get an answer with the passages it came from.
> Every answer cites its sources, and the retriever is measured rather than asserted.

Status: **weeks 1–2 of 4 complete** · Location: `ai-engineering/production-rag/` · Follows `exception-desk` (Month 1)

**Week 1** shipped the corpus, the structural chunker, the `documents`/`chunks` schema (migration
`0001_initial_schema`) and `POST /documents`. Measured on the real corpus: **7 documents,
450 chunks, 662,816 characters**, with heading paths nesting four levels deep. Two design
corrections came out of running it against real documents rather than fixtures, and both are
recorded in the README: leaf-per-chunk fragmentation (112 of 519 chunks under 100 tokens) and
contentless containers absorbing their children's identity.

**Week 2** shipped the embedding provider abstraction (local / openai / ollama), the HNSW index
and the query log (migration `0002_retrieval`), and `POST /search`. 92 tests. The measurement
worth carrying forward is in §9a: the deterministic local embedder is lexical, and running real
questions through it produced a reproducible failure — a question naming a rare term loses to a
passage sharing several common ones.

---

## 1. Why this project

Month 1 built a service that decides *what to do about an exception*. It assumes the planner
already knows the policy — when to escalate, who authorises air freight, how to allocate scarce
stock across two orders.

In practice that knowledge lives in a folder of PDFs nobody reads. The question "can I authorise
this expedite?" gets answered by asking whoever has been there longest.

This is the retrieval layer for that folder. It is deliberately **not** a chatbot over the
internet: the corpus is a closed set of operational documents, and the only acceptable answer is
one traceable to a passage in it.

**Why it is the right second project.** `exception-desk` established the patterns — a provider
abstraction, a versioned-prompt discipline, an eval harness with a gate, offline-first testing.
RAG reuses all of them and adds the one thing M1 could not teach: **retrieval quality is a
measurable quantity with its own failure modes**, and it fails silently. A retriever that misses
the governing clause returns a fluent, confident, wrong answer.

## 2. What it does

1. **Ingest** — `POST /documents` takes a policy document, splits it on its own structure, embeds
   each chunk, and stores both. Idempotent on content hash, so re-ingesting is a no-op.
2. **Search** — `POST /search` embeds a query, finds the nearest chunks by cosine distance, and
   returns them ranked with their source document and heading path. No generation.
3. **Answer** — `POST /ask` retrieves, then asks the model to answer **using only those passages**,
   returning the answer alongside the citations it used.
4. **Measure** — `evals/run.py` scores the retriever against a labelled query set: recall@k, MRR
   and nDCG@k, with a `--fail-under` gate. `GET /evals/latest` reports the last run.

## 3. The decisions worth defending

| Decision | Alternative rejected | Why |
| --- | --- | --- |
| Chunk on the document's own structure | Fixed-size character windows | Policy documents are already divided into clauses and sections. Splitting mid-clause produces chunks that are individually meaningless and jointly redundant — and the heading path is what makes a citation useful |
| Store the heading path with every chunk | Store the chunk text alone | "Section 4.2, Allocation" is a citation a planner can check. A bare paragraph is not |
| Vector search only, no hybrid | BM25 fused with vector from day one | The honest starting point. Hybrid and reranking are the obvious next step, and they are only worth building once there is a measured baseline that shows what they would fix |
| Retrieval is evaluated; the answer is not | Score the generated answer | Retrieval is where RAG fails, and it fails silently — a fluent answer over the wrong passages scores well on any fluency metric. Fix the retrieval first |
| A deterministic local embedder for tests | Call a hosted embedding API in CI | The suite must run with no key and no spend, and a hash-based embedder is enough to exercise the plumbing. Same argument as the mock LLM, and the same caveat applies: it measures the harness, not the retriever |
| `pgvector` with an HNSW index | IVFFlat | IVFFlat needs a representative sample to build its lists and is poor on small corpora. HNSW has no training step and behaves well from the first row |
| Embeddings are versioned and recorded | Store a vector and hope | Changing the embedding model silently invalidates every stored vector. Recording the model and dimension per chunk makes a re-embed a query rather than a mystery |

## 4. Architecture

```
                    POST /documents                     POST /search
                          │                                  │
                    ┌─────▼──────┐                    ┌──────▼───────┐
                    │  chunker   │                    │   embedder   │
                    │  (structural)                   │  (provider)  │
                    └─────┬──────┘                    └──────┬───────┘
                          │                                  │
                          ▼                                  ▼
                    ┌─────────────────────────────────────────────┐
                    │  Postgres + pgvector                        │
                    │  documents · chunks · queries               │
                    └─────────────────────┬───────────────────────┘
                                          │  nearest chunks
                                    ┌─────▼──────┐
                                    │  POST /ask │──► model ──► answer + citations
                                    └────────────┘
```

Two structural rules, carried over from Month 1 because they earned their place:

- **All SQL lives in `db/repo.py`.** No queries in route handlers.
- **`pipeline/` imports without FastAPI**, because `evals/run.py` calls the retriever directly
  rather than over HTTP. It measures retrieval, not the transport.

## 5. Repository layout

```
production-rag/
├── PLAN.md
├── README.md
├── alembic.ini
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── app/
│   ├── config.py                 ← every knob typed, nothing else reads os.environ
│   ├── api/
│   │   ├── deps.py
│   │   ├── documents.py          ← ingest, list, detail
│   │   ├── search.py             ← /search and /ask
│   │   └── ops.py                ← healthz, readyz, /evals/latest
│   ├── domain/
│   │   ├── models.py             ← pydantic schemas
│   │   └── chunking.py           ← structural splitter, heading paths
│   ├── embedding/
│   │   ├── base.py               ← the interface
│   │   ├── local.py              ← deterministic hashing, for tests and CI
│   │   ├── openai.py             ← text-embedding-3-small
│   │   └── ollama.py             ← nomic-embed-text, local and free
│   ├── llm/                      ← answer generation, same shape as Month 1
│   │   ├── base.py
│   │   ├── mock.py
│   │   ├── anthropic.py
│   │   └── openai.py
│   ├── pipeline/
│   │   ├── ingest.py             ← document → chunks → vectors
│   │   ├── retrieve.py           ← query → ranked chunks
│   │   └── answer.py             ← chunks → grounded answer
│   └── db/
│       ├── models.py
│       ├── repo.py
│       ├── session.py
│       └── migrations/
├── corpus/                       ← real, openly-licensed documents, committed as markdown
│   ├── sources.py                ← the manifest: source URL, licence, attribution
│   ├── fetch.py                  ← fetch and convert to markdown (re-runnable)
│   ├── ATTRIBUTION.md            ← generated from sources.py
│   └── uk-01..uk-07*.md          ← 7 documents, 662,816 characters, 450 chunks
├── evals/
│   ├── golden/retrieval_cases.jsonl
│   ├── run.py
│   └── results/
└── tests/
```

## 5a. The corpus, and why it is licensed the way it is

**Real documents, not synthetic ones.** A RAG service evaluated against text its author wrote is
evaluated against text shaped by the same assumptions as the retriever. Real documents have real
awkwardness: inconsistent heading depth, tables that break the reading order, cross-references to
clauses in other documents, and vocabulary that does not match how anyone would ask a question.
That is the point.

**Every document is redistributable, and the licence is recorded per document.** The corpus lives
in a public repository, so "we found it on the internet" is not good enough.

| Source | Licence | Basis |
| --- | --- | --- |
| UK government guidance (gov.uk) | **Open Government Licence v3.0** | Crown copyright. Worldwide, royalty-free, perpetual, permits adaptation and redistribution including commercially. **Attribution required.** |
| NIST Special Publications | **Not subject to copyright in the US** | Stated in the publication itself: *"may be used by nongovernmental organizations on a voluntary basis and is not subject to copyright in the United States. Attribution would, however, be appreciated by NIST."* |

Two things deliberately **excluded**, and worth recording because they are the obvious first
choices:

- **Incoterms** — ICC copyright, licensed per publication. Cannot be redistributed.
- **ISO standards** — same, and considerably more expensive to get wrong.
- **NIST SP 800-53** control text — technically usable, but SP 800-161 already embeds the
  relevant control selections and a second overlapping source muddies the retrieval evaluation.

`corpus/ATTRIBUTION.md` carries the exact source URL, the licence, and the attribution statement
each document requires. The ingestion script reads it and stores the licence on the `documents`
row, so a citation can show where its source came from and under what terms — which matters more
for a corpus you did not write than for one you did.

## 6. Data model

Four tables. `chunks` is the one that matters — it is the unit of retrieval, of citation, and of
evaluation.

```sql
documents
  id              uuid    pk
  title           text
  doc_type        text            -- agreement | sla | policy | procedure
  source_path     text            -- corpus/03-escalation-policy.md
  version         text            -- the document's own version string
  effective_date  date
  content_hash    text  unique    -- idempotent re-ingest
  ingested_at     timestamptz

chunks
  id              bigserial pk
  document_id     uuid    fk → documents
  ordinal         int             -- position within the document
  heading_path    text            -- "3. Escalation > 3.2 Thresholds"
  text            text
  token_count     int
  embedding       vector(1536)
  embedding_model text            -- which model produced this vector
  embedding_dim   int
  unique (document_id, ordinal)

queries                           -- a log, not a cache
  id              bigserial pk
  text            text
  top_k           int
  latency_ms      int
  created_at      timestamptz

retrieval_hits                    -- what a query returned, for diagnosis
  id              bigserial pk
  query_id        bigint  fk → queries
  chunk_id        bigint  fk → chunks
  rank            int
  score           real
```

`queries` and `retrieval_hits` exist so that "why did it miss?" is answerable after the fact
rather than only during a live debug. They are the retrieval equivalent of Month 1's evidence
table.

**Why `embedding_model` on every chunk.** Swap the embedding model and every stored vector is
suddenly meaningless, but nothing errors — the queries still return *something*, just the wrong
things. Recording the model per row turns a silent corruption into a `WHERE embedding_model <> $1`.

## 7. Chunking

The part that decides whether any of the rest works.

**Split on structure, not on length.** Policy documents are already divided into numbered sections
and clauses. The splitter walks the markdown, tracks the heading path, and emits one chunk per
leaf section — then splits a section further only if it exceeds the token budget, at a paragraph
boundary, with a one-paragraph overlap.

| Rule | Why |
| --- | --- |
| One chunk per leaf section | A clause is the smallest unit that means something on its own |
| Never split a table | A table split in half is worse than a table that overflows the budget |
| Carry the heading path | The citation has to be checkable: "Section 3.2" beats "somewhere in this file" |
| Overlap one paragraph when a section must be split | A clause that spans the boundary is otherwise unreachable from either side |
| Target ~400 tokens, hard ceiling ~800 | Small enough to be specific, large enough to be self-contained |

## 8. API contract

| Method | Path | Returns | Notes |
| --- | --- | --- | --- |
| `POST` | `/documents` | `201` `{document_id, chunks, duplicate}` | Idempotent on content hash |
| `GET` | `/documents` | paginated list | `?doc_type=&limit=&cursor=` |
| `GET` | `/documents/{id}` | document + its chunks in order | The audit view for a source |
| `POST` | `/search` | ranked chunks with scores and citations | No generation — pure retrieval |
| `POST` | `/ask` | `{answer, citations[], retrieved[]}` | Grounded in the retrieved passages only |
| `GET` | `/evals/latest` | last retrieval run + per-metric scores | |
| `GET` | `/healthz` · `/readyz` | | liveness vs database-and-index reachable |

A search result:

```json
{
  "query": "who can authorise air freight for a critical part?",
  "k": 5,
  "results": [
    {
      "rank": 1,
      "score": 0.82,
      "chunk_id": 417,
      "document": {"id": "…", "title": "Expedite and Freight Authority", "version": "3.1"},
      "heading_path": "5. Expedite and Freight > 5.3 Authority thresholds",
      "text": "Air freight above $5,000 requires the Supply Chain Manager's approval…"
    }
  ],
  "latency_ms": 41
}
```

## 9. Evaluation

Retrieval only, and that is a deliberate limitation. Scoring the generated answer measures the
model; scoring the retriever measures the system.

**The query set** — `evals/golden/retrieval_cases.jsonl`, hand-written against the corpus:

```json
{
  "id": "r014",
  "query": "who can authorise air freight for a critical part?",
  "relevant": [{"doc": "05-expedite-and-freight", "heading": "5.3 Authority thresholds"}],
  "notes": "the $5,000 threshold and the role are both in 5.3; 5.1 mentions freight but not authority"
}
```

**The metrics:**

- **recall@k** — of the passages that should have been found, how many were, in the top k.
  Reported at k = 1, 3, 5, 10.
- **MRR** — the reciprocal rank of the first relevant passage. Sensitive to whether the best
  passage is first, which is what a citation list actually needs.
- **nDCG@k** — rank-weighted, so returning the governing clause first beats returning it third.

**Reported per query type.** Factual lookups, threshold questions, and multi-hop questions
(those needing two clauses together) fail differently, and an aggregate hides that.

**The gate.** `--fail-under 0.80` on recall@5, run in CI against the local embedder. Same
argument as Month 1: a gate that cannot fail is decoration, and a live embedding call on every
push gets disabled within a fortnight.

## 9a. The two embedders, measured against each other

The deterministic `local` embedder is lexical — signed feature hashing over word unigrams and
bigrams — and it exists so the suite and CI run with no key, no network and no spend. It is not
semantic, and the gap is measurable rather than theoretical.

Five questions, the same 450-chunk index, embedded once with each model. "Correct" means the top
hit is from the document that should answer the question.

| Question | `local-hash-v1-768` | `nomic-embed-text@768` |
| --- | --- | --- |
| economic and financial standing of a supplier | Sourcing Playbook — *partial* | ✅ EFS guidance |
| options for improving supply chain resilience | Critical Imports — *partial* | ✅ Resilience Framework |
| ransomware risk in the supply chain | ❌ ransomware document absent | ✅ ransomware guidance |
| stockpiling and strategic reserves | ❌ insolvency planning | ✅ Resilience Framework |
| onshoring production | ❌ outsourcing pilots | ❌ outsourcing pilots |

**The lexical failure.** `"ransomware"` alone ranks the ransomware document first; the full
question does not. Every term contributes equally to the cosine, so a passage sharing four
*common* terms (`supply`, `chain`, `risk`) outscores a passage containing one *rare* term
(`ransomware`). Absent IDF weighting, the more natural the question, the worse it does — and the
natural phrasing is what a user types.

**The semantic failure, which matters more.** A real model fixes three of four lexical misses and
misses the fourth differently: it answers a question about **onshoring** with passages about
**outsourcing**. Neighbours in embedding space, opposites in meaning. Semantic retrieval does not
fail by returning unrelated text; it fails by returning *plausibly related* text, at visibly lower
confidence (0.59, against 0.83 for the questions it got right). That is the failure a retrieval
evaluation exists to catch, and it is why week 4 measures retrieval rather than trusting it.

**Not fixed here, deliberately.** The local embedder is a test stand-in, not the production path,
and "add IDF weighting and see" without a measurement is the guessing this project rejects. Both
defects are recorded with named causes and plausible fixes — inverse document frequency or hybrid
BM25 fusion for the first, a reranker for the second — which is what §3 deferred them for.

Five questions is a demonstration, not an evaluation. The standing caveat applies: a high score
against the deterministic embedder would prove the harness works, not that retrieval is good.

## 10. Four weeks, with done-criteria

| Week | Build | Done when |
| --- | --- | --- |
| 1 | ~~Corpus, structural chunker, `documents` + `chunks` schema, migration, `POST /documents`~~ | ✅ **Done** — 7 documents / 450 chunks ingested; paths nest four deep; 58 tests pass |
| 2 | ~~Embedding providers, HNSW index, `POST /search`, `GET /documents`~~ | ✅ **Done** — 450 chunks embedded; HNSW with `vector_cosine_ops`; search returns ranked hits with provenance and logs every query |
| 3 | `POST /ask` with citations, answer grounding, refusal when the corpus does not cover it | An answer cites checkable passages, and a question outside the corpus is refused rather than guessed at |
| 4 | Query set, eval harness with the gate, `GET /evals/latest`, README | The retriever has a recall@5 number, and the README says what it is |

## 11. Pitfalls

1. **Chunking by character count.** The single most common way to build a RAG that looks fine and
   retrieves nothing useful. Split on the document's structure.
2. **Embedding the query with a different model than the corpus.** It does not error. It returns
   plausible neighbours from the wrong region of the space, and the failure looks like "the model
   is bad at answering" rather than "the vectors are incomparable".
3. **Forgetting to normalise, or normalising inconsistently.** Cosine distance is only cosine
   distance if both sides are treated the same way. Pick one and assert it in a test.
4. **Evaluating with queries written from the passages.** A query set derived from the corpus text
   measures string overlap, not retrieval. Write the query the way a planner would ask it, before
   looking at the clause that answers it.
5. **IVFFlat on a small corpus.** It needs a representative sample to build lists, and with a few
   hundred rows it is both slower and less accurate than a sequential scan. Use HNSW.
6. **`k` large enough to be meaningless.** recall@10 on a corpus of 12 documents is not a metric.
   Report recall@1 as well — it is the number that decides whether the citation list is useful.
7. **Answering when the corpus does not contain the answer.** The most damaging RAG failure, and
   the one users trust most. The prompt has to permit "the corpus does not cover this", and there
   has to be a case in the query set for it.
8. **Committing documents you do not have the right to redistribute.** A corpus in a public repo
   is a publication. Record the source URL and the licence per document, check the licence rather
   than assuming it from the publisher, and note that "US government work" has carve-outs — NIST
   among them, which is why the notice in the document itself is the thing to read.
9. **Assuming real documents are shaped like the ones you would have written.** Heading depth
   varies within a single file, tables interrupt the reading order, and clauses cross-reference
   each other by number. The chunker has to survive that, and the fixtures have to include a
   document that does it badly.

## 12. What carries over from Month 1

Deliberately reused, because they were the parts that earned their place:

- The provider abstraction — a module and one branch in a factory adds a vendor
- Versioned prompts as files, with the version recorded per call
- An eval harness that imports the pipeline directly and gates on a threshold
- The offline-first default: the whole thing runs with no key and no spend
- `--fail-under` in CI against a deterministic local stand-in
- `render()` refusing a placeholder the template does not use

And one lesson learned the hard way: **a deterministic stand-in that derives its answers from a
different source than the real component is measuring itself.** Month 1's mock held at 100% while
the extraction prompt was not passing the tool results at all. The local embedder here has the
same hazard, and `evals/README.md` will say so in the same words.
