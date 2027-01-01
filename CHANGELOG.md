# Changelog

Releases follow [Semantic Versioning](https://semver.org/) and the public API, Python support,
and deprecation policy in [Versioning and support](README.md#versioning-and-support).

## Unreleased

- CI audits the locked runtime and dev dependencies with pip-audit, on every pull request and weekly (#12).
- The core SDK is now tested and classified for Python 3.14 (#5).
- `CartIQ` and `AsyncCartIQ` have a readable `repr` that never includes the API key (#31).
- `AsyncCartIQ` awaits an async `on_response` hook instead of silently dropping it (#26).
- CrewAI: `cartiq_crewai_tools()`, one CrewAI tool per CartIQ tool (#19).

- `ResponseInfo.elapsed` gives each attempt's duration in seconds (#28).

- `with_options()` accepts `headers` and `on_response` (#29).

- LangChain and ADK tool errors include `retry`, `retry_after` and `request_id` (#30).

- A negative `max_retry_delay` raises `ValueError` when the client is created instead of crashing on the first retry (#25).
- An invalid `request_id` raises `ValueError` before the request is sent (#27).
- LangChain: `cartiq_langchain_tools()`, one `langchain-core` `StructuredTool` per CartIQ tool with sync/async support, generated schemas, and a runnable agent example (#3).
- Google ADK: `cartiq_adk_tools()`, one ADK function tool per CartIQ tool, and docs for the MCP route (#20).
- Docs and examples: corporate-network setup through `http_client` (#15), an OpenTelemetry tracing example using `http_client` and `on_response` (#16), and examples that run offline with HTTPX `MockTransport` (#9).

## 0.1.0

- First release: sync `CartIQ` and async `AsyncCartIQ` clients with a typed method for every
  `/markets/{jurisdiction}/v1/<tool>` route, TypedDict results generated from the OpenAPI
  contract, `CartIQError` with the API's closed code set, and automatic retries for `backoff`
  and `after_header` refusals.
