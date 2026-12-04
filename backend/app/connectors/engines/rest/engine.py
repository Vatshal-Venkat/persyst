"""REST engine: Jira/GitHub-style presets, OpenAPI imports and hand-built endpoints.

Read-only by construction: only GET operations, plus POST operations the admin explicitly
confirmed as read-only (requires_confirmation); PUT/PATCH/DELETE are never offered. The URL
is always the source's fixed base URL + a path template filled with validated,
percent-encoded params; the model never supplies headers, hosts or raw URLs.
"""

from __future__ import annotations

import copy
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from pydantic import ValidationError

from app.connectors.engines.rest.client import HttpResult, RestClient, cfg_of, transport
from app.connectors.engines.rest.mapping import extract_items, get_path, to_table
from app.connectors.engines.rest.models import RestConfig, RestSecret
from app.connectors.engines.rest.openapi import (
    SpecError,
    from_endpoints,
    import_openapi,
    parse_document,
)
from app.connectors.engines.rest.saas_scope import content_id_cql, restrict_cql
from app.connectors.engines.rest.scope import (
    github_repo_of,
    issue_project,
    restrict_github_code_search,
    restrict_github_search,
    restrict_jql,
)
from app.connectors.engines.rest.spec import (
    LIMIT_PARAM,
    PLACEHOLDER,
    DiscoverySpec,
    Operation,
    Pagination,
    PresetSpec,
    RequestTemplate,
    ResponseCheck,
    placeholder,
)
from app.connectors.guards.args import validate_args
from app.connectors.guards.http import (
    ResponseTooLarge,
    UrlNotAllowed,
    check_url,
    display_url,
    guarded_client,
    read_capped,
)
from app.connectors.results import QueryResult
from app.connectors.sdk import (
    ConnectorError,
    ExposedItem,
    ObjectInfo,
    Preset,
    SchemaSnapshot,
    SourceContext,
    StageRecorder,
    TestReport,
    ToolEngine,
    ToolRejected,
    ToolRun,
    ToolSpec,
)

STAGES = [
    ("url", "Address allowed"),
    ("network", "Server reachable (TLS)"),
    ("auth", "Signed in"),
    ("privileges", "Read-only access"),
    ("objects", "Data visible"),
]
_ORDER = [key for key, _ in STAGES]
MAX_PAGES = 10
MAX_ENUM = 200
SCOPE_KIND = "project"


def preset_spec(ctx_or_preset: SourceContext | Preset | None) -> PresetSpec:
    preset = ctx_or_preset.preset if isinstance(ctx_or_preset, SourceContext) else ctx_or_preset
    return PresetSpec.model_validate((preset.spec if preset else {}) or {})


def _encode_segment(value: Any, name: str) -> str:
    text = ("true" if value else "false") if isinstance(value, bool) else str(value)
    if (
        text in ("", ".", "..")
        or "/" in text
        or "\\" in text
        or any(ord(c) < 32 or ord(c) == 127 for c in text)
    ):
        raise ToolRejected("invalid_path_param", f"Invalid value for {name}.")
    return quote(text, safe="")


def _query_value(value: Any) -> list[str]:
    if isinstance(value, bool):
        return ["true" if value else "false"]
    if isinstance(value, list):
        return [v for item in value for v in _query_value(item)]
    if value is None:
        return []
    return [str(value)]


_ERROR_CODE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_AUTH_ERRORS = {"invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive"}


def check_response(check: ResponseCheck | None, body: Any) -> None:
    """APIs like Slack answer HTTP 200 with {"ok": false, "error": "not_in_channel"}."""
    if check is None or get_path(body, check.ok_field) is not False:
        return
    code = get_path(body, check.error_field) if check.error_field else None
    # Only short machine codes are echoed; free text could carry anything.
    shown = code if isinstance(code, str) and _ERROR_CODE.match(code) else "unknown_error"
    if shown in _AUTH_ERRORS:
        raise ConnectorError(f"The API rejected the credentials ({shown}).", stage="auth")
    if shown == "ratelimited":
        raise ConnectorError("The API's rate limit was reached. Try again later.", stage="query")
    raise ConnectorError(f"The API reported an error: {shown}.", stage="query")


def _link_token(link: Any, name: str) -> str | None:
    """The `name` query value of a "next" link such as /wiki/api/v2/spaces?cursor=abc."""
    if not isinstance(link, str) or not link:
        return None
    values = parse_qs(urlsplit(link).query).get(name)
    return values[0] if values and values[0] else None


