"""MongoDB aggregation pipeline validator: the Mongo counterpart of guards/sql_validator.

The pipeline comes from the LLM, so it is untrusted (invariant 3). We:

- only accept a list of stage objects, each with exactly one allowlisted `$stage` key;
- reject write/server-side-code operators ($out, $merge, $function, $accumulator, $where, ...)
  anywhere in the tree, including inside $facet / $lookup / $unionWith sub-pipelines and $expr;
- only allow exposed collections, including in $lookup / $graphLookup / $unionWith;
- reject references to hidden fields, and on top of that keep ONLY visible fields at the
  source (an inclusion `$project` at every collection entry point, also for joined
  collections), so undiscovered fields and whole-document tricks like `$$ROOT` or
  `$getField` can't reach anything else;
- convert a small set of extended-JSON values ($oid, $date, $numberDecimal, $numberLong) so
  the model can filter by ObjectId or date;
- append `{$limit: max_rows + 1}` so truncation can be detected.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Any

from bson import Decimal128, Int64, ObjectId
from bson.errors import InvalidId

from app.connectors.sdk import ToolRejected

MAX_STAGES = 30
MAX_DEPTH = 24  # nesting of dicts/lists in the whole pipeline
MAX_NODES = 4000  # dicts + lists + scalars
MAX_SUBPIPELINE_NESTING = 3  # $facet/$lookup/$unionWith inside each other
MAX_SAMPLE_SIZE = 10_000

ALLOWED_STAGES = frozenset(
    {
        "$match",
        "$project",
        "$group",
        "$sort",
        "$limit",
        "$skip",
        "$unwind",
        "$count",
        "$addFields",
        "$set",
        "$unset",
        "$sortByCount",
        "$bucket",
        "$bucketAuto",
        "$facet",
        "$lookup",
        "$graphLookup",
        "$unionWith",
        "$replaceRoot",
        "$replaceWith",
        "$sample",
        "$setWindowFields",
        "$densify",
        "$fill",
    }
)

# Never allowed, at any depth: writes, server-side JavaScript, server/cluster introspection.
DENIED_OPERATORS = frozenset(
    {
        "$out",
        "$merge",
        "$function",
        "$accumulator",
        "$where",
        "$currentOp",
        "$collStats",
        "$indexStats",
        "$planCacheStats",
        "$listSessions",
        "$listLocalSessions",
        "$listCatalog",
        "$listSearchIndexes",
        "$listSampledQueries",
        "$shardedDataDistribution",
        "$querySettings",
        "$documents",
        "$changeStream",
        "$changeStreamSplitLargeEvent",
        "$queryStats",
    }
)

_WRITE_HINT = frozenset({"$out", "$merge"})
_CODE_HINT = frozenset({"$function", "$accumulator", "$where"})

# Extended JSON the model may use for values: {"$oid": "..."}, {"$date": "2024-01-01"}, ...
_EXTENDED_JSON = frozenset({"$oid", "$date", "$numberDecimal", "$numberLong"})

_VAR_ROOT = re.compile(r"^\$\$(ROOT|CURRENT)(\.(.+))?$")


@dataclass(frozen=True)
class FieldPolicy:
    """Field paths of one collection: `visible` is the allowlist (only these survive the
    projection we prepend); `hidden` are known fields the admin hid (rejected with a clear
    message when referenced)."""

    visible: frozenset[str]
    hidden: frozenset[str] = frozenset()


@dataclass(frozen=True)
class MongoPolicy:
    """What the model may touch: exposed collection -> its fields."""

    collections: dict[str, FieldPolicy]
    max_rows: int
    max_stages: int = MAX_STAGES


@dataclass(frozen=True)
class ValidatedPipeline:
    collection: str
    pipeline: list[dict[str, Any]]  # what we execute (allowlist projections, ext JSON, limit)
    display: list[Any]  # what we show: the model's pipeline + our limit (no hidden names)


def _reject(code: str, message: str) -> ToolRejected:
    return ToolRejected(code, message)


# ---------------------------------------------------------------- helpers


def normalize_path(path: str) -> str:
    """'items.0.sku' -> 'items.sku' (array indexes don't change which field is read)."""
    return ".".join(part for part in path.split(".") if part and not part.isdigit())


def is_hidden(path: str, hidden: frozenset[str]) -> bool:
    """A path is hidden if it is a hidden field or lies inside one."""
    path = normalize_path(path)
    return any(path == h or path.startswith(h + ".") for h in hidden)


NO_FIELDS = "__persyst_no_visible_fields"


def visible_leaves(fields: FieldPolicy) -> list[str]:
    """Visible paths with no known sub-fields (so projecting them can't drag along hidden
    or known children), excluding anything inside a hidden field. No path is a prefix of
    another, so the projection has no path collisions."""
    known = fields.visible | fields.hidden
    return sorted(
        path
        for path in fields.visible
        if not is_hidden(path, fields.hidden)
        and not any(other.startswith(path + ".") for other in known)
    )


def allowlist_projection(fields: FieldPolicy) -> dict[str, Any]:
    """Inclusion $project keeping only visible fields. Undiscovered fields, hidden fields
    and keys that can't be addressed (containing '.' or starting with '$') are dropped."""
    leaves = visible_leaves(fields)
    spec: dict[str, Any] = {path: 1 for path in leaves}
    if "_id" not in spec and not any(p.startswith("_id.") for p in leaves):
        spec["_id"] = 0
    if not any(value == 1 for value in spec.values()):
        spec[NO_FIELDS] = 1  # nothing visible: include a missing field -> {}
    return {"$project": spec}


def visible_top_level(fields: FieldPolicy) -> list[str]:
    """Top-level keys that may be kept whole (no known sub-fields)."""
    return [p for p in visible_leaves(fields) if "." not in p]


def strip_hidden(value: Any, hidden: frozenset[str], prefix: str = "") -> Any:
    """Safety net on output documents: drop known-hidden paths (through arrays too)."""
    if isinstance(value, list):
        return [strip_hidden(v, hidden, prefix) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, inner in value.items():
        path = f"{prefix}{key}"
        if path in hidden:
            continue
        out[key] = strip_hidden(inner, hidden, path + ".")
    return out


def _measure(value: Any, depth: int = 0) -> int:
    if depth > MAX_DEPTH:
        raise _reject("pipeline_too_large", "The pipeline is nested too deeply.")
    if isinstance(value, dict):
        return 1 + sum(_measure(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return 1 + sum(_measure(v, depth + 1) for v in value)
    return 1


def _check_operators(value: Any) -> None:
    """Reject denied operators anywhere in the tree (keys and `$stage` strings alike)."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if not isinstance(key, str):
                raise _reject("invalid_pipeline", "Object keys must be strings.")
            if key in DENIED_OPERATORS:
                raise _denied(key)
            _check_operators(inner)
    elif isinstance(value, list):
        for inner in value:
            _check_operators(inner)


def _denied(op: str) -> ToolRejected:
    if op in _WRITE_HINT:
        why = "it writes data"
    elif op in _CODE_HINT:
        why = "it runs server-side code"
    else:
        why = "it isn't a read-only data query"
    return _reject("operator_not_allowed", f"{op} is not allowed ({why}). Only reads are allowed.")


class _RefChecker:
    """Finds field references and rejects those to hidden fields."""

    def __init__(self, collection: str, fields: FieldPolicy) -> None:
        self.collection = collection
        self.hidden = fields.hidden
        self.fields = fields

    def raw_path(self, path: str) -> None:
        """Join keys are evaluated on the joined collection's raw documents (before our
        projection), so they must be visible fields, not just "not hidden"."""
        self.path(path)
        norm = normalize_path(path)
        leaves = visible_leaves(self.fields)
        if not any(norm == leaf or norm.startswith(leaf + ".") for leaf in leaves):
            raise _reject(
                "unknown_field",
                f"'{path}' is not a listed field of '{self.collection}' and can't be used to join.",
            )

    def raw_keys(self, value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if not key.startswith("$"):
                    self.raw_path(key)
                self.raw_keys(inner)
        elif isinstance(value, list):
            for inner in value:
                self.raw_keys(inner)
        self.strings(value)

    def path(self, path: str) -> None:
        if self.hidden and is_hidden(path, self.hidden):
            raise _reject(
                "hidden_field",
                f"The field '{path}' of '{self.collection}' is hidden and can't be used.",
            )

    def strings(self, value: Any) -> None:
        """Every "$a.b" string is a field path; "$$ROOT.a" / "$$CURRENT.a" too."""
        if isinstance(value, str):
            if value.startswith("$$"):
                m = _VAR_ROOT.match(value)
                if m and m.group(3):
                    self.path(m.group(3))
            elif value.startswith("$") and len(value) > 1:
                self.path(value[1:])
        elif isinstance(value, dict):
            for inner in value.values():
                self.strings(inner)
        elif isinstance(value, list):
            for inner in value:
                self.strings(inner)

    def keys(self, value: Any) -> None:
        """Query documents ($match): every non-operator key is a field path."""
        if isinstance(value, dict):
            for key, inner in value.items():
                if not key.startswith("$"):
                    self.path(key)
                self.keys(inner)
        elif isinstance(value, list):
            for inner in value:
                self.keys(inner)
        self.strings(value)


# ---------------------------------------------------------------- validation


class _Validator:
    def __init__(self, policy: MongoPolicy) -> None:
        self.policy = policy

    def collection(self, name: Any, where: str) -> str:
        if not isinstance(name, str) or name not in self.policy.collections:
            available = ", ".join(sorted(self.policy.collections)) or "none"
            shown = name if isinstance(name, str) else type(name).__name__
            raise _reject(
                "unknown_collection",
                f"{where}: collection '{shown}' is not available. Available: {available}.",
            )
        return name

    def pipeline(self, stages: Any, collection: str, nesting: int) -> None:
        if nesting > MAX_SUBPIPELINE_NESTING:
            raise _reject("pipeline_too_large", "Sub-pipelines are nested too deeply.")
        if not isinstance(stages, list):
            raise _reject("invalid_pipeline", "A pipeline must be a list of stage objects.")
        if len(stages) > self.policy.max_stages:
            raise _reject(
                "pipeline_too_large",
                f"A pipeline may have at most {self.policy.max_stages} stages.",
            )
        refs = _RefChecker(collection, self.policy.collections[collection])
        for index, stage in enumerate(stages):
            if not isinstance(stage, dict) or len(stage) != 1:
                raise _reject(
                    "invalid_pipeline",
                    f"Stage {index + 1} must be an object with exactly one $stage key.",
                )
            ((name, body),) = stage.items()
            if not isinstance(name, str) or not name.startswith("$"):
                raise _reject("invalid_pipeline", f"Stage {index + 1} must start with '$'.")
            if name in DENIED_OPERATORS:
                raise _denied(name)
            if name not in ALLOWED_STAGES:
                raise _reject("stage_not_allowed", f"The {name} stage is not allowed.")
            self.stage(name, body, refs, nesting)

    def stage(self, name: str, body: Any, refs: _RefChecker, nesting: int) -> None:
        if name == "$match":
            if not isinstance(body, dict):
                raise _reject("invalid_pipeline", "$match takes an object.")
            refs.keys(body)
        elif name == "$project":
            if not isinstance(body, dict):
                raise _reject("invalid_pipeline", "$project takes an object.")
            for key, inner in body.items():
                if inner not in (0, False):  # excluding a hidden field is harmless
                    refs.path(key)
            refs.strings(body)
        elif name == "$sort":
            if not isinstance(body, dict) or not body:
                raise _reject("invalid_pipeline", "$sort takes a non-empty object.")
            for key in body:
                refs.path(key)
            refs.strings(body)
        elif name in ("$limit", "$skip"):
            low = 1 if name == "$limit" else 0
            if not isinstance(body, int) or isinstance(body, bool) or body < low:
                raise _reject("invalid_pipeline", f"{name} takes a whole number >= {low}.")
        elif name == "$sample":
            size = body.get("size") if isinstance(body, dict) else None
            if not isinstance(size, int) or isinstance(size, bool) or size < 1:
                raise _reject("invalid_pipeline", "$sample takes {size: <positive number>}.")
            if size > MAX_SAMPLE_SIZE:
                raise _reject("invalid_pipeline", f"$sample size is capped at {MAX_SAMPLE_SIZE}.")
        elif name == "$count":
            if not isinstance(body, str) or not body or body.startswith("$") or "." in body:
                raise _reject("invalid_pipeline", "$count takes an output field name.")
        elif name == "$facet":
            if not isinstance(body, dict) or not body:
                raise _reject("invalid_pipeline", "$facet takes an object of sub-pipelines.")
            for sub in body.values():
                self.pipeline(sub, refs.collection, nesting + 1)
        elif name == "$lookup":
            self.lookup(body, refs, nesting)
        elif name == "$graphLookup":
            self.graph_lookup(body, refs)
        elif name == "$unionWith":
            coll, sub = _union_parts(body)
            self.collection(coll, "$unionWith")
            if sub is not None:
                self.pipeline(sub, coll, nesting + 1)
        else:
            # $group, $addFields/$set, $unset, $unwind, $sortByCount, $bucket(Auto),
            # $replaceRoot/With, $setWindowFields, $densify, $fill: field refs are "$path"s.
            refs.strings(body)

    def lookup(self, body: Any, refs: _RefChecker, nesting: int) -> None:
        if not isinstance(body, dict):
            raise _reject("invalid_pipeline", "$lookup takes an object.")
        allowed = {"from", "localField", "foreignField", "let", "pipeline", "as"}
        if extra := set(body) - allowed:
            raise _reject("invalid_pipeline", f"$lookup: unsupported option {sorted(extra)[0]}.")
        foreign = self.collection(body.get("from"), "$lookup")
        if not isinstance(body.get("as"), str) or not body["as"] or body["as"].startswith("$"):
            raise _reject("invalid_pipeline", "$lookup needs an 'as' output field name.")
        has_fields = "localField" in body or "foreignField" in body
        if has_fields:
            local, remote = body.get("localField"), body.get("foreignField")
            if not isinstance(local, str) or not isinstance(remote, str):
                raise _reject(
                    "invalid_pipeline", "$lookup needs both 'localField' and 'foreignField'."
                )
            refs.path(local)
            _RefChecker(foreign, self.policy.collections[foreign]).raw_path(remote)
        elif "pipeline" not in body:
            raise _reject(
                "invalid_pipeline", "$lookup needs localField/foreignField or a pipeline."
            )
        if "let" in body:
            if not isinstance(body["let"], dict):
                raise _reject("invalid_pipeline", "$lookup 'let' takes an object.")
            refs.strings(body["let"])
        if "pipeline" in body:
            self.pipeline(body["pipeline"], foreign, nesting + 1)

    def graph_lookup(self, body: Any, refs: _RefChecker) -> None:
        if not isinstance(body, dict):
            raise _reject("invalid_pipeline", "$graphLookup takes an object.")
        allowed = {
            "from",
            "startWith",
            "connectFromField",
            "connectToField",
            "as",
            "maxDepth",
            "depthField",
            "restrictSearchWithMatch",
        }
        if extra := set(body) - allowed:
            raise _reject(
                "invalid_pipeline", f"$graphLookup: unsupported option {sorted(extra)[0]}."
            )
        foreign = self.collection(body.get("from"), "$graphLookup")
        for key in ("as", "connectFromField", "connectToField"):
            if not isinstance(body.get(key), str) or not body[key]:
                raise _reject("invalid_pipeline", f"$graphLookup needs '{key}'.")
        foreign_refs = _RefChecker(foreign, self.policy.collections[foreign])
        foreign_refs.raw_path(body["connectFromField"])
        foreign_refs.raw_path(body["connectToField"])
        depth = body.get("depthField")
        if depth is not None and (not isinstance(depth, str) or depth.startswith("$")):
            raise _reject("invalid_pipeline", "$graphLookup 'depthField' takes a field name.")
        if "restrictSearchWithMatch" in body:
            foreign_refs.raw_keys(body["restrictSearchWithMatch"])
        refs.strings(body.get("startWith"))


def _union_parts(body: Any) -> tuple[Any, Any]:
    if isinstance(body, str):
        return body, None
    if isinstance(body, dict) and set(body) <= {"coll", "pipeline"} and "coll" in body:
        return body["coll"], body.get("pipeline")
    raise _reject("invalid_pipeline", "$unionWith takes a collection name or {coll, pipeline}.")


# ---------------------------------------------------------------- rewriting


class _Rewriter:
    """Builds the executed pipeline: an allowlist projection at every collection entry
    point (main collection, $lookup / $unionWith sub-pipelines, $graphLookup results), and
    extended-JSON values converted."""

    def __init__(self, policy: MongoPolicy) -> None:
        self.policy = policy

    def pipeline(self, stages: list[Any], collection: str) -> list[dict[str, Any]]:
        out = [allowlist_projection(self.policy.collections[collection])]
        out.extend(self.stages(stages, collection))
        return out

    def stages(self, stages: list[Any], collection: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for stage in stages:
            out.extend(self.stage(stage, collection))
        return out

    def stage(self, stage: dict[str, Any], collection: str) -> list[dict[str, Any]]:
        ((name, body),) = stage.items()
        if name == "$facet":
            # Facet inputs are this pipeline's documents, already projected.
            return [{name: {k: self.stages(v, collection) for k, v in body.items()}}]
        if name == "$lookup":
            # Joined documents always pass through the joined collection's projection.
            # (localField/foreignField together with a pipeline needs MongoDB 5.0+.)
            foreign = body["from"]
            new = {k: _convert(v) for k, v in body.items() if k != "pipeline"}
            new["pipeline"] = self.pipeline(body.get("pipeline") or [], foreign)
            return [{name: new}]
        if name == "$graphLookup":
            return [{name: _convert(body)}, self._filter_graph(body)]
        if name == "$unionWith":
            coll, sub = _union_parts(body)
            return [{name: {"coll": coll, "pipeline": self.pipeline(sub or [], coll)}}]
        return [{name: _convert(body)}]

    def _filter_graph(self, body: dict[str, Any]) -> dict[str, Any]:
        """$graphLookup has no sub-pipeline: keep only visible top-level keys of each found
        document (objects with known sub-fields are dropped whole: conservative)."""
        allowed = visible_top_level(self.policy.collections[body["from"]])
        if isinstance(body.get("depthField"), str):
            allowed.append(body["depthField"])
        as_field = body["as"]
        keep = {
            "$arrayToObject": {
                "$filter": {
                    "input": {"$objectToArray": "$$found"},
                    "as": "kv",
                    "cond": {"$in": ["$$kv.k", allowed]},
                }
            }
        }
        mapped = {"$map": {"input": f"${as_field}", "as": "found", "in": keep}}
        return {"$set": {as_field: mapped}}


def _convert(value: Any) -> Any:
    """Turn {"$oid": ...}, {"$date": ...}, {"$numberDecimal": ...}, {"$numberLong": ...}
    into BSON values; everything else is copied as is."""
    if isinstance(value, list):
        return [_convert(v) for v in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        ((key, inner),) = value.items()
        if key in _EXTENDED_JSON:
            return _extended(key, inner)
    return {k: _convert(v) for k, v in value.items()}


def _extended(key: str, value: Any) -> Any:
    try:
        if key == "$oid" and isinstance(value, str):
            return ObjectId(value)
        if key == "$date":
            if isinstance(value, dict) and set(value) == {"$numberLong"}:
                value = int(value["$numberLong"])
            if isinstance(value, int) and not isinstance(value, bool):
                return dt.datetime.fromtimestamp(value / 1000, tz=dt.UTC)
            if isinstance(value, str):
                parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
        if key == "$numberDecimal" and isinstance(value, str):
            return Decimal128(value)
        if key == "$numberLong" and isinstance(value, (str, int)) and not isinstance(value, bool):
            return Int64(int(value))
    except (InvalidId, ValueError, ArithmeticError, OverflowError, OSError):
        pass
    raise _reject("invalid_value", f"Invalid {key} value: {str(value)[:60]!r}.")


# ---------------------------------------------------------------- entry point


def validate_pipeline(collection: Any, pipeline: Any, policy: MongoPolicy) -> ValidatedPipeline:
    """Validate the model's pipeline and build the one we execute. Raises ToolRejected."""
    v = _Validator(policy)
    name = v.collection(collection, "run_mongo")
    if not isinstance(pipeline, list):
        raise _reject("invalid_pipeline", "A pipeline must be a list of stage objects.")
    if _measure(pipeline) > MAX_NODES:
        raise _reject("pipeline_too_large", "The pipeline is too large.")
    _check_operators(pipeline)
    v.pipeline(pipeline, name, nesting=0)
    executed = _Rewriter(policy).pipeline(copy.deepcopy(pipeline), name)
    executed.append({"$limit": policy.max_rows + 1})
    display: list[Any] = [*copy.deepcopy(pipeline), {"$limit": policy.max_rows + 1}]
    return ValidatedPipeline(collection=name, pipeline=executed, display=display)


def display_query(collection: str, display: list[Any], max_chars: int = 4000) -> str:
    text = json.dumps(display, ensure_ascii=False, default=str, separators=(", ", ": "))
    shown = f"db.{collection}.aggregate({text})"
    return shown if len(shown) <= max_chars else shown[: max_chars - 1] + "…"
