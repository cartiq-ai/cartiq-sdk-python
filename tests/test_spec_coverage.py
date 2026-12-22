"""Every `/markets/{jurisdiction}/v1/<tool>` path in the spec has a client method."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

import pytest

import cartiq
from cartiq import TOOLS, AsyncCartIQ, CartIQ

from .conftest import Recorder, load_spec, make, make_async

SPEC = load_spec()
PREFIX = "/markets/{jurisdiction}/v1/"
SPEC_TOOLS = {
    path[len(PREFIX) :]: [p for p in item["get"].get("parameters", []) if p["in"] == "query"]
    for path, item in SPEC["paths"].items()
    if path.startswith(PREFIX)
}


def dummy_args(params: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        p["name"]: (["a", "b"] if p["schema"].get("type") == "array" else "x")
        for p in params
        if p.get("required")
    }


def test_spec_has_tools() -> None:
    assert len(SPEC_TOOLS) >= 18


def test_tools_constant_matches_spec() -> None:
    assert set(TOOLS) == set(SPEC_TOOLS)


@pytest.mark.parametrize("tool", sorted(SPEC_TOOLS))
def test_sync_method_calls_its_path(tool: str) -> None:
    params = SPEC_TOOLS[tool]
    method = getattr(CartIQ, tool, None)
    assert callable(method), f"CartIQ.{tool} is missing"
    accepted = set(inspect.signature(method).parameters)
    assert {p["name"] for p in params} <= accepted, f"{tool} is missing parameters"
    rec = Recorder()
    getattr(make(rec), tool)(**dummy_args(params))
    assert rec.last.url.path == f"/markets/sg/v1/{tool}"
    for p in params:
        if p.get("required"):
            assert p["name"] in rec.last.url.params


@pytest.mark.parametrize("tool", sorted(SPEC_TOOLS))
def test_async_method_calls_its_path(tool: str) -> None:
    params = SPEC_TOOLS[tool]
    method = getattr(AsyncCartIQ, tool, None)
    assert method is not None and inspect.iscoroutinefunction(method), f"AsyncCartIQ.{tool}"
    rec = Recorder()

    async def run() -> None:
        async with make_async(rec) as c:
            await getattr(c, tool)(**dummy_args(params))

    asyncio.run(run())
    assert rec.last.url.path == f"/markets/sg/v1/{tool}"


def test_only_the_production_server() -> None:
    assert SPEC["servers"] == [{"description": "production", "url": "https://serve.cartiq.net"}]


def test_every_response_schema_has_a_type() -> None:
    for path, item in SPEC["paths"].items():
        if not path.startswith(PREFIX):
            continue
        ref = item["get"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        assert hasattr(cartiq.types, ref.rsplit("/", 1)[-1])


def test_integration_schemas_match_spec() -> None:
    from cartiq.integrations._schemas import TOOL_SCHEMAS, select_tools

    assert tuple(TOOL_SCHEMAS) == TOOLS
    assert set(TOOL_SCHEMAS) == set(SPEC_TOOLS)
    for tool_name, spec_params in SPEC_TOOLS.items():
        schema = TOOL_SCHEMAS[tool_name]
        assert schema.name == tool_name
        assert schema.description
        assert schema.price
        expected_order = [p["name"] for p in spec_params if p.get("required")] + [
            p["name"] for p in spec_params if not p.get("required")
        ]
        assert [p.name for p in schema.params] == expected_order
        by_name = {p["name"]: p for p in spec_params}
        for param in schema.params:
            raw = by_name[param.name]
            assert param.type == raw["schema"]["type"]
            assert param.required is bool(raw.get("required"))
            assert param.description
            if param.type == "array":
                assert param.items_type == raw["schema"]["items"]["type"]
            else:
                assert param.items_type is None
        json_schema = schema.input_json_schema()
        assert json_schema["type"] == "object"
        assert set(json_schema["properties"]) == {p["name"] for p in spec_params}
        required_names = [p["name"] for p in spec_params if p.get("required")]
        assert json_schema.get("required", []) == required_names

    subset = select_tools(["product", "search", "product"])
    assert [s.name for s in subset] == ["product", "search"]
    assert select_tools([]) == ()
    with pytest.raises(ValueError, match="no_such_tool"):
        select_tools(["no_such_tool"])
    with pytest.raises(TypeError, match="not a string"):
        select_tools("search")


def test_core_imports_do_not_require_google_adk() -> None:
    import subprocess
    import sys

    script = (
        "import importlib.abc, sys\n"
        "class _BlockADK(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'google.adk' or fullname.startswith('google.adk.'):\n"
        "            raise ModuleNotFoundError(f'blocked {fullname}', name=fullname)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockADK())\n"
        "import cartiq\n"
        "import cartiq.integrations\n"
        "from cartiq.integrations._schemas import TOOL_SCHEMAS\n"
        "assert not any(m == 'google.adk' or m.startswith('google.adk.') for m in sys.modules)\n"
        "assert len(TOOL_SCHEMAS) == len(cartiq.TOOLS)\n"
        "try:\n"
        "    import cartiq.integrations.adk\n"
        "except ImportError as exc:\n"
        "    assert 'cartiq[adk]' in str(exc), str(exc)\n"
        "else:\n"
        "    raise AssertionError('expected ImportError when google.adk is missing')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], check=False, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_core_imports_do_not_require_langchain() -> None:
    import subprocess
    import sys

    script = (
        "import importlib.abc, sys\n"
        "class _BlockLangChain(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'langchain_core' or fullname.startswith('langchain_core.'):\n"
        "            raise ModuleNotFoundError(f'blocked {fullname}', name=fullname)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockLangChain())\n"
        "import cartiq\n"
        "import cartiq.integrations\n"
        "from cartiq.integrations._schemas import TOOL_SCHEMAS\n"
        "assert not any(\n"
        "    m == 'langchain_core' or m.startswith('langchain_core.') for m in sys.modules\n"
        ")\n"
        "assert len(TOOL_SCHEMAS) == len(cartiq.TOOLS)\n"
        "try:\n"
        "    import cartiq.integrations.langchain\n"
        "except ImportError as exc:\n"
        "    assert 'cartiq[langchain]' in str(exc), str(exc)\n"
        "else:\n"
        "    raise AssertionError('expected ImportError when langchain_core is missing')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], check=False, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
