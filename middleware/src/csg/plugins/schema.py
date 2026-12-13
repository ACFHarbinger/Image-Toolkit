"""A small JSON Schema subset for plugin operation inputs, options and outputs.

Plugins exchange numpy arrays, which JSON Schema cannot describe, so this adds
an ``ndarray`` type with ``dtype``, ``ndim`` and ``shape`` keywords. Keywords
outside the subset are rejected when the manifest loads instead of being
silently ignored at run time.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

from middleware.src.csg.plugins.errors import PluginError


class SchemaValidationError(PluginError):
    """Raised when a value does not match an operation's declared schema."""


def _is_integer(value: Any) -> bool:
    return isinstance(value, int | np.integer) and not isinstance(value, bool | np.bool_)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float | np.integer | np.floating) and not isinstance(value, bool | np.bool_)


TYPES: dict[str, Callable[[Any], bool]] = {
    "object": lambda value: isinstance(value, Mapping),
    "array": lambda value: isinstance(value, list | tuple),
    "string": lambda value: isinstance(value, str),
    "integer": _is_integer,
    "number": _is_number,
    "boolean": lambda value: isinstance(value, bool | np.bool_),
    "null": lambda value: value is None,
    "ndarray": lambda value: isinstance(value, np.ndarray),
}

_ANNOTATIONS = frozenset({"title", "description", "default", "examples"})


def _kind(value: Any) -> str:
    if isinstance(value, np.ndarray):
        return f"ndarray {value.dtype} {tuple(value.shape)}"
    for name in ("null", "boolean", "integer", "number", "string", "array", "object"):
        if TYPES[name](value):
            return name
    return type(value).__name__


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else [value]


# --- schema definition checks (manifest load time) -------------------------


def _check_type(value: Any, where: str) -> None:
    for name in _as_list(value):
        if name not in TYPES:
            raise ValueError(f"{where}: unknown type {name!r}; use one of {', '.join(TYPES)}")


def _check_subschema(value: Any, where: str) -> None:
    check_schema(value, where)


def _check_properties(value: Any, where: str) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{where}: 'properties' must be an object")
    for name, schema in value.items():
        check_schema(schema, f"{where}.{name}")


def _check_additional(value: Any, where: str) -> None:
    if not isinstance(value, bool):
        check_schema(value, where)


def _check_strings(value: Any, where: str) -> None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{where}: expected a list of strings")


def _check_count(value: Any, where: str) -> None:
    if not _is_integer(value) or value < 0:
        raise ValueError(f"{where}: expected a non-negative integer")


def _check_bound(value: Any, where: str) -> None:
    if not _is_number(value):
        raise ValueError(f"{where}: expected a number")


