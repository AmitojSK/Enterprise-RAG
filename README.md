# Enterprise RAG

A production-minded Retrieval-Augmented Generation service. Upload documents, index them as vector embeddings, and ask grounded questions that answer **only** from the retrieved text — with inspectable citations, token-by-token streaming, and a deployed multi-cloud footprint.

**[▶ Watch the 100-second demo →](https://youtu.be/IUU4LF7NDNU)** · [Live demo](https://enterprise-rag-static-site.onrender.com) · [API docs](https://enterprise-rag-zkot.onrender.com/docs) · [Deployment guide](DEPLOYMENT.md)

[![Watch the Enterprise RAG demo](docs/demo-thumbnail.png)](https://youtu.be/IUU4LF7NDNU)

<!-- Demo: clickable thumbnail (docs/demo-thumbnail.png) → unlisted YouTube video. To reuse on another project, drop in a thumbnail image and swap the video link; raw video files stay gitignored. -->

*▶️ A 100-second walkthrough: upload a document, ask a question, and watch the grounded, cited answer stream in beside the source PDF.*

> The API runs on a free tier that sleeps after 15 minutes idle. The first request
> may take 50–90 seconds while it wakes; the page itself loads instantly, so it can
> look like it has hung. Warm it first with
> [`/healthz`](https://enterprise-rag-zkot.onrender.com/healthz).
>
> The demo is intentionally unauthenticated and the document library is shared —
> please don't upload anything confidential.

---

## What it does

```mermaid
flowchart LR
  U[Document] --> P[Extract & chunk]
  P --> E[Embed]
  E --> Q[(Qdrant)]
  P --> M[(Postgres<br/>metadata)]
  QU[Question] --> QE[Embed query]
  QE --> Q
  Q --> R[Rerank<br/>LLM or cross-encoder]
  R --> A[Answer + citations]
```

Retrieval is deliberately conservative: candidates are pulled by cosine similarity, filtered by a score threshold, reranked (a fast LLM judge by default, or a Cohere cross-encoder via `RERANKER=cohere`), and only then passed to the answering model as **evidence rather than instructions**. If nothing clears the threshold, the service says so instead of inventing an answer.

## Features

- **Grounded answers with citations** — every response is traceable to a filename and page, and the model answers *only* from retrieved text (or abstains)
- **In-app source viewer** — the original PDF renders beside the answer; clicking a citation jumps the viewer to that page. Originals are stored in Cloudflare R2 and proxied through the API
- **Scoped retrieval** — ask across the whole library or restrict to a single open document (a `This document / All documents` toggle)
- **Query rewriting (optional, measurable)** — `QUERY_REWRITE=multi` rephrases the question into several diverse search queries, searches each, and fuses the results with **Reciprocal Rank Fusion** before reranking, lifting recall when the question's wording differs from the source text. Off by default; falls back to the raw query on any failure, and the harness [measures the gain](docs/evaluation.md#results) (a small, honest +1–2pp on a source-aligned set)
- **Reranking (pluggable & benchmarked)** — retrieves `TOP_K` candidates, keeps the best `RERANK_K`; LLM-as-judge by default, swappable to a **Cohere cross-encoder** via `RERANKER`. On a [146-case benchmark](docs/evaluation.md#results) over the real docs the cross-encoder wins — **+13pp hit@1** (0.70 → 0.83), recall@3 0.97, ~17% faster — and runs in production
- **Score-threshold filtering + abstention** — weak matches never reach the model, and the service says "I couldn't find it" rather than inventing an answer
- **Prompt-injection defense in depth** — a boundary input filter, plus a system prompt and fenced, untrusted-labelled excerpts that defend against *indirect* (document-embedded) injection; pinned by an adversarial test suite
- **Observability built in** — Prometheus `/metrics`, request correlation IDs on every log line, structured JSON logs, and per-request token/cost tracking
- **Evaluated & gated** — a versioned golden-set eval (recall@k, MRR, LLM-judged faithfulness, abstention) that runs as a `--gate` CI check so a retrieval/prompt regression fails the build
- **SSE streaming** — tokens arrive as they're generated, citations as a final event
- **Content-hash deduplication** — re-uploading the same bytes re-indexes rather than duplicating; a renamed file is not new work
- **Idempotent vector writes** — deterministic point IDs (UUIDv5) mean a retried upsert updates rather than duplicates
- **Asynchronous ingestion** — Celery workers index large documents outside the request cycle, with the API falling back to synchronous ingestion when no broker is configured
- **Graceful degradation** — a vector-store outage returns `503`, not a `500`

## Tech stack

| Layer | Technology |
|---|---|
| **API** | Python 3.12, FastAPI, Uvicorn, Pydantic v2 |
| **LLM & embeddings** | OpenAI `gpt-4o-mini`, `text-embedding-3-small` |
| **Reranking** | OpenAI LLM-as-judge (default) or Cohere Rerank `rerank-v3.5` (cross-encoder) |
| **Vector store** | Qdrant (cosine similarity, payload-indexed filtering) |
| **Relational store** | PostgreSQL 16 + SQLAlchemy 2.x |
| **Object storage** | Cloudflare R2 (S3-compatible) for original uploaded files |
| **Task queue** | Celery 5.x, Redis broker |
| **Frontend** | Angular 22, TypeScript 6, SCSS, pdf.js |
| **Document parsing** | pypdf, python-docx |
| **Observability** | Prometheus (`prometheus-client`), structured logging |
| **Infrastructure** | Docker, Docker Compose, Nginx, Caddy |
| **CI/CD** | GitHub Actions (lint, tests, builds; eval gate), Render auto-deploy |
| **Quality** | pytest, httpx, Ruff |

## Deployment

The live deployment spans three providers, split along one line: **whatever sits in the hot path of a question stays next to the API; everything else can be remote.**

```mermaid
flowchart TB
  B[Browser] --> S[Static Site<br/>Render CDN]
  B --> A[FastAPI<br/>Render · Frankfurt]
  A -->|every question| Q[(Qdrant Cloud<br/>eu-central-1)]
  A -->|every question| O[OpenAI API]
  A -->|reranking| C[Cohere Rerank]
  A -.->|uploads and listing only| P[(PostgreSQL + TLS<br/>self-hosted VPS)]
  A -.->|source files| R[(Cloudflare R2<br/>object storage)]
```

| Component | Host | Rationale |
|---|---|---|
| Frontend | Render Static Site | Consumes zero instance-hours and never sleeps |
| API | Render Web Service (Docker), Frankfurt | Co-located with Qdrant, which every query hits |
| Vectors | Qdrant Cloud, `eu-central-1` | Managed, and in the latency-critical path |
| Metadata | PostgreSQL on a self-hosted VPS | Render's free database is deleted after 30 days; this one isn't |
| Original files | Cloudflare R2 (S3-compatible) | Render's disk is ephemeral; blobs don't belong in Postgres; R2 has zero egress fees |
| Reranking | Cohere Rerank API | Hosted cross-encoder — quality without self-hosting a model |
| LLM | OpenAI | — |

**Why Postgres is remote but Qdrant is not.** The `/v1/query` endpoints take no database dependency at all — answering a question touches only Qdrant and OpenAI. Postgres is read and written solely by document CRUD, which is infrequent and tolerant of a cross-network hop. That asymmetry is what makes a free, permanent deployment possible without putting latency in front of users.

Notable hardening in the deployed configuration:

- Postgres accepts **TLS-only** connections and its firewall is scoped to Render's published egress ranges rather than the open internet
- The container binds the platform-assigned `$PORT` and `exec`s the server as PID 1, so it receives `SIGTERM` and shuts down gracefully on redeploy
- Managed `postgres://` URLs are normalized to psycopg 3 at startup, preserving query parameters such as `sslmode`
- CORS origins are environment-driven, since the static frontend is a separate origin from the API

Full step-by-step instructions, including the trade-offs and the failure modes worth knowing about, are in **[DEPLOYMENT.md](DEPLOYMENT.md)**. To run the entire stack on a single server instead — no cold starts, Celery worker included — see **[docs/self-hosting.md](docs/self-hosting.md)**.

### Known limitations of the free-tier demo

| Limitation | Consequence |
|---|---|
| API sleeps after 15 min idle | 50–90 s cold start on the first request |
| No background worker on Render's free tier | Ingestion runs inside the request; uploads capped at 20 MB |
| Free Qdrant clusters suspend when idle | Retrieval fails with `503` until reactivated; a weekly keep-alive mitigates it |
| No authentication | Anyone can upload, query, and delete — deliberate for a demo, unsuitable for real data |

## Quick start

### Docker Compose

```bash
cp .env.example .env      # add your OPENAI_API_KEY
docker compose up --build
```

Open <http://localhost:4200>. Nginx proxies `/v1/` to the API, so the browser sees a single origin and CORS never applies. This stack includes Postgres, Qdrant, Redis, and the Celery worker — the full asynchronous ingestion path.

### Local development

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e '.[dev]'
cp .env.example .env
docker compose up -d qdrant postgres redis
uvicorn enterprise_rag.main:app --reload
```

```bash
cd web && npm install && npm start
```

## API

Interactive OpenAPI docs are at [`/docs`](https://enterprise-rag-zkot.onrender.com/docs).

```bash
# Upload a document (.pdf, .docx, .txt, .md)
curl -X POST http://127.0.0.1:8000/v1/documents -F "file=@policy.pdf"

# Ask a grounded question
curl -X POST http://127.0.0.1:8000/v1/query \
  -H "Content-Type: application/json" \
  -d '{"question":"What is the retention policy?"}'

# Stream the answer token by token
curl -X POST http://127.0.0.1:8000/v1/query/stream \
  -H "Content-Type: application/json" \
  -d '{"question":"What is the retention policy?"}'

# List, inspect, delete
curl http://127.0.0.1:8000/v1/documents
curl http://127.0.0.1:8000/v1/documents/{id}
curl -X DELETE http://127.0.0.1:8000/v1/documents/{id}
```

An upload returns `201` immediately with status `processing` when a Celery broker is configured, and the frontend polls until the document reports `indexed`.

## Testing, evaluation & CI

```bash
pytest                 # 44 offline tests (no API keys needed — expensive paths are mocked at seams)
ruff check src tests
```

The suite covers pure logic (chunking, metrics, point-ID determinism), the HTTP contract (via `TestClient` + SQLite), the reranker dispatch and its fallbacks, and an **adversarial / red-team** set that verifies the injection guardrails fail closed.

**Retrieval quality is evaluated separately** in [`evals/`](evals/) — a versioned golden set scored for recall@k, MRR (pre- and post-rerank), LLM-judged faithfulness and relevance, and abstention on out-of-corpus questions, all against an isolated Qdrant collection. `python -m evals.run_eval --gate` turns it into a pass/fail regression gate.

```bash
python -m evals.run_eval --reindex          # recall@k, MRR, faithfulness, abstention
python -m evals.run_eval --gate             # exit non-zero if metrics drop below thresholds
python -m evals.rerank_benchmark            # LLM-judge vs Cohere cross-encoder head-to-head
```

**CI** ([`.github/workflows/`](.github/workflows)) runs lint + the full offline test suite + Docker and frontend builds on every push/PR (no secrets); a separate manual workflow runs the paid eval gate. Render deploys only **after CI checks pass**.

## Project structure

```
src/enterprise_rag/
  api/routes.py            HTTP endpoints
  services/
    rag.py                 Retrieval, reranking (LLM / Cohere), answer generation
    vector_store.py        Qdrant repository with retry and idempotent writes
    embeddings.py          OpenAI embedding client
    object_store.py        Cloudflare R2 (S3) client for original files
    chunking.py            Page-aware text chunking
    document_loader.py     PDF / DOCX / text extraction
    audit.py               Privacy-conscious audit logging (metadata only)
    tasks.py               Celery background ingestion
  security.py              Boundary prompt-injection filter
  observability.py         Correlation IDs, token accounting, JSON log formatter
  metrics.py               Prometheus metrics (/metrics)
  config.py                Environment-validated settings
  database.py              SQLAlchemy engine and URL normalization
web/                       Angular frontend (chat + pdf.js source viewer)
evals/                     Golden-set evaluation, regression gate, reranker benchmark
.github/workflows/         CI (lint + tests + builds) and the manual eval gate
deploy/vps-postgres.yml    TLS-enabled Postgres for a self-hosted database
docker-compose.yml         Local development stack
docker-compose.prod.yml    Single-server production stack
tests/                     pytest suite (unit, integration, adversarial)
```

## Documentation

- **[Deployment guide](DEPLOYMENT.md)** — the live multi-cloud setup, step by step
- **[Self-hosting](docs/self-hosting.md)** — the whole stack on one server
- [Architecture](docs/architecture.md)
- [Sequence diagrams](docs/sequence-diagrams.md)
- [Evaluation](docs/evaluation.md) — method **and [measured results](docs/evaluation.md#results)** · [evals/ harness & reranker benchmark](evals/)
- [Production readiness](docs/production-readiness.md)

## Before using this with real data

This project is a public demo and is explicit about it. Prior to handling anything confidential:

- Add authentication and per-user authorization — the library is currently shared and world-writable
- Move secrets into a managed secret store; never commit `.env`
- Enforce rate limits and request-size caps at the edge
- Replace `create_all` with managed migrations (Alembic)
- Issue a CA-signed certificate for Postgres — the deployed one is self-signed, which stops passive interception but not an active man-in-the-middle
- Configure backups and monitoring for both Qdrant and Postgres
- Expand the golden set and make the `--gate` eval a required check (it exists; wire the paid eval job into CI with secrets and a larger, human-verified set)
- Add PII detection/redaction before indexing confidential documents
