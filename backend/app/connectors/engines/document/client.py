"""Building a MongoDB client safely: SSRF-checked targets, no URIs, short timeouts.

SSRF notes (invariant 5):
- Every host we hand to pymongo was resolved and checked by `resolve_target` first.
- mongodb+srv is only allowed for MongoDB Atlas hosts (*.mongodb.net): with SRV, DNS and
  then the cluster decide which servers pymongo connects to.
- For mongodb+srv we resolve the SRV records ourselves, require the targets to live under the
  cluster's parent domain (as the SRV spec does), check each one, and pass pymongo the
  explicit seed list, so pymongo never does its own SRV/TXT lookups.
- Non-SRV connections use `directConnection=True`, so pymongo only ever talks to the host the
  admin entered (it does not follow replica-set member lists from the server).
- Residual risk: with TLS we must give pymongo the hostname (for certificate verification),
  so it resolves the name again (DNS rebinding window between our check and its connect).
  Without TLS (dev only) we pin the checked IP. For SRV clusters pymongo also connects to the
  replica-set members the server advertises; those come from the cluster, not the user.
  The egress firewall (deny private ranges) is the backstop for both.
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from typing import Any

import dns.asyncresolver
import dns.exception
from pymongo.errors import (
    ConfigurationError,
    ConnectionFailure,
    ExecutionTimeout,
    OperationFailure,
    ServerSelectionTimeoutError,
)

from app.connectors.engines.document.models import SRV_ATLAS_ONLY, MongoConfig, is_atlas_host
from app.connectors.guards.network import (
    BlockedTarget,
    ResolvedTarget,
    UnresolvableTarget,
    denied_networks,
    resolve_target,
)
from app.connectors.sdk import ConnectorError, SourceContext

MAX_SRV_TARGETS = 16


@dataclass(frozen=True)
class MongoTargets:
    """Checked addresses to connect to. `seeds` are "host:port" strings for pymongo."""

    seeds: tuple[str, ...]
    resolved: tuple[ResolvedTarget, ...]

    def describe(self) -> str:
        return ", ".join(f"{t.host}:{t.port}" for t in self.resolved)


async def lookup_srv(name: str, lifetime: float) -> list[tuple[str, int]]:
    """SRV records for `_mongodb._tcp.<name>` as (target, port). Patched in tests."""
    answer = await dns.asyncresolver.resolve(f"_mongodb._tcp.{name}", "SRV", lifetime=lifetime)
    return [
        (record.target.to_text(omit_final_dot=True).lower(), int(record.port)) for record in answer
    ]


def _check_srv_target(cluster: str, target: str) -> None:
    """The SRV spec requires the name to have 3+ labels and each target to share its
    parent domain (cluster0.abc.mongodb.net -> *.abc.mongodb.net)."""
    labels = cluster.lower().rstrip(".").split(".")
    if len(labels) < 3:
        raise BlockedTarget("an SRV hostname needs at least three parts (cluster.domain.tld)")
    parent = "." + ".".join(labels[1:])
    if not target.endswith(parent):
        raise BlockedTarget("an SRV record points outside the cluster's domain")


def _seed(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


async def resolve_targets(ctx: SourceContext) -> MongoTargets:
    """Resolve + SSRF-check the configured host (or every SRV target). Raises ConnectorError."""
    cfg = ctx.config
    assert isinstance(cfg, MongoConfig)  # noqa: S101
    settings = ctx.settings

    async def check(host: str, port: int) -> ResolvedTarget:
        return await resolve_target(
            host,
            port,
            allow_private=settings.connector_allow_private_hosts,
            extra_denied=denied_networks(settings.connector_denied_cidrs),
            dns_timeout=settings.connector_timeout_seconds,
        )

    try:
        if not cfg.srv:
            target = await check(cfg.host, cfg.port)
            # Without TLS nothing needs the hostname, so pin the checked IP (no rebinding).
            host = target.host if cfg.tls == "require" else target.pinned_ip
            return MongoTargets(seeds=(_seed(host, target.port),), resolved=(target,))

        if not is_atlas_host(cfg.host):  # also enforced by MongoConfig
            raise BlockedTarget(SRV_ATLAS_ONLY.rstrip("."))
        try:
            records = await lookup_srv(
                cfg.host.strip().rstrip("."), settings.connector_timeout_seconds
            )
        except (dns.exception.DNSException, OSError):
            raise UnresolvableTarget(f"no SRV records for {cfg.host}") from None
        if not records:
            raise UnresolvableTarget(f"no SRV records for {cfg.host}")
        resolved = []
        for name, port in records[:MAX_SRV_TARGETS]:
            _check_srv_target(cfg.host, name)
            resolved.append(await check(name, port))
        return MongoTargets(
            seeds=tuple(_seed(t.host, t.port) for t in resolved), resolved=tuple(resolved)
        )
    except BlockedTarget as exc:
        msg = f"Blocked: {exc}. Persyst only connects to public addresses."
        raise ConnectorError(msg, stage="network") from None
    except UnresolvableTarget:
        what = "SRV records" if cfg.srv else "a server"
        raise ConnectorError(f"Couldn't find {what} for {cfg.host}.", stage="network") from None


def client_kwargs(ctx: SourceContext, targets: MongoTargets) -> dict[str, Any]:
    """Keyword arguments for AsyncMongoClient, built only from validated parts (no URI)."""
    cfg = ctx.config
    assert isinstance(cfg, MongoConfig)  # noqa: S101
    settings = ctx.settings
    if cfg.tls == "disable" and settings.connector_require_tls:
        raise ConnectorError(
            "Unencrypted connections aren't allowed. Set TLS to 'require'.", stage="tls"
        )
    password = getattr(ctx.secret, "password", None)
    connect_ms = int(settings.connector_timeout_seconds * 1000)
    return {
        "host": list(targets.seeds),
        "username": cfg.username,
        "password": password.get_secret_value() if password is not None else None,
        "authSource": cfg.auth_source,
        "tls": cfg.tls == "require",
        # Only talk to the host the admin entered; SRV seeds come from checked records.
        "directConnection": not cfg.srv,
        "readPreference": "secondaryPreferred",
        "retryWrites": False,
        "serverSelectionTimeoutMS": connect_ms,
        "connectTimeoutMS": connect_ms,
        "socketTimeoutMS": int((settings.query_timeout_seconds + 5) * 1000),
        "maxPoolSize": 2,
        "minPoolSize": 0,
        "appname": "Persyst",
        "tz_aware": True,
        "uuidRepresentation": "standard",
    }


def make_client(ctx: SourceContext, targets: MongoTargets) -> Any:
    kwargs = client_kwargs(ctx, targets)
    factory = ctx.extras.get("mongo_client_factory")
    if factory is not None:  # tests inject a fake client
        return factory(**kwargs)
    from pymongo import AsyncMongoClient

    return AsyncMongoClient(**kwargs)


# ---------------------------------------------------------------- errors

_AUTH_CODES = {18, 8000}  # AuthenticationFailed; Atlas "bad auth"
_UNAUTHORIZED = {13}
_TIMEOUT_CODES = {50, 262}  # MaxTimeMSExpired, ExceededTimeLimit


def classify_error(exc: BaseException) -> tuple[str, str]:
    """Map a connect error to (stage, user-facing message). Never echoes server text."""
    if isinstance(exc, OperationFailure):
        if exc.code in _AUTH_CODES:
            return (
                "auth",
                "Sign-in failed. Check the username, password and authentication database.",
            )
        if exc.code in _UNAUTHORIZED:
            return "auth", "This user isn't allowed to read that database."
        return "auth", f"The server refused the request (code {exc.code})."
    text = str(exc).lower()
    if isinstance(exc, ssl.SSLError) or any(w in text for w in ("ssl", "tls", "certificate")):
        return "tls", "The TLS handshake failed. Check the TLS setting and server certificate."
    if isinstance(exc, (ServerSelectionTimeoutError, ConnectionFailure, TimeoutError, OSError)):
        return (
            "network",
            "Couldn't connect. Check host and port, and that our IP is allowlisted.",
        )
    if isinstance(exc, ConfigurationError):
        return "network", "The connection settings were rejected by the MongoDB driver."
    return "network", f"Connection failed ({type(exc).__name__})."


def query_error_message(exc: BaseException) -> str:
    """A safe, LLM-useful message for a failed aggregate."""
    if isinstance(exc, ExecutionTimeout) or (
        isinstance(exc, OperationFailure) and exc.code in _TIMEOUT_CODES
    ):
        return "The query took too long and was cancelled. Narrow it with $match or $limit."
    if isinstance(exc, OperationFailure):
        details = exc.details or {}
        message = details.get("errmsg") if isinstance(details, dict) else None
        return f"Database error: {message or 'code ' + str(exc.code)}"[:500]
    if isinstance(exc, TimeoutError):
        return "The query took too long and was cancelled."
    if isinstance(exc, (ConnectionFailure, OSError)):
        return "Couldn't reach the database. Try again shortly."
    return f"Query failed ({type(exc).__name__})."


# ---------------------------------------------------------------- privileges

WRITE_ACTIONS = frozenset(
    {
        "insert",
        "update",
        "remove",
        "bypassDocumentValidation",
        "createCollection",
        "createIndex",
        "dropCollection",
        "dropDatabase",
        "dropIndex",
        "renameCollectionSameDB",
        "collMod",
        "convertToCapped",
        "compact",
        "createUser",
        "dropUser",
        "createRole",
        "dropRole",
        "grantRole",
        "revokeRole",
        "applyOps",
        "shutdown",
    }
)


def write_privileges(status: dict[str, Any]) -> list[str]:
    """Findings like 'insert, update on shop.*' from a connectionStatus(showPrivileges)."""
    auth = status.get("authInfo") or {}
    findings: list[str] = []
    for priv in auth.get("authenticatedUserPrivileges") or []:
        actions = sorted(set(priv.get("actions") or []) & WRITE_ACTIONS)
        if not actions:
            continue
        resource = priv.get("resource") or {}
        if resource.get("cluster"):
            where = "the cluster"
        elif resource.get("anyResource"):
            where = "any resource"
        else:
            db = resource.get("db") or "*"
            coll = resource.get("collection") or "*"
            where = f"{db}.{coll}"
        findings.append(f"{', '.join(actions[:4])}{'…' if len(actions) > 4 else ''} on {where}")
    return findings
