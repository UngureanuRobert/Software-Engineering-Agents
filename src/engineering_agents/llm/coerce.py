"""Repair one common mistake of local models before validating structured output: a list or an object sent as a
string (``"criteria": "[{'id': 'AC1', ...}]"``), as JSON or as a Python literal, at any depth of the expected
model. The string is parsed only where the schema expects a container, and only with ``json`` or
``ast.literal_eval`` (literals only, never code). Anything else is left for validation to report."""

from __future__ import annotations

import ast
import json
import types
import typing
from typing import Any

from pydantic import BaseModel


def _parse_container(text: str) -> Any:
    stripped = text.strip()
    if not stripped or stripped[0] not in "[{(":
        return None
    try:
        value = json.loads(stripped)
    except ValueError:
        try:
            value = ast.literal_eval(stripped)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            return None
    if isinstance(value, tuple):
        value = list(value)
    return value if isinstance(value, list | dict) else None


def _unwrap(annotation: Any) -> list[Any]:
    """The concrete types an annotation allows (Optional and unions unwrapped)."""
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        return [t for arg in typing.get_args(annotation) for t in _unwrap(arg)]
    return [annotation]


def _coerce(annotation: Any, value: Any) -> Any:
    for candidate in _unwrap(annotation):
        origin = typing.get_origin(candidate)
        is_model = isinstance(candidate, type) and issubclass(candidate, BaseModel)
        wants_container = is_model or origin in (list, dict, set, tuple) or candidate in (list, dict)
        if not wants_container:
            continue
        if isinstance(value, str):
            parsed = _parse_container(value)
            if parsed is None:
                continue
            value = parsed
        if is_model and isinstance(value, dict):
            return coerce_for(candidate, value)
        if origin is list and isinstance(value, list):
            (item_type,) = typing.get_args(candidate) or (Any,)
            return [_coerce(item_type, item) for item in value]
        if origin is dict and isinstance(value, dict):
            args = typing.get_args(candidate)
            item_type = args[1] if len(args) == 2 else Any
            return {k: _coerce(item_type, v) for k, v in value.items()}
        return value
    return value


def coerce_for(model: type[BaseModel], data: dict[str, Any]) -> dict[str, Any]:
    """``data`` with container fields that arrived as strings parsed into containers (recursively)."""
    hints = typing.get_type_hints(model)
    fixed = dict(data)
    for name, field in model.model_fields.items():
        key = name if name in fixed else field.alias
        if key is None or key not in fixed:
            continue
        fixed[key] = _coerce(hints.get(name, field.annotation), fixed[key])
    return fixed
