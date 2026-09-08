"""Outbound URL validation (SSRF defence).

WHY THIS EXISTS
---------------
Companies register their own HR system webhook URL and we make outbound HTTP
requests to it. Without validation that turns this backend into a proxy an
attacker can aim at anything our network can reach:

    http://169.254.169.254/latest/meta-data/   cloud instance credentials
    http://127.0.0.1:5432/                     our own database
    http://10.0.0.0/8, 192.168.0.0/16          internal services

The database already constrains webhook URLs to https://. That stops plaintext
delivery but does nothing about the destination, because https://localhost is a
perfectly valid https URL. So this module resolves the hostname and checks every
address it resolves to before we connect.

TWO THINGS THAT ARE EASY TO GET WRONG AND ARE HANDLED HERE
  1. DNS rebinding: a hostname can resolve to a public address when validated
     and a private one when connected. We resolve once and connect to the
     resolved address, rather than validating a name and then re-resolving.
  2. Redirects: a compliant public URL can 302 to http://169.254.169.254.
     Callers must disable redirects; see connectors.py.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class UnsafeUrlError(ValueError):
    """Raised when a URL is not safe to request."""


# Ports we are willing to talk to. Anything else is almost certainly an attempt
# to reach an internal service rather than a webhook.
_ALLOWED_PORTS = {443}


def _is_disallowed_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for any address that is not a normal public destination."""
    return (
        ip.is_private          # 10/8, 172.16/12, 192.168/16, fc00::/7
        or ip.is_loopback      # 127/8, ::1
        or ip.is_link_local    # 169.254/16 - cloud metadata lives here
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified   # 0.0.0.0
        # IPv4-mapped IPv6 (::ffff:127.0.0.1) would otherwise slip past the
        # checks above, since the wrapper object is not itself loopback.
        or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None
            and _is_disallowed_address(ip.ipv4_mapped))
    )


def resolve_safe_url(url: str, *, allow_http_for_tests: bool = False) -> list[str]:
    """Validate an outbound URL and return the addresses it resolves to.

    Raises UnsafeUrlError if the URL is malformed, uses a disallowed scheme or
    port, or resolves to any address that is not a public destination.

    The returned addresses are what a caller should actually connect to, so the
    name cannot be re-resolved to something different between check and use.
    """
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise UnsafeUrlError("Malformed URL.") from exc

    allowed_schemes = {"https"} | ({"http"} if allow_http_for_tests else set())
    if parsed.scheme not in allowed_schemes:
        raise UnsafeUrlError("Only https URLs may be called.")

    if not parsed.hostname:
        raise UnsafeUrlError("URL has no host.")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not allow_http_for_tests and port not in _ALLOWED_PORTS:
        raise UnsafeUrlError("Only port 443 may be called.")

    # A literal IP in the URL is checked directly; a name is resolved first.
    try:
        infos = socket.getaddrinfo(
            parsed.hostname, port, proto=socket.IPPROTO_TCP
        )
    except socket.gaierror as exc:
        raise UnsafeUrlError("Host could not be resolved.") from exc

    addresses: list[str] = []
    for info in infos:
        raw = info[4][0]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            raise UnsafeUrlError("Host resolved to an unreadable address.") from None

        if _is_disallowed_address(ip):
            # Do not tell the caller which range it hit: that would make this a
            # convenient internal network scanner.
            raise UnsafeUrlError("Host resolves to a disallowed address.")

        addresses.append(raw)

    if not addresses:
        raise UnsafeUrlError("Host resolved to no usable address.")

    return addresses


def is_safe_url(url: str) -> bool:
    """Boolean form, for validating a URL at registration time."""
    try:
        resolve_safe_url(url)
    except UnsafeUrlError:
        return False
    return True
