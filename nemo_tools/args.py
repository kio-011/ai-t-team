"""Проверка аргументов, которые прислала модель (ядро проверяет только схему)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nemo_tools.errors import INVALID_REQUEST, ToolError


def _invalid(name: str, expected: str) -> ToolError:
    return ToolError(INVALID_REQUEST, f"Аргумент '{name}' должен быть {expected}")


def require_str(args: Mapping[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str):
        raise _invalid(name, "строкой")
    return value


def optional_str(args: Mapping[str, Any], name: str, *, default: str) -> str:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, str):
        raise _invalid(name, "строкой")
    return value


def optional_int(
    args: Mapping[str, Any],
    name: str,
    *,
    default: int | None = None,
    minimum: int | None = None,
) -> int | None:
    value = args.get(name)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(name, "целым числом")
    if minimum is not None and value < minimum:
        raise ToolError(INVALID_REQUEST, f"Аргумент '{name}' должен быть не меньше {minimum}")
    return value


def optional_bool(args: Mapping[str, Any], name: str, *, default: bool = False) -> bool:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _invalid(name, "true или false")
    return value
