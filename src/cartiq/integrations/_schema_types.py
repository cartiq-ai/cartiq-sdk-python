"""Types and conversions shared by integrations using the generated schemas."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, Literal, TypeAlias

ScalarType: TypeAlias = Literal["string", "integer", "boolean", "number"]
ParamType: TypeAlias = Literal["string", "integer", "boolean", "number", "array"]

_SCALAR_PYTHON_TYPES: Final[Mapping[ScalarType, Any]] = MappingProxyType(
    {
        "string": str,
        "integer": int,
        "boolean": bool,
        "number": float,
    }
)
_ARRAY_PYTHON_TYPES: Final[Mapping[ScalarType, Any]] = MappingProxyType(
    {
        "string": list[str],
        "integer": list[int],
        "boolean": list[bool],
        "number": list[float],
    }
)


@dataclass(frozen=True)
class ParamSchema:
    """Schema metadata for one query parameter of a CartIQ tool."""

    name: str
    type: ParamType
    description: str
    required: bool
    items_type: ScalarType | None = None
    default: str | int | float | bool | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    min_items: int | None = None
    max_items: int | None = None
    max_length: int | None = None
    item_max_length: int | None = None

    def python_type(self) -> Any:
        """Runtime Python type annotation for this parameter."""
        if self.type == "array":
            if self.items_type is None:  # pragma: no cover
                raise ValueError(f"array parameter {self.name!r} is missing items_type")
            base: Any = _ARRAY_PYTHON_TYPES[self.items_type]
        else:
            base = _SCALAR_PYTHON_TYPES[self.type]
        return base if self.required else base | None

    def doc_description(self) -> str:
        """Parameter description including server default note when declared."""
        if self.default is None:
            return self.description
        return f"{self.description} (server default: {json.dumps(self.default)})"

    def json_schema(self) -> dict[str, Any]:
        """JSON Schema property definition for this parameter."""
        schema: dict[str, Any] = {"type": self.type}
        if self.description:
            schema["description"] = self.doc_description()
        if self.type == "array" and self.items_type is not None:
            item_schema: dict[str, Any] = {"type": self.items_type}
            if self.item_max_length is not None:
                item_schema["maxLength"] = self.item_max_length
            schema["items"] = item_schema
        if self.default is not None:
            schema["default"] = self.default
        if self.minimum is not None:
            schema["minimum"] = self.minimum
        if self.maximum is not None:
            schema["maximum"] = self.maximum
        if self.min_items is not None:
            schema["minItems"] = self.min_items
        if self.max_items is not None:
            schema["maxItems"] = self.max_items
        if self.max_length is not None:
            schema["maxLength"] = self.max_length
        return schema


@dataclass(frozen=True)
class ToolSchema:
    """Schema metadata for one CartIQ tool endpoint."""

    name: str
    summary: str
    description: str
    price: str
    params: tuple[ParamSchema, ...]

    def docstring(self) -> str:
        """Google-style tool docstring built from spec metadata."""
        parts = [self.description or self.summary, self.price]
        text = "\n\n".join(part for part in parts if part)
        if not self.params:
            return text
        args_block = "\n".join(f"    {p.name}: {p.doc_description()}" for p in self.params)
        return f"{text}\n\nArgs:\n{args_block}"

    def input_json_schema(self) -> dict[str, Any]:
        """JSON Schema object describing the tool's keyword arguments."""
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {p.name: p.json_schema() for p in self.params},
        }
        required = [p.name for p in self.params if p.required]
        if required:
            schema["required"] = required
        return schema
