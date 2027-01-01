"""Push in-process Prometheus metrics to a hosted Prometheus (Grafana Cloud).

Pull-based scraping does not fit the deployed free tier: the API sleeps after
~15 min idle, so an external scraper would either keep it awake 24/7 or collect
gappy, cold-started data. Instead the app pushes its own metrics to a hosted
Prometheus via the remote_write protocol, on a timer, and only while it is awake
and serving traffic. When the instance is idle it sleeps and simply stops
pushing -- there is no traffic to report anyway.

The metrics themselves are unchanged: this reads the same default registry that
/metrics exposes (metrics.py), so every series name/label matches the pull
endpoint and the Grafana dashboard works against either.

Opt-in and fail-safe:
  * Starts only when the three METRICS_REMOTE_WRITE_* settings are all present
    (``is_configured``); otherwise it is a no-op and the app is unchanged.
  * A push error is logged at WARNING and the loop continues -- telemetry never
    crashes the app or blocks a request (the blocking HTTP send runs in a thread).
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import socket
import time
from typing import Any

from prometheus_client import REGISTRY

from enterprise_rag.config import Settings

logger = logging.getLogger(__name__)

# prometheus_client emits a `*_created` gauge alongside every counter/histogram
# (the series' creation timestamp). It is noise for remote storage, so skip it.
_SKIP_SUFFIXES = ("_created",)


def _collect_series(now_ms: int) -> list[dict[str, Any]]:
    """Snapshot the default registry as remote_write series at ``now_ms``."""

    series: list[dict[str, Any]] = []
    for metric in REGISTRY.collect():
        for sample in metric.samples:
            if sample.name.endswith(_SKIP_SUFFIXES):
                continue
            value = sample.value
            if math.isnan(value):  # nothing to report
                continue
            series.append(
                {
                    "metric": {"__name__": sample.name, **sample.labels},
                    "values": [value],
                    "timestamps": [now_ms],
                }
            )
    return series


def push_once(writer: Any, *, instance: str) -> int:
    """Collect the current registry and remote-write it. Returns series count."""

    now_ms = int(time.time() * 1000)
    series = _collect_series(now_ms)
    # Tag every series so Grafana can tell this app apart from anything else
    # writing to the same Prometheus. setdefault: never clobber a real label.
    for item in series:
        item["metric"].setdefault("job", "enterprise-rag-api")
        item["metric"].setdefault("instance", instance)
    if series:
        writer.send(series)
    return len(series)


def is_configured(settings: Settings) -> bool:
    """True when the URL, username and API token are all set."""

    return bool(
        settings.metrics_remote_write_url
        and settings.metrics_remote_write_username
        and settings.metrics_remote_write_api_key
    )


async def _run(settings: Settings) -> None:
    try:
        from prometheus_remote_writer import RemoteWriter  # lazy: optional dependency
    except ImportError:
        logger.warning("prometheus-remote-writer not installed; metrics push disabled")
        return

    writer = RemoteWriter(
        url=settings.metrics_remote_write_url,
        auth={
            "username": settings.metrics_remote_write_username,
            "password": settings.metrics_remote_write_api_key,
        },
        timeout=10,
    )
    interval = max(5, settings.metrics_push_interval_seconds)
    instance = os.environ.get("RENDER_INSTANCE_ID") or socket.gethostname()
    logger.info("Metrics remote-write push started (every %ss, instance=%s)", interval, instance)
    while True:
        try:
            count = await asyncio.to_thread(push_once, writer, instance=instance)
            logger.debug("Pushed %d metric series to remote write", count)
        except asyncio.CancelledError:
            logger.info("Metrics remote-write push stopped")
            raise
        except Exception:
            # Telemetry must never crash the app: log and keep the loop running.
            logger.warning("Metrics remote-write push failed; will retry", exc_info=True)
        await asyncio.sleep(interval)


def start(settings: Settings) -> asyncio.Task[None] | None:
    """Start the background push loop if configured; otherwise return None."""

    if not is_configured(settings):
        logger.info("Metrics remote-write not configured; push disabled")
        return None
    return asyncio.create_task(_run(settings), name="metrics-remote-write")