def _check_list(value: Any, where: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{where}: expected a list")


def _check_pattern(value: Any, where: str) -> None:
    try:
        re.compile(value)
    except (re.error, TypeError) as error:
        raise ValueError(f"{where}: invalid pattern: {error}") from None


def _check_any_of(value: Any, where: str) -> None:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{where}: 'anyOf' must be a non-empty list")
    for index, schema in enumerate(value):
        check_schema(schema, f"{where}[{index}]")


def _check_dtype(value: Any, where: str) -> None:
    for name in _as_list(value):
        try:
            dtype = np.dtype(name)
        except TypeError:
            raise ValueError(f"{where}: unknown dtype {name!r}") from None
        if dtype.hasobject:
            raise ValueError(f"{where}: object dtypes cannot cross the worker boundary")


def _check_ndim(value: Any, where: str) -> None:
    for item in _as_list(value):
        _check_count(item, where)


def _check_shape(value: Any, where: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{where}: expected a list of non-negative integers or null")
    for item in value:
        if item is not None:
            _check_count(item, where)


_SCHEMA_CHECKS: dict[str, Callable[[Any, str], None]] = {
    "type": _check_type,
    "properties": _check_properties,
    "required": _check_strings,
    "additionalProperties": _check_additional,
    "items": _check_subschema,
    "minItems": _check_count,
    "maxItems": _check_count,
    "minLength": _check_count,
    "maxLength": _check_count,
    "minimum": _check_bound,
    "maximum": _check_bound,
    "exclusiveMinimum": _check_bound,
    "exclusiveMaximum": _check_bound,
    "enum": _check_list,
    "const": lambda value, where: None,
    "pattern": _check_pattern,
    "anyOf": _check_any_of,
    "dtype": _check_dtype,
    "ndim": _check_ndim,
    "shape": _check_shape,
}

SUPPORTED_KEYWORDS = frozenset(_SCHEMA_CHECKS) | _ANNOTATIONS


def check_schema(schema: Any, where: str) -> None:
    """Raise ``ValueError`` if ``schema`` is not a schema this validator understands."""
    if not isinstance(schema, dict):
        raise ValueError(f"{where}: a schema must be a JSON object")
    for keyword, value in schema.items():
        if keyword in _ANNOTATIONS:
            continue
        check = _SCHEMA_CHECKS.get(keyword)
        if check is None:
            raise ValueError(
                f"{where}: unsupported schema keyword {keyword!r}; supported: {', '.join(sorted(SUPPORTED_KEYWORDS))}"
            )
        check(value, f"{where}.{keyword}")


# --- value validation (before launch, and on results) ----------------------


def _fail(path: str, message: str) -> None:
    raise SchemaValidationError(f"{path}: {message}")


def _validate_type(value: Any, expected: Any, path: str) -> None:
    names = _as_list(expected)
    if not any(TYPES[name](value) for name in names):
        _fail(path, f"expected {' or '.join(names)}, got {_kind(value)}")


def _validate_object(value: Any, schema: dict[str, Any], path: str) -> None:
    if not isinstance(value, Mapping):
        return
    properties = schema.get("properties", {})
    for name in schema.get("required", ()):
        if name not in value:
            _fail(path, f"missing required field {name!r}")
    additional = schema.get("additionalProperties", True)
    for name, item in value.items():
        if name in properties:
            validate(item, properties[name], f"{path}.{name}")
        elif additional is False:
            allowed = ", ".join(sorted(properties)) or "none"
            _fail(path, f"unexpected field {name!r}; allowed: {allowed}")
        elif isinstance(additional, dict):
            validate(item, additional, f"{path}.{name}")


def _validate_sized(value: Any, schema: dict[str, Any], path: str) -> None:
    if isinstance(value, list | tuple):
        if "items" in schema:
            for index, item in enumerate(value):
                validate(item, schema["items"], f"{path}[{index}]")
        size, noun = len(value), "items"
    elif isinstance(value, str):
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            _fail(path, f"does not match pattern {schema['pattern']!r}")
        size, noun = len(value), "characters"
    else:
        return
    low = schema.get("minItems" if noun == "items" else "minLength")
    high = schema.get("maxItems" if noun == "items" else "maxLength")
    if low is not None and size < low:
        _fail(path, f"needs at least {low} {noun}, got {size}")
    if high is not None and size > high:
        _fail(path, f"allows at most {high} {noun}, got {size}")


_BOUNDS: tuple[tuple[str, Callable[[Any, Any], bool], str], ...] = (
    ("minimum", lambda value, bound: value >= bound, ">="),
    ("maximum", lambda value, bound: value <= bound, "<="),
    ("exclusiveMinimum", lambda value, bound: value > bound, ">"),
    ("exclusiveMaximum", lambda value, bound: value < bound, "<"),
)


def _validate_number(value: Any, schema: dict[str, Any], path: str) -> None:
    if not _is_number(value):
        return
    for keyword, holds, symbol in _BOUNDS:
        if keyword in schema and not holds(value, schema[keyword]):
            _fail(path, f"must be {symbol} {schema[keyword]}, got {value}")


def _validate_array(value: Any, schema: dict[str, Any], path: str) -> None:
    if not isinstance(value, np.ndarray):
        return
    if "dtype" in schema:
        allowed = [np.dtype(name) for name in _as_list(schema["dtype"])]
        if value.dtype not in allowed:
            _fail(path, f"expected dtype {' or '.join(map(str, allowed))}, got {value.dtype}")
    if "ndim" in schema and value.ndim not in _as_list(schema["ndim"]):
        _fail(path, f"expected ndim {schema['ndim']}, got shape {tuple(value.shape)}")
    shape = schema.get("shape")
    if shape is not None:
        matches = len(shape) == value.ndim and all(
            want in (None, got) for want, got in zip(shape, value.shape, strict=False)
        )
        if not matches:
            _fail(path, f"expected shape {shape}, got {list(value.shape)}")


def _validate_choice(value: Any, schema: dict[str, Any], path: str) -> None:
    if "const" in schema and not _equal(value, schema["const"]):
        _fail(path, f"must be {schema['const']!r}")
    if "enum" in schema and not any(_equal(value, option) for option in schema["enum"]):
        _fail(path, f"must be one of {schema['enum']!r}")
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                validate(value, option, path)
                return
            except SchemaValidationError:
                continue
        _fail(path, f"matches none of the allowed forms (got {_kind(value)})")


def _equal(value: Any, expected: Any) -> bool:
    if isinstance(value, np.ndarray) or isinstance(value, bool | np.bool_) != isinstance(expected, bool):
        return False
    return bool(value == expected)


def validate(value: Any, schema: dict[str, Any], path: str) -> None:
    """Raise :class:`SchemaValidationError` naming the first mismatch under ``path``."""
    if "type" in schema:
        _validate_type(value, schema["type"], path)
    _validate_choice(value, schema, path)
    _validate_object(value, schema, path)
    _validate_sized(value, schema, path)
    _validate_number(value, schema, path)
    _validate_array(value, schema, path)
