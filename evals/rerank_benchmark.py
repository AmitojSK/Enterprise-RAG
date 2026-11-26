"""Head-to-head reranker benchmark: LLM-as-judge vs Cohere cross-encoder.

The main evaluation (``run_eval.py``) cannot compare rerankers: its fixture is
smaller than ``rerank_k``, so ``_rerank`` early-returns and reranking never fires
(post-rerank == pre-rerank). This benchmark fills that gap. It calls the two
reranker backends directly on the *same* hand-labelled candidate sets -- each with
one relevant passage among topically-near distractors (hard negatives) -- so the
backends can actually diverge, and reports ranking quality and latency.

It bypasses the ``_rerank`` dispatch and calls ``_rerank_llm`` / the Cohere seam
directly, so reranking always runs regardless of ``rerank_k`` vs candidate count.

Run from the repo root (needs OPENAI_API_KEY, and COHERE_API_KEY for the cohere
backend):

    python -m evals.rerank_benchmark
    python -m evals.rerank_benchmark --rerank-k 3 --report evals/reports/rr.json

Costs money: one OpenAI chat call and one Cohere rerank call per case per backend.
Each call is retried a few times so a transient network/TLS blip doesn't silently
corrupt a run; only the successful attempt is timed (retry sleeps excluded), so
the latency figures are clean but relative to wherever you run it.

The labelled set below is small (directional, not a verdict). A cross-encoder's
advantage shows most on large, noisy candidate sets; extend CASES with harder,
multi-relevant queries before drawing strong conclusions.
"""

import argparse
import json
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

from enterprise_rag.config import get_settings
from enterprise_rag.observability import begin_token_accounting
from enterprise_rag.services.embeddings import get_openai_client
from enterprise_rag.services.rag import RAGService
from enterprise_rag.services.vector_store import RetrievedChunk
from evals.metrics import hit_at_k, mean, recall_at_k, reciprocal_rank

EVAL_DIR = Path(__file__).resolve().parent
REPORTS_DIR = EVAL_DIR / "reports"

# (question, [candidate passages], index-of-relevant). The relevant passage is
# deliberately NOT first, so reranking has to move it up. Distractors are on the
# same topic (hard negatives) so the task is non-trivial.
CASES: list[tuple[str, list[str], int]] = [
    ("How do remote employees get reimbursed for home internet?",
     ["Travel expenses are reimbursed at standard per-diem rates with receipts.",
      "The cafeteria menu rotates weekly and lists vegetarian options.",
      "Finance reviews reimbursement requests within 10 business days of filing.",
      "Remote staff may claim a monthly reimbursement for home internet and office equipment.",
      "New hires complete onboarding paperwork in the first week.",
      "The VPN client must be installed before accessing internal tools."], 3),
    ("What is the maximum file size I can upload?",
     ["Supported upload types are PDF, DOCX, TXT, and Markdown.",
      "Uploads are capped at 20 MB; larger files are rejected with HTTP 413.",
      "Downloaded exports are limited to 100 rows in the free tier.",
      "Indexed documents are retained until explicitly deleted.",
      "Images are compressed to WebP before display.",
      "The API applies a per-minute request rate limit."], 1),
    ("Which vector index does the system use when the collection is small?",
     ["HNSW parameters m=16 and ef_construct=100 are the defaults.",
      "Embeddings use the text-embedding-3-small model at 1536 dimensions.",
      "At small scale Qdrant keeps a plain FLAT exact index until the segment exceeds the indexing threshold.",
      "Cosine distance is configured per collection.",
      "A payload index on document_id enables filtered search.",
      "Vectors are written in batches of 32 with retry on timeout."], 2),
    ("How are user passwords stored?",
     ["API keys live in environment variables, never in the repo.",
      "All traffic is served over TLS with sslmode=require to Postgres.",
      "Session cookies are marked HttpOnly and Secure.",
      "User passwords are hashed with bcrypt before storage; plaintext is never persisted.",
      "The database volume is encrypted at rest on the host.",
      "OAuth is available for single sign-on."], 3),
    ("What makes ingestion run synchronously instead of in a worker?",
     ["Celery retries failed tasks with exponential backoff.",
      "Chunk size is tuned to roughly 512 tokens with overlap.",
      "An empty REDIS_URL disables the worker, so uploads are parsed and embedded inside the request.",
      "The Qdrant client timeout defaults to 60 seconds.",
      "Postgres connections are pooled per process.",
      "A nightly cron compacts old segments."], 2),
    ("How does the app avoid making up answers?",
     ["Reranking keeps the eight most relevant chunks.",
      "Answers stream token-by-token over server-sent events.",
      "Citations are shown with a filename and page number.",
      "The model answers only from retrieved excerpts and abstains when nothing clears the score threshold.",
      "A prompt-injection filter rejects suspicious questions.",
      "Generation temperature is set to zero for determinism."], 3),
    ("Which region is the API deployed in?",
     ["The frontend is a static site served from a CDN.",
      "Postgres runs on a self-hosted VPS in India.",
      "The API runs as a Render web service in Frankfurt, co-located with the Qdrant cluster.",
      "Original files are stored in Cloudflare R2.",
      "The free tier sleeps after 15 minutes of inactivity.",
      "DNS is managed through the registrar's nameservers."], 2),
    ("How are duplicate documents detected on upload?",
     ["Filenames are shown in the document list.",
      "A SHA-256 content hash of the bytes dedups uploads, so renaming a file does not re-index it.",
      "Chunk IDs are derived with uuid5 from the document UUID.",
      "Created and indexed timestamps are stored per document.",
      "Embedding similarity groups related passages at query time.",
      "The upload endpoint accepts multipart form data."], 1),
]


