"""Exercise the examples with real SDK clients and an offline HTTP transport."""

import asyncio

import httpx
import pytest
from examples import async_compare, quickstart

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
