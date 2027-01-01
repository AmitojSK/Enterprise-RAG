"""Offline tests for the Grafana Cloud metrics pusher (no network)."""

from __future__ import annotations

from enterprise_rag import metrics
from enterprise_rag.config import Settings
from enterprise_rag.services import metrics_push


def _settings(**overrides: object) -> Settings:
    base = {
        "metrics_remote_write_url": "",
        "metrics_remote_write_username": "",
        "metrics_remote_write_api_key": "",
    }
    base.update(overrides)
    return Settings(**base)


def test_is_configured_requires_all_three() -> None:
    assert metrics_push.is_configured(_settings()) is False
    assert (
        metrics_push.is_configured(
            _settings(metrics_remote_write_url="https://x/api/prom/push")
        )
        is False
    )
    assert (
        metrics_push.is_configured(
            _settings(
                metrics_remote_write_url="https://x/api/prom/push",
                metrics_remote_write_username="123",
                metrics_remote_write_api_key="token",
            )
        )
        is True
    )


def test_start_returns_none_when_unconfigured() -> None:
    # No event loop / no network needed: it short-circuits before creating a task.
    assert metrics_push.start(_settings()) is None


def test_collect_series_shape_and_timestamp() -> None:
    series = metrics_push._collect_series(1_700_000_000_000)
    assert series, "registry should expose at least the default/process metrics"
    for item in series:
        assert set(item) == {"metric", "values", "timestamps"}
        assert "__name__" in item["metric"]
        assert item["timestamps"] == [1_700_000_000_000]
        assert len(item["values"]) == 1
        # `*_created` bookkeeping series are filtered out.
        assert not item["metric"]["__name__"].endswith("_created")


def test_push_once_sends_recorded_metrics_with_tags() -> None:
    # Record one rerank fallback, then confirm it reaches the (fake) writer.
    metrics.observe_rerank("cohere", "fallback")
    sent: list[list[dict[str, object]]] = []

    class _FakeWriter:
        def send(self, data: list[dict[str, object]]) -> None:
            sent.append(data)

    count = metrics_push.push_once(_FakeWriter(), instance="test-host")
    assert count > 0
    assert len(sent) == 1
    names = {s["metric"]["__name__"] for s in sent[0]}
    assert "rerank_calls_total" in names
    # Every series is tagged with a stable job + instance.
    for s in sent[0]:
        assert s["metric"]["job"] == "enterprise-rag-api"
        assert s["metric"]["instance"] == "test-host"
