"""Outbound network guard (SSRF protection) for every customer-supplied host.

Customers type hostnames for databases, APIs and MCP servers. Without this guard, a host like
`169.254.169.254`, `localhost` or our own database's address could be used to reach internal
services. We resolve the name once, reject the target if ANY resolved address is in a denied
range, and return a pinned IP for the actual connection (prevents DNS rebinding).
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_HOSTNAME = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$"
)

# Always blocked, even in dev: cloud metadata/link-local, multicast, unspecified, broadcast.
_ALWAYS_DENIED: tuple[IPNetwork, ...] = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "169.254.0.0/16",  # link-local incl. 169.254.169.254 metadata
        "224.0.0.0/4",  # multicast
        "240.0.0.0/4",  # reserved incl. broadcast
        "fe80::/10",  # IPv6 link-local
        "ff00::/8",  # IPv6 multicast
        "::/128",
        "fd00:ec2::254/128",  # AWS IPv6 metadata
        # IPv6 forms that embed or route to IPv4 (could reach private/metadata IPv4):
        "64:ff9b::/96",  # NAT64 well-known prefix
        "64:ff9b:1::/48",  # NAT64 local-use
        "2002::/16",  # 6to4
        "fec0::/10",  # site-local (deprecated)
    )
)

# Blocked unless private hosts are explicitly allowed (local dev/tests only).
_PRIVATE: tuple[IPNetwork, ...] = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",  # carrier-grade NAT
        "127.0.0.0/8",
        "192.0.0.0/24",
        "198.18.0.0/15",  # benchmarking
        "::1/128",
        "fc00::/7",  # unique local
    )
)


class BlockedTarget(Exception):
    """The host is not allowed (private/internal) or not a valid hostname."""


class UnresolvableTarget(Exception):
    """DNS lookup failed."""


@dataclass(frozen=True)
class ResolvedTarget:
    host: str
    port: int
    addresses: tuple[str, ...]

    @property
    def pinned_ip(self) -> str:
        return self.addresses[0]


def _normalize_ip(ip: IPAddress) -> IPAddress:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    # IPv4-compatible (::a.b.c.d, deprecated): judge it as the IPv4 address it carries.
    if isinstance(ip, ipaddress.IPv6Address) and 1 < int(ip) < 2**32:
        return ipaddress.IPv4Address(int(ip))
    return ip


def check_ip(
    ip: IPAddress, *, allow_private: bool, extra_denied: tuple[IPNetwork, ...] = ()
) -> None:
    ip = _normalize_ip(ip)
    if any(ip in net for net in _ALWAYS_DENIED + extra_denied):
        raise BlockedTarget(f"{ip} is in a blocked network range")
    if not allow_private and any(ip in net for net in _PRIVATE):
        raise BlockedTarget(f"{ip} is a private or internal address")
    if ip.is_multicast or ip.is_unspecified:
        raise BlockedTarget(f"{ip} is not a routable address")


def parse_host(host: str) -> str | IPAddress:
    """Return an IP object for IP literals, else the validated hostname."""
    raw = host.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    try:
        return ipaddress.ip_address(raw)
    except ValueError:
        pass
    # Reject decimal/octal/hex IPv4 tricks like "2130706433" or "0x7f.1" outright.
    if re.fullmatch(r"[0-9.xX]+", raw):
        raise BlockedTarget("unusual numeric host; use a dotted IP address or a hostname")
    if not _HOSTNAME.match(raw):
        raise BlockedTarget("not a valid hostname")
    host = raw.rstrip(".").lower()
    # Real domains never end in a numeric/hex label; resolvers may read "0x7f.1" as an IP.
    if re.fullmatch(r"(0x[0-9a-f]*|[0-9]+)", host.rsplit(".", 1)[-1]):
        raise BlockedTarget("unusual numeric host; use a dotted IP address or a hostname")
    return host


def denied_networks(cidrs: list[str]) -> tuple[IPNetwork, ...]:
    return tuple(ipaddress.ip_network(c, strict=False) for c in cidrs)


async def resolve_target(
    host: str,
    port: int,
    *,
    allow_private: bool,
    extra_denied: tuple[IPNetwork, ...] = (),
    dns_timeout: float = 5.0,
) -> ResolvedTarget:
    if not 1 <= port <= 65535:
        raise BlockedTarget("port out of range")
    parsed = parse_host(host)
    if not isinstance(parsed, str):
        check_ip(parsed, allow_private=allow_private, extra_denied=extra_denied)
        return ResolvedTarget(host=str(parsed), port=port, addresses=(str(_normalize_ip(parsed)),))

    internal_name = parsed == "localhost" or parsed.endswith((".localhost", ".internal"))
    if internal_name and not allow_private:
        raise BlockedTarget("internal hostnames are not allowed")

    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(parsed, port, type=socket.SOCK_STREAM), timeout=dns_timeout
        )
    except (TimeoutError, OSError) as exc:
        raise UnresolvableTarget(f"could not resolve {parsed}") from exc

    addresses: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        ip = _normalize_ip(ipaddress.ip_address(sockaddr[0]))
        check_ip(ip, allow_private=allow_private, extra_denied=extra_denied)  # ANY bad => reject
        if str(ip) not in addresses:
            addresses.append(str(ip))
    if not addresses:
        raise UnresolvableTarget(f"no addresses for {parsed}")
    # Prefer IPv4 for broad driver compatibility.
    addresses.sort(key=lambda a: ":" in a)
    return ResolvedTarget(host=parsed, port=port, addresses=tuple(addresses))
