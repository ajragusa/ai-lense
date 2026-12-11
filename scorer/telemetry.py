import os

from scorer.server import Metrics, NoopTracer

_providers = []


def _install(tracer):
    from scorer.spans import install

    install(tracer)


def build_telemetry():
    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
    except ImportError:
        tracer = NoopTracer()
        _install(tracer)
        return tracer, Metrics()

    resource = Resource.create({"service.name": "ai-lens-scorer"})
    provider = TracerProvider(resource=resource)
    _providers.append(provider)
    traces = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.environ.get(
        "OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    metrics_endpoint = os.environ.get(
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"
    ) or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    meter = None
    if traces:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    if metrics_endpoint:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

        reader = PeriodicExportingMetricReader(OTLPMetricExporter())
        meter_provider = MeterProvider(resource=resource, metric_readers=[reader])
        _providers.append(meter_provider)
        meter = meter_provider.get_meter("ai-lens-scorer")
    tracer = provider.get_tracer("ai-lens-scorer")
    _install(tracer)
    return tracer, Metrics(meter)


def flush():
    ok = True
    for provider in list(_providers):
        force = getattr(provider, "force_flush", None)
        if force is None:
            continue
        if force() is False:
            ok = False
    return ok


def shutdown():
    while _providers:
        provider = _providers.pop()
        close = getattr(provider, "shutdown", None)
        if close is not None:
            close()
