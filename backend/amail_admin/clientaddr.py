"""Who is really on the other end of a request.

A tunnel or reverse proxy on this machine (cloudflared) connects from
loopback, so the connection's own address says nothing about the visitor.
Only a request from a configured proxy may name the real client, and only in
the one header that proxy writes: a client can send any header it likes.
"""
from __future__ import annotations

import ipaddress


def _peer(remote_addr: str):
    try:
        return ipaddress.ip_address(remote_addr or "")
    except ValueError:
        return None


def forwarded_ip(remote_addr: str, headers, trusted_proxies: tuple,
                 proxy_header: str) -> str | None:
    """The address a trusted proxy says the request came from; None when the
    request didn't come through one (or it named no valid address)."""
    peer = _peer(remote_addr)
    if peer is None:
        return None
    if peer.version == 6 and peer.ipv4_mapped:
        peer = peer.ipv4_mapped
    if not any(peer in net for net in trusted_proxies
               if net.version == peer.version):
        return None
    # The proxy overwrites (or appends to) this header, so the last
    # X-Forwarded-For entry is the proxy's own observation.
    fwd = headers.get(proxy_header, "")
    if proxy_header.lower() == "x-forwarded-for":
        fwd = fwd.split(",")[-1]
    try:
        return str(ipaddress.ip_address(fwd.strip()))
    except ValueError:
        return None


def client_ip(remote_addr: str, headers, trusted_proxies: tuple,
              proxy_header: str) -> str:
    """The caller's address: the forwarded one through a trusted proxy,
    otherwise the connection's own."""
    return (forwarded_ip(remote_addr, headers, trusted_proxies, proxy_header)
            or remote_addr or "")
