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
