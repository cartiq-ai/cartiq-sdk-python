# mypy: disable-error-code="import-not-found"
"""Hermetic tests for the LangChain integration (no network, no model provider calls)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from typing import Any

import httpx
import pytest

from cartiq import TOOLS, AsyncCartIQ, CartIQ

from .conftest import BASE, Recorder, load_spec, make, make_async, refusal, reply

try:
    from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
    from langchain_core.tools import BaseTool, StructuredTool
    from langchain_core.utils.function_calling import convert_to_openai_tool
    from pydantic import ValidationError

    from cartiq.integrations.langchain import cartiq_langchain_tools
except ModuleNotFoundError as exc:
    if exc.name != "langchain_core":
        raise
    pytest.skip("langchain-core is not installed", allow_module_level=True)

SPEC = load_spec()
PREFIX = "/markets/{jurisdiction}/v1/"
SPEC_TOOLS: dict[str, dict[str, Any]] = {
    path[len(PREFIX) :]: item["get"]
    for path, item in SPEC["paths"].items()
    if path.startswith(PREFIX)
}


def test_factory_returns_all_tools_with_cartiq_prefix() -> None:
    tools = cartiq_langchain_tools()
    assert len(tools) == len(TOOLS) == len(SPEC_TOOLS)
    assert all(isinstance(tool, StructuredTool) for tool in tools)
    assert [tool.name for tool in tools] == [f"cartiq_{name}" for name in TOOLS]
    assert all(tool.func is not None and tool.coroutine is not None for tool in tools)


def test_only_subset_deduplication_and_validation() -> None:
    tools = cartiq_langchain_tools(only=["product", "search", "product"])
    assert [tool.name for tool in tools] == ["cartiq_product", "cartiq_search"]

    assert cartiq_langchain_tools(only=[]) == []

    with pytest.raises(ValueError, match="not_a_tool"):
        cartiq_langchain_tools(only=["search", "not_a_tool"])

    with pytest.raises(TypeError, match="not a string"):
        cartiq_langchain_tools(only="search")


def test_invalid_client_arguments_raise() -> None:
    rec = Recorder()
    with make(rec) as sync_client:
        with pytest.raises(TypeError, match="async_client"):
            cartiq_langchain_tools(async_client=sync_client)  # type: ignore[arg-type]

        with pytest.raises(TypeError, match="client"):
            cartiq_langchain_tools(client="not-a-client")  # type: ignore[arg-type]

    async def check_duplicate_async() -> None:
        async with make_async(rec) as async_a, make_async(rec) as async_b:
            with pytest.raises(ValueError, match="either"):
                cartiq_langchain_tools(client=async_a, async_client=async_b)

    asyncio.run(check_duplicate_async())


@pytest.mark.parametrize("tool_name", sorted(SPEC_TOOLS))
def test_schema_matches_openapi_spec(tool_name: str) -> None:
    (tool,) = cartiq_langchain_tools(only=[tool_name])
    assert tool.name == f"cartiq_{tool_name}"
    assert tool.description

    op = SPEC_TOOLS[tool_name]
    summary = " ".join(op.get("summary", "").split())
    assert summary in tool.description

    query_params = [p for p in op.get("parameters", []) if p["in"] == "query"]
    for schema in (
        tool.get_input_jsonschema(),
        convert_to_openai_tool(tool)["function"]["parameters"],
    ):
        assert schema["type"] == "object"
        props = schema["properties"]
        assert set(props) == {p["name"] for p in query_params}

        expected_required = {p["name"] for p in query_params if p.get("required")}
        assert set(schema.get("required", [])) == expected_required

        for param in query_params:
            name = param["name"]
            prop = props[name]
            assert prop.get("description"), f"{tool_name}.{name} missing description"
            raw_schema = param["schema"]
            expected_type = raw_schema["type"]
            if param.get("required"):
                inner = prop
            else:
                assert prop["default"] is None
                non_null = [branch for branch in prop["anyOf"] if branch.get("type") != "null"]
                assert len(non_null) == 1
                inner = non_null[0]

            assert inner["type"] == expected_type
            for key in ("minimum", "maximum", "minItems", "maxItems", "maxLength"):
                if key in raw_schema:
                    assert inner.get(key) == raw_schema[key], f"{tool_name}.{name}.{key}"
            if expected_type == "array":
                assert inner["items"]["type"] == raw_schema["items"]["type"]
                if "maxLength" in raw_schema["items"]:
                    assert inner["items"]["maxLength"] == raw_schema["items"]["maxLength"]


def test_sync_invoke_hits_endpoints_and_preserves_falsy_and_omitted_args() -> None:
    search_body = {"hits": [{"sku_id": "c65", "title": "65W Charger"}], "total": 1}
    compare_body = {"comparison": {"differences": ["wattage"]}, "not_in_this_epoch": []}
    describe_body = {"hard_facets": ["connector"], "soft_facets": []}
    product_body = {"sku_id": "c65", "title": "65W Charger"}
    rec = Recorder(
        reply(search_body),
        reply(compare_body),
        reply(describe_body),
        reply(search_body),
        reply(search_body),
        reply(search_body),
        reply(product_body),
    )

    with make(rec) as client:
        by_name = {
            t.name: t
            for t in cartiq_langchain_tools(
                client=client, only=["search", "compare", "describe", "product"]
            )
        }
        r_search = by_name["cartiq_search"].invoke(
            {
                "q": "usb-c charger",
                "facets": ["connector=usb-c", "wattage=65w"],
                "filters": ["price_minor<=5000"],
                "in_stock": True,
                "limit": 5,
            }
        )
        r_compare = by_name["cartiq_compare"].invoke({"sku_ids": ["sku-a", "sku-b"]})
        r_describe = by_name["cartiq_describe"].invoke({})
        r_falsy = by_name["cartiq_search"].invoke(
            {"q": "cable", "in_stock": False, "max_price_minor": 0, "limit": None}
        )
        r_explicit_default = by_name["cartiq_search"].invoke({"q": "explicit", "limit": 10})
        r_tool_call = by_name["cartiq_search"].invoke(
            {
                "type": "tool_call",
                "name": "cartiq_search",
                "id": "call_sync_1",
                "args": {"q": "minimal"},
            }
        )
        r_product_str = by_name["cartiq_product"].invoke("c65")

    assert type(r_search) is dict and r_search == search_body
    assert type(r_compare) is dict and r_compare == compare_body
    assert type(r_describe) is dict and r_describe == describe_body
    assert type(r_falsy) is dict and r_falsy == search_body
    assert type(r_explicit_default) is dict and r_explicit_default == search_body
    assert isinstance(r_tool_call, ToolMessage)
    assert r_tool_call.tool_call_id == "call_sync_1"
    assert json.loads(str(r_tool_call.content)) == search_body
    assert type(r_product_str) is dict and r_product_str == product_body

    (
        req_search,
        req_compare,
        req_describe,
        req_falsy,
        req_explicit_default,
        req_minimal,
        req_product,
    ) = rec.requests
    assert req_search.url.path == "/markets/sg/v1/search"
    assert req_search.url.params["q"] == "usb-c charger"
    assert req_search.url.params.get_list("facets") == ["connector=usb-c", "wattage=65w"]
    assert req_search.url.params.get_list("filters") == ["price_minor<=5000"]
    assert req_search.url.params["in_stock"] == "true"
    assert req_search.url.params["limit"] == "5"
    assert "region" not in req_search.url.params

    assert req_compare.url.path == "/markets/sg/v1/compare"
    assert req_compare.url.query == b"sku_ids=sku-a&sku_ids=sku-b"

    assert req_describe.url.path == "/markets/sg/v1/describe"
    assert req_describe.url.query == b""

    assert req_falsy.url.path == "/markets/sg/v1/search"
    assert req_falsy.url.params["in_stock"] == "false"
    assert req_falsy.url.params["max_price_minor"] == "0"
    assert "limit" not in req_falsy.url.params

    assert req_explicit_default.url.path == "/markets/sg/v1/search"
    assert req_explicit_default.url.params["q"] == "explicit"
    assert req_explicit_default.url.params["limit"] == "10"

    assert req_minimal.url.path == "/markets/sg/v1/search"
    assert req_minimal.url.query == b"q=minimal"

    assert req_product.url.path == "/markets/sg/v1/product"
    assert req_product.url.query == b"sku_id=c65"


def test_async_ainvoke_hits_endpoints_and_preserves_falsy_and_omitted_args() -> None:
    search_body = {"hits": [{"sku_id": "c65", "title": "65W Charger"}], "total": 1}
    compare_body = {"comparison": {"differences": ["wattage"]}, "not_in_this_epoch": []}
    describe_body = {"hard_facets": ["connector"], "soft_facets": []}
    rec = Recorder(
        reply(search_body), reply(compare_body), reply(describe_body), reply(search_body)
    )

    async def run() -> tuple[Any, Any, Any, Any]:
        async with make_async(rec) as client:
            by_name = {
                t.name: t
                for t in cartiq_langchain_tools(
                    async_client=client, only=["search", "compare", "describe"]
                )
            }
            r_search = await by_name["cartiq_search"].ainvoke(
                {"q": "usb-c charger", "in_stock": False, "max_price_minor": 0}
            )
            r_compare = await by_name["cartiq_compare"].ainvoke({"sku_ids": ["sku-a", "sku-b"]})
            r_describe = await by_name["cartiq_describe"].ainvoke({})
            r_tool_call = await by_name["cartiq_search"].ainvoke(
                {
                    "type": "tool_call",
                    "name": "cartiq_search",
                    "id": "call_async_1",
                    "args": {"q": "cable"},
                }
            )
            return r_search, r_compare, r_describe, r_tool_call

    r_search, r_compare, r_describe, r_tool_call = asyncio.run(run())

    assert r_search == search_body
    assert r_compare == compare_body
    assert r_describe == describe_body
    assert isinstance(r_tool_call, ToolMessage)
    assert r_tool_call.tool_call_id == "call_async_1"
    assert json.loads(str(r_tool_call.content)) == search_body

    req_search, req_compare, req_describe, req_minimal = rec.requests
    assert req_search.url.params["in_stock"] == "false"
    assert req_search.url.params["max_price_minor"] == "0"
    assert "limit" not in req_search.url.params
    assert req_compare.url.query == b"sku_ids=sku-a&sku_ids=sku-b"
    assert req_describe.url.query == b""
    assert req_minimal.url.query == b"q=cable"


def test_search_accepts_langchain_single_string_input() -> None:
    rec = Recorder(reply({"hits": []}))
    with make(rec) as client:
        (tool,) = cartiq_langchain_tools(client, only=["search"])
        assert tool.invoke("kettle") == {"hits": []}
    assert dict(rec.last.url.params) == {"q": "kettle"}


def test_validation_rejects_missing_out_of_range_and_extra_args_before_http() -> None:
    rec = Recorder(reply({"hits": []}))
    with make(rec) as client:
        by_name = {
            t.name: t for t in cartiq_langchain_tools(client=client, only=["search", "compare"])
        }
        search_tool = by_name["cartiq_search"]
        compare_tool = by_name["cartiq_compare"]

        with pytest.raises(ValidationError):
            search_tool.invoke({})
        with pytest.raises(ValidationError):
            search_tool.invoke({"q": "kettle", "limit": 0})
        with pytest.raises(ValidationError):
            search_tool.invoke({"q": "kettle", "limit": 101})
        with pytest.raises(ValidationError):
            search_tool.invoke({"q": "kettle", "facets": []})
        with pytest.raises(ValidationError):
            search_tool.invoke({"q": "kettle", "unexpected": 1})
        with pytest.raises(ValidationError):
            compare_tool.invoke({"sku_ids": ["only-one"]})
        with pytest.raises(ValidationError):
            compare_tool.invoke({"sku_ids": ["a" * 129, "b"]})

        assert search_tool.func is not None
        with pytest.raises(TypeError):
            search_tool.func()
        with pytest.raises(TypeError):
            search_tool.func(q="kettle", unexpected=1)

    assert rec.requests == []


def test_cartiq_errors_returned_as_structured_error_dict_sync_and_async() -> None:
    sync_rec = Recorder(
        refusal("not_in_epoch", 404),
        httpx.ConnectError("offline-sync"),
        refusal("invalid_key", 401),
    )
    with make(sync_rec, max_retries=0) as sync_client:
        (product_tool,) = cartiq_langchain_tools(client=sync_client, only=["product"])
        api_err = product_tool.invoke({"sku_id": "missing"})
        net_err = product_tool.invoke({"sku_id": "offline"})
        tc_err = product_tool.invoke(
            {
                "type": "tool_call",
                "name": "cartiq_product",
                "id": "call_err_1",
                "args": {"sku_id": "bad-key"},
            }
        )

    assert api_err == {"error": {"code": "not_in_epoch", "message": "refused: not_in_epoch"}}
    assert net_err["error"]["code"] == "connection_error"
    assert "offline-sync" in net_err["error"]["message"]
    assert isinstance(tc_err, ToolMessage)
    assert json.loads(str(tc_err.content)) == {
        "error": {"code": "invalid_key", "message": "refused: invalid_key"}
    }

    async_rec = Recorder(
        refusal("not_in_epoch", 404),
        httpx.ConnectError("offline-async"),
    )

    async def run_async() -> tuple[Any, Any]:
        async with make_async(async_rec, max_retries=0) as async_client:
            (async_product,) = cartiq_langchain_tools(async_client=async_client, only=["product"])
            return (
                await async_product.ainvoke({"sku_id": "missing"}),
                await async_product.ainvoke({"sku_id": "offline"}),
            )

    async_api_err, async_net_err = asyncio.run(run_async())
    assert async_api_err == {"error": {"code": "not_in_epoch", "message": "refused: not_in_epoch"}}
    assert async_net_err["error"]["code"] == "connection_error"
    assert "offline-async" in async_net_err["error"]["message"]


def test_stateless_default_mode_scopes_and_closes_sync_and_async_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = Recorder(
        reply({"hard_facets": ["color"]}),
        refusal("invalid_key", 401),
        reply({"hard_facets": ["size"]}),
        refusal("not_in_epoch", 404),
    )
    monkeypatch.setenv("CARTIQ_API_KEY", "env-key")
    monkeypatch.setenv("CARTIQ_MARKET", "sg")
    monkeypatch.setenv("CARTIQ_API_URL", BASE)

    real_client = httpx.Client
    real_async_client = httpx.AsyncClient
    created_sync: list[httpx.Client] = []
    created_async: list[httpx.AsyncClient] = []

    def tracked_sync(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(rec)
        http = real_client(*args, **kwargs)
        created_sync.append(http)
        return http

    def tracked_async(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(rec)
        http = real_async_client(*args, **kwargs)
        created_async.append(http)
        return http

    monkeypatch.setattr(httpx, "Client", tracked_sync)
    monkeypatch.setattr(httpx, "AsyncClient", tracked_async)

    (describe_tool,) = cartiq_langchain_tools(only=["describe"])
    assert created_sync == []
    assert created_async == []

    sync_ok = describe_tool.invoke({})
    sync_err = describe_tool.invoke({})

    async def run_async() -> tuple[Any, Any]:
        return await describe_tool.ainvoke({}), await describe_tool.ainvoke({})

    async_ok, async_err = asyncio.run(run_async())

    assert sync_ok == {"hard_facets": ["color"]}
    assert sync_err == {"error": {"code": "invalid_key", "message": "refused: invalid_key"}}
    assert async_ok == {"hard_facets": ["size"]}
    assert async_err == {"error": {"code": "not_in_epoch", "message": "refused: not_in_epoch"}}
    assert len(created_sync) == 2
    assert len(created_async) == 2
    assert all(http.is_closed for http in created_sync)
    assert all(http.is_closed for http in created_async)
    assert [req.headers["authorization"] for req in rec.requests] == ["Bearer env-key"] * 4


def test_sync_only_client_keeps_ownership_and_uses_fallback_without_env_async_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CARTIQ_API_KEY", "env-key-must-not-be-used")
    monkeypatch.setenv("CARTIQ_API_URL", BASE)

    def forbid_env_async(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("sync-only tool must not instantiate AsyncCartIQ from environment")

    monkeypatch.setattr(httpx, "AsyncClient", forbid_env_async)

    rec = Recorder(
        reply({"sku_id": "s1", "title": "Kettle"}),
        reply({"sku_id": "s2", "title": "Mug"}),
        refusal("not_in_epoch", 404),
        reply({"hard_facets": []}),
    )
    http = httpx.Client(transport=httpx.MockTransport(rec))
    client = CartIQ(api_key="caller-sync-key", base_url=BASE, max_retries=0, http_client=http)
    closed = False
    orig_close = client.close

    def tracked_close() -> None:
        nonlocal closed
        closed = True
        orig_close()

    client.close = tracked_close  # type: ignore[method-assign]
    try:
        (product_tool,) = cartiq_langchain_tools(client=client, only=["product"])
        assert product_tool.func is not None
        assert product_tool.coroutine is None

        first = product_tool.invoke({"sku_id": "s1"})
        second = asyncio.run(product_tool.ainvoke({"sku_id": "s2"}))
        third = asyncio.run(product_tool.ainvoke({"sku_id": "missing"}))
        still_usable: Any = client.describe()
    finally:
        orig_close()
        http.close()

    assert closed is False
    assert first == {"sku_id": "s1", "title": "Kettle"}
    assert second == {"sku_id": "s2", "title": "Mug"}
    assert third == {"error": {"code": "not_in_epoch", "message": "refused: not_in_epoch"}}
    assert still_usable == {"hard_facets": []}
    assert [req.headers["authorization"] for req in rec.requests] == ["Bearer caller-sync-key"] * 4


@pytest.mark.parametrize("via_client_param", [False, True])
def test_async_only_client_keeps_ownership_and_rejects_sync_without_env_client(
    monkeypatch: pytest.MonkeyPatch,
    via_client_param: bool,
) -> None:
    monkeypatch.setenv("CARTIQ_API_KEY", "env-key-must-not-be-used")
    monkeypatch.setenv("CARTIQ_API_URL", BASE)

    def forbid_env_sync(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("async-only tool must not instantiate CartIQ from environment")

    monkeypatch.setattr(httpx, "Client", forbid_env_sync)

    rec = Recorder(
        reply({"sku_id": "s1", "title": "Kettle"}),
        refusal("not_in_epoch", 404),
        reply({"hard_facets": []}),
    )

    async def run() -> tuple[bool, Any, Any, Any]:
        http = httpx.AsyncClient(transport=httpx.MockTransport(rec))
        client = AsyncCartIQ(
            api_key="caller-async-key",
            base_url=BASE,
            max_retries=0,
            http_client=http,
        )
        closed = False
        orig_aclose = client.aclose

        async def tracked_aclose() -> None:
            nonlocal closed
            closed = True
            await orig_aclose()

        client.aclose = tracked_aclose  # type: ignore[method-assign]
        try:
            if via_client_param:
                (product_tool,) = cartiq_langchain_tools(client=client, only=["product"])
            else:
                (product_tool,) = cartiq_langchain_tools(async_client=client, only=["product"])
            assert product_tool.func is None
            assert product_tool.coroutine is not None

            with pytest.raises(NotImplementedError):
                product_tool.invoke({"sku_id": "s1"})

            first = await product_tool.ainvoke({"sku_id": "s1"})
            second = await product_tool.ainvoke({"sku_id": "missing"})
            still_usable = await client.describe()
            return closed, first, second, still_usable
        finally:
            await orig_aclose()
            await http.aclose()

    was_closed, first, second, still_usable = asyncio.run(run())
    assert was_closed is False
    assert first == {"sku_id": "s1", "title": "Kettle"}
    assert second == {"error": {"code": "not_in_epoch", "message": "refused: not_in_epoch"}}
    assert still_usable == {"hard_facets": []}
    assert [req.headers["authorization"] for req in rec.requests] == ["Bearer caller-async-key"] * 3


def test_both_sync_and_async_clients_route_to_matching_client_and_keep_ownership() -> None:
    sync_rec = Recorder(reply({"hard_facets": ["sync"]}))
    async_rec = Recorder(reply({"hard_facets": ["async"]}))

    async def run() -> tuple[Any, Any]:
        with make(sync_rec) as sync_client:
            async with make_async(async_rec) as async_client:
                (describe_tool,) = cartiq_langchain_tools(
                    client=sync_client, async_client=async_client, only=["describe"]
                )
                assert describe_tool.func is not None
                assert describe_tool.coroutine is not None
                s_res = describe_tool.invoke({})
                a_res = await describe_tool.ainvoke({})
                return s_res, a_res

    s_res, a_res = asyncio.run(run())
    assert s_res == {"hard_facets": ["sync"]}
    assert a_res == {"hard_facets": ["async"]}
    assert len(sync_rec.requests) == 1
    assert len(async_rec.requests) == 1


class _FakeToolCallingChatModel:
    """Minimal offline chat model implementing bind_tools/invoke for agent loop tests."""

    def __init__(self, bound_tool_names: list[str] | None = None) -> None:
        self.bound_tool_names = bound_tool_names or []

    def bind_tools(
        self,
        tools: Sequence[StructuredTool],
        **kwargs: Any,
    ) -> _FakeToolCallingChatModel:
        names = [tool.name for tool in tools if isinstance(tool, BaseTool)]
        return _FakeToolCallingChatModel(bound_tool_names=names)

    def invoke(self, input: list[BaseMessage], **kwargs: Any) -> AIMessage:
        assert "cartiq_search" in self.bound_tool_names
        tool_msgs = [m for m in input if isinstance(m, ToolMessage)]
        if not tool_msgs:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "cartiq_search",
                        "args": {"q": "usb-c charger 65w", "in_stock": True, "limit": 3},
                        "id": "call_example_1",
                        "type": "tool_call",
                    }
                ],
            )
        payload = json.loads(str(tool_msgs[-1].content))
        top = payload["hits"][0]
        return AIMessage(content=f"Found {top['sku_id']}: {top['title']}")


def test_langchain_agent_example_runs_offline_with_mock_transport() -> None:
    from examples import langchain_agent

    rec = Recorder(
        reply({"hits": [{"sku_id": "c65", "title": "65W GaN Charger"}], "total": 1}),
    )
    model = _FakeToolCallingChatModel()
    with make(rec) as client:
        answer = langchain_agent.run_agent(
            model=model,
            prompt="Find an in-stock 65W USB-C charger.",
            client=client,
        )

    assert answer == "Found c65: 65W GaN Charger"
    assert len(rec.requests) == 1
    assert rec.last.url.path == "/markets/sg/v1/search"
    assert rec.last.url.params["q"] == "usb-c charger 65w"
    assert rec.last.url.params["in_stock"] == "true"
    assert rec.last.url.params["limit"] == "3"
