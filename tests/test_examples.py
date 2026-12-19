"""Exercise the examples with real SDK clients and an offline HTTP transport."""

import asyncio

import httpx
import pytest
from examples import async_compare, otel, quickstart
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from cartiq import AsyncCartIQ, CartIQ
from cartiq.types import Compare, Describe, Offers, Product, SearchResponse

from .conftest import BASE, Recorder, reply


def test_quickstart(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    grammar = Describe(
        version=1,
        filters=[],
        filterable=[],
        sortable=[],
        tools=[],
        hard_facets=["connector"],
        soft_facets=[],
        unavailable=[],
        notes=[],
    )
    results = SearchResponse(
        hits=[
            {"sku_id": "c65", "title": "Charger", "price_minor": 2500, "score": 1.0, "facets": []}
        ],
        total=1,
        examined=1,
        facet_coverage=[],
        exhaustive=True,
        rejected_filters=[],
    )
    offers = Offers(
        sku_id="c65",
        price_currency="SGD",
        cheapest=2500,
        unquoted=0,
        note="",
        offers=[
            {
                "price_minor": 2500,
                "shipping_minor": 0,
                "delivered_minor": 2500,
                "in_stock": True,
                "verified_secs_ago": 10,
            }
        ],
    )
    recorder = Recorder(reply(grammar), reply(results), reply(offers))
    with httpx.Client(transport=httpx.MockTransport(recorder)) as http:
        client = CartIQ(base_url=BASE, http_client=http)
        monkeypatch.setattr(quickstart, "CartIQ", lambda: client)
        assert quickstart.main() == 0

    describe, search, prices = recorder.requests
    assert describe.url.path.endswith("/describe")
    assert search.url.path.endswith("/search")
    assert search.url.params["q"] == "usb-c charger 65w"
    assert prices.url.path.endswith("/offers")
    assert prices.url.params["sku_id"] == "c65"
    output = capsys.readouterr().out
    assert "connector" in output
    assert "c65 Charger 2500" in output
    assert "cheapest: 2500 SGD" in output


def test_async_compare(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    products = {"a": "White mug", "b": "Blue mug"}
    table = Compare(
        comparison={
            "subjects": [{"sku_id": sku, "title": title} for sku, title in products.items()],
            "rows": [
                {
                    "facet": "color",
                    "kind": "Categorical",
                    "role": "Hard",
                    "cells": [
                        {"values": ["white"], "unaligned": []},
                        {"values": ["blue"], "unaligned": []},
                    ],
                    "differs": True,
                    "missing": [],
                }
            ],
            "differences": ["color"],
            "incomplete": [],
            "undeclared": [],
            "facet_coverage": [],
            "unaligned_keys": [],
        },
        not_in_this_epoch=[],
    )

    # Product and comparison requests can arrive in either order.
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/product"):
            sku = request.url.params["sku_id"]
            return reply(Product(sku_id=sku, title=products[sku], facets=[], images=[]))
        assert request.url.path.endswith("/compare")
        assert request.url.params.get_list("sku_ids") == list(products)
        return reply(table)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            client = AsyncCartIQ(base_url=BASE, http_client=http)
            monkeypatch.setattr(async_compare, "AsyncCartIQ", lambda: client)
            await async_compare.main(list(products))

    asyncio.run(run())
    output = capsys.readouterr().out
    assert "a White mug" in output
    assert "b Blue mug" in output
    assert "color" in output


def test_otel(capsys: pytest.CaptureFixture[str]) -> None:
    grammar = Describe(
        version=1,
        filters=[],
        filterable=[],
        sortable=[],
        tools=[],
        hard_facets=["connector"],
        soft_facets=[],
        unavailable=[],
        notes=[],
    )
    results = SearchResponse(
        hits=[
            {"sku_id": "c65", "title": "Charger", "price_minor": 2500, "score": 1.0, "facets": []}
        ],
        total=1,
        examined=1,
        facet_coverage=[],
        exhaustive=True,
        rejected_filters=[],
    )
    recorder = Recorder(
        reply(grammar, headers={"x-request-id": "req-describe-1"}),
        reply(results, headers={"x-request-id": "req-search-2"}),
    )
    span_exporter = InMemorySpanExporter()
    metric_reader = InMemoryMetricReader()

    with httpx.Client(transport=httpx.MockTransport(recorder)) as http:
        code = otel.main(
            http_client=http,
            base_url=BASE,
            span_exporter=span_exporter,
            metric_reader=metric_reader,
        )

    assert code == 0
    output = capsys.readouterr().out
    assert "connector" in output
    assert "c65 Charger 2500" in output

    spans = span_exporter.get_finished_spans()
    span_names = [s.name for s in spans]
    assert "cartiq.example" in span_names
    # HTTPXClientInstrumentor creates child HTTP spans for describe and search.
    assert len(spans) >= 3

    root = next(s for s in spans if s.name == "cartiq.example")
    response_events = [ev for ev in root.events if ev.name == "cartiq.response"]
    assert len(response_events) == 2
    tools_seen = [ev.attributes["cartiq.tool"] for ev in response_events if ev.attributes]
    req_ids_seen = [ev.attributes["cartiq.request_id"] for ev in response_events if ev.attributes]
    assert tools_seen == ["describe", "search"]
    assert req_ids_seen == ["req-describe-1", "req-search-2"]

    metrics_data = metric_reader.get_metrics_data()
    assert metrics_data is not None
    metric_names = [
        m.name
        for rm in metrics_data.resource_metrics
        for sm in rm.scope_metrics
        for m in sm.metrics
    ]
    assert "cartiq.requests" in metric_names
