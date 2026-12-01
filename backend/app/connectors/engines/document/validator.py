"""MongoDB aggregation pipeline validator: the Mongo counterpart of guards/sql_validator.

The pipeline comes from the LLM, so it is untrusted (invariant 3). We:

- only accept a list of stage objects, each with exactly one allowlisted `$stage` key;
- reject write/server-side-code operators ($out, $merge, $function, $accumulator, $where, ...)
  anywhere in the tree, including inside $facet / $lookup / $unionWith sub-pipelines and $expr;
- only allow exposed collections, including in $lookup / $graphLookup / $unionWith;
- reject references to hidden fields, and on top of that strip hidden fields at the source
  (a leading `$unset`, also inside joined collections), so whole-document tricks like
  `$$ROOT` or `$getField` still can't reach them;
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
class MongoPolicy:
    """What the model may touch: exposed collection -> hidden field paths."""

    collections: dict[str, frozenset[str]]
    max_rows: int
    max_stages: int = MAX_STAGES


@dataclass(frozen=True)
class ValidatedPipeline:
    collection: str
    pipeline: list[dict[str, Any]]  # what we execute (hidden-field unsets, ext JSON, limit)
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


def minimal_unset(hidden: frozenset[str]) -> list[str]:
    """Hidden paths without those already covered by a hidden ancestor ($unset rejects
    overlapping paths like ['a', 'a.b'])."""
    out = []
    for path in sorted(hidden):
        if not any(path.startswith(other + ".") for other in hidden if other != path):
            out.append(path)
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

    def __init__(self, collection: str, hidden: frozenset[str]) -> None:
        self.collection = collection
        self.hidden = hidden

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
            _RefChecker(foreign, self.policy.collections[foreign]).path(remote)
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
        foreign_refs.path(body["connectFromField"])
        foreign_refs.path(body["connectToField"])
        if "restrictSearchWithMatch" in body:
            foreign_refs.keys(body["restrictSearchWithMatch"])
        refs.strings(body.get("startWith"))


def _union_parts(body: Any) -> tuple[Any, Any]:
    if isinstance(body, str):
        return body, None
    if isinstance(body, dict) and set(body) <= {"coll", "pipeline"} and "coll" in body:
        return body["coll"], body.get("pipeline")
    raise _reject("invalid_pipeline", "$unionWith takes a collection name or {coll, pipeline}.")


# ---------------------------------------------------------------- rewriting


class _Rewriter:
    """Builds the executed pipeline: strips hidden fields at every collection entry point
    and converts extended-JSON values."""

    def __init__(self, policy: MongoPolicy) -> None:
        self.policy = policy

    def pipeline(self, stages: list[Any], collection: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        hidden = minimal_unset(self.policy.collections[collection])
        if hidden:
            out.append({"$unset": hidden})
        for stage in stages:
            out.extend(self.stage(stage, collection))
        return out

    def stage(self, stage: dict[str, Any], collection: str) -> list[dict[str, Any]]:
        ((name, body),) = stage.items()
        if name == "$facet":
            # Facet inputs are this pipeline's documents, already stripped.
            return [{name: {k: self.sub(v, collection, strip=False) for k, v in body.items()}}]
        if name == "$lookup":
            foreign = body["from"]
            new = {k: _convert(v) for k, v in body.items() if k != "pipeline"}
            if "pipeline" in body:
                new["pipeline"] = self.pipeline(body["pipeline"], foreign)
            return [{name: new}, *self._strip_joined(body["as"], foreign)]
        if name == "$graphLookup":
            return [{name: _convert(body)}, *self._strip_joined(body["as"], body["from"])]
        if name == "$unionWith":
            coll, sub = _union_parts(body)
            return [{name: {"coll": coll, "pipeline": self.pipeline(sub or [], coll)}}]
        return [{name: _convert(body)}]

    def sub(self, stages: list[Any], collection: str, *, strip: bool) -> list[dict[str, Any]]:
        if strip:
            return self.pipeline(stages, collection)
        out: list[dict[str, Any]] = []
        for stage in stages:
            out.extend(self.stage(stage, collection))
        return out

    def _strip_joined(self, as_field: str, foreign: str) -> list[dict[str, Any]]:
        hidden = minimal_unset(self.policy.collections[foreign])
        return [{"$unset": [f"{as_field}.{h}" for h in hidden]}] if hidden else []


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
