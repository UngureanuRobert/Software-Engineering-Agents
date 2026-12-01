"""Logging, tracing and metrics endpoints for the API and the workers.

Tracing is OpenTelemetry: spans for API requests, Temporal workflows and activities (Temporal's tracing
interceptor carries the context from the API through the workflow to every activity) and for every model call,
tool call, validation run and sandbox execution. Exported over OTLP when ``ENGINEERING_AGENTS_OTEL_ENDPOINT`` is set;
without it the API calls are no-ops. Metrics are Prometheus: the API serves /metrics, workers serve them on
``ENGINEERING_AGENTS_METRICS_PORT``.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from opentelemetry import trace

from engineering_agents import __version__
from engineering_agents.config import Settings

tracer = trace.get_tracer("engineering-agents", __version__)
_configured: set[str] = set()


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        span = trace.get_current_span().get_span_context()
        data: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        if span.is_valid:
            data["trace_id"] = f"{span.trace_id:032x}"
            data["span_id"] = f"{span.span_id:016x}"
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str)


def configure_logging(settings: Settings) -> None:
    if "logging" in _configured:
        return
    _configured.add("logging")
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        JsonFormatter() if settings.log_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.log_level.upper())
    for noisy in ("httpx", "httpcore", "urllib3", "docker", "kubernetes"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def configure_tracing(settings: Settings, service: str) -> bool:
    """Install the OTLP exporter once per process. Returns whether tracing is exported."""
    if not settings.otel_endpoint or "tracing" in _configured:
        return "tracing" in _configured
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": service, "service.version": __version__, "deployment.environment": settings.env}
        )
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_endpoint, insecure=True)))
    trace.set_tracer_provider(provider)
    _configured.add("tracing")
    return True


def temporal_interceptors(settings: Settings) -> list[Any]:
    if not settings.otel_endpoint:
        return []
    from temporalio.contrib.opentelemetry import TracingInterceptor

    return [TracingInterceptor()]


def start_metrics_server(settings: Settings) -> None:
    if settings.metrics_port and "metrics" not in _configured:
        from prometheus_client import start_http_server

        start_http_server(settings.metrics_port)
        _configured.add("metrics")