class RestEngine(ToolEngine):
    key = "rest"
    config_model = RestConfig
    secret_model = RestSecret

    # ------------------------------------------------------------ presets

    def check_preset(self, preset: Preset) -> None:
        try:
            spec = preset_spec(preset)
        except ValidationError as exc:
            err = exc.errors()[0]
            where = ".".join(str(p) for p in err["loc"]) or "spec"
            raise ValueError(f"invalid spec at {where}: {err['msg']}") from None
        if spec.discovery is not None and spec.test is None:
            raise ValueError("presets with discovery need a test request")
        if spec.tools and "base_url" not in preset.hidden_fields and not spec.base_url_pattern:
            raise ValueError("presets with tools must fix base_url or set base_url_pattern")

    # ------------------------------------------------------------ operations

    async def _operations(self, ctx: SourceContext) -> tuple[list[Operation], int]:
        """Operations offered by this source and the number skipped from an import."""
        spec = preset_spec(ctx)
        if spec.tools:
            return list(spec.tools), 0
        cfg = cfg_of(ctx)
        taken: set[str] = set()
        ops: list[Operation] = []
        skipped = 0
        text = cfg.openapi_spec
        if cfg.openapi_url and not text:
            text = await self._fetch_spec(ctx, cfg.openapi_url)
        if text:
            try:
                ops, skipped = import_openapi(parse_document(text), taken)
            except SpecError as exc:
                raise ConnectorError(f"OpenAPI import failed: {exc}", stage="objects") from None
        try:
            ops.extend(from_endpoints(cfg.endpoints, taken))
        except ValueError:
            raise ConnectorError("An endpoint definition is invalid.", stage="objects") from None
        return ops, skipped

    async def _fetch_spec(self, ctx: SourceContext, url: str) -> str:
        try:
            check_url(url, ctx.settings)
            async with (
                guarded_client(
                    ctx.settings,
                    headers={"Accept": "application/json, application/yaml;q=0.9, */*;q=0.5"},
                    inner=transport(ctx),
                ) as client,
                client.stream("GET", url) as resp,
            ):
                raw = await read_capped(resp, ctx.settings.http_max_response_bytes)
                status = resp.status_code
        except UrlNotAllowed as exc:
            raise ConnectorError(f"OpenAPI URL: {exc}", stage="objects") from None
        except ResponseTooLarge as exc:
            raise ConnectorError(f"The OpenAPI document {exc}.", stage="objects") from None
        except Exception as exc:
            raise ConnectorError(
                f"Couldn't download the OpenAPI document ({type(exc).__name__}).", stage="objects"
            ) from None
        if status != 200:
            raise ConnectorError(
                f"Couldn't download the OpenAPI document (HTTP {status}).", stage="objects"
            )
        return raw.decode("utf-8", "replace")

    def _op_object(self, op: Operation) -> ObjectInfo:
        return ObjectInfo(
            path=op.name,
            kind="operation",
            name=op.name,
            namespace=None,
            description=op.description or None,
            meta=op.model_dump(mode="json"),
            requires_confirmation=op.request.method == "POST",
        )

    # ------------------------------------------------------------ discovery

    async def discover(self, ctx: SourceContext) -> SchemaSnapshot:
        ops, _ = await self._operations(ctx)
        objects = [self._op_object(op) for op in ops]
        truncated = False
        spec = preset_spec(ctx)
        if spec.discovery is not None:
            async with RestClient(ctx) as client:
                scope_objects, truncated = await self._discover_scope(client, spec.discovery)
            names = {o.path for o in objects}
            objects.extend(o for o in scope_objects if o.path not in names)
        return SchemaSnapshot(objects=objects, truncated=truncated)

    async def _discover_scope(
        self, client: RestClient, disc: DiscoverySpec
    ) -> tuple[list[ObjectInfo], bool]:
        pattern = re.compile(disc.id_pattern)
        items: list[Any]
        if disc.request is None:
            items, more = list(disc.static_items), False
        else:
            path, params, body = self._build_request(disc.request, {}, set())
            items, more = await self._paginate(
                client,
                disc.request.method,
                path,
                params,
                disc.items,
                disc.pagination,
                disc.max_items,
                body=body,
                check=preset_spec(client.ctx).response_check,
            )
        out: dict[str, ObjectInfo] = {}
        for item in items:
            ident = get_path(item, disc.id_field)
            if not isinstance(ident, str) or not pattern.match(ident) or ident in out:
                continue
            name = get_path(item, disc.name_field) if disc.name_field else None
            desc = get_path(item, disc.description_field) if disc.description_field else None
            out[ident] = ObjectInfo(
                path=ident,
                kind=SCOPE_KIND,
                name=str(name)[:200] if name else ident,
                description=str(desc)[:1000] if isinstance(desc, str) and desc else None,
                meta={"scope": disc.label},
            )
        return list(out.values()), more

    # ------------------------------------------------------------ test

    async def test_connection(self, ctx: SourceContext) -> TestReport:
        rec = StageRecorder(STAGES)
        stage = {"current": "url"}

        def at(key: str) -> None:
            stage["current"] = key

        try:
            await self._run_test(ctx, rec, at)
        except ConnectorError as exc:
            # A blocked address can surface during any request (DNS is checked per host).
            failed = stage["current"]
            if exc.stage == "url":
                failed = "url"
            elif exc.stage == "auth" and failed == "url":  # credentials missing
                rec.passed("url")
                failed = "auth"
            rec.fail(failed, ctx.scrub(str(exc)))
        return rec.report()

    async def _run_test(self, ctx: SourceContext, rec: StageRecorder, at: Any) -> None:
        spec = preset_spec(ctx)
        cfg = cfg_of(ctx)
        async with RestClient(ctx) as client:  # checks the URL and credentials are present
            rec.passed("url")
            at("network")
            if spec.test is not None:
                path, params, _ = self._build_request(spec.test.request, {}, set())
            else:
                path, params = cfg.test_path or "/", []
            res = await client.request("GET", path, params, allow_error=True)
            rec.passed("network", f"HTTP {res.status}")
            at("auth")
            if spec.test is None and not cfg.test_path:
                if res.status >= 500:
                    rec.fail("auth", f"The server returned HTTP {res.status}.")
                    return
                rec.warn("auth", "No test path is configured, so the credentials weren't checked.")
            elif res.status in (401, 403):
                rec.fail("auth", f"The credentials were rejected (HTTP {res.status}).")
                return
            elif not 200 <= res.status < 300:
                rec.fail("auth", f"The test request returned HTTP {res.status}.")
                return
            else:
                try:
                    check_response(spec.response_check, res.body)
                except ConnectorError as exc:
                    rec.fail("auth", ctx.scrub(str(exc)))
                    return
                rec.passed("auth")
            at("privileges")
            self._check_privileges(rec, spec, res)
            at("objects")
            ops, skipped = await self._operations(ctx)
            detail = f"{len(ops)} operation{'s' if len(ops) != 1 else ''}"
            if skipped:
                detail += f" ({skipped} skipped: writes or unsupported)"
            if spec.discovery is not None:
                scope, more = await self._discover_scope(client, spec.discovery)
                label = spec.discovery.label
                if not scope:
                    rec.warn("objects", f"No {label}s are visible to these credentials.")
                    return
                detail = f"{len(scope)}{'+' if more else ''} {label}s, " + detail
            if not ops:
                rec.warn("objects", "No operations found. Add an OpenAPI spec or endpoints.")
            else:
                rec.passed("objects", detail)

    def _check_privileges(self, rec: StageRecorder, spec: PresetSpec, res: HttpResult) -> None:
        test = spec.test
        if test is None or not test.scopes_header:
            rec.passed("privileges", "Persyst only sends read requests")
            return
        header = res.headers.get(test.scopes_header)
        if header is None:
            rec.passed("privileges", "Persyst only sends read requests")
            return
        scopes = [s.strip() for s in header.split(",") if s.strip()]
        # Entries ending in ":" are prefixes ("write:"), others exact scope names.
        risky = [
            s
            for s in scopes
            if any(s == w or (w.endswith(":") and s.startswith(w)) for w in test.write_scopes)
        ]
        if risky:
            rec.warn(
                "privileges",
                "This token can change data (scopes: "
                + ", ".join(risky[:5])
                + "). Persyst only reads, but a read-only token is strongly recommended.",
            )
        else:
            rec.passed("privileges", "Read-only token")

    # ------------------------------------------------------------ tools

    def _exposed_ops(
        self, ctx: SourceContext, exposed: list[ExposedItem]
    ) -> tuple[dict[str, tuple[Operation, ExposedItem]], list[str]]:
        spec = preset_spec(ctx)
        preset_ops = {op.name: op for op in spec.tools}
        ops: dict[str, tuple[Operation, ExposedItem]] = {}
        scope_ids: list[str] = []
        for item in exposed:
            if item.kind == SCOPE_KIND and spec.discovery is not None:
                if re.match(spec.discovery.id_pattern, item.path):
                    scope_ids.append(item.path)
                continue
            if item.kind != "operation":
                continue
            if preset_ops:
                op = preset_ops.get(item.path)  # presets: the YAML is authoritative
            else:
                try:
                    op = Operation.model_validate(item.meta)
                except (ValidationError, ValueError):
                    op = None
            if op is None or op.name != item.path or op.request.method not in ("GET", "POST"):
                continue
            ops[op.name] = (op, item)
        if not ops and scope_ids and preset_ops:
            # The admin chose which repositories/projects the AI may use but didn't pick
            # individual operations: offer the preset's curated read-only (GET) operations,
            # which are all restricted to those repositories/projects. POST operations still
            # need an explicit, confirmed exposure.
            for op in preset_ops.values():
                if op.request.method != "GET":
                    continue
                ops[op.name] = (
                    op,
                    ExposedItem(
                        path=op.name,
                        kind="operation",
                        name=op.name,
                        description=None,
                        synonyms=(),
                        columns=(),
                        row_estimate=None,
                        meta={},
                    ),
                )
        return ops, sorted(set(scope_ids))

    def _parameters(self, op: Operation, scope_ids: list[str], max_rows: int) -> dict[str, Any]:
        params = copy.deepcopy(op.params)
        props: dict[str, Any] = params.setdefault("properties", {})
        for rule in op.scope:
            name = rule.repo_param if rule.type in ("github_search", "cql") else rule.param
            if (
                rule.type in ("param", "github_search", "cql")
                and name
                and name in props
                and len(scope_ids) <= MAX_ENUM
            ):
                props[name]["enum"] = scope_ids
                props[name].pop("pattern", None)
        if op.result.items != "$" or op.pagination.type != "none":
            props[LIMIT_PARAM] = {
                "type": "integer",
                "minimum": 1,
                "maximum": max_rows,
                "description": f"Maximum number of records to return (default/max {max_rows}).",
            }
        return params

    def build_tools(self, ctx: SourceContext, exposed: list[ExposedItem]) -> list[ToolSpec]:
        ops, scope_ids = self._exposed_ops(ctx, exposed)
        spec = preset_spec(ctx)
        label = spec.discovery.label if spec.discovery else ""
        tools: list[ToolSpec] = []
        for op, item in ops.values():
            if op.scope and not scope_ids:
                continue  # nothing in scope: the tool could only fail
            description = (item.description or op.description or op.name)[:900]
            if op.scope and len(scope_ids) > MAX_ENUM:
                description += f" Only the exposed {label}s may be used."
            tools.append(
                ToolSpec(
                    action=op.name,
                    description=description,
                    parameters=self._parameters(op, scope_ids, ctx.settings.query_max_rows),
                )
            )
        return tools

    def digest(self, ctx: SourceContext, exposed: list[ExposedItem]) -> str:
        ops, scope_ids = self._exposed_ops(ctx, exposed)
        spec = preset_spec(ctx)
        lines = []
        if spec.discovery is not None:
            label = spec.discovery.label
            by_path = {i.path: i for i in exposed}
            lines.append(f"Exposed {label}s (only these can be queried):")
            for ident in scope_ids[:MAX_ENUM]:
                item = by_path[ident]
                line = f"- {ident}"
                if item.name and item.name != ident:
                    line += f" ({item.name})"
                if item.description:
                    line += f": {item.description[:200]}"
                if item.synonyms:
                    line += f" [also called: {', '.join(item.synonyms)}]"
                lines.append(line)
        lines.append("Operations: " + ", ".join(sorted(ops)) if ops else "No operations.")
        return "\n".join(lines)

    # ------------------------------------------------------------ calling

    def _build_request(
        self, req: RequestTemplate, args: dict[str, Any], multi_segment: set[str]
    ) -> tuple[str, list[tuple[str, str]], Any]:
        def fill(m: re.Match[str]) -> str:
            name = m.group(1)
            value = args.get(name)
            if value is None or value == "":
                raise ToolRejected("invalid_path_param", f"{name} is required.")
            if name in multi_segment:
                return "/".join(_encode_segment(seg, name) for seg in str(value).split("/"))
            return _encode_segment(value, name)

        path = PLACEHOLDER.sub(fill, req.path)
        params: list[tuple[str, str]] = []
        for key, template in req.query.items():
            name = placeholder(template)
            if name is None:
                params.append((key, template))
                continue
            params.extend((key, v) for v in _query_value(args.get(name)))
        body = args.get(req.body) if req.body else None
        if body is None and req.body_fields:
            body = {}
            for key, template in req.body_fields.items():
                name = placeholder(template) if isinstance(template, str) else None
                if name is None:
                    body[key] = copy.deepcopy(template)
                elif args.get(name) is not None:
                    body[key] = args[name]
        return path, params, body

    async def call_tool(
        self,
        ctx: SourceContext,
        action: str,
        args: dict[str, Any],
        exposed: list[ExposedItem],
        *,
        max_rows: int,
    ) -> ToolRun:
        ops, scope_ids = self._exposed_ops(ctx, exposed)
        found = ops.get(action)
        if found is None:
            raise ToolRejected("unknown_tool", f"Unknown or disabled operation {action!r}.")
        op, _ = found
        if op.scope and not scope_ids:
            raise ToolRejected("scope", "Nothing is exposed for this operation.")
        validate_args(args, self._parameters(op, scope_ids, max_rows))

        # Defaults from the schema, then the scope rules (which may rewrite params).
        props = op.params.get("properties", {})
        values = {
            name: schema["default"]
            for name, schema in props.items()
            if isinstance(schema, dict) and "default" in schema
        }
        values.update({k: v for k, v in args.items() if k != LIMIT_PARAM})
        limit = min(int(args.get(LIMIT_PARAM) or max_rows), max_rows)
        in_scope = self._apply_scope(op, values, scope_ids)

        multi = op.path_scope_params | set(op.request.segments)
        path, params, body = self._build_request(op.request, values, multi)
        shown = "&".join(f"{k}={v}" for k, v in params)
        display = f"{op.request.method} {display_url(path + ('?' + shown if shown else ''))}"
        started = time.perf_counter()
        async with RestClient(ctx) as client:
            items, more = await self._paginate(
                client,
                op.request.method,
                path,
                params,
                op.result.items,
                op.pagination,
                limit,
                body=body,
                check=preset_spec(ctx).response_check,
            )
        if in_scope is not None:
            kept = [item for item in items if in_scope(item)]
            if op.result.items == "$" and items and not kept:
                spec = preset_spec(ctx)
                label = spec.discovery.label if spec.discovery else SCOPE_KIND
                raise ToolRejected("scope", f"That record isn't in an exposed {label}.")
            items = kept
        columns, rows = to_table(items[:limit], op.result)
        return ToolRun(
            result=QueryResult(
                columns=columns,
                rows=rows,
                truncated=more or len(items) > limit,
                duration_ms=int((time.perf_counter() - started) * 1000),
            ),
            display_query=ctx.scrub(display),
        )

    def _apply_scope(
        self, op: Operation, values: dict[str, Any], scope_ids: list[str]
    ) -> Callable[[Any], bool] | None:
        """Enforce the operation's scope rules on `values` (in place). Returns a filter for
        result records (defence in depth), or None."""
        allowed = {s.lower(): s for s in scope_ids}
        keep: Callable[[Any], bool] | None = None
        for rule in op.scope:
            value = values.get(rule.param) if rule.param else None
            if rule.type == "unscoped":
                continue
            if rule.type == "result_field":
                if value is not None and not isinstance(value, str):
                    raise ToolRejected("scope", f"Invalid value for {rule.param}.")
                field = rule.field or ""

                def keep_field(item: Any, field: str = field) -> bool:
                    found = get_path(item, field)
                    return isinstance(found, str) and found.lower() in allowed

                keep = keep_field
                continue
            if rule.type in ("cql", "cql_content_id"):
                assert rule.param is not None  # noqa: S101 (checked by ScopeRule)
                spaces = scope_ids
                if rule.type == "cql_content_id":
                    values[rule.param] = content_id_cql(value, spaces)
                else:
                    chosen = values.pop(rule.repo_param, None) if rule.repo_param else None
                    if chosen is not None:
                        if not isinstance(chosen, str) or chosen.lower() not in allowed:
                            raise ToolRejected("scope", f"{str(chosen)[:100]!r} isn't exposed.")
                        spaces = [allowed[chosen.lower()]]
                    values[rule.param] = restrict_cql(str(value or ""), spaces)
                space_keys = set(spaces)

                def keep_space(item: Any, keys: set[str] = space_keys) -> bool:
                    return get_path(item, "space.key") in keys

                keep = keep_space
                continue
            assert rule.param is not None  # noqa: S101 (checked by ScopeRule)
            if rule.type == "param":
                if value is None:
                    continue
                if not isinstance(value, str) or value.lower() not in allowed:
                    raise ToolRejected("scope", f"{str(value)[:100]!r} isn't exposed.")
                values[rule.param] = allowed[value.lower()]
            elif rule.type in ("jql", "jira_issue_key"):
                keys = set(scope_ids)
                if rule.type == "jql":
                    values[rule.param] = restrict_jql(str(value or ""), scope_ids)
                elif issue_project(value) not in keys:
                    raise ToolRejected("scope", "That issue isn't in an exposed Jira project.")

                def keep_issue(item: Any, keys: set[str] = keys) -> bool:
                    return issue_project(get_path(item, "key")) in keys

                keep = keep_issue
            elif rule.type in ("github_search", "github_code_search"):
                repos = scope_ids
                chosen = values.pop(rule.repo_param, None) if rule.repo_param else None
                if chosen is not None:
                    if not isinstance(chosen, str) or chosen.lower() not in allowed:
                        raise ToolRejected("scope", f"{str(chosen)[:100]!r} isn't exposed.")
                    repos = [allowed[chosen.lower()]]
                restrict = (
                    restrict_github_code_search
                    if rule.type == "github_code_search"
                    else restrict_github_search
                )
                values[rule.param] = restrict(str(value or ""), repos)
                lowered = {r.lower() for r in repos}

                def keep_repo(item: Any, lowered: set[str] = lowered) -> bool:
                    return github_repo_of(item) in lowered

                keep = keep_repo
        return keep

    async def _paginate(
        self,
        client: RestClient,
        method: str,
        path: str,
        params: list[tuple[str, str]],
        items_path: str,
        p: Pagination,
        limit: int,
        *,
        body: Any = None,
        check: ResponseCheck | None = None,
    ) -> tuple[list[Any], bool]:
        """Fetch up to `limit` records (bounded by MAX_PAGES). Returns (items, maybe_more)."""
        reserved = {p.size_param, p.page_param, p.start_param, p.token_param}
        in_body = p.location == "body" and method == "POST"
        base = [(k, v) for k, v in params if k not in reserved]
        size = min(p.size, max(limit, 1))
        if in_body:
            given = body if isinstance(body, dict) else {}
            body = {k: v for k, v in given.items() if k not in reserved}
        if p.size_param and p.type != "none":
            if in_body:
                body[p.size_param] = size
            else:
                base.append((p.size_param, str(size)))
        pages = 1 if p.type == "none" else MAX_PAGES
        items: list[Any] = []
        token: str | None = None
        for page in range(pages):
            extra: list[tuple[str, Any]] = []
            if p.type == "page" and p.page_param:
                extra.append((p.page_param, page + 1))
            elif p.type == "offset" and p.start_param:
                extra.append((p.start_param, len(items)))
            elif p.type == "next_token" and token and p.token_param:
                extra.append((p.token_param, token))
            if in_body:
                body = {**body, **dict(extra)}
                extra = []
            else:
                extra = [(k, str(v)) for k, v in extra]
            res = await client.request(method, path, base + extra, json_body=body)
            check_response(check, res.body)
            batch, is_list = extract_items(res.body, items_path)
            items.extend(batch)
            if not is_list or p.type == "none":
                return items, False
            last = get_path(res.body, p.last_field) if p.last_field else None
            if p.type == "next_token":
                found = get_path(res.body, p.token_field) if p.token_field else None
                if p.token_from_link and p.token_param:
                    found = _link_token(found, p.token_param)
                has_next = isinstance(found, str) and bool(found) and found != token
                token = found if has_next else None
            elif isinstance(last, bool):
                has_next = bool(batch)
            else:
                has_next = len(batch) >= size
            if last is True:
                has_next = False
            if not has_next:
                return items, False
            if len(items) >= limit:
                return items, True
        return items, True
