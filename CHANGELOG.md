# Changelog

## Unreleased

- Google ADK: `cartiq_adk_tools()`, one ADK function tool per CartIQ tool, and docs for the MCP route (#20).

## 0.1.0

- First release: sync `CartIQ` and async `AsyncCartIQ` clients with a typed method for every
  `/markets/{jurisdiction}/v1/<tool>` route, TypedDict results generated from the OpenAPI
  contract, `CartIQError` with the API's closed code set, and automatic retries for `backoff`
  and `after_header` refusals.