def _chunks(passages: list[str]) -> list[RetrievedChunk]:
    # document_id is the candidate's identity; score decreasing with position is
    # the pre-rerank (vector) order the reranker is given.
    return [
        RetrievedChunk(document_id=str(i), filename=str(i), page_number=0, text=text, score=1.0 - i * 0.01)
        for i, text in enumerate(passages)
    ]


def _pages(chunks: list[RetrievedChunk]) -> list[tuple[str, int]]:
    # Reuse evals.metrics, which identifies results by (filename, page_number).
    return [(c.filename, c.page_number or 0) for c in chunks]


# Delay before each Cohere call to respect trial-key rate limits (set from --cohere-delay).
_COHERE_DELAY = 0.0


def _timed_retry(fn, retries: int):
    """Run ``fn`` with retries; return (result, success_ms). Times only the
    successful attempt, so retry backoff never inflates the latency figure. A 429
    (rate limit) backs off far longer than a transient network blip."""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            start = time.perf_counter()
            result = fn()
            return result, (time.perf_counter() - start) * 1000
        except Exception as exc:  # noqa: BLE001 - generic retry: transient blip or rate limit
            last = exc
            wait = 30.0 * (attempt + 1) if "429" in str(exc) else 1.5 * (attempt + 1)
            time.sleep(wait)
    raise RuntimeError(f"failed after {retries} tries: {last}")


def _llm_ranked(svc: RAGService, question: str, chunks: list[RetrievedChunk], retries: int):
    out, ms = _timed_retry(lambda: svc._rerank_llm(question, chunks), retries)
    return _pages(out), ms


def _cohere_ranked(svc: RAGService, question: str, chunks: list[RetrievedChunk], retries: int):
    documents = [c.text[:4000] for c in chunks]
    k = svc.settings.rerank_k
    if _COHERE_DELAY:
        time.sleep(_COHERE_DELAY)   # pace under the trial rate limit, OUTSIDE the timed call

    def call():
        results = svc._cohere_rerank(question, documents)
        return [chunks[r["index"]] for r in results
                if isinstance(r.get("index"), int) and 0 <= r["index"] < len(chunks)][:k]

    out, ms = _timed_retry(call, retries)
    return _pages(out), ms


def load_cases(path: str) -> list[tuple[str, list[str], int]]:
    """Load generated rerank cases ({query, passages, relevant}) from a JSON file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [(c["query"], c["passages"], c["relevant"]) for c in data]


def evaluate(label: str, ranker, k: int, cases) -> dict:
    hits, rrs, recalls, lat = [], [], [], []
    for question, passages, rel in cases:
        relevant = {(str(rel), 0)}
        ranked, ms = ranker(question, _chunks(passages))
        hits.append(hit_at_k(ranked, relevant, 1))
        rrs.append(reciprocal_rank(ranked, relevant))
        recalls.append(recall_at_k(ranked, relevant, k))
        lat.append(ms)
    return {
        "label": label,
        "hit@1": round(mean(hits), 3),
        f"MRR@{k}": round(mean(rrs), 3),
        f"recall@{k}": round(mean(recalls), 3),
        "latency_median_ms": round(statistics.median(lat)),
        "latency_mean_ms": round(statistics.mean(lat)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark LLM vs Cohere reranking.")
    parser.add_argument("--rerank-k", type=int, default=3, help="candidates to keep")
    parser.add_argument("--retries", type=int, default=5, help="retries per call for flaky networks / rate limits")
    parser.add_argument("--cases", type=str, default=None, help="JSON file of generated cases (else the built-in 8)")
    parser.add_argument("--limit", type=int, default=None, help="use only the first N cases (subsample)")
    parser.add_argument("--cohere-delay", type=float, default=0.0, help="seconds to pace before each Cohere call (trial rate limits)")
    parser.add_argument("--report", type=str, default=None, help="path to write a JSON report")
    args = parser.parse_args()

    global _COHERE_DELAY
    _COHERE_DELAY = args.cohere_delay
    cases = load_cases(args.cases) if args.cases else CASES
    if args.limit:
        cases = cases[: args.limit]
    settings = get_settings().model_copy(update={"rerank_k": args.rerank_k})
    svc = RAGService.__new__(RAGService)  # bypass __init__: only .settings/.llm are needed
    svc.settings = settings
    svc.llm = get_openai_client(settings.openai_api_key)
    begin_token_accounting()

    cand_counts = {len(c[1]) for c in cases}
    print(f"cases={len(cases)}  candidates/case={min(cand_counts)}-{max(cand_counts)}  rerank_k={settings.rerank_k}")
    print(f"llm={settings.chat_model}  cohere={settings.rerank_model}\n")

    # Warm up connection pools; excluded from timing.
    _llm_ranked(svc, cases[0][0], _chunks(cases[0][1]), args.retries)
    _cohere_ranked(svc, cases[0][0], _chunks(cases[0][1]), args.retries)

    rows = [
        evaluate("LLM judge", lambda q, c: _llm_ranked(svc, q, c, args.retries), settings.rerank_k, cases),
        evaluate("Cohere cross-encoder", lambda q, c: _cohere_ranked(svc, q, c, args.retries), settings.rerank_k, cases),
    ]
    for row in rows:
        print(f"{row['label']:22} " + "  ".join(f"{key}={value}" for key, value in row.items() if key != "label"))

    if args.report:
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "generated_at": datetime.now(UTC).isoformat(),
            "rerank_k": settings.rerank_k,
            "llm_model": settings.chat_model,
            "cohere_model": settings.rerank_model,
            "cases": len(cases),
            "results": rows,
        }, indent=2))
        print(f"\nReport written to {path}")


if __name__ == "__main__":
    main()
