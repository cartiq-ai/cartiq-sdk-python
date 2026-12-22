# Changelog

## Unreleased

- LangChain: `cartiq_langchain_tools()`, one `langchain-core` `StructuredTool` per CartIQ tool with sync/async support, generated schemas, and a runnable agent example (#3).
- Google ADK: `cartiq_adk_tools()`, one ADK function tool per CartIQ tool, and docs for the MCP route (#20).
- Docs and examples: corporate-network setup through `http_client` (#15), an OpenTelemetry tracing example using `http_client` and `on_response` (#16), and examples that run offline with HTTPX `MockTransport` (#9).

## 0.1.0

- First release: sync `CartIQ` and async `AsyncCartIQ` clients with a typed method for every
  `/markets/{jurisdiction}/v1/<tool>` route, TypedDict results generated from the OpenAPI
  contract, `CartIQError` with the API's closed code set, and automatic retries for `backoff`
  and `after_header` refusals.
