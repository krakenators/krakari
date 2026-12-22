"""Cluster-internal Prometheus metrics router (`GET /metrics`).

SECURITY NOTE:
`/metrics` is intended solely for in-cluster Prometheus scraping over the
ClusterIP Service (`family-brain-api.family-rag.svc.cluster.local:8000`) via
a Kubernetes `ServiceMonitor`. Never expose `/metrics` publicly on Traefik
Ingress without explicit internal IP allowlisting / auth.
"""

from __future__ import annotations

from fastapi import APIRouter, Response

from app.observability import PROMETHEUS_CONTENT_TYPE, render_prometheus_metrics

router = APIRouter(tags=["observability"])


@router.get("/metrics", include_in_schema=False)
def prometheus_metrics() -> Response:
    return Response(
        content=render_prometheus_metrics(),
        media_type=PROMETHEUS_CONTENT_TYPE,
        headers={"Cache-Control": "no-store"},
    )
