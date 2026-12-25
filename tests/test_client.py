from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest

from cartiq import DEFAULT_BASE_URL, AsyncCartIQ, CartIQ, ResponseInfo, __version__, encode_params

from .conftest import BASE, Recorder, make, make_async, reply


def test_calls_the_tool_path_with_get() -> None:
    rec = Recorder()
    make(rec).product("sku-1")
    req = rec.last
    assert req.method == "GET"
    assert str(req.url) == f"{BASE}/markets/sg/v1/product?sku_id=sku-1"


def test_sends_bearer_key_and_accept() -> None:
    rec = Recorder()
    make(rec, api_key="k_123").describe()
    assert rec.last.headers["authorization"] == "Bearer k_123"
    assert rec.last.headers["accept"] == "application/json"
    assert rec.last.headers["user-agent"] == f"cartiq-sdk-python/{__version__}"


def test_no_authorization_without_a_key() -> None:
    rec = Recorder()
    CartIQ(base_url=BASE, http_client=httpx.Client(transport=httpx.MockTransport(rec))).describe()
    assert "authorization" not in rec.last.headers


def test_lists_are_repeated_keys_and_none_is_dropped() -> None:
    rec = Recorder()
    make(rec).search(
        "usb c charger",
        facets=["connector=usb-c", "wattage=65w"],
        filters=["price_minor<=5000"],
        in_stock=True,
        limit=5,
        region=None,
    )
    params = rec.last.url.params
    assert params["q"] == "usb c charger"
    assert params.get_list("facets") == ["connector=usb-c", "wattage=65w"]
    assert params.get_list("filters") == ["price_minor<=5000"]
    assert params["in_stock"] == "true"
    assert params["limit"] == "5"
    assert "region" not in params


def test_compare_sends_repeated_sku_ids() -> None:
    rec = Recorder()
    make(rec).compare(["a", "b", "c"])
    assert rec.last.url.query == b"sku_ids=a&sku_ids=b&sku_ids=c"


def test_encode_params() -> None:
    assert encode_params(None) == []
    assert encode_params({"a": False, "b": 0, "c": None, "e": ["x y", 1], "f": "str"}) == [
        ("a", "false"),
        ("b", "0"),
        ("e", "x y"),
        ("e", "1"),
        ("f", "str"),
    ]


def test_request_id_and_extra_headers() -> None:
    rec = Recorder()
    make(rec, headers={"x-app": "demo"}).describe(request_options={"request_id": "req-42"})
    assert rec.last.headers["x-request-id"] == "req-42"
    assert rec.last.headers["x-app"] == "demo"


@pytest.mark.parametrize("request_id", ["abc-123_x.y", "a" * 64])
def test_valid_request_ids_are_sent(request_id: str) -> None:
    rec = Recorder()
    make(rec).describe(request_options={"request_id": request_id})
    assert rec.last.headers["x-request-id"] == request_id


@pytest.mark.parametrize("request_id", ["", "has space", "a\nb", "a" * 65])
def test_invalid_request_ids_raise_before_request(request_id: str) -> None:
    rec = Recorder()
    with pytest.raises(ValueError, match="request_id must be 1-64 characters"):
        make(rec).describe(request_options={"request_id": request_id})
    assert rec.requests == []


def test_base_url_trailing_slash_and_market_encoding() -> None:
    rec = Recorder()
    make(rec, base_url=BASE + "/", market="a/b").describe()
    assert rec.last.url.raw_path == b"/markets/a%2Fb/v1/describe"


def test_returns_parsed_body() -> None:
    body = {"sku_id": "s", "title": "T", "facets": [], "images": []}
    assert make(Recorder(reply(body))).product("s") == body


def test_defaults() -> None:
    c = CartIQ()
    assert c.base_url == DEFAULT_BASE_URL == "https://serve.cartiq.net"
    assert c.jurisdiction == "sg"
    c.close()


def test_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARTIQ_API_KEY", "env-key")
    monkeypatch.setenv("CARTIQ_MARKET", "jp")
    monkeypatch.setenv("CARTIQ_API_URL", "https://env.example.com")
    rec = Recorder()
    CartIQ(http_client=httpx.Client(transport=httpx.MockTransport(rec))).describe()
    assert str(rec.last.url) == "https://env.example.com/markets/jp/v1/describe"
    assert rec.last.headers["authorization"] == "Bearer env-key"


def test_explicit_options_win_over_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARTIQ_MARKET", "jp")
    assert CartIQ(market="us").jurisdiction == "us"


def test_market_scopes_a_copy() -> None:
    rec = Recorder()
    sg = make(rec)
    us = sg.market("us")
    assert isinstance(us, CartIQ)
    assert (us.jurisdiction, sg.jurisdiction) == ("us", "sg")
    us.search("kettle")
    sg.search("kettle")
    assert [r.url.path for r in rec.requests] == [
        "/markets/us/v1/search",
        "/markets/sg/v1/search",
    ]
    assert rec.requests[0].headers["authorization"] == "Bearer test-key"


