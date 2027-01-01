# Observability — live-app dashboard (Grafana Cloud)

The deployed API exposes Prometheus metrics at `/metrics`, but the Render free
tier **sleeps after ~15 min idle**, so pull-based scraping is impractical (a
scraper would either keep it awake or collect gappy data). Instead the app
**pushes** its own metrics to a hosted Prometheus (Grafana Cloud) via the
`remote_write` protocol — on a timer, and only while it is awake and serving
traffic. When idle, the instance sleeps and simply stops pushing.

- Pusher: [`src/enterprise_rag/services/metrics_push.py`](../src/enterprise_rag/services/metrics_push.py)
- Metrics: [`src/enterprise_rag/metrics.py`](../src/enterprise_rag/metrics.py)
- Dashboard: [`enterprise-rag-dashboard.json`](enterprise-rag-dashboard.json)

## 1. Create a free Grafana Cloud stack

Sign up at <https://grafana.com/> and create a stack. Open the stack's
**Prometheus** details to find its **remote-write endpoint** and generate a
token:

| Setting | Where it comes from |
|---|---|
| `METRICS_REMOTE_WRITE_URL` | Prometheus → *Sending metrics* → the remote-write URL (ends in `/api/prom/push`) |
| `METRICS_REMOTE_WRITE_USERNAME` | the numeric **instance / user ID** shown next to that URL |
| `METRICS_REMOTE_WRITE_API_KEY` | a **Grafana Cloud access-policy token** with the `metrics:write` scope (create under *Access Policies*) |

The URL and username are not secret; the **token is** — set it only in the
Render dashboard / local `.env`, never commit it.

## 2. Set the env vars

On the Render **API service** (Environment tab), add:

```
METRICS_REMOTE_WRITE_URL=https://prometheus-prod-xx-prod-REGION.grafana.net/api/prom/push
METRICS_REMOTE_WRITE_USERNAME=1234567
METRICS_REMOTE_WRITE_API_KEY=<access-policy token>
# optional, defaults to 30
METRICS_PUSH_INTERVAL_SECONDS=30
```

Locally, the same three variables go in `.env`. If any is blank the pusher never
starts and the app is unchanged (`metrics_push.is_configured`). Redeploy; the
log line `Metrics remote-write push started` confirms it is active.

## 3. Import the dashboard

In Grafana Cloud: **Dashboards → New → Import → Upload JSON file →**
`enterprise-rag-dashboard.json`, then pick your Prometheus data source when
prompted (the dashboard uses a `datasource` template variable, so it is not tied
to any one stack).

Panels: request rate, 5xx error rate, p95 latency, **rerank fallback rate** (the
key retrieval-health signal — Cohere degrading to vector order), request rate by
status, p50/p95/p99 latency, token spend by kind, rerank calls by backend/outcome,
avg citations per query, and query rewrites by outcome.

## Notes

- **Data appears only while the app is awake.** Hit the live URL (or `/healthz`)
  to wake it, run a few queries, and the series fill in. Gaps during sleep are
  expected and correct.
- **Counters reset on each redeploy** (metrics are in-process). `rate()` is
  reset-aware, so the dashboard handles this; absolute counters restart at zero.
- Series names/labels are identical to the `/metrics` pull endpoint, so the same
  dashboard works against a local Prometheus too if you ever scrape instead.
