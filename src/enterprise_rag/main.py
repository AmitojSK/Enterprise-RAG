"""FastAPI application factory and operational endpoints."""

import asyncio
import contextlib
import logging
import time

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from enterprise_rag import metrics
from enterprise_rag.api.routes import router
from enterprise_rag.config import get_settings
from enterprise_rag.database import initialize_database
from enterprise_rag.observability import (
    JsonLogFormatter,
    RequestIdLogFilter,
    begin_token_accounting,
    new_request_id,
    request_id_var,
)
from enterprise_rag.services import metrics_push

settings = get_settings()
# One root handler carrying the correlation ID (via RequestIdLogFilter) and one of
# two formats: human-readable text for local dev, or one-JSON-object-per-line for
# aggregators when LOG_FORMAT=json. The filter runs before formatting, so
# `[%(request_id)s]` / the JSON `request_id` field is always populated.
_log_handler = logging.StreamHandler()
if settings.log_format.lower() == "json":
    _log_handler.setFormatter(JsonLogFormatter())
else:
    _log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"))
_log_handler.addFilter(RequestIdLogFilter())
logging.basicConfig(level=settings.log_level, handlers=[_log_handler])


class CorrelationIdMiddleware:
    """Give every request a correlation ID and a fresh token accumulator.

    A pure-ASGI middleware (not ``@app.middleware("http")``) so the ``ContextVar``
    is set in the same task that runs the endpoint, guaranteeing it propagates to
    the endpoint and its downstream service calls. An inbound ``X-Request-ID`` is
    honoured so a correlation ID from an upstream proxy is preserved; the chosen
    ID is echoed back in the response header.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # ASGI middleware receives three things for every request lifecycle event:
        # - scope: metadata about the request (method, path, headers, etc.)
        # - receive: a callable used to read inbound request messages/body chunks
        # - send: a callable used to emit outbound response messages back to the
        #   server
        # Only HTTP requests get correlation tracking; WebSocket or lifespan events
        # are passed straight through without any request-specific state.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Use an incoming X-Request-ID if the caller already supplied one; otherwise
        # create a fresh correlation ID so every log line in this request can be
        # tied back to the same trace.
        incoming = next((v.decode() for k, v in scope["headers"] if k == b"x-request-id"), None)
        request_id = incoming or new_request_id()

        # Store the current request ID in a ContextVar so code deeper in the stack
        # can access it without threading the value through function parameters.
        token = request_id_var.set(request_id)

        # Initialize a fresh token counter for this request before any OpenAI calls
        # happen. This keeps usage accounting scoped to a single HTTP request.
        begin_token_accounting()

        # Wrap send() so the middleware can mutate the HTTP response before it is
        # flushed to the client. This adds the X-Request-ID response header while
        # preserving the original message flow.
        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            # Invoke the next ASGI layer (routing + endpoint logic + downstream
            # service calls). Because request_id_var is set before this call, every
            # nested logger call in the same async task sees the same request ID.
            await self.app(scope, receive, send_with_header)
        finally:
            # Clear the request-scoped state after the response is complete so later
            # requests cannot accidentally reuse the same correlation ID or token
            # accumulator.
            request_id_var.reset(token)


class PrometheusMiddleware:
    """Time every HTTP request and record it for the /metrics endpoint.

    Pure-ASGI so it can read the matched route template from the scope after
    routing. Recording is in-memory, so it adds no request latency. The /metrics
    scrape is skipped so it doesn't count itself.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        status = {"code": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            # The route template (e.g. /v1/documents/{document_id}) keeps label
            # cardinality bounded; unmatched paths (bots, 404s) collapse to one.
            route = scope.get("route")
            path = getattr(route, "path", None) or "unmatched"
            metrics.observe_http(
                scope.get("method", "UNKNOWN"), path, status["code"], time.perf_counter() - start
            )

app = FastAPI(title="Enterprise RAG API", version="0.2.0", description="Public, cited document intelligence API.")
# Keep the allowed origins explicit rather than allowing arbitrary websites to
# call the API. ALLOWED_ORIGINS defaults to Angular's local development server
# and is overridden with the deployed frontend's URL in hosted environments.
allowed_origins = [origin.strip() for origin in settings.allowed_origins.split(",") if origin.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
    # Let the browser read the correlation ID off the response, since the API is
    # a different origin from the static frontend.
    expose_headers=["X-Request-ID"],
)
app.add_middleware(PrometheusMiddleware)
# Added last so it is the outermost middleware: the correlation ID is set before
# anything else (CORS, routing, metrics timing) runs, and stays set for the whole
# response.
app.add_middleware(CorrelationIdMiddleware)
app.include_router(router)


@app.on_event("startup")
def create_local_schema() -> None:
    """Initialize V2 document metadata before accepting API requests."""

    initialize_database()


_metrics_push_task: asyncio.Task[None] | None = None


@app.on_event("startup")
async def start_metrics_push() -> None:
    """Begin pushing metrics to a hosted Prometheus, if configured.

    No-op unless the METRICS_REMOTE_WRITE_* settings are present, so local and
    unconfigured deployments are unaffected. See services/metrics_push.py.
    """

    global _metrics_push_task
    _metrics_push_task = metrics_push.start(settings)


@app.on_event("shutdown")
async def stop_metrics_push() -> None:
    """Cancel the metrics push loop cleanly on shutdown."""

    if _metrics_push_task is not None:
        _metrics_push_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _metrics_push_task


@app.get("/healthz", tags=["Operations"])
def health_check() -> dict[str, str]:
    """Liveness probe: proves that the API process is accepting traffic."""

    return {"status": "ok"}


@app.get("/metrics", tags=["Operations"])
def prometheus_metrics() -> Response:
    """Expose Prometheus metrics for scraping.

    Unauthenticated, like the rest of this demo API. In a real deployment this
    would be bound to an internal network or protected, since it exposes request
    counts and token totals.
    """

    payload, content_type = metrics.render()
    return Response(content=payload, media_type=content_type)
