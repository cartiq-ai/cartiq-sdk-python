"""Trace CartIQ calls with OpenTelemetry via ``http_client`` and ``on_response``.

Run with:
    CARTIQ_API_KEY=... uv run --group otel python examples/otel.py
"""

from __future__ import annotations

import httpx
from opentelemetry import trace
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    ConsoleMetricExporter,
    MetricReader,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor, SpanExporter

from cartiq import CartIQ, CartIQError, ResponseInfo


def main(
    *,
    http_client: httpx.Client | None = None,
    base_url: str | None = None,
    span_exporter: SpanExporter | None = None,
    metric_reader: MetricReader | None = None,
) -> int:
    resource = Resource.create({"service.name": "cartiq-sdk-example"})

    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        SimpleSpanProcessor(span_exporter if span_exporter is not None else ConsoleSpanExporter())
    )
    reader: MetricReader = (
        metric_reader
        if metric_reader is not None
        else PeriodicExportingMetricReader(ConsoleMetricExporter())
    )
    meter_provider = MeterProvider(resource=resource, metric_readers=[reader])

    tracer = tracer_provider.get_tracer("cartiq.examples.otel")
    meter = meter_provider.get_meter("cartiq.examples.otel")
    request_counter = meter.create_counter(
        name="cartiq.requests",
        unit="1",
        description="CartIQ SDK HTTP exchanges observed via on_response.",
    )

    def on_response(info: ResponseInfo) -> None:
        span = trace.get_current_span()
        attrs: dict[str, str | int] = {
            "cartiq.tool": info.tool,
            "cartiq.market": info.market,
            "http.response.status_code": info.status,
            "cartiq.attempt": info.attempt,
        }
        if info.request_id is not None:
            attrs["cartiq.request_id"] = info.request_id
        if info.rate_limit is not None:
            attrs["cartiq.rate_limit.remaining"] = info.rate_limit.remaining

        if span.is_recording():
            span.set_attribute("cartiq.tool", info.tool)
            if info.request_id is not None:
                span.set_attribute("cartiq.request_id", info.request_id)
            span.add_event("cartiq.response", attributes=attrs)

        request_counter.add(
            1,
            attributes={
                "cartiq.tool": info.tool,
                "cartiq.market": info.market,
                "http.response.status_code": info.status,
            },
        )

    owns_http = http_client is None
    http = http_client if http_client is not None else httpx.Client()
    HTTPXClientInstrumentor.instrument_client(http, tracer_provider=tracer_provider)
    try:
        with (
            tracer.start_as_current_span("cartiq.example") as root_span,
            CartIQ(base_url=base_url, http_client=http, on_response=on_response) as cartiq,
        ):
            try:
                grammar = cartiq.describe()
                print("hard facets:", ", ".join(grammar["hard_facets"]))

                result = cartiq.search("usb-c charger 65w", limit=3)
                root_span.set_attribute("cartiq.search.total", result["total"])
                for hit in result["hits"]:
                    print(hit["sku_id"], hit["title"], hit.get("price_minor"))
            except CartIQError as e:
                root_span.record_exception(e)
                print(f"{e.code} ({e.status}, retry: {e.retry}) request {e.request_id}")
                return 1
    finally:
        HTTPXClientInstrumentor.uninstrument_client(http)
        if owns_http:
            http.close()
        tracer_provider.shutdown()
        meter_provider.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
