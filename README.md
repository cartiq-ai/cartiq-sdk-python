# cartiq

[![CI](https://github.com/cartiq-ai/cartiq-sdk-python/actions/workflows/ci.yml/badge.svg)](https://github.com/cartiq-ai/cartiq-sdk-python/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/cartiq-ai/cartiq-sdk-python)](LICENSE)

Python client for the [CartIQ](https://www.cartiq.net) market API: grounded product search,
barcode lookup, offers, price history and market intelligence over resolved commerce catalogs.

- Sync `CartIQ` and asyncio `AsyncCartIQ` clients with the same surface.
- One typed method per tool. Results are `TypedDict`s generated from the API's OpenAPI contract
  (`spec/openapi.json`), so editors and `mypy` know every field.
- `CartIQError` carries the API's closed set of refusal codes, and the client retries where the
  contract says a retry helps.
- One runtime dependency: [httpx](https://www.python-httpx.org/). Python 3.10+.

## Install

```sh
pip install cartiq
# or
uv add cartiq
```

## Get a key

Create an API key at [www.cartiq.net](https://www.cartiq.net), then export it:

```sh
export CARTIQ_API_KEY=...
```

## Quick start

```python
from cartiq import CartIQ

with CartIQ() as cartiq:  # reads CARTIQ_API_KEY; market defaults to "sg"
    result = cartiq.search(
        "usb-c charger 65w",
        facets=["connector=usb-c"],
        in_stock=True,
        limit=5,
    )
    for hit in result["hits"]:
        print(hit["sku_id"], hit["title"], hit.get("price_minor"))
```

Async:

```python
import asyncio
from cartiq import AsyncCartIQ

async def main() -> None:
    async with AsyncCartIQ() as cartiq:
        product = await cartiq.product("sku-123")
        print(product["title"])

asyncio.run(main())
```

Every call is `GET https://serve.cartiq.net/markets/{market}/v1/<tool>`.

## Configuration

```python
cartiq = CartIQ(
    api_key="...",                         # default: CARTIQ_API_KEY
    market="sg",                           # default: CARTIQ_MARKET, then "sg"
    base_url="https://serve.cartiq.net",   # default: CARTIQ_API_URL, then this
    timeout=30.0,                          # seconds per attempt; None disables
    max_retries=2,                         # automatic retries for retryable refusals
    max_retry_delay=60.0,                  # never sleep longer than this before a retry
    headers={"x-app": "my-agent"},
    http_client=None,                      # bring your own httpx.Client (you close it)
    on_response=lambda info: print(info.request_id, info.rate_limit),
)
```

`with_options(timeout=..., max_retries=..., max_retry_delay=..., headers=..., on_response=...)`
returns a copy with some settings changed, sharing the connection pool. Header overrides
merge with the existing headers; set a header value to `None` to remove it. Set
`on_response=None` to disable the hook for that copy. Omitted options keep their current
values, and the original client is unchanged.

### Markets

A client is scoped to one market (jurisdiction). `market()` returns a copy scoped to another,
sharing the settings and connection pool:

```python
sg = CartIQ()
us = sg.market("us")
us.product("sku-123")  # GET /markets/us/v1/product?sku_id=sku-123
```

### Corporate networks

`CartIQ` and `AsyncCartIQ` use `httpx` under the hood, which honours `HTTPS_PROXY`, `NO_PROXY`,
and `SSL_CERT_FILE` automatically. For explicit proxy, custom CA, OS trust store, or mTLS client
certificate configuration, pass a caller-owned `httpx.Client` or `httpx.AsyncClient`:

```python
import ssl
import httpx
from cartiq import CartIQ

ctx = ssl.create_default_context(cafile="/path/to/corporate-ca.pem")
ctx.load_cert_chain("/path/to/client.crt", "/path/to/client.key")  # mTLS, optional
# Or use the OS certificate store via the `truststore` package:
# import truststore
# ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

with httpx.Client(proxy="http://proxy.corp.local:8080", verify=ctx) as http:
    cartiq = CartIQ(http_client=http)
    print(cartiq.describe()["hard_facets"])
```

A caller-owned `http_client` is **not** closed by `CartIQ.close()` / `AsyncCartIQ.close()` (or
exiting `with CartIQ(http_client=http):`); close it yourself or manage it in its own `with` /
`async with` block. See [`examples/corporate_network.py`](examples/corporate_network.py) for both
sync and async examples.

## Tools

Required parameters are positional; optional ones are keyword-only.

| method | price |
|---|---|
| `search(q, *, region, max_price_minor, in_stock, max_price_age_secs, facets, filters, rerank_by, limit, currency)` | 1 x catalog_read |
| `describe()` | free |
| `resolve(q, *, region)` | 1 x catalog_read |
| `lookup(gtin)` | 1 x catalog_read |
| `browse(tag, *, in_stock, max_price_minor, limit, currency)` | 1 x catalog_read |
| `product(sku_id)` | 1 x catalog_read |
| `offers(sku_id, *, currency)` | 1 x catalog_read |
| `price_history(sku_id, *, days, currency)` | 3 x history_read |
| `compare(sku_ids)` | 5 x graph_traversal |
| `market_map(*, category, region, limit)` | 5 x graph_traversal |
| `gaps(*, category, region, limit)` | 5 x graph_traversal |
| `trend(*, category, region, limit)` | 5 x graph_traversal |
| `whitespace(*, category, region, limit)` | 5 x graph_traversal |
| `position(sku_id)` | 5 x graph_traversal |
| `alternatives(sku_id, *, limit, currency)` | 5 x graph_traversal |
| `why_not(merchant, url)` | 5 x graph_traversal |
| `brand_brief(brand, *, limit)` | 5 x graph_traversal |
| `assortment_gap(merchant, *, min_core, limit)` | 5 x graph_traversal |

Prices are the metered units each operation's `x-price` documents in the spec. A refusal is never
billed. Call `describe()` first: it is free and tells you which facets are hard (enforced) and
which are soft (refused as filters), which columns can be filtered and sorted, and which tools
the market serves.

List parameters (`facets`, `filters`, `sku_ids`) are sent as repeated query keys:

```python
cartiq.compare(["sku-a", "sku-b", "sku-c"])
# GET /markets/sg/v1/compare?sku_ids=sku-a&sku_ids=sku-b&sku_ids=sku-c
```

Some results are unions that say what kind of answer you got (`types.Lookup` is
`LookupMatch | LookupRefused`). Check the distinguishing key before use:

```python
result = cartiq.lookup("0012345678905")
if "sku_id" in result:
    print(result["sku_id"], result["title"])
else:
    print("not resolved:", result["refusal"], result["candidates"])
```

Every tool method also takes `request_options={"request_id": ..., "timeout": ...,
"max_retries": ...}`. A `request_id` is sent as `x-request-id`, so your logs and the API's
agree. `request(tool, params)` calls any tool by name, for tools newer than this SDK.

## Errors

Every refusal raises `CartIQError`:

```python
from cartiq import CartIQError

try:
    cartiq.product("nope")
except CartIQError as e:
    e.code         # "not_in_epoch", "invalid_key", "rate_limited", ...
    e.status       # 404
    e.retry        # "never" | "after_header" | "backoff" | "after_publication"
    e.request_id   # x-request-id: quote it when reporting a problem
    e.retry_after  # seconds, when the response carried retry-after
    e.message      # a sentence for a person; its wording may change
```

Branch on `code`. The full table, with each code's status, retry hint and meaning, is
`cartiq.ERROR_CODES`.

The SDK adds three codes of its own, with `status` `0` when no response arrived:
`connection_error`, `client_timeout`, and `unexpected_response` (a response that is not the API's
`{code, error}` shape, such as a proxy's HTML error page).

### Retries

| hint | what the client does |
|---|---|
| `backoff` | retries up to `max_retries` times with exponential backoff and jitter (0.5 s, 1 s, 2 s, ... capped at 8 s) |
| `after_header` | waits for `retry-after`, then retries; if that wait exceeds `max_retry_delay` it raises at once with `retry_after` set |
| `never` | raises at once |
| `after_publication` | raises at once: the market does not serve this tool yet |

Connection failures and client timeouts are retried like `backoff`. All tools are read-only `GET`
requests, so a retry is safe.

### Market readiness

A market whose catalog is still loading answers `503 jurisdiction_not_ready` (a `backoff` code).
The client retries it `max_retries` times and then raises, so check for that code if you call a
market that may not be live yet.

## Rate limits and request ids

Every response carries `x-request-id` and, on success, `x-ratelimit-limit` and
`x-ratelimit-remaining`. Limits are per serving replica. Read them with `on_response`:

```python
from cartiq import CartIQ, ResponseInfo

def watch(info: ResponseInfo) -> None:
    if info.rate_limit and info.rate_limit.remaining < 5:
        print("slow down", info.tool, info.rate_limit)

cartiq = CartIQ(on_response=watch)
```

`AsyncCartIQ` accepts both plain and `async def` hooks, awaiting the hook's result.

## Observability

Because `CartIQ` and `AsyncCartIQ` accept a caller-owned `httpx.Client` / `httpx.AsyncClient`, you
can instrument HTTP calls directly with `opentelemetry-instrumentation-httpx` and attach
`ResponseInfo` metadata (`tool`, `request_id`, `status`, `rate_limit`, `elapsed` in seconds)
to spans and metrics in `on_response` without adding OpenTelemetry to the SDK's runtime
dependencies.

See [`examples/otel.py`](examples/otel.py) for a self-contained console-exporter example:

```sh
CARTIQ_API_KEY=... uv run --group otel python examples/otel.py
```

## LangChain

The optional `langchain` extra works on Python 3.10+ and depends only on `langchain-core`.

```sh
pip install 'cartiq[langchain]'
# or
uv add 'cartiq[langchain]'
```

`cartiq_langchain_tools()` returns one `langchain_core.tools.StructuredTool` per CartIQ tool
(prefixed `cartiq_`, e.g. `cartiq_search`, `cartiq_describe`, `cartiq_compare`) with typed input
schemas, constraints, and descriptions generated from `spec/openapi.json`. `CartIQError` refusals
are returned as `{"error": {"code": ..., "message": ..., "retry": ...}}` so the model can recover cleanly.
The error also includes `retry_after` (seconds) and `request_id` when available;
absent optional values are omitted. The `retry` hint tells the agent whether to
retry (`backoff`, `after_header`, `after_publication`) or stop (`never`).

```python
from langchain_openai import ChatOpenAI  # install your preferred LangChain chat model provider

from cartiq.integrations.langchain import cartiq_langchain_tools

tools = cartiq_langchain_tools()
model = ChatOpenAI(model="gpt-4o-mini").bind_tools(tools)
```

Pass `only=["describe", "search", "product", "offers"]` to expose a subset. When `client` and
`async_client` are omitted, each `invoke()` / `ainvoke()` opens and closes a short-lived `CartIQ`
or `AsyncCartIQ` client using `CARTIQ_API_KEY` and `CARTIQ_MARKET`. Pass `client=CartIQ(...)`
and/or `async_client=AsyncCartIQ(...)` to share connection pools across calls (caller retains
ownership and closes supplied clients). When only a sync `client` is supplied, `ainvoke()` uses
LangChain's default thread-pool fallback against that client. When only an `AsyncCartIQ` client is
supplied (via `async_client=` or `client=`), sync `invoke()` raises `NotImplementedError`.
See [`examples/langchain_agent.py`](examples/langchain_agent.py).

## CrewAI

Install `pip install 'cartiq[crewai]'` (Python 3.10–3.13), then give an agent
CartIQ tools with generated Pydantic argument validation:

```python
from cartiq import CartIQ
from cartiq.integrations.crewai import cartiq_crewai_tools

with CartIQ() as client:
    tools = cartiq_crewai_tools(client, only=["search", "product", "offers"])
    print(tools[0].run(q="USB-C charger", limit=3))
```

Tools are named `cartiq_<tool>` and return JSON text. Omit `only` to expose all
generated tools; use unprefixed names to select a subset (unknown names raise `ValueError`).
Refusals return an `error` object containing `code`, `message`, `retry` and,
when available, `retry_after` and `request_id`. A supplied client stays open under
the caller's ownership. Without one, each invocation opens and closes its own
client using `CARTIQ_API_KEY`, `CARTIQ_MARKET` (default `sg`) and other SDK defaults.
Importing `cartiq` alone does not load CrewAI.

[crewai_research_crew.py](examples/crewai_research_crew.py) demonstrates a single-agent
crew that shortlists products. Run it explicitly after configuring CartIQ and your
CrewAI model provider credentials; crew execution can incur provider/API charges.
The integration tests use real CrewAI tools with mocked HTTP, set
`CREWAI_TELEMETRY_DISABLED=true`, deny socket connections, and never start a crew.

## Google ADK

The optional `adk` extra requires Python 3.11+. The core SDK also supports Python 3.10.

```sh
pip install 'cartiq[adk]'
# or
uv add 'cartiq[adk]'
```

`cartiq_adk_tools()` returns one `google.adk.tools.FunctionTool` per CartIQ tool (prefixed
`cartiq_`, e.g. `cartiq_search`, `cartiq_describe`, `cartiq_compare`) with typed keyword parameters
and docstrings generated from `spec/openapi.json`. `CartIQError` refusals are returned as
`{"error": {"code": ..., "message": ..., "retry": ...}}` so the model can recover cleanly.
The error also includes `retry_after` (seconds) and `request_id` when available;
absent optional values are omitted. The `retry` hint tells the agent whether to
retry (`backoff`, `after_header`, `after_publication`) or stop (`never`).

```python
from google.adk.agents import LlmAgent

from cartiq.integrations.adk import cartiq_adk_tools

agent = LlmAgent(
    name="cartiq_shopper",
    model="gemini-2.5-flash",
    instruction="Use CartIQ tools to ground product search and comparisons.",
    tools=cartiq_adk_tools(),
)
```

Pass `only=["describe", "search", "product", "offers"]` to expose a subset, or pass a shared
`client=AsyncCartIQ(...)` if you want connection pooling across calls (close the supplied client yourself).
When `client` is omitted, each call opens and closes an `AsyncCartIQ` client using
`CARTIQ_API_KEY` and `CARTIQ_MARKET`. See
[`examples/adk_agent.py`](examples/adk_agent.py).

### Using CartIQ over MCP in ADK

ADK's `McpToolset` can also connect directly to CartIQ's MCP server.
Install the `mcp` extra to use either transport below.

```sh
pip install 'google-adk[mcp]>=2.17,<3'
```

Use Streamable HTTP to connect to the hosted endpoint.

```python
import os

from google.adk.agents import LlmAgent
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

market = os.environ.get("CARTIQ_MARKET", "sg")
cartiq_mcp = McpToolset(
    connection_params=StreamableHTTPConnectionParams(
        url=f"https://serve.cartiq.net/markets/{market}/mcp",
        headers={"Authorization": f"Bearer {os.environ['CARTIQ_API_KEY']}"},
    )
)

agent = LlmAgent(
    name="cartiq_shopper",
    model="gemini-2.5-flash",
    tools=[cartiq_mcp],
)
```

To use the local `cartiq-mcp` stdio server, build the toolset as follows.

```python
import os

from google.adk.tools.mcp_tool import McpToolset, StdioConnectionParams
from mcp import StdioServerParameters

cartiq_mcp = McpToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command="cartiq-mcp",
            env={"CARTIQ_API_KEY": os.environ["CARTIQ_API_KEY"]},
        )
    )
)
```

## Versioning and support

Releases follow [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`).

### Public API

The public API is the names exported from `cartiq` (listed in `cartiq.__all__`), including the
generated response types exposed through `cartiq.types`. The documented `cartiq.integrations`
entry points (currently the `langchain` and `adk` extras) follow the same versioning and
deprecation rules. Names starting with `_` are internal and may change without notice. Error
messages (`CartIQError.message`) are also not part of the stable contract; branch on
`CartIQError.code` or `cartiq.ERROR_CODES` instead.

### What can change in a release

- Patch releases contain backward-compatible bug fixes and documentation updates.
- Minor releases contain backward-compatible additions, including new API tools, new optional
  parameters with defaults, new response fields, and new error codes. Branch on the codes in
  `cartiq.ERROR_CODES` rather than hard-coding assumptions about the current set.
- Removing or renaming public API, removing an API tool or error code, or changing public
  behavior incompatibly requires a major release.

While the package is at `0.x` (currently `0.1.0`), minor releases may still contain breaking
changes to the public API if necessary; those changes are called out in
[CHANGELOG.md](CHANGELOG.md). Patch releases during `0.x` do not intentionally break public API.
Once `1.0` is released, breaking changes only arrive in major releases.

### Supported Python versions

| Python version | Status |
|---|---|
| 3.10 | Supported (minimum) |
| 3.11 | Supported |
| 3.12 | Supported |
| 3.13 | Supported |

The core SDK supports Python 3.10 and newer versions listed here, matching `requires-python` and
the classifiers in `pyproject.toml`. CI runs the test suite on every supported version. The
optional `adk` extra requires Python 3.11+; the `langchain` extra works on Python 3.10+.

A Python version is dropped only after it reaches
[CPython end of life](https://devguide.python.org/versions/) or when a required dependency stops
supporting it. Dropping a version happens in a minor release and is noted in
[CHANGELOG.md](CHANGELOG.md); patch releases keep the same minimum Python version.

### Deprecations

Public API is deprecated with `warnings.warn(..., DeprecationWarning)` before it is removed, and
the deprecation message names the replacement or the reason. Deprecated API keeps working for at
least one minor release after the deprecation is announced, and the deprecation and planned
removal are recorded in [CHANGELOG.md](CHANGELOG.md). Removal then follows the versioning rules
above: a major release after `1.0`, or a minor release during `0.x`.

## Development

```sh
uv sync                              # creates .venv
uv run python scripts/generate.py    # regenerate types.py, _tools.py, _error_codes.py, integrations/_schemas.py
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest
uv build
```

`spec/openapi.json` is a vendored copy of the API contract. To update it, replace the file and
run the generator; the test suite fails if a tool path in the spec has no client method, and CI
fails if the generated modules are stale.

CI also audits the locked runtime and dev dependencies with `pip-audit`. To run the same checks
locally:

```sh
uv export --locked --no-hashes --format requirements-txt --no-dev > /tmp/requirements-runtime.txt
uvx pip-audit==2.9.0 -r /tmp/requirements-runtime.txt
uv export --locked --no-hashes --format requirements-txt --only-dev > /tmp/requirements-dev.txt
uvx pip-audit==2.9.0 -r /tmp/requirements-dev.txt
```

## Releasing

1. Turn the `## Unreleased` entries in [CHANGELOG.md](CHANGELOG.md) into a new `## [X.Y.Z] - YYYY-MM-DD` section (the brackets matter: the release workflow looks for `## [X.Y.Z]`), and bump `__version__` in `src/cartiq/_version.py`.
2. Tag the release commit `vX.Y.Z` and push the tag (`git tag vX.Y.Z && git push origin vX.Y.Z`).
3. The `Release` workflow builds and tests, creates the GitHub Release with that changelog section as its notes, then publishes to PyPI (once `PYPI_PUBLISH` is set). If the section is missing, the release job fails and nothing is published.

## License

MIT. See [LICENSE](LICENSE).
