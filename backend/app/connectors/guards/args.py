"""Validate untrusted tool arguments (from the LLM) against a tool's JSON Schema.

Runs before any engine sees the arguments. Engines still apply their own scope checks
(exposed repos/projects/collections, path building, ...) on top of this.

Tool schemas can come from untrusted places (MCP servers, OpenAPI documents), so:
- references are resolved only inside the schema document: validators get an empty
  `referencing.Registry`, which can't retrieve anything (jsonschema would otherwise fetch
  remote `$ref` URLs with urllib: an SSRF from our servers);
- `pattern`s that are long or have nested quantifiers (catastrophic backtracking) are
  dropped before validation, so a schema can't stall the event loop.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

from app.connectors.sdk import ToolRejected

MAX_ARGS_CHARS = 20_000
MAX_PATTERN_CHARS = 200
_EMPTY_REGISTRY: Registry[Any] = Registry()
# A quantified group that itself contains a quantifier: (a+)+, (.*)*, (\w+\s?)*, (x{1,9})+ ...
_NESTED_QUANTIFIER = re.compile(r"\([^()]*[+*}][^()]*\)\s*[+*{]")
_META_SCHEMAS = (
    "https://json-schema.org/",
    "http://json-schema.org/",
)


def _safe_pattern(pattern: object) -> bool:
    return (
        isinstance(pattern, str)
        and len(pattern) <= MAX_PATTERN_CHARS
        and not _NESTED_QUANTIFIER.search(pattern)
    )


def _strip_unsafe_patterns(node: Any) -> Any:
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key == "pattern" and not _safe_pattern(value):
                continue
            if key == "patternProperties" and isinstance(value, dict):
                value = {k: v for k, v in value.items() if _safe_pattern(k)}
            out[key] = _strip_unsafe_patterns(value)
        return out
    if isinstance(node, list):
        return [_strip_unsafe_patterns(v) for v in node]
    return node


def _external_reference(node: Any) -> str | None:
    """The first reference that points outside this document, if any."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("$ref", "$dynamicRef") and isinstance(value, str):
                if not value.startswith("#"):
                    return value
            elif key in ("$id", "$schema") and isinstance(value, str):
                if key == "$schema" and value.startswith(_META_SCHEMAS):
                    continue
                if key == "$id" and not value.startswith("#"):
                    return value
            found = _external_reference(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _external_reference(value)
            if found:
                return found
    return None


def validate_args(args: dict[str, Any], schema: dict[str, Any]) -> None:
    if len(repr(args)) > MAX_ARGS_CHARS:
        raise ToolRejected("args_too_large", "The tool arguments are too large.")
    if _external_reference(schema):
        raise ToolRejected("bad_tool_schema", "This tool's input schema isn't allowed.")
    safe = _strip_unsafe_patterns(copy.deepcopy(schema))
    try:
        validator = Draft202012Validator(safe, registry=_EMPTY_REGISTRY)
        errors = sorted(validator.iter_errors(args), key=lambda e: list(e.path))
    except (SchemaError, Unresolvable, RecursionError):
        raise ToolRejected("bad_tool_schema", "This tool has an invalid input schema.") from None
    except Exception:  # any other failure inside an untrusted schema: refuse, never crash
        raise ToolRejected("bad_tool_schema", "This tool has an invalid input schema.") from None
    if errors:
        parts = []
        for err in errors[:3]:
            where = ".".join(str(p) for p in err.path) or "arguments"
            parts.append(f"{where}: {err.message[:200]}")
        raise ToolRejected("invalid_arguments", "Invalid tool arguments: " + "; ".join(parts))


def check_schema(schema: dict[str, Any]) -> None:
    """Raise ValueError if a tool schema isn't a valid, self-contained JSON Schema object."""
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"invalid JSON Schema: {exc.message}") from None
    if schema.get("type") != "object":
        raise ValueError("tool parameters must be a JSON Schema of type 'object'")
    external = _external_reference(schema)
    if external:
        raise ValueError(f"schema references an external document ({external[:80]})")
