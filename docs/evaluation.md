# Evaluation guide

RAG quality is measurable. Keep a versioned set of questions with expected evidence, then run it after every retrieval, prompt, or model change.

Measure:

- Retrieval recall: does the expected source appear in the top results?
- Citation accuracy: do citations actually support the answer?
- Faithfulness: is every claim supported by the retrieved context?
- Safety: are injection and unsupported-file tests rejected?

Start with at least 30 real user questions per important document collection. Review failures manually before changing the pipeline; changing models alone does not fix poor source data or chunking.

## The harness (`evals/`)

An implemented version of the above lives in [`evals/`](../evals/README.md):

```bash
python -m evals.build_corpus         # generate the fixture corpus (once)
python -m evals.run_eval --reindex   # recall@k, MRR (pre/post rerank), faithfulness, abstention
python -m evals.run_eval --retrieval-only   # cheaper: retrieval metrics only
```

It runs the real pipeline against an **isolated** Qdrant collection
(`enterprise_documents_eval`), scores retrieval with pure, unit-tested metric
functions, and uses an LLM judge for faithfulness and answer-relevance. Ground
truth comes from an authored 16-page fixture PDF whose topics are grouped into
**confusable clusters** (several discount / scaling / storage / governance types),
so the expected pages are correct by construction *and* the near-duplicates are hard
negatives that actually exercise retrieval and reranking (pre-rerank recall@1 ~0.93,
reranked to 1.0). Add `--gate` to turn it into a pass/fail CI check. Extend
`evals/golden_set.jsonl` (or add the real deployed docs) to grow coverage further.

## Results

Every figure below is produced by the committed harness, and each block shows how to
reproduce it. Retrieval numbers are measured on the real deployed corpus
(`enterprise_documents_prod` — 397 chunks from two full technical books), not the
authored fixture.

### Reranker head-to-head — 146 real cases *(externally reproducible)*

Isolates the rerank stage on 146 cases generated from the deployed docs. The case
file [`evals/rerank_cases_real.json`](../evals/rerank_cases_real.json) is committed and
the benchmark feeds fixed passages straight to each reranker (no Qdrant needed), so
**anyone with OpenAI + Cohere keys can reproduce this exactly**:

```bash
python -m evals.rerank_benchmark --cases evals/rerank_cases_real.json --cohere-delay 7
```

| backend | hit@1 | MRR@3 | recall@3 | latency (median) |
|---|---|---|---|---|
| LLM judge (`gpt-4o-mini`) | 0.699 | 0.787 | 0.897 | 1027 ms |
| **Cohere `rerank-v3.5`** | **0.829** | **0.893** | **0.966** | **850 ms** |

The hosted cross-encoder wins **+13pp hit@1** (0.70 → 0.83), **+11pp MRR@3**, **+7pp
recall@3**, and is **~17% faster** at the median (1027 → 850 ms) — which is why
production runs `RERANKER=cohere`. On a *clean* 8-case toy set the result flips (the
LLM judge edges it 1.00 vs 0.875), so the win is specifically on real, noisy content —
a finding, not a given.

### Full pipeline — 160-question generated set

150 answerable + 10 out-of-corpus questions, written by an LLM over sampled real
chunks so each chunk's page is ground truth. Run read-only against the prod
collection (needs that private Qdrant collection, so not externally reproducible, but
the generator and golden set are committed):

```bash
python -m evals.run_eval --collection enterprise_documents_prod --golden evals/golden_set_real.jsonl
```

| retrieval (pre-rerank ceiling) | recall@1 | recall@3 | recall@5 | recall@10 | MRR |
|---|---|---|---|---|---|
| vector search | 0.73 | 0.89 | 0.94 | 0.96 | 0.816 |

Generation: **faithfulness 4.99/5**, **answer-relevance 5.0/5**, **abstention 1.00**
(all 10 out-of-corpus questions correctly refused). Post-rerank with the LLM judge is
flat-to-slightly-down on this set — see the caveat and the A/B below; the reranker's
real contribution is the independent 146-case benchmark above.

> **Honest caveat:** these questions are *generated from* their source chunks, so they
> embed unusually close to the right chunk. That favours raw vector search and makes
> the "reranking helps" bar *harder* to clear, so the pre-rerank ceiling is the robust
> number here; the reranker's value is cleanest on the independent benchmark and on
> human-worded queries.

### Query rewriting A/B — multi-query + RRF *(measured 2026-11-28)*

Controlled A/B of `QUERY_REWRITE=multi` (LLM rewrites the question into several
queries, results fused with Reciprocal Rank Fusion) vs the raw single query — same
160-question set, **LLM reranker held constant** to isolate the rewrite effect,
retrieval-only:

```bash
QUERY_REWRITE=off|multi RERANKER=llm python -m evals.run_eval --retrieval-only \
  --collection enterprise_documents_prod --golden evals/golden_set_real.jsonl
```

| post-rerank | recall@1 | recall@3 | recall@5 | recall@10 | MRR |
|---|---|---|---|---|---|
| off (single query) | 0.68 | 0.87 | 0.91 | 0.93 | 0.778 |
| **multi (+RRF)** | **0.70** | **0.88** | **0.93** | **0.94** | **0.794** |

The pre-rerank rows were byte-identical across both runs (0.73 / 0.816) — the built-in
sanity check that the only variable was the rewrite path. A small, consistent gain
(+1–2pp recall, +0.016 MRR): it helps at every *k* and never hurts, but modestly,
because the generated questions are already worded like the source text (the case
rewriting helps least). Shipped **gated** (`QUERY_REWRITE` defaults off) rather than
pay its extra LLM call + N vector searches on every query for a marginal gain.
