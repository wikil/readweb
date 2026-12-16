"""Validate the complete request URL and connect to the exact checked address."""

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlsplit, urlunsplit

from readweb.core.config import origin

type RequestTarget = tuple[str, dict[str, str], dict[str, str]]
type UrlResolver = Callable[[str], RequestTarget]

_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
_LOCAL_NAT64 = ipaddress.IPv6Network("64:ff9b:1::/48")
_SIIT = ipaddress.IPv6Network("::ffff:0:0:0/96")
_V4_COMPATIBLE = ipaddress.IPv6Network("::/96")


def _public_address(address) -> bool:
    if (
        not address.is_global
        or address.is_multicast
        or address.is_reserved
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_unspecified
    ):
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.is_site_local or any(
            address in net for net in (_NAT64, _LOCAL_NAT64, _SIIT, _V4_COMPATIBLE)
        ):
            return False
        embedded = (address.ipv4_mapped, address.sixtofour, *(address.teredo or ()))
        return all(ip is None or _public_address(ip) for ip in embedded)
    return True


def resolve_public_url(url: str, *, private: bool) -> RequestTarget:
    if not private:
        return url, {}, {}
    scheme, host, port = origin(url)
    parts = urlsplit(url)
    if "%" in host or parts.fragment:
        raise ValueError("端点无效")
    addresses = {
        ipaddress.ip_address(address[4][0])
        for address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    }
    if not addresses or not all(map(_public_address, addresses)):
        raise ValueError("私有部署仅允许公网解析端点")
    ip = min(addresses, key=lambda value: (value.version, int(value)))
    netloc = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
    pinned = urlunsplit((scheme, netloc, parts.path, parts.query, ""))
    return pinned, {"Host": parts.netloc}, {"sni_hostname": host}