def test_request_calls_any_tool() -> None:
    rec = Recorder()
    make(rec).request("future_tool", {"a": 1})
    assert str(rec.last.url) == f"{BASE}/markets/sg/v1/future_tool?a=1"


def test_on_response_reports_metadata() -> None:
    seen: list[ResponseInfo] = []
    rec = Recorder(
        reply(
            {},
            headers={
                "x-request-id": "rid-1",
                "x-ratelimit-limit": "60",
                "x-ratelimit-remaining": "59",
            },
        )
    )
    make(rec, on_response=seen.append).describe()
    (info,) = seen
    assert info.tool == "describe"
    assert info.market == "sg"
    assert info.url == f"{BASE}/markets/sg/v1/describe"
    assert info.status == 200
    assert info.request_id == "rid-1"
    assert info.rate_limit is not None
    assert (info.rate_limit.limit, info.rate_limit.remaining) == (60, 59)
    assert info.attempt == 0
    assert isinstance(info.elapsed, float) and info.elapsed >= 0


def test_async_on_response_hook_is_awaited_on_each_attempt(
    sleeps: list[float],
) -> None:
    rec = Recorder(
        httpx.Response(503, json={"code": "draining", "error": "refused: draining"}),
        reply({"ok": True}),
    )
    seen: list[int] = []

    async def hook(info: ResponseInfo) -> None:
        seen.append(info.attempt)

    async def run() -> None:
        async with make_async(rec, max_retries=1, on_response=hook) as client:
            await client.describe()

    asyncio.run(run())
    assert seen == [0, 1]


def test_sync_on_response_hook_still_works_on_async_client() -> None:
    rec = Recorder(reply({"ok": True}))
    seen: list[int] = []

    async def run() -> None:
        async with make_async(rec, on_response=lambda info: seen.append(info.attempt)) as client:
            await client.describe()

    asyncio.run(run())
    assert seen == [0]


def test_sync_client_rejects_async_on_response_hook() -> None:
    async def hook(info: ResponseInfo) -> None:
        pass

    with pytest.raises(TypeError, match="on_response"):
        CartIQ(on_response=hook)  # type: ignore[arg-type]


def test_sync_with_options_rejects_async_on_response_hook() -> None:
    async def hook(info: ResponseInfo) -> None:
        pass

    with pytest.raises(TypeError, match="on_response"):
        make(Recorder()).with_options(on_response=hook)  # type: ignore[arg-type]


def test_async_with_options_accepts_async_on_response_hook() -> None:
    rec = Recorder(reply({"ok": True}))
    seen: list[int] = []

    async def hook(info: ResponseInfo) -> None:
        seen.append(info.attempt)

    async def run() -> None:
        async with make_async(rec) as base:
            await base.with_options(on_response=hook).describe()

    asyncio.run(run())
    assert seen == [0]


def test_with_options_keeps_unspecified_settings() -> None:
    c = make(Recorder(), timeout=5.0, max_retries=4)
    d = c.with_options(max_retries=0)
    assert d._config.timeout == 5.0
    assert d._config.max_retries == 0
    assert c.with_options(timeout=None)._config.timeout is None


def test_negative_max_retry_delay_raises_at_construction() -> None:
    with pytest.raises(ValueError, match="max_retry_delay must be >= 0"):
        CartIQ(max_retry_delay=-1)
    with pytest.raises(ValueError, match="max_retry_delay must be >= 0"):
        AsyncCartIQ(max_retry_delay=-1)
    with pytest.raises(ValueError, match="max_retry_delay must be >= 0"):
        CartIQ().with_options(max_retry_delay=-0.5)
    with pytest.raises(ValueError, match="max_retry_delay must be >= 0"):
        AsyncCartIQ().with_options(max_retry_delay=-0.5)


def test_zero_max_retry_delay_is_accepted() -> None:
    c = CartIQ(max_retry_delay=0)
    assert c._config.max_retry_delay == 0
    assert c.with_options(max_retry_delay=0)._config.max_retry_delay == 0


def test_close_only_closes_an_owned_client() -> None:
    shared = httpx.Client(transport=httpx.MockTransport(Recorder()))
    with CartIQ(http_client=shared):
        pass
    assert not shared.is_closed
    owned = CartIQ()
    owned.close()
    assert owned._client.is_closed


def test_passed_http_client_handles_requests_and_retries_without_closing() -> None:
    rec = Recorder(
        httpx.Response(503, json={"error": {"code": "unavailable", "message": "busy"}}),
        reply({"hard_facets": ["color"]}),
    )
    shared = httpx.Client(transport=httpx.MockTransport(rec))
    with CartIQ(api_key="test-key", base_url=BASE, max_retries=1, http_client=shared) as client:
        data = client.describe()
    assert data["hard_facets"] == ["color"]
    assert len(rec.requests) == 2
    assert not shared.is_closed
    shared.close()


