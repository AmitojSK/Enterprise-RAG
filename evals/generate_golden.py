"""Generate a large golden set (and reranker cases) from the real deployed docs.

The authored fixture (`golden_set.jsonl`) is clean and small; this builds a
statistically meaningful set over the *real* indexed documents so retrieval/MRR
numbers actually move and the reranker comparison has enough queries.

How it works, per sampled chunk:
  1. an LLM writes one natural question answerable from that chunk -- so the
     chunk's page is ground truth for free (no hand-labelling);
  2. it retrieves the real pre-rerank top-k for that question and marks the source
     page's chunk relevant -- giving the reranker benchmark real hard negatives.

Run from the repo root (needs OPENAI_API_KEY + Qdrant creds in .env):

    python -m evals.generate_golden --source enterprise_documents_prod --n 150

Costs money (one small LLM call + one embedding + one search per sampled chunk,
~$0.02-0.05 total). Writes evals/golden_set_real.jsonl and evals/rerank_cases_real.json.
"""

import argparse
import json
import random
import time
from pathlib import Path

from qdrant_client import QdrantClient

from enterprise_rag.config import get_settings
from enterprise_rag.services.embeddings import OpenAIEmbeddingService, get_openai_client
from enterprise_rag.services.vector_store import QdrantStore

EVAL_DIR = Path(__file__).resolve().parent
GOLDEN_OUT = EVAL_DIR / "golden_set_real.jsonl"
CASES_OUT = EVAL_DIR / "rerank_cases_real.json"

# Out-of-corpus questions (not in these two software/cloud books) to measure abstention.
OUT_OF_CORPUS = [
    "What is the company's parental leave policy?",
    "What were the third quarter sales figures for the sales team?",
    "What is the recipe for a classic margherita pizza?",
    "Who won the 2022 FIFA World Cup final?",
    "How do I file an expense reimbursement for a business trip?",
    "What are the common side effects of ibuprofen?",
    "What is the capital city of Australia?",
    "How do I change the engine oil in a diesel car?",
    "What is the best way to train for a marathon?",
    "What are the rules of chess en passant?",
]

GEN_SYSTEM = (
    "You write evaluation questions for a document-retrieval system. Given ONE passage "
    "from a technical book, produce a single specific, natural question a reader could "
    "answer using ONLY that passage, without outside knowledge. Avoid vague questions "
    "(not 'what is discussed') and do not copy the passage wording verbatim. "
    'Return ONLY JSON: {"question": "...", "key_fact": "<a distinctive 2-4 word phrase '
    'copied from the passage that a correct answer should contain>"}.'
)


def scroll_chunks(client: QdrantClient, collection: str) -> list[dict]:
    chunks, offset = [], None
    while True:
        points, offset = client.scroll(
            collection, limit=256, offset=offset, with_payload=True, with_vectors=False
        )
        for p in points:
            pl = p.payload or {}
            chunks.append(
                {"filename": pl.get("filename"), "page": pl.get("page_number"), "text": pl.get("text", "")}
            )
        if offset is None:
            return chunks


def gen_question(llm, model: str, text: str, retries: int = 4) -> tuple[str, str]:
    for attempt in range(retries):
        try:
            resp = llm.chat.completions.create(
                model=model, temperature=0.3,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": GEN_SYSTEM},
                          {"role": "user", "content": text[:1500]}],
            )
            data = json.loads(resp.choices[0].message.content or "{}")
            return data.get("question", "").strip(), data.get("key_fact", "").strip()
        except Exception:  # noqa: BLE001 - flaky proxy / malformed JSON: retry then skip
            time.sleep(1.5 * (attempt + 1))
    return "", ""


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate a golden set from real indexed docs.")
    ap.add_argument("--source", default="enterprise_documents_prod", help="Qdrant collection to sample")
    ap.add_argument("--n", type=int, default=150, help="number of answerable questions to generate")
    ap.add_argument("--min-chars", type=int, default=250, help="skip chunks shorter than this")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    s = get_settings()
    client = QdrantClient(url=s.qdrant_url, api_key=s.qdrant_api_key, timeout=60)
    llm = get_openai_client(s.openai_api_key)
    emb = OpenAIEmbeddingService(s)
    store = QdrantStore(s.model_copy(update={"qdrant_collection": args.source}))

    chunks = scroll_chunks(client, args.source)
    rich = [c for c in chunks if c["page"] is not None and len(c["text"]) >= args.min_chars]
    random.seed(args.seed)
    random.shuffle(rich)
    sample = rich[: args.n]
    print(f"scrolled {len(chunks)} chunks | {len(rich)} content-rich | sampling {len(sample)}")

    golden, cases = [], []
    for i, c in enumerate(sample, 1):
        question, key = gen_question(llm, s.chat_model, c["text"])
        if not question:
            continue
        must = [key] if key and key.lower() in c["text"].lower() else []
        golden.append({
            "id": f"r{i:03d}", "question": question, "doc": c["filename"],
            "pages": [c["page"]], "must_include": must, "answerable": True,
        })
        # Real reranker case: pre-rerank top-20, relevant = a chunk on the source page.
        vector = emb.embed([question])[0]
        cands = store.search(vector, 20, None, 0.0)
        rel_idx = next(
            (j for j, rc in enumerate(cands) if rc.filename == c["filename"] and rc.page_number == c["page"]),
            None,
        )
        if rel_idx is not None and len(cands) > 4:
            cases.append({"query": question, "passages": [rc.text for rc in cands], "relevant": rel_idx})
        if i % 25 == 0:
            print(f"  {i}/{len(sample)} done ({len(cases)} rerank cases)")

    for i, q in enumerate(OUT_OF_CORPUS, 1):
        golden.append({"id": f"n{i:02d}", "question": q, "answerable": False})

    GOLDEN_OUT.write_text("\n".join(json.dumps(g) for g in golden) + "\n", encoding="utf-8")
    CASES_OUT.write_text(json.dumps(cases, indent=1), encoding="utf-8")
    answerable = sum(1 for g in golden if g["answerable"])
    print(f"\nwrote {GOLDEN_OUT.name}: {answerable} answerable + {len(OUT_OF_CORPUS)} out-of-corpus")
    print(f"wrote {CASES_OUT.name}: {len(cases)} rerank cases (relevant chunk retrieved in top-20)")


if __name__ == "__main__":
    main()
