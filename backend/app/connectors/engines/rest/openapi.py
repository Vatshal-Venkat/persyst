"""OpenAPI 3.x import and the manual endpoint builder -> Operations.

The spec is untrusted: only local `$ref`s are resolved (depth- and cycle-limited), YAML
aliases are refused (no "billion laughs"), only GET (and POST, which needs admin
confirmation) operations are kept, parameter schemas are reduced to a small safe subset of
JSON Schema, and counts and lengths are capped.
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from app.connectors.engines.rest.models import Endpoint
from app.connectors.engines.rest.spec import (
    LIMIT_PARAM,
    Operation,
    RequestTemplate,
    ResultMapping,
    check_path_template,
)

MAX_OPERATIONS = 200
MAX_PARAMS = 30
MAX_DESCRIPTION = 1000
MAX_SCHEMA_DEPTH = 4
MAX_PROPERTIES = 50
MAX_REF_DEPTH = 20
_SCALARS = ("string", "integer", "number", "boolean")
_KEEP = (
    "format",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
)


class SpecError(ValueError):
    """User-safe reason why an OpenAPI document can't be imported."""


class _NoAliasLoader(yaml.SafeLoader):
    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise SpecError("YAML anchors/aliases aren't supported in OpenAPI documents.")
        return super().compose_node(parent, index)


def parse_document(text: str) -> dict[str, Any]:
    text = text.strip()
    try:
        doc = json.loads(text) if text.startswith("{") else yaml.load(text, _NoAliasLoader)  # noqa: S506
    except SpecError:
        raise
    except (ValueError, yaml.YAMLError):
        raise SpecError("The OpenAPI document isn't valid JSON or YAML.") from None
    if not isinstance(doc, dict):
        raise SpecError("The OpenAPI document must be a JSON/YAML object.")
    version = str(doc.get("openapi", ""))
    if not version.startswith("3."):
        if "swagger" in doc:
            raise SpecError("Swagger 2.0 isn't supported; convert it to OpenAPI 3.x first.")
        raise SpecError("Only OpenAPI 3.x documents are supported.")
    if not isinstance(doc.get("paths"), dict):
        raise SpecError("The OpenAPI document has no paths.")
    return doc


class _Resolver:
    def __init__(self, doc: dict[str, Any]) -> None:
        self.doc = doc

    def lookup(self, ref: str) -> Any:
        if not ref.startswith("#/"):
            raise SpecError("only local $refs are supported")
        cur: Any = self.doc
        for raw in ref[2:].split("/"):
            part = raw.replace("~1", "/").replace("~0", "~")
            if not isinstance(cur, dict) or part not in cur:
                raise SpecError(f"unresolvable $ref {ref[:100]}")
            cur = cur[part]
        return cur

    def deref(self, node: Any, chain: tuple[str, ...] = ()) -> tuple[Any, tuple[str, ...]]:
        while isinstance(node, dict) and isinstance(node.get("$ref"), str):
            ref = node["$ref"]
            if ref in chain or len(chain) >= MAX_REF_DEPTH:
                raise SpecError("circular or too deep $ref")
            chain = (*chain, ref)
            node = self.lookup(ref)
        return node, chain


