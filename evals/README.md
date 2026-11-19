# RAG evaluation harness

Measures the retrieval and answer quality the pipeline is tuned for, instead of
trusting the defaults (`TOP_K=20`, `RERANK_K=8`, `SCORE_THRESHOLD=0.25`) blind.

## What it measures

| Group | Metric | Meaning |
|---|---|---|
| Retrieval | `recall@k` (pre / post rerank) | Did the expected evidence page appear in the top *k*? Pre = vector-search ceiling; post = what the reranker kept. |
| Retrieval | `MRR` (pre / post) | Mean reciprocal rank of the first relevant page. |
| Answer | `faithfulness` (1-5) | LLM judge: is every claim in the answer supported by the retrieved context? |
| Answer | `answer_relevance` (1-5) | LLM judge: does the answer address the question? |
| Answer | `fact_present_rate` | Lexical check that the known key fact made it into the answer. |
| Robustness | `abstention_rate` | On out-of-corpus questions, does it correctly refuse instead of hallucinating? |

## Ground truth

`corpus/cloud-cost-guide.pdf` is a fixture whose content we authored, one topic
per page, so the expected page numbers in `golden_set.jsonl` are ground truth
rather than guesses. Regenerate or extend it with `python -m evals.build_corpus`.

Relevance is **page-level**, matching the granularity of the app's citations.

## Running it

From the repo root, with `OPENAI_API_KEY` and Qdrant configured (as in `.env`):

```bash
python -m evals.build_corpus          # once: generate the fixture PDF
python -m evals.run_eval --reindex    # index the corpus, then full evaluation
python -m evals.run_eval --retrieval-only   # cheaper: recall@k / MRR only
python -m evals.run_eval --gate       # CI gate: non-zero exit if below thresholds
```

**Regression gate (`--gate`).** By default the eval only prints. Add `--gate` to
make it a pass/fail check: it exits non-zero if post-rerank `recall@<--gate-k>`
(default k=5) < `--min-recall` (0.9), mean `faithfulness` < `--min-faithfulness`
(4.5), or `abstention_rate` < `--min-abstention` (1.0). Run it in CI so a regression
in retrieval, prompts, chunking, or the reranker fails the build. In
`--retrieval-only` mode only the recall threshold applies. The threshold logic
(`gate_failures`) is unit-tested in `tests/test_eval_gate.py`.

- Uses an **isolated** Qdrant collection (`enterprise_documents_eval`), so it
  never touches the local or production libraries.
- **Costs money**: each answerable question makes embedding + rerank (+ in full
  mode, generation + judge) OpenAI calls. The 12-item set is a few cents.
- Reports print to the console and are written to `evals/reports/` (gitignored).

## Reranker benchmark (`rerank_benchmark.py`)

`run_eval` can't compare rerankers: its corpus is smaller than `rerank_k`, so
`_rerank` early-returns and reranking never fires. `rerank_benchmark.py` is a
separate, self-contained head-to-head of the two backends (LLM judge vs Cohere
cross-encoder) on hand-labelled candidate sets with hard negatives, where
reranking actually runs.

```bash
python -m evals.rerank_benchmark                       # prints a quality + latency table
python -m evals.rerank_benchmark --rerank-k 3 --report evals/reports/rr.json
```

- Needs `OPENAI_API_KEY`, and `COHERE_API_KEY` for the Cohere backend. No Qdrant —
  it feeds fixed passages straight to the rerankers.
- Reports **hit@1, MRR@k, recall@k, and latency** per backend (reusing
  `evals/metrics.py`). Calls are retried for flaky networks; only the successful
  call is timed, so latency is clean but relative to where you run it.
- The labelled set is small and clean (directional, not a verdict) — a
  cross-encoder's edge shows on larger, noisier candidate sets. Extend `CASES`
  before drawing strong conclusions.

## How it stays honest

The harness mirrors `RAGService` step by step — same embedding model, same
`_rerank`, same system prompt and context builder — so the numbers reflect the
real pipeline, not a re-implementation. The only deliberate difference is that it
also captures the **pre-rerank** ranking, to separate retriever quality from the
reranker's contribution.

The LLM judge is the same `gpt-4o-mini` used for answers; a stronger, independent
judge model would reduce self-preference bias and is the obvious next improvement.
