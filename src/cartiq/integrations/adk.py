# mypy: disable-error-code="import-not-found"
"""Google ADK integration: one ADK ``FunctionTool`` per CartIQ tool.

Requires Python 3.11+ and the ``adk`` extra (``pip install 'cartiq[adk]'``).
"""

from __future__ import annotations

import inspect
import operator
from collections.abc import Callable, Coroutine, Iterable
from typing import Annotated, Any, cast

from cartiq import AsyncCartIQ, CartIQError
from cartiq.integrations._schema_types import ToolSchema
from cartiq.integrations._schemas import select_tools

try:
    from google.adk.tools.function_tool import FunctionTool
    from pydantic import Field
except ModuleNotFoundError as exc:
    if exc.name not in {"google", "google.adk", "pydantic"}:
        raise
    raise ImportError(
        "Google ADK integration requires `google-adk` (Python 3.11+). "
        "Install it with: pip install 'cartiq[adk]'"
    ) from exc

__all__ = ["cartiq_adk_tools"]

_TOOL_PREFIX = "cartiq_"


def _annotated_param_type(py_type: Any, description: str) -> Any:
    """Attach a Pydantic Field description to a runtime parameter type."""
    return operator.getitem(Annotated, (py_type, Field(description=description)))


def _build_tool_callable(
    schema: ToolSchema,
    client: AsyncCartIQ | None,
) -> Callable[..., Coroutine[Any, Any, dict[str, Any]]]:
    tool_name = schema.name
    fn_name = f"{_TOOL_PREFIX}{tool_name}"

    parameters: list[inspect.Parameter] = []
    annotations: dict[str, Any] = {}
    for param in schema.params:
        annotation = _annotated_param_type(param.python_type(), param.doc_description())
        default = inspect.Parameter.empty if param.required else None
        parameters.append(
            inspect.Parameter(
                param.name,
                inspect.Parameter.KEYWORD_ONLY,
                default=default,
                annotation=annotation,
            )
        )
        annotations[param.name] = annotation
    annotations["return"] = dict[str, Any]
    signature = inspect.Signature(parameters, return_annotation=dict[str, Any])

    async def tool_fn(**kwargs: Any) -> dict[str, Any]:
        bound = signature.bind(**kwargs)
        bound.apply_defaults()
        params = {key: value for key, value in bound.arguments.items() if value is not None}
        try:
            if client is not None:
                raw = await client.request(tool_name, params or None)
            else:
                async with AsyncCartIQ() as managed:
                    raw = await managed.request(tool_name, params or None)
        except CartIQError as exc:
            return {"error": {"code": exc.code, "message": exc.message}}
        if isinstance(raw, dict):
            return dict(raw)
        return {"result": raw}

    tool_fn.__name__ = fn_name
    tool_fn.__qualname__ = fn_name
    tool_fn.__doc__ = schema.docstring()
    tool_fn.__annotations__ = annotations
    cast(Any, tool_fn).__signature__ = signature
    return tool_fn


def cartiq_adk_tools(
    client: AsyncCartIQ | None = None,
    only: Iterable[str] | None = None,
) -> list[FunctionTool]:
    """Return one Google ADK :class:`FunctionTool` per CartIQ tool.

    Each tool is named ``cartiq_<tool>`` with typed keyword parameters and a
    docstring generated from CartIQ's OpenAPI specification. Tool calls return
    plain ``dict`` payloads; :class:`cartiq.CartIQError` refusals and transport
    failures come back as ``{"error": {"code": ..., "message": ...}}``.

    Args:
        client: Optional shared :class:`cartiq.AsyncCartIQ` client. When
            supplied, the caller retains ownership and is responsible for
            closing it. When omitted, each tool call opens and closes a
            short-lived ``AsyncCartIQ`` client using environment defaults.
        only: Optional subset of CartIQ tool names (from :data:`cartiq.TOOLS`)
            to expose. Unknown names raise :class:`ValueError`.
    """
    schemas = select_tools(only)
    return [FunctionTool(_build_tool_callable(schema, client)) for schema in schemas]
