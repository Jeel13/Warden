"""Strict JSON parsing for policy management bodies. Pure.

Rejects duplicate keys at any depth, non-finite numbers, oversized bodies, deep nesting and non-UTF-8."""

import json
from typing import Any

MAX_BYTES = 64 * 1024
MAX_DEPTH = 12


class StrictJsonError(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise StrictJsonError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise StrictJsonError("non-finite number")


def _depth(value: Any, level: int = 1) -> int:
    if level > MAX_DEPTH:
        raise StrictJsonError("nesting too deep")
    if isinstance(value, dict):
        return max([level] + [_depth(v, level + 1) for v in value.values()])
    if isinstance(value, list):
        return max([level] + [_depth(v, level + 1) for v in value])
    return level


def loads_strict(raw: bytes) -> Any:
    if len(raw) > MAX_BYTES:
        raise StrictJsonError("body too large")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_reject_constant)
    except StrictJsonError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise StrictJsonError("invalid json") from None
    _depth(data)
    return data
