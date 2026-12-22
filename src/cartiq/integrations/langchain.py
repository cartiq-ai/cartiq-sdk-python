# mypy: disable-error-code="import-not-found"
"""LangChain integration: one LangChain ``StructuredTool`` per CartIQ tool.

Requires Python 3.10+ and the ``langchain`` extra (``pip install 'cartiq[langchain]'``).
"""

from __future__ import annotations

import inspect
import operator
from collections.abc import Callable, Coroutine, Iterable
from functools import cache
from types import GenericAlias
from typing import Annotated, Any, cast

from cartiq import AsyncCartIQ, CartIQ, CartIQError
from cartiq.integrations._schema_types import ParamSchema, ToolSchema
from cartiq.integrations._schemas import select_tools

try:
    from langchain_core.tools import StructuredTool
    from pydantic import ConfigDict, Field, create_model
except ModuleNotFoundError as exc:
    if exc.name not in {"pydantic", "langchain_core"}:
        raise
    raise ImportError(
        "LangChain integration requires `langchain-core`. "
        "Install it with: pip install 'cartiq[langchain]'"
    ) from exc

__all__ = ["cartiq_langchain_tools"]

_TOOL_PREFIX = "cartiq_"


def _format_result(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    return {"result": raw}


def _format_error(exc: CartIQError) -> dict[str, Any]:
    return {"error": {"code": exc.code, "message": exc.message}}


def _param_field_type(param: ParamSchema) -> Any:
    """Return the Pydantic field annotation for a parameter, preserving item constraints."""
    if param.type == "array" and param.item_max_length is not None and param.items_type == "string":
        item_type = operator.getitem(Annotated, (str, Field(max_length=param.item_max_length)))
        array_type: Any = GenericAlias(list, (item_type,))
        return array_type if param.required else array_type | None
    return param.python_type()


@cache
def _build_args_schema(schema: ToolSchema) -> Any:
    """Build a Pydantic input model from a generated ``ToolSchema``."""
    fields: dict[str, Any] = {}
    for param in schema.params:
        field_kwargs: dict[str, Any] = {"description": param.doc_description()}
        if param.minimum is not None:
            field_kwargs["ge"] = param.minimum
        if param.maximum is not None:
            field_kwargs["le"] = param.maximum
        if param.min_items is not None:
            field_kwargs["min_length"] = param.min_items
        if param.max_items is not None:
            field_kwargs["max_length"] = param.max_items
        if param.max_length is not None:
            field_kwargs["max_length"] = param.max_length
        default: Any = ... if param.required else None
        fields[param.name] = (_param_field_type(param), Field(default=default, **field_kwargs))

    model_name = "CartIQ" + "".join(part.capitalize() for part in schema.name.split("_")) + "Input"
    return create_model(
        model_name,
        __config__=ConfigDict(extra="forbid"),
        **fields,
    )


def _build_signature(schema: ToolSchema) -> inspect.Signature:
    parameters = [
        inspect.Parameter(
            param.name,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            default=inspect.Parameter.empty if param.required else None,
            annotation=param.python_type(),
        )
        for param in schema.params
    ]
    return inspect.Signature(parameters, return_annotation=dict[str, Any])


def _extract_params(
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> dict[str, Any] | None:
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    params = {key: value for key, value in bound.arguments.items() if value is not None}
    return params or None


def _resolve_clients(
    client: CartIQ | AsyncCartIQ | None,
    async_client: AsyncCartIQ | None,
) -> tuple[CartIQ | None, AsyncCartIQ | None, bool]:
    """Validate and resolve caller-supplied clients and stateless mode."""
    if async_client is not None and not isinstance(async_client, AsyncCartIQ):
        raise TypeError("async_client must be an AsyncCartIQ instance")
    if isinstance(client, AsyncCartIQ):
        if async_client is not None:
            raise ValueError(
                "pass an AsyncCartIQ instance via either `client` or `async_client`, not both"
            )
        return None, client, False
    if client is not None and not isinstance(client, CartIQ):
        raise TypeError("client must be a CartIQ or AsyncCartIQ instance")
    stateless = client is None and async_client is None
    return client, async_client, stateless


def _build_tool(
    schema: ToolSchema,
    sync_client: CartIQ | None,
    async_client: AsyncCartIQ | None,
    *,
    stateless: bool,
) -> StructuredTool:
    tool_name = schema.name
    fn_name = f"{_TOOL_PREFIX}{tool_name}"
    description = schema.docstring()
    signature = _build_signature(schema)
    annotations = {param.name: param.python_type() for param in schema.params}
    annotations["return"] = dict[str, Any]

    sync_fn: Callable[..., dict[str, Any]] | None = None
    if stateless or sync_client is not None:

        def _call_sync(*args: Any, **kwargs: Any) -> dict[str, Any]:
            params = _extract_params(signature, args, kwargs)
            try:
                if sync_client is not None:
                    raw = sync_client.request(tool_name, params)
                else:
                    with CartIQ() as managed:
                        raw = managed.request(tool_name, params)
            except CartIQError as exc:
                return _format_error(exc)
            return _format_result(raw)

        _call_sync.__name__ = fn_name
        _call_sync.__qualname__ = fn_name
        _call_sync.__doc__ = description
        _call_sync.__annotations__ = annotations
        cast(Any, _call_sync).__signature__ = signature
        sync_fn = _call_sync

    async_fn: Callable[..., Coroutine[Any, Any, dict[str, Any]]] | None = None
    if stateless or async_client is not None:

        async def _call_async(*args: Any, **kwargs: Any) -> dict[str, Any]:
            params = _extract_params(signature, args, kwargs)
            try:
                if async_client is not None:
                    raw = await async_client.request(tool_name, params)
                else:
                    async with AsyncCartIQ() as managed:
                        raw = await managed.request(tool_name, params)
            except CartIQError as exc:
                return _format_error(exc)
            return _format_result(raw)

        _call_async.__name__ = fn_name
        _call_async.__qualname__ = fn_name
        _call_async.__doc__ = description
        _call_async.__annotations__ = annotations
        cast(Any, _call_async).__signature__ = signature
        async_fn = _call_async

    return StructuredTool.from_function(
        func=sync_fn,
        coroutine=async_fn,
        name=fn_name,
        description=description,
        args_schema=_build_args_schema(schema),
    )


def cartiq_langchain_tools(
    client: CartIQ | AsyncCartIQ | None = None,
    only: Iterable[str] | None = None,
    *,
    async_client: AsyncCartIQ | None = None,
) -> list[StructuredTool]:
    """Return one LangChain :class:`StructuredTool` per CartIQ tool.

    Each tool is named ``cartiq_<tool>`` with typed input schemas, constraints,
    and descriptions generated from CartIQ's OpenAPI specification. Tool calls
    return plain ``dict`` payloads. :class:`cartiq.CartIQError` refusals and
    transport failures come back as ``{"error": {"code": ..., "message": ...}}``.

    Client ownership and sync/async behavior:

    - When both ``client`` and ``async_client`` are omitted (default), each
      sync ``invoke()`` opens and closes a scoped :class:`cartiq.CartIQ` client
      and each async ``ainvoke()`` opens and closes a scoped
      :class:`cartiq.AsyncCartIQ` client using environment defaults.
    - When only a sync :class:`cartiq.CartIQ` client is supplied, ``invoke()``
      uses it directly and ``ainvoke()`` falls back to LangChain's default
      thread-pool execution of that same client without creating an environment
      async client.
    - When only an :class:`cartiq.AsyncCartIQ` client is supplied (via
      ``async_client=`` or ``client=``), ``ainvoke()`` uses it directly and
      sync ``invoke()`` raises :class:`NotImplementedError`.
    - When both are supplied, ``invoke()`` uses ``client`` and ``ainvoke()``
      uses ``async_client``. Caller-supplied clients are never closed by the
      tools.

    Args:
        client: Optional shared :class:`cartiq.CartIQ` (or
            :class:`cartiq.AsyncCartIQ` for async-only usage). Caller retains
            ownership and is responsible for closing it.
        only: Optional subset of CartIQ tool names (from :data:`cartiq.TOOLS`)
            to expose. Unknown names raise :class:`ValueError`.
        async_client: Optional shared :class:`cartiq.AsyncCartIQ` for async
            ``ainvoke()`` calls. Caller retains ownership and is responsible
            for closing it.
    """
    sync_client, resolved_async, stateless = _resolve_clients(client, async_client)
    schemas = select_tools(only)
    return [
        _build_tool(schema, sync_client, resolved_async, stateless=stateless) for schema in schemas
    ]