def _text(value: Any, limit: int = MAX_DESCRIPTION) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _sanitize(
    res: _Resolver, schema: Any, chain: tuple[str, ...], depth: int, *, objects: bool
) -> dict[str, Any] | None:
    """Reduce a schema to a safe subset; None = unsupported (incl. circular refs)."""
    try:
        schema, chain = res.deref(schema, chain)
    except SpecError:
        return None
    if not isinstance(schema, dict) or depth > MAX_SCHEMA_DEPTH:
        return None
    kind = schema.get("type")
    if isinstance(kind, list):  # OpenAPI 3.1: ["string", "null"]
        kind = next((k for k in kind if k != "null"), None)
    if kind is None:
        if "properties" in schema:
            kind = "object"
        elif "enum" in schema:
            kind = "string"
        else:
            return {} if objects else {"type": "string"}  # anything goes; validated as JSON
    out: dict[str, Any] = {}
    if kind in _SCALARS:
        out["type"] = kind
        for key in _KEEP:
            value = schema.get(key)
            if isinstance(value, str) if key == "format" else _is_number(value):
                out[key] = schema[key]
        enum = schema.get("enum")
        if isinstance(enum, list) and enum and len(enum) <= 100:
            values = [v for v in enum if isinstance(v, (str, int, float, bool))]
            if values:
                out["enum"] = values
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and _safe_pattern(pattern):
            try:
                re.compile(pattern)
                out["pattern"] = pattern
            except re.error:
                pass
        if isinstance(schema.get("default"), (str, int, float, bool)):
            out["default"] = schema["default"]
    elif kind == "array":
        items = _sanitize(res, schema.get("items", {}), chain, depth + 1, objects=objects)
        if items is None or (not objects and items.get("type") not in _SCALARS):
            return None
        out = {
            "type": "array",
            "items": items,
            "maxItems": min(_int(schema.get("maxItems"), 50), 50),
        }
    elif kind == "object" and objects:
        props: dict[str, Any] = {}
        raw_props = schema.get("properties") or {}
        if isinstance(raw_props, dict):
            for name, sub in list(raw_props.items())[:MAX_PROPERTIES]:
                clean = _sanitize(res, sub, chain, depth + 1, objects=True)
                if clean is not None and isinstance(name, str) and len(name) <= 64:
                    props[name] = clean
        out = {"type": "object", "properties": props}
        required = [
            r for r in _as_list(schema.get("required")) if isinstance(r, str) and r in props
        ]
        if required:
            out["required"] = required
        if schema.get("additionalProperties") is False:
            out["additionalProperties"] = False
    else:
        return None
    desc = _text(schema.get("description"), 300)
    if desc:
        out["description"] = desc
    return out


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _int(value: Any, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


_NESTED_QUANTIFIER = re.compile(r"\)[*+?{]|\\[1-9]|\(\?P=")


def _safe_pattern(pattern: str) -> bool:
    """Drop regexes prone to catastrophic backtracking (quantified groups, backrefs)."""
    unbounded = len(re.findall(r"[*+]|\{\d*,\}", pattern))
    return len(pattern) <= 200 and not _NESTED_QUANTIFIER.search(pattern) and unbounded <= 2


def _snake(value: str) -> str:
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    value = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").lower()
    return value


def action_name(raw: str, taken: set[str]) -> str:
    base = _snake(raw) or "operation"
    if not base[0].isalpha():
        base = "op_" + base
    base = base[:32].rstrip("_")
    name, n = base, 2
    while name in taken:
        suffix = f"_{n}"
        name = base[: 32 - len(suffix)] + suffix
        n += 1
    taken.add(name)
    return name


def _param_key(raw: str, taken: set[str]) -> str:
    key = re.sub(r"[^A-Za-z0-9_]", "_", raw).strip("_") or "param"
    if not key[0].isalpha() and key[0] != "_":
        key = "p_" + key
    key = key[:64]
    if key == LIMIT_PARAM:
        key = "param_" + key
    out, n = key, 2
    while out in taken:
        out = f"{key[:60]}_{n}"
        n += 1
    taken.add(out)
    return out


def import_openapi(doc: dict[str, Any], taken: set[str]) -> tuple[list[Operation], int]:
    """Operations from an OpenAPI 3.x document. Returns (operations, skipped count)."""
    res = _Resolver(doc)
    ops: list[Operation] = []
    skipped = 0
    for path, item in doc["paths"].items():
        if not isinstance(path, str) or not isinstance(item, dict):
            continue
        try:
            item, _ = res.deref(item)
        except SpecError:
            skipped += 1
            continue
        if not isinstance(item, dict):
            continue
        for method in ("get", "post", "put", "patch", "delete"):
            raw_op = item.get(method)
            if not isinstance(raw_op, dict):
                continue
            if method not in ("get", "post"):
                skipped += 1  # never offered: writes
                continue
            if len(ops) >= MAX_OPERATIONS:
                skipped += 1
                continue
            try:
                op = _operation(res, path, method.upper(), item, raw_op, taken)
            except Exception:  # untrusted document: skip anything malformed
                op = None
            if op is None:
                skipped += 1
            else:
                ops.append(op)
    return ops, skipped


def _operation(
    res: _Resolver,
    path: str,
    method: str,
    item: dict[str, Any],
    raw_op: dict[str, Any],
    taken: set[str],
) -> Operation | None:
    params: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in [*_as_list(item.get("parameters")), *_as_list(raw_op.get("parameters"))][:100]:
        p, chain = res.deref(raw)
        if isinstance(p, dict) and isinstance(p.get("name"), str) and isinstance(p.get("in"), str):
            params[(p["name"], p["in"])] = {**p, "_chain": chain}
    properties: dict[str, Any] = {}
    required: list[str] = []
    keys: set[str] = set()
    query: dict[str, str] = {}
    path_map: dict[str, str] = {}
    for (name, location), p in list(params.items())[:MAX_PARAMS]:
        is_required = bool(p.get("required")) or location == "path"
        if location not in ("path", "query"):
            if is_required:
                return None  # needs a header/cookie we won't let the model set
            continue
        schema = _sanitize(res, p.get("schema", {}), p["_chain"], 0, objects=False)
        if schema is None:
            if is_required:
                return None
            continue
        desc = _text(p.get("description"), 300)
        if desc and "description" not in schema:
            schema["description"] = desc
        key = _param_key(name, keys)
        properties[key] = schema
        if is_required:
            required.append(key)
        if location == "path":
            path_map[name] = key
        else:
            query[name] = "{" + key + "}"

    def _replace(m: re.Match[str]) -> str:
        if m.group(1) not in path_map:
            raise SpecError("path placeholder without a path parameter")
        return "{" + path_map[m.group(1)] + "}"

    template = re.sub(r"\{([^{}/]+)\}", _replace, path)
    check_path_template(template)

    body: str | None = None
    if method == "POST":
        rb, chain = res.deref(raw_op.get("requestBody") or {})
        if rb:
            content = (rb.get("content") or {}) if isinstance(rb, dict) else {}
            media = content.get("application/json") if isinstance(content, dict) else None
            if not isinstance(media, dict):
                return None  # only JSON bodies
            schema = _sanitize(res, media.get("schema", {}), chain, 0, objects=True)
            if schema is None:
                return None
            body = _param_key("body", keys)
            properties[body] = schema
            if rb.get("required"):
                required.append(body)

    op_id = raw_op.get("operationId")
    raw_name = op_id if isinstance(op_id, str) and op_id else f"{method}_{path}"
    summary = _text(raw_op.get("summary"), 300)
    description = _text(raw_op.get("description"))
    text = summary if not description else f"{summary}. {description}" if summary else description
    return Operation(
        name=action_name(raw_name[:100], taken),
        description=(text or f"{method} {path}")[:MAX_DESCRIPTION],
        request=RequestTemplate(method=method, path=template, query=query, body=body),
        params={
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
        result=ResultMapping(items="auto"),
    )


def from_endpoints(endpoints: list[Endpoint], taken: set[str]) -> list[Operation]:
    ops: list[Operation] = []
    for ep in endpoints:
        properties: dict[str, Any] = {}
        required: list[str] = []
        keys: set[str] = set()
        query: dict[str, str] = {}
        path_map: dict[str, str] = {}
        for p in ep.params:
            schema: dict[str, Any] = {"type": p.type}
            if p.description:
                schema["description"] = p.description
            if p.enum:
                schema["enum"] = p.enum
            key = _param_key(p.name, keys)
            properties[key] = schema
            if p.required or p.location == "path":
                required.append(key)
            if p.location == "path":
                path_map[p.name] = key
            else:
                query[p.name] = "{" + key + "}"

        def _replace(m: re.Match[str], path_map: dict[str, str] = path_map) -> str:
            if m.group(1) not in path_map:
                raise ValueError(f"{{{m.group(1)}}} in the path isn't a path parameter")
            return "{" + path_map[m.group(1)] + "}"

        template = re.sub(r"\{([^{}/]+)\}", _replace, ep.path.strip())
        name = ep.name if ep.name not in taken else action_name(ep.name, taken)
        taken.add(name)
        ops.append(
            Operation(
                name=name,
                description=ep.description or f"{ep.method} {ep.path}",
                request=RequestTemplate(method=ep.method, path=template, query=query),
                params={
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                result=ResultMapping(items=ep.items_path or "auto"),
            )
        )
    return ops
