from __future__ import annotations

import ipaddress

import pytest

from app.connectors.guards.network import (
    BlockedTarget,
    check_ip,
    denied_networks,
    parse_host,
    resolve_target,
)


@pytest.mark.parametrize(
    "ip",
    [
        "169.254.169.254",  # cloud metadata
        "169.254.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "255.255.255.255",
        "fe80::1",
        "::ffff:169.254.169.254",  # IPv4-mapped metadata
        "fd00:ec2::254",
    ],
)
def test_always_blocked_even_in_dev(ip: str) -> None:
    with pytest.raises(BlockedTarget):
        check_ip(ipaddress.ip_address(ip), allow_private=True)


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.5",
        "192.168.1.1",
        "100.64.0.1",
        "::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
    ],
)
def test_private_blocked_unless_allowed(ip: str) -> None:
    with pytest.raises(BlockedTarget):
        check_ip(ipaddress.ip_address(ip), allow_private=False)
    check_ip(ipaddress.ip_address(ip), allow_private=True)


@pytest.mark.parametrize("ip", ["8.8.8.8", "52.95.110.1", "2606:4700:4700::1111"])
def test_public_allowed(ip: str) -> None:
    check_ip(ipaddress.ip_address(ip), allow_private=False)


def test_extra_denied_cidrs() -> None:
    nets = denied_networks(["52.0.0.0/8"])
    with pytest.raises(BlockedTarget):
        check_ip(ipaddress.ip_address("52.1.2.3"), allow_private=False, extra_denied=nets)


@pytest.mark.parametrize(
    "host",
    [
        "2130706433",
        "0x7f.1",
        "0177.0.0.1",
        "017700000001",
        "host name",
        "a" * 300,
        "-bad.com",
        "a..b",
    ],
)
def test_weird_hosts_rejected(host: str) -> None:
    with pytest.raises(BlockedTarget):
        parse_host(host)


def test_valid_hostnames_parse() -> None:
    assert parse_host("DB.Example.com.") == "db.example.com"
    assert parse_host("[::1]") == ipaddress.ip_address("::1")


async def test_resolve_blocks_internal_names_and_private_results() -> None:
    with pytest.raises(BlockedTarget):
        await resolve_target("localhost", 5432, allow_private=False)
    with pytest.raises(BlockedTarget):
        await resolve_target("127.0.0.1", 5432, allow_private=False)
    with pytest.raises(BlockedTarget):
        await resolve_target("169.254.169.254", 80, allow_private=True)
    with pytest.raises(BlockedTarget):
        await resolve_target("example.com", 0, allow_private=False)


async def test_resolve_pins_an_ip() -> None:
    target = await resolve_target("localhost", 5432, allow_private=True)
    assert target.pinned_ip in ("127.0.0.1", "::1")
    assert target.port == 5432
