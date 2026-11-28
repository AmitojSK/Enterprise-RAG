"""Prometheus metrics, collected in-process and exposed for scraping at /metrics.

Pull-based on purpose: Prometheus scrapes the endpoint, so nothing is pushed on
the request path. Recording a metric is an in-memory counter/histogram update
(microseconds), so this adds no meaningful latency to a query that spends
hundreds of milliseconds to seconds in OpenAI and Qdrant round trips.

Single default registry. That is correct for this deployment, which runs one
uvicorn worker; multiple workers would need prometheus_client's multiprocess
mode (a shared directory and a MultiProcessCollector) so each scrape aggregates
across processes.
"""

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

# --- HTTP-level metrics (recorded by PrometheusMiddleware) ---
# `path` is the route *template* (e.g. /v1/documents/{document_id}), never the
# raw path, so a URL per document ID can't explode label cardinality.
http_requests_total = Counter(
    "http_requests_total",
    "Total HTTP requests handled.",
    ["method", "path", "status"],
)
http_request_duration_seconds = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds.",
    ["method", "path"],
)

# --- RAG-domain metrics (recorded when a query completes) ---
# Token spend is the metric most likely to become a surprise bill; it is read off
# responses the code already holds (see observability.record_token_usage).
rag_tokens_total = Counter(
    "rag_tokens_total",
    "OpenAI tokens consumed by query requests.",
    ["kind"],  # prompt | completion | embedding
)
rag_query_citations = Histogram(
    "rag_query_citations",
    "Citations returned per answered query.",
    buckets=(0, 1, 2, 4, 8, 16),
)
# Rerank calls by backend and outcome. The Cohere reranker is billed per search
# unit rather than per token, so its cost does NOT show up in rag_tokens_total;
# rerank_calls_total{backend="cohere",outcome="ok"} is the count to watch for that
# spend. outcome="fallback" means the backend errored or returned nothing usable
# and the query degraded to the raw vector order.
rerank_calls_total = Counter(
    "rerank_calls_total",
    "Rerank calls by backend and outcome.",
    ["backend", "outcome"],  # backend: llm | cohere ; outcome: ok | fallback
)
# Query-rewrite (multi-query expansion) attempts. outcome="ok" means the model
# returned usable rewrites that were fused into retrieval; outcome="fallback"
# means the rewrite call failed or returned nothing and retrieval used the raw
# single query. Like the LLM reranker, each "ok" also spends chat tokens (counted
# in rag_tokens_total), so watch this alongside token spend when it is enabled.
query_rewrites_total = Counter(
    "query_rewrites_total",
    "Query-rewrite (multi-query) attempts by outcome.",
    ["outcome"],  # ok | fallback
)


def observe_http(method: str, path: str, status: int, duration_seconds: float) -> None:
    """Record one completed HTTP request."""

    http_request_duration_seconds.labels(method, path).observe(duration_seconds)
    http_requests_total.labels(method, path, str(status)).inc()


def observe_query(citation_count: int, tokens: dict[str, int]) -> None:
    """Record the outcome of one answered query: citations and token spend."""

    rag_query_citations.observe(citation_count)
    for kind in ("prompt", "completion", "embedding"):
        rag_tokens_total.labels(kind).inc(tokens.get(kind, 0))


def observe_rerank(backend: str, outcome: str) -> None:
    """Record one rerank attempt.

    ``outcome`` is ``ok`` when the backend ranked the candidates, or ``fallback``
    when it errored / returned nothing usable and the query used the vector order.
    """

    rerank_calls_total.labels(backend, outcome).inc()


def observe_query_rewrite(outcome: str) -> None:
    """Record one query-rewrite attempt.

    ``outcome`` is ``ok`` when the model returned usable rewrites that were fused
    into retrieval, or ``fallback`` when the rewrite call failed / returned nothing
    and retrieval used the raw single query.
    """

    query_rewrites_total.labels(outcome).inc()


def render() -> tuple[bytes, str]:
    """Return the metrics exposition payload and its content type for /metrics."""

    return generate_latest(), CONTENT_TYPE_LATEST
