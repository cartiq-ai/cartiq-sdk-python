# mypy: disable-error-code="import-not-found"
"""Hermetic tests for the Google ADK integration (no network, no Google accounts)."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from cartiq import TOOLS, AsyncCartIQ

from .conftest import BASE, Recorder, load_spec, make_async, refusal, reply

try:
    from google.adk.agents.invocation_context import InvocationContext
    from google.adk.features import FeatureName
    from google.adk.features._feature_registry import temporary_feature_override
    from google.adk.sessions.session import Session
    from google.adk.tools.function_tool import FunctionTool
    from google.adk.tools.tool_context import ToolContext

    from cartiq.integrations.adk import cartiq_adk_tools
except ModuleNotFoundError as exc:
    if exc.name not in {"google", "google.adk"}:
        raise
    pytest.skip("google-adk is not installed", allow_module_level=True)

SPEC = load_spec()
PREFIX = "/markets/{jurisdiction}/v1/"
SPEC_TOOLS: dict[str, dict[str, Any]] = {
    path[len(PREFIX) :]: item["get"]
    for path, item in SPEC["paths"].items()
    if path.startswith(PREFIX)
}


def _make_tool_context() -> ToolContext:
    invocation_context = MagicMock(spec=InvocationContext)
    invocation_context._state_schema = None
    invocation_context.session = MagicMock(spec=Session)
    invocation_context.session.state = {}
    return ToolContext(invocation_context=invocation_context)


def test_factory_returns_all_tools_with_cartiq_prefix_and_no_confirmation() -> None:
    tools = cartiq_adk_tools()
    assert len(tools) == len(TOOLS) == len(SPEC_TOOLS)
    assert all(isinstance(tool, FunctionTool) for tool in tools)
    assert [tool.name for tool in tools] == [f"cartiq_{name}" for name in TOOLS]

    ctx = _make_tool_context()

    async def check_confirmations() -> list[bool]:
        return [await tool.check_require_confirmation({}, ctx) for tool in tools]

    assert not any(asyncio.run(check_confirmations()))


def test_only_subset_deduplication_and_validation() -> None:
    tools = cartiq_adk_tools(only=["product", "search", "product"])
    assert [tool.name for tool in tools] == ["cartiq_product", "cartiq_search"]

    assert cartiq_adk_tools(only=[]) == []

    with pytest.raises(ValueError, match="not_a_tool"):
        cartiq_adk_tools(only=["search", "not_a_tool"])

    with pytest.raises(TypeError, match="not a string"):
        cartiq_adk_tools(only="search")


@pytest.mark.parametrize("tool_name", sorted(SPEC_TOOLS))
def test_declaration_matches_openapi_spec(tool_name: str) -> None:
    (tool,) = cartiq_adk_tools(only=[tool_name])
    declaration = tool._get_declaration()
    assert declaration is not None
    assert declaration.name == f"cartiq_{tool_name}"
    assert declaration.description

    op = SPEC_TOOLS[tool_name]
    summary = " ".join(op.get("summary", "").split())
    assert summary in declaration.description

    query_params = [p for p in op.get("parameters", []) if p["in"] == "query"]
    schema = declaration.parameters_json_schema
    if not query_params:
        assert schema is None
        return

    assert schema is not None
    props = schema["properties"]
    assert set(props) == {p["name"] for p in query_params}

    expected_required = {p["name"] for p in query_params if p.get("required")}
    assert set(schema.get("required", [])) == expected_required

    for param in query_params:
        name = param["name"]
        prop = props[name]
        assert prop.get("description"), f"{tool_name}.{name} missing description"
        expected_type = param["schema"]["type"]
        if param.get("required"):
            assert prop["type"] == expected_type
            if expected_type == "array":
                assert prop["items"]["type"] == param["schema"]["items"]["type"]
        else:
            assert prop["default"] is None
            non_null = [branch for branch in prop["anyOf"] if branch.get("type") != "null"]
            assert len(non_null) == 1
            assert non_null[0]["type"] == expected_type
            if expected_type == "array":
                assert non_null[0]["items"]["type"] == param["schema"]["items"]["type"]


def test_declarations_work_on_vertex_ai_and_legacy_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = {t.name: t for t in cartiq_adk_tools(only=["search", "compare", "describe"])}

    monkeypatch.setenv("GOOGLE_GENAI_USE_ENTERPRISE", "TRUE")
    search_vertex = tools["cartiq_search"]._get_declaration()
    assert search_vertex is not None
    assert search_vertex.parameters_json_schema is not None
    limit_prop = search_vertex.parameters_json_schema["properties"]["limit"]
    assert limit_prop["type"] == "integer"
    assert limit_prop["nullable"] is True
    assert limit_prop.get("description")

    describe_vertex = tools["cartiq_describe"]._get_declaration()
    assert describe_vertex is not None
    assert describe_vertex.parameters_json_schema is None

    monkeypatch.delenv("GOOGLE_GENAI_USE_ENTERPRISE")
    with temporary_feature_override(FeatureName.JSON_SCHEMA_FOR_FUNC_DECL, False):
        legacy_search = tools["cartiq_search"]._get_declaration()
        legacy_compare = tools["cartiq_compare"]._get_declaration()
        legacy_describe = tools["cartiq_describe"]._get_declaration()
        assert legacy_search is not None and legacy_search.parameters is not None
        assert legacy_search.parameters.required == ["q"]
        assert legacy_compare is not None and legacy_compare.parameters is not None
        assert legacy_compare.parameters.required == ["sku_ids"]
        assert legacy_describe is not None and legacy_describe.parameters is None


def test_run_async_hits_endpoint_and_encodes_query_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ADK_SUPPRESS_EXPERIMENTAL_FEATURE_WARNINGS", "TRUE")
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
                for t in cartiq_adk_tools(client=client, only=["search", "compare", "describe"])
            }
            ctx = _make_tool_context()
            r_search = await by_name["cartiq_search"].run_async(
                args={
                    "q": "usb-c charger",
                    "facets": ["connector=usb-c", "wattage=65w"],
                    "filters": ["price_minor<=5000"],
                    "in_stock": True,
                    "limit": 5,
                },
                tool_context=ctx,
            )
            r_compare = await by_name["cartiq_compare"].run_async(
                args={"sku_ids": ["sku-a", "sku-b"]},
                tool_context=ctx,
            )
            r_describe = await by_name["cartiq_describe"].run_async(args={}, tool_context=ctx)
            with temporary_feature_override(FeatureName.FUNCTION_TOOL_ARG_VALIDATION, True):
                r_falsy = await by_name["cartiq_search"].run_async(
                    args={"q": "cable", "in_stock": False, "max_price_minor": 0},
                    tool_context=ctx,
                )
            return r_search, r_compare, r_describe, r_falsy

    r_search, r_compare, r_describe, r_falsy = asyncio.run(run())

    assert type(r_search) is dict and r_search == search_body
    assert type(r_compare) is dict and r_compare == compare_body
    assert type(r_describe) is dict and r_describe == describe_body
    assert type(r_falsy) is dict and r_falsy == search_body

    req_search, req_compare, req_describe, req_falsy = rec.requests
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


def test_missing_required_and_unexpected_args_are_rejected() -> None:
    rec = Recorder(reply({"hits": []}))

    async def run() -> Any:
        async with make_async(rec) as client:
            (search_tool,) = cartiq_adk_tools(client=client, only=["search"])
            missing = await search_tool.run_async(args={}, tool_context=_make_tool_context())
            with pytest.raises(TypeError):
                await search_tool.func()
            with pytest.raises(TypeError):
                await search_tool.func(q="kettle", unexpected=1)
            return missing

    result = asyncio.run(run())
    assert isinstance(result, dict) and "error" in result
    assert rec.requests == []


def test_cartiq_errors_returned_as_structured_error_dict() -> None:
    rec = Recorder(
        refusal("not_in_epoch", 404),
        httpx.ConnectError("offline"),
    )

    async def run() -> tuple[Any, Any]:
        async with make_async(rec, max_retries=0) as client:
            (product_tool,) = cartiq_adk_tools(client=client, only=["product"])
            ctx = _make_tool_context()
            api_err = await product_tool.run_async(args={"sku_id": "missing"}, tool_context=ctx)
            net_err = await product_tool.run_async(args={"sku_id": "offline"}, tool_context=ctx)
            return api_err, net_err

    api_err, net_err = asyncio.run(run())
    assert api_err == {"error": {"code": "not_in_epoch", "message": "refused: not_in_epoch"}}
    assert net_err["error"]["code"] == "connection_error"
    assert "offline" in net_err["error"]["message"]


def test_default_client_disposes_short_lived_resources_per_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = Recorder(
        reply({"hard_facets": ["color"]}),
        refusal("invalid_key", 401),
    )
    monkeypatch.setenv("CARTIQ_API_KEY", "env-key")
    monkeypatch.setenv("CARTIQ_MARKET", "sg")
    monkeypatch.setenv("CARTIQ_API_URL", BASE)

    real_async_client = httpx.AsyncClient
    created: list[httpx.AsyncClient] = []

    def tracked_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(rec)
        client = real_async_client(*args, **kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", tracked_async_client)

    (describe_tool,) = cartiq_adk_tools(only=["describe"])
    assert created == []

    async def run() -> tuple[Any, Any]:
        ctx = _make_tool_context()
        ok = await describe_tool.run_async(args={}, tool_context=ctx)
        err = await describe_tool.run_async(args={}, tool_context=ctx)
        return ok, err

    ok, err = asyncio.run(run())
    assert ok == {"hard_facets": ["color"]}
    assert err == {"error": {"code": "invalid_key", "message": "refused: invalid_key"}}
    assert len(created) == 2
    assert all(http.is_closed for http in created)
    assert [req.headers["authorization"] for req in rec.requests] == [
        "Bearer env-key",
        "Bearer env-key",
    ]


def test_supplied_client_preserves_caller_ownership() -> None:
    rec = Recorder(
        reply({"sku_id": "s1", "title": "Kettle"}),
        refusal("not_in_epoch", 404),
        reply({"hard_facets": []}),
    )

    async def run() -> tuple[bool, Any, Any, Any]:
        http = httpx.AsyncClient(transport=httpx.MockTransport(rec))
        client = AsyncCartIQ(
            api_key="test-key",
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
            tools = {t.name: t for t in cartiq_adk_tools(client=client, only=["product"])}
            ctx = _make_tool_context()
            first = await tools["cartiq_product"].run_async(
                args={"sku_id": "s1"},
                tool_context=ctx,
            )
            second = await tools["cartiq_product"].run_async(
                args={"sku_id": "missing"},
                tool_context=ctx,
            )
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


def test_adk_agent_example_builds_llm_agent() -> None:
    from examples import adk_agent

    rec = Recorder(reply({"hard_facets": ["connector"]}))

    async def run() -> None:
        async with make_async(rec) as client:
            agent = adk_agent.build_agent(client=client)
            assert agent.name == "cartiq_shopper"
            assert len(agent.tools) == len(TOOLS)
            tool_names = [t.name for t in agent.tools if isinstance(t, FunctionTool)]
            assert tool_names == [f"cartiq_{name}" for name in TOOLS]

    asyncio.run(run())
