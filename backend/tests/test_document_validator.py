"""MongoDB pipeline validator corpus: allowed pipelines, denied stages/operators anywhere in
the tree, collection scope, hidden fields, malformed and oversized pipelines."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from bson import Decimal128, Int64, ObjectId

from app.connectors.engines.document.validator import (
    FieldPolicy,
    MongoPolicy,
    allowlist_projection,
    display_query,
    strip_hidden,
    validate_pipeline,
)
from app.connectors.sdk import ToolRejected

ORDERS = FieldPolicy(
    visible=frozenset(
        {"_id", "status", "total", "user_id", "uid", "sku", "customer", "customer.name", "items"}
    ),
    hidden=frozenset({"card_number", "customer.email"}),
)
USERS = FieldPolicy(
    visible=frozenset({"_id", "name", "manager_id", "boss", "a"}),
    hidden=frozenset({"password_hash"}),
)
PRODUCTS = FieldPolicy(visible=frozenset({"_id", "sku", "name", "active"}))
POLICY = MongoPolicy(
    collections={"orders": ORDERS, "users": USERS, "products": PRODUCTS},
    max_rows=100,
)
ORDERS_PROJECTION = {
    "$project": {
        "_id": 1,
        "customer.name": 1,
        "items": 1,
        "sku": 1,
        "status": 1,
        "total": 1,
        "uid": 1,
        "user_id": 1,
    }
}
USERS_PROJECTION = {"$project": {"_id": 1, "a": 1, "boss": 1, "manager_id": 1, "name": 1}}


def ok(pipeline: list[Any], collection: str = "orders") -> list[dict[str, Any]]:
    return validate_pipeline(collection, pipeline, POLICY).pipeline


def rejected(pipeline: Any, collection: Any = "orders") -> str:
    with pytest.raises(ToolRejected) as info:
        validate_pipeline(collection, pipeline, POLICY)
    return info.value.code


# ---------------------------------------------------------------- allowed

ALLOWED = [
    [],
    [{"$match": {"status": "paid", "total": {"$gte": 100}}}],
    [{"$match": {"$or": [{"status": "paid"}, {"status": "shipped"}]}}, {"$count": "n"}],
    [{"$group": {"_id": "$status", "revenue": {"$sum": "$total"}}}, {"$sort": {"revenue": -1}}],
    [{"$project": {"status": 1, "customer.name": 1, "_id": 0}}],
    [{"$project": {"card_number": 0}}],  # excluding a hidden field is fine
    [{"$addFields": {"year": {"$year": "$created_at"}}}, {"$limit": 5}, {"$skip": 1}],
    [{"$unwind": "$items"}, {"$group": {"_id": "$items.sku", "qty": {"$sum": "$items.qty"}}}],
    [{"$unwind": {"path": "$items", "preserveNullAndEmptyArrays": True}}],
    [{"$sortByCount": "$status"}],
    [{"$bucket": {"groupBy": "$total", "boundaries": [0, 100, 1000], "default": "other"}}],
    [{"$bucketAuto": {"groupBy": "$total", "buckets": 4}}],
    [{"$facet": {"by_status": [{"$sortByCount": "$status"}], "n": [{"$count": "n"}]}}],
    [{"$match": {"$expr": {"$gt": ["$total", "$discount"]}}}],
    [{"$set": {"x": 1}}, {"$unset": ["x"]}, {"$replaceRoot": {"newRoot": "$customer"}}],
    [{"$replaceWith": {"status": "$status"}}],
    [{"$sample": {"size": 10}}],
    [
        {
            "$setWindowFields": {
                "sortBy": {"created_at": 1},
                "output": {
                    "running": {"$sum": "$total", "window": {"documents": ["unbounded", "current"]}}
                },
            }
        }
    ],
    [{"$lookup": {"from": "users", "localField": "user_id", "foreignField": "_id", "as": "user"}}],
    [
        {
            "$lookup": {
                "from": "products",
                "let": {"sku": "$sku"},
                "pipeline": [{"$match": {"$expr": {"$eq": ["$sku", "$$sku"]}}}],
                "as": "product",
            }
        }
    ],
    [
        {
            "$graphLookup": {
                "from": "users",
                "startWith": "$user_id",
                "connectFromField": "manager_id",
                "connectToField": "_id",
                "as": "chain",
            }
        }
    ],
    [{"$unionWith": "products"}],
    [{"$unionWith": {"coll": "products", "pipeline": [{"$match": {"active": True}}]}}],
    [{"$match": {"_id": {"$oid": "65a1b2c3d4e5f60718293a4b"}}}],
]


@pytest.mark.parametrize("pipeline", ALLOWED)
def test_allowed_pipelines(pipeline: list[Any]) -> None:
    executed = ok(pipeline)
    assert executed[-1] == {"$limit": 101}


def test_limit_is_appended_after_the_models_own_limit() -> None:
    executed = ok([{"$limit": 5000}])
    assert executed[-2:] == [{"$limit": 5000}, {"$limit": 101}]


def test_display_shows_model_pipeline_and_limit_without_hidden_names() -> None:
    checked = validate_pipeline("orders", [{"$match": {"status": "paid"}}], POLICY)
    shown = display_query(checked.collection, checked.display)
    assert shown == 'db.orders.aggregate([{"$match": {"status": "paid"}}, {"$limit": 101}])'
    assert "card_number" not in shown


def test_display_is_capped() -> None:
    checked = validate_pipeline("orders", [{"$match": {"note": "x" * 9000}}], POLICY)
    assert len(display_query(checked.collection, checked.display)) <= 4000


# ---------------------------------------------------------------- denied stages/operators

DENIED_STAGES = [
    "$out",
    "$merge",
    "$currentOp",
    "$collStats",
    "$indexStats",
    "$planCacheStats",
    "$listSessions",
    "$listLocalSessions",
    "$documents",
    "$changeStream",
    "$listSearchIndexes",
]


@pytest.mark.parametrize("stage", DENIED_STAGES)
def test_denied_stages(stage: str) -> None:
    assert rejected([{stage: {}}]) == "operator_not_allowed"


@pytest.mark.parametrize("stage", DENIED_STAGES)
def test_denied_stages_inside_facet_lookup_and_union(stage: str) -> None:
    assert rejected([{"$facet": {"a": [{stage: {}}]}}]) == "operator_not_allowed"
    lookup = {"from": "users", "pipeline": [{stage: {}}], "as": "u"}
    assert rejected([{"$lookup": lookup}]) == "operator_not_allowed"
    union = {"coll": "users", "pipeline": [{stage: "x"}]}
    assert rejected([{"$unionWith": union}]) == "operator_not_allowed"


@pytest.mark.parametrize(
    "stage",
    ["$geoNear", "$search", "$vectorSearch", "$redact", "$listCollections", "$foo", "$indexes"],
)
def test_unknown_stages_are_not_allowed(stage: str) -> None:
    assert rejected([{stage: {}}]) == "stage_not_allowed"


def test_out_and_merge_explain_why() -> None:
    with pytest.raises(ToolRejected) as info:
        validate_pipeline("orders", [{"$match": {}}, {"$out": "stolen"}], POLICY)
    assert "writes data" in info.value.message
    with pytest.raises(ToolRejected) as info:
        validate_pipeline("orders", [{"$merge": {"into": "orders"}}], POLICY)
    assert "writes data" in info.value.message


CODE = {"body": "function() { return 1 }", "args": [], "lang": "js"}
DENIED_OPERATOR_PIPELINES = [
    [{"$match": {"$where": "this.total > 1"}}],
    [{"$match": {"$and": [{"status": "x"}, {"$where": "sleep(10000)"}]}}],
    [{"$match": {"$expr": {"$function": CODE}}}],
    [{"$addFields": {"x": {"$function": CODE}}}],
    [{"$project": {"x": {"$cond": [True, {"$function": CODE}, 0]}}}],
    [{"$group": {"_id": None, "x": {"$accumulator": {"init": "function(){}"}}}}],
    [{"$facet": {"a": [{"$addFields": {"x": {"$function": CODE}}}]}}],
    [{"$lookup": {"from": "users", "pipeline": [{"$match": {"$where": "1"}}], "as": "u"}}],
    [
        {
            "$graphLookup": {
                "from": "users",
                "startWith": {"$function": CODE},
                "connectFromField": "a",
                "connectToField": "b",
                "as": "c",
            }
        }
    ],
    [{"$setWindowFields": {"output": {"x": {"$accumulator": {}}}}}],
    [{"$match": {"tags": {"$elemMatch": {"$where": "1"}}}}],
]


@pytest.mark.parametrize("pipeline", DENIED_OPERATOR_PIPELINES)
def test_server_side_code_is_denied_anywhere(pipeline: list[Any]) -> None:
    assert rejected(pipeline) == "operator_not_allowed"


# ---------------------------------------------------------------- collection scope


def test_collection_must_be_exposed() -> None:
    assert rejected([], collection="secrets") == "unknown_collection"
    assert rejected([], collection="system.users") == "unknown_collection"
    assert rejected([], collection=None) == "unknown_collection"
    assert rejected([], collection={"$ne": None}) == "unknown_collection"


@pytest.mark.parametrize(
    "stage",
    [
        {"$lookup": {"from": "secrets", "localField": "a", "foreignField": "b", "as": "s"}},
        {"$lookup": {"from": "secrets", "pipeline": [], "as": "s"}},
        {"$lookup": {"from": {"db": "admin", "coll": "system.users"}, "pipeline": [], "as": "s"}},
        {"$lookup": {"localField": "a", "foreignField": "b", "as": "s"}},
        {
            "$graphLookup": {
                "from": "secrets",
                "startWith": "$a",
                "connectFromField": "a",
                "connectToField": "b",
                "as": "s",
            }
        },
        {"$unionWith": "secrets"},
        {"$unionWith": {"coll": "secrets"}},
        {"$facet": {"x": [{"$unionWith": "secrets"}]}},
        {
            "$lookup": {
                "from": "users",
                "pipeline": [{"$unionWith": "secrets"}],
                "as": "u",
            }
        },
    ],
)
def test_joined_collections_must_be_exposed(stage: dict[str, Any]) -> None:
    assert rejected([stage]) == "unknown_collection"


# ---------------------------------------------------------------- hidden fields

HIDDEN_REFERENCES = [
    [{"$match": {"card_number": "4111"}}],
    [{"$match": {"card_number": {"$exists": True}}}],
    [{"$match": {"$or": [{"status": "x"}, {"customer.email": {"$regex": "@acme"}}]}}],
    [{"$match": {"$expr": {"$eq": ["$card_number", "1"]}}}],
    [{"$match": {"customer.email.domain": "acme.com"}}],  # inside a hidden field
    [{"$project": {"card_number": 1}}],
    [{"$project": {"c": "$card_number"}}],
    [{"$project": {"c": "$$ROOT.card_number"}}],
    [{"$project": {"c": "$$CURRENT.customer.email"}}],
    [{"$group": {"_id": "$customer.email"}}],
    [{"$addFields": {"x": {"$concat": ["$customer.email", "!"]}}}],
    [{"$sort": {"card_number": 1}}],
    [{"$unwind": "$card_number"}],
    [{"$sortByCount": "$customer.email"}],
    [{"$facet": {"x": [{"$group": {"_id": "$card_number"}}]}}],
    # Join keys / foreign references to hidden fields of the joined collection.
    [{"$lookup": {"from": "users", "localField": "card_number", "foreignField": "_id", "as": "u"}}],
    [
        {
            "$lookup": {
                "from": "users",
                "localField": "uid",
                "foreignField": "password_hash",
                "as": "u",
            }
        }
    ],
    [
        {
            "$lookup": {
                "from": "users",
                "pipeline": [{"$match": {"password_hash": {"$exists": True}}}],
                "as": "u",
            }
        }
    ],
    [{"$lookup": {"from": "users", "let": {"c": "$card_number"}, "pipeline": [], "as": "u"}}],
    [
        {
            "$graphLookup": {
                "from": "users",
                "startWith": "$uid",
                "connectFromField": "password_hash",
                "connectToField": "_id",
                "as": "c",
            }
        }
    ],
    [
        {
            "$graphLookup": {
                "from": "users",
                "startWith": "$uid",
                "connectFromField": "a",
                "connectToField": "_id",
                "as": "c",
                "restrictSearchWithMatch": {"password_hash": "x"},
            }
        }
    ],
    [{"$unionWith": {"coll": "users", "pipeline": [{"$project": {"p": "$password_hash"}}]}}],
]


@pytest.mark.parametrize("pipeline", HIDDEN_REFERENCES)
def test_hidden_field_references_are_rejected(pipeline: list[Any]) -> None:
    assert rejected(pipeline) == "hidden_field"


def test_array_index_paths_are_normalized() -> None:
    fields = FieldPolicy(visible=frozenset({"items.sku"}), hidden=frozenset({"items.cost"}))
    policy = MongoPolicy(collections={"orders": fields}, max_rows=10)
    with pytest.raises(ToolRejected) as info:
        validate_pipeline("orders", [{"$match": {"items.0.cost": 1}}], policy)
    assert info.value.code == "hidden_field"


def test_sibling_and_parent_fields_stay_usable() -> None:
    ok([{"$match": {"customer.name": "Ada"}}])
    ok([{"$project": {"customer": 1}}])  # the hidden child is stripped at the source
    ok([{"$match": {"card_number_last4": "1234"}}])
    ok([{"$match": {"items.card_number": "x"}}])  # a different field than top-level card_number


def test_only_visible_fields_survive_at_every_entry_point() -> None:
    executed = ok(
        [
            {"$lookup": {"from": "users", "localField": "uid", "foreignField": "_id", "as": "u"}},
            {"$lookup": {"from": "users", "pipeline": [{"$limit": 1}], "as": "v"}},
            {
                "$graphLookup": {
                    "from": "users",
                    "startWith": "$uid",
                    "connectFromField": "boss",
                    "connectToField": "_id",
                    "as": "w",
                    "depthField": "depth",
                }
            },
            {"$unionWith": "users"},
            {"$replaceWith": "$$ROOT"},
        ]
    )
    assert executed[0] == ORDERS_PROJECTION
    # localField/foreignField lookups get the joined collection's projection as a pipeline.
    assert executed[1]["$lookup"]["pipeline"] == [USERS_PROJECTION]
    assert executed[2]["$lookup"]["pipeline"] == [USERS_PROJECTION, {"$limit": 1}]
    found = executed[4]["$set"]["w"]["$map"]
    assert found["input"] == "$w"
    allowed = found["in"]["$arrayToObject"]["$filter"]["cond"]["$in"][1]
    assert allowed == ["_id", "a", "boss", "manager_id", "name", "depth"]
    assert executed[5] == {"$unionWith": {"coll": "users", "pipeline": [USERS_PROJECTION]}}
    assert "password_hash" not in str(executed)


def test_projection_keeps_top_most_visible_leaves_without_collisions() -> None:
    fields = FieldPolicy(
        visible=frozenset({"customer", "customer.name", "customer.address", "tags"}),
        hidden=frozenset({"customer.email", "_id"}),
    )
    # "customer" has known children, so only its visible children are projected;
    # undiscovered children of customer (and every unknown top-level field) are dropped.
    assert allowlist_projection(fields) == {
        "$project": {"customer.address": 1, "customer.name": 1, "tags": 1, "_id": 0}
    }


def test_projection_with_nothing_visible_returns_empty_documents() -> None:
    projection = allowlist_projection(FieldPolicy(visible=frozenset(), hidden=frozenset({"x"})))
    assert projection["$project"]["_id"] == 0
    assert any(v == 1 for v in projection["$project"].values())  # inclusion, not exclusion


def test_visible_children_of_a_hidden_parent_are_not_projected() -> None:
    fields = FieldPolicy(visible=frozenset({"a.b", "c"}), hidden=frozenset({"a"}))
    assert allowlist_projection(fields)["$project"] == {"c": 1, "_id": 0}


def test_unknown_fields_are_allowed_but_simply_absent() -> None:
    # Not hidden, not visible: the reference passes validation; the projection that runs
    # first has already removed the field, so it matches/returns nothing.
    executed = ok([{"$project": {"password": 1}}, {"$match": {"ssn": {"$exists": True}}}])
    assert executed[0] == ORDERS_PROJECTION
    assert "password" not in executed[0]["$project"]


@pytest.mark.parametrize(
    "stage",
    [
        {"$lookup": {"from": "users", "localField": "uid", "foreignField": "secret", "as": "u"}},
        {
            "$graphLookup": {
                "from": "users",
                "startWith": "$uid",
                "connectFromField": "secret",
                "connectToField": "_id",
                "as": "c",
            }
        },
        {
            "$graphLookup": {
                "from": "users",
                "startWith": "$uid",
                "connectFromField": "boss",
                "connectToField": "_id",
                "as": "c",
                "restrictSearchWithMatch": {"ssn": "1"},
            }
        },
    ],
)
def test_join_keys_on_raw_documents_must_be_visible(stage: dict[str, Any]) -> None:
    # These run on the joined collection's raw documents, before our projection.
    assert rejected([stage]) == "unknown_field"


def test_strip_hidden_safety_net() -> None:
    doc = {
        "a": 1,
        "card_number": "x",
        "customer": {"name": "A", "email": "e"},
        "rows": [{"customer": {"email": "e"}}],
    }
    out = strip_hidden(doc, frozenset({"card_number", "customer.email"}))
    assert out == {"a": 1, "customer": {"name": "A"}, "rows": [{"customer": {"email": "e"}}]}


# ---------------------------------------------------------------- malformed / oversized


@pytest.mark.parametrize(
    "pipeline",
    [
        {"$match": {}},
        "[{'$match': {}}]",
        [[{"$match": {}}]],
        ["$match"],
        [{}],
        [{"$match": {}, "$limit": 1}],
        [{"match": {}}],
        [{"$match": []}],
        [{"$limit": 0}],
        [{"$limit": "5"}],
        [{"$limit": True}],
        [{"$skip": -1}],
        [{"$sample": {"size": 10**9}}],
        [{"$sample": {}}],
        [{"$count": "$x"}],
        [{"$sort": {}}],
        [{"$facet": {"a": {"$match": {}}}}],
        [{"$facet": []}],
        [{"$lookup": {"from": "users", "as": "u"}}],
        [{"$lookup": {"from": "users", "localField": "a", "as": "u"}}],
        [{"$lookup": {"from": "users", "pipeline": [], "as": "$u"}}],
        [{"$lookup": {"from": "users", "pipeline": [], "as": "u", "into": "x"}}],
        [{"$unionWith": {"pipeline": []}}],
        [{"$graphLookup": {"from": "users", "startWith": "$a", "as": "c"}}],
    ],
)
def test_malformed_pipelines(pipeline: Any) -> None:
    assert rejected(pipeline) == "invalid_pipeline"


def test_too_many_stages() -> None:
    assert rejected([{"$match": {}}] * 31) == "pipeline_too_large"


def test_deep_nesting_is_rejected() -> None:
    expr: Any = 1
    for _ in range(40):
        expr = {"$add": [expr, 1]}
    assert rejected([{"$addFields": {"x": expr}}]) == "pipeline_too_large"


def test_huge_pipelines_are_rejected() -> None:
    assert rejected([{"$match": {"x": {"$in": list(range(5000))}}}]) == "pipeline_too_large"


def test_nested_sub_pipelines_are_capped() -> None:
    inner: list[Any] = [{"$match": {}}]
    for _ in range(5):
        inner = [{"$facet": {"a": inner}}]
    assert rejected(inner) == "pipeline_too_large"


# ---------------------------------------------------------------- extended JSON values


def test_extended_json_values_are_converted() -> None:
    executed = ok(
        [
            {
                "$match": {
                    "_id": {"$in": [{"$oid": "65a1b2c3d4e5f60718293a4b"}]},
                    "created_at": {"$gte": {"$date": "2026-01-01T00:00:00Z"}},
                    "updated_at": {"$lt": {"$date": 1767225600000}},
                    "price": {"$gt": {"$numberDecimal": "9.99"}},
                    "views": {"$gt": {"$numberLong": "5000000000"}},
                }
            }
        ],
        collection="products",
    )
    match = executed[1]["$match"]
    assert match["_id"]["$in"][0] == ObjectId("65a1b2c3d4e5f60718293a4b")
    assert match["created_at"]["$gte"] == dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    assert match["updated_at"]["$lt"] == dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    assert match["price"]["$gt"] == Decimal128("9.99")
    assert match["views"]["$gt"] == Int64(5_000_000_000)


@pytest.mark.parametrize(
    "value",
    [{"$oid": "nope"}, {"$date": "yesterday"}, {"$numberDecimal": 5}, {"$numberLong": "x"}],
)
def test_bad_extended_json_values(value: dict[str, Any]) -> None:
    assert rejected([{"$match": {"x": value}}], collection="products") == "invalid_value"


def test_naive_dates_are_utc() -> None:
    executed = ok([{"$match": {"d": {"$date": "2026-03-01"}}}], collection="products")
    assert executed[1]["$match"]["d"] == dt.datetime(2026, 3, 1, tzinfo=dt.UTC)
