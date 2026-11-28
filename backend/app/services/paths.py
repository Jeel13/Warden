"""Pure path-template and request-path handling. Standard library only.

Templates support literal segments and simple `{name}` parameters. There are no regular
expressions, wildcards or catch-all segments. Request paths are validated in their raw,
undecoded form, so any percent-encoding is rejected rather than interpreted.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

MAX_SEGMENTS = 8
MAX_SEGMENT_LENGTH = 64
MAX_TEMPLATE_LENGTH = 200
MAX_PATH_LENGTH = 512

_LITERAL = re.compile(r"[A-Za-z0-9_-]{1,64}")
_PARAM_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_PARAM_VALUE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_REQUEST_PATH = re.compile(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*")


class InvalidTemplate(ValueError):
    pass


class InvalidPath(ValueError):
    pass


@dataclass(frozen=True)
class Literal:
    text: str


@dataclass(frozen=True)
class Param:
    name: str


Segment = Literal | Param


def parse_template(template: str) -> tuple[Segment, ...]:
    if not isinstance(template, str) or not template or len(template) > MAX_TEMPLATE_LENGTH:
        raise InvalidTemplate("invalid template")
    if not template.startswith("/") or template.endswith("/"):
        raise InvalidTemplate("invalid template")
    raw_segments = template[1:].split("/")
    if len(raw_segments) > MAX_SEGMENTS:
        raise InvalidTemplate("too many segments")
    segments: list[Segment] = []
    seen: set[str] = set()
    for raw in raw_segments:
        if raw.startswith("{") and raw.endswith("}"):
            name = raw[1:-1]
            if not _PARAM_NAME.fullmatch(name) or name in seen:
                raise InvalidTemplate("invalid parameter")
            seen.add(name)
            segments.append(Param(name))
        elif _LITERAL.fullmatch(raw):
            segments.append(Literal(raw))
        else:
            raise InvalidTemplate("invalid segment")
    return tuple(segments)


def param_names(segments: Sequence[Segment]) -> tuple[str, ...]:
    return tuple(s.name for s in segments if isinstance(s, Param))


def route_signature(method: str, segments: Sequence[Segment]) -> str:
    path = "/" + "/".join(s.text if isinstance(s, Literal) else "{}" for s in segments)
    return f"{method} {path}"


def templates_overlap(a: Sequence[Segment], b: Sequence[Segment]) -> bool:
    """True if some concrete path could match both templates (method is compared by the caller)."""
    if len(a) != len(b):
        return False
    for x, y in zip(a, b, strict=True):
        if isinstance(x, Literal) and isinstance(y, Literal) and x.text != y.text:
            return False
    return True


def validate_request_path(path: str) -> tuple[str, ...]:
    """Validate a raw request path and return its segments. Raises InvalidPath."""
    if not isinstance(path, str) or len(path) > MAX_PATH_LENGTH or not _REQUEST_PATH.fullmatch(path):
        raise InvalidPath("invalid path")
    segments = tuple(path[1:].split("/"))
    if len(segments) > MAX_SEGMENTS or any(len(s) > MAX_SEGMENT_LENGTH for s in segments):
        raise InvalidPath("invalid path")
    return segments


def match_segments(template: Sequence[Segment], path_segments: Sequence[str]) -> dict[str, str] | None:
    if len(template) != len(path_segments):
        return None
    params: dict[str, str] = {}
    for seg, value in zip(template, path_segments, strict=True):
        if isinstance(seg, Literal):
            if seg.text != value:
                return None
        else:
            if not _PARAM_VALUE.fullmatch(value):
                return None
            params[seg.name] = value
    return params


def render_template(template: str, params: Mapping[str, str]) -> str:
    """Build a path from a template and exactly its parameters. Raises InvalidPath."""
    segments = parse_template(template)
    if set(params) != set(param_names(segments)):
        raise InvalidPath("parameter mismatch")
    out = []
    for seg in segments:
        if isinstance(seg, Literal):
            out.append(seg.text)
        else:
            value = params[seg.name]
            if not isinstance(value, str) or not _PARAM_VALUE.fullmatch(value):
                raise InvalidPath("invalid parameter value")
            out.append(value)
    return "/" + "/".join(out)
