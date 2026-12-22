"""Client IP derivation and allowlist matching (PLAN.md D7).

Tailscale IP discovery (M8) is not implemented here.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def normalize_ip(value: str) -> IPAddress | None:
    """Parse an IP string; IPv4-mapped IPv6 (``::ffff:a.b.c.d``) becomes IPv4.

    Returns None if the value is not an IP address. Zone ids (``fe80::1%eth0``) are stripped.
    """
    text = value.strip().strip("[]")
    if "%" in text:
        text = text.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def parse_networks(entries: Iterable[str]) -> list[IPNetwork]:
    return [ipaddress.ip_network(e, strict=True) for e in entries]


def ip_in_networks(ip: IPAddress | None, networks: Iterable[IPNetwork]) -> bool:
    """True if ``ip`` is in any network. IP versions never match across families."""
    if ip is None:
        return False
    return any(ip.version == n.version and ip in n for n in networks)


def _header(headers: Mapping[str, str], name: str) -> str | None:
    return headers.get(name)


def resolve_client_ip(
    peer: str | None,
    headers: Mapping[str, str],
    trusted_proxies: Iterable[IPNetwork],
) -> IPAddress | None:
    """Return the client IP.

    The socket ``peer`` is the base. Only when the peer is a trusted proxy are
    ``X-Forwarded-For`` / ``X-Real-IP`` consulted: the chain ``XFF + [peer]`` is walked
    from the right and the first hop not in ``trusted_proxies`` is the client (the
    right-most untrusted hop). If every hop is trusted, the left-most is used. An
    unparsable hop stops the walk and the last valid (nearer) hop is used, so garbage
    cannot be used to spoof an allowed address.

    ``headers`` must have lower-case keys.
    """
    trusted = list(trusted_proxies)
    peer_ip = normalize_ip(peer) if peer else None
    if peer_ip is None or not ip_in_networks(peer_ip, trusted):
        return peer_ip

    hops: list[str] = []
    xff = _header(headers, "x-forwarded-for")
    if xff:
        hops = [h.strip() for h in xff.split(",") if h.strip()]
    else:
        real = _header(headers, "x-real-ip")
        if real:
            hops = [real.strip()]

    current = peer_ip
    for raw in reversed(hops):
        hop = normalize_ip(raw)
        if hop is None:
            return current
        current = hop
        if not ip_in_networks(hop, trusted):
            return hop
    return current