def test_async_client_has_the_same_surface() -> None:
    rec = Recorder(reply({"ok": True}))

    async def run() -> None:
        async with make_async(rec) as c:
            assert dict(await c.search("kettle", facets=["a=b"])) == {"ok": True}
            us = c.market("us")
            assert isinstance(us, AsyncCartIQ)
            await us.compare(["x", "y"])
            await c.request("describe")

    asyncio.run(run())
    assert [str(r.url) for r in rec.requests] == [
        f"{BASE}/markets/sg/v1/search?q=kettle&facets=a%3Db",
        f"{BASE}/markets/us/v1/compare?sku_ids=x&sku_ids=y",
        f"{BASE}/markets/sg/v1/describe",
    ]
    assert rec.requests[0].headers["authorization"] == "Bearer test-key"


def test_response_info_positional_compatibility() -> None:
    info = ResponseInfo("describe", "sg", BASE, 200, None, None, 0)
    assert info.elapsed == 0.0


def test_response_elapsed_reports_each_attempt(sleeps: list[float]) -> None:
    from .conftest import refusal

    seen: list[ResponseInfo] = []
    rec = Recorder(refusal("unavailable", 503), reply())
    make(rec, on_response=seen.append).describe()
    assert [info.attempt for info in seen] == [0, 1]
    assert [info.status for info in seen] == [503, 200]
    assert all(isinstance(info.elapsed, float) and info.elapsed >= 0 for info in seen)
    assert len(sleeps) == 1


def test_async_response_elapsed_reports_each_attempt(sleeps: list[float]) -> None:
    from .conftest import refusal

    seen: list[ResponseInfo] = []
    rec = Recorder(refusal("unavailable", 503), reply())

    async def run() -> None:
        await make_async(rec, on_response=seen.append).describe()

    asyncio.run(run())
    assert [info.attempt for info in seen] == [0, 1]
    assert [info.status for info in seen] == [503, 200]
    assert all(isinstance(info.elapsed, float) and info.elapsed >= 0 for info in seen)
    assert len(sleeps) == 1


def test_response_elapsed_converts_httpx_duration_to_seconds() -> None:
    seen: list[ResponseInfo] = []
    response = httpx.Response(200, request=httpx.Request("GET", BASE))
    response.elapsed = timedelta(seconds=1, microseconds=250_000)
    make(Recorder(), on_response=seen.append)._report("describe", response, 0)
    assert seen[0].elapsed == 1.25


def test_response_elapsed_uses_clock_for_buffered_custom_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import cartiq._client as client_module

    clock = iter((10.0, 11.25))
    monkeypatch.setattr(client_module, "_clock", lambda: next(clock))
    seen: list[ResponseInfo] = []
    make(Recorder(), on_response=seen.append).describe()
    assert seen[0].elapsed == 1.25


def test_with_options_headers_and_hooks() -> None:
    rec = Recorder()
    seen: list[ResponseInfo] = []
    replacement: list[ResponseInfo] = []
    c = make(
        rec,
        headers={"x-keep": "yes", "X-Remove": "old", "x-change": "old"},
        on_response=seen.append,
    )
    headers: dict[str, str | None] = {"x-add": "new", "x-remove": None, "x-change": "new"}
    d = c.with_options(headers=headers, on_response=replacement.append)
    headers["x-add"] = "mutated"
    assert d._client is c._client
    d.describe()
    assert rec.last.headers["x-keep"] == "yes"
    assert rec.last.headers["x-add"] == "new"
    assert rec.last.headers["x-change"] == "new"
    assert "x-remove" not in rec.last.headers
    assert len(replacement) == 1 and not seen
    d.with_options(on_response=None).describe()
    assert len(replacement) == 1
    c.with_options().describe()
    assert rec.last.headers["x-remove"] == "old"
    assert rec.last.headers["x-change"] == "old"
    assert "x-add" not in rec.last.headers
    assert len(seen) == 1


def test_async_with_options_headers_and_hooks() -> None:
    async def run() -> None:
        rec = Recorder()
        seen: list[ResponseInfo] = []
        replacement: list[ResponseInfo] = []
        c = make_async(
            rec,
            headers={"x-keep": "yes", "X-Remove": "old", "x-change": "old"},
            on_response=seen.append,
        )
        headers: dict[str, str | None] = {"x-add": "new", "x-remove": None, "x-change": "new"}
        d = c.with_options(headers=headers, on_response=replacement.append)
        headers["x-add"] = "mutated"
        assert d._client is c._client
        await d.describe()
        assert rec.last.headers["x-keep"] == "yes"
        assert rec.last.headers["x-add"] == "new"
        assert rec.last.headers["x-change"] == "new"
        assert "x-remove" not in rec.last.headers
        assert len(replacement) == 1 and not seen
        await d.with_options(on_response=None).describe()
        assert len(replacement) == 1
        await c.with_options().describe()
        assert rec.last.headers["x-remove"] == "old"
        assert rec.last.headers["x-change"] == "old"
        assert "x-add" not in rec.last.headers
        assert len(seen) == 1
        await c.aclose()

    asyncio.run(run())
