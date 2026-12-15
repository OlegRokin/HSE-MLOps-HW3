from __future__ import annotations

import logging
import os
from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

logger = logging.getLogger(__name__)


def configure_telemetry(app: Any) -> None:
    """Configure FastAPI tracing and export spans to Jaeger using OTLP/HTTP."""
    if getattr(app.state, "otel_provider", None) is not None:
        return

    endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if not endpoint:
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        if not endpoint:
            app.state.otel_status = "disabled"
            logger.warning("OpenTelemetry endpoint is not configured")
            return
        endpoint = endpoint.rstrip("/")
        if not endpoint.endswith("/v1/traces"):
            endpoint += "/v1/traces"

    provider = TracerProvider(
        resource=Resource.create({
            "service.name": os.getenv("OTEL_SERVICE_NAME", "nimbusdesk-agent-api"),
            "service.version": "0.3.0",
        })
    )
    exporter = OTLPSpanExporter(endpoint=endpoint, timeout=5)
    provider.add_span_processor(BatchSpanProcessor(exporter))

    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)

    app.state.otel_provider = provider
    app.state.otel_status = "enabled"
    logger.info("OpenTelemetry enabled: endpoint=%s", endpoint)


def shutdown_telemetry(app: Any) -> None:
    """Flush and shut down the exporter gracefully."""
    provider = getattr(app.state, "otel_provider", None)
    if provider is not None:
        try:
            provider.force_flush(timeout_millis=5000)
        finally:
            provider.shutdown()
            app.state.otel_provider = None
