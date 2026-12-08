"""Resolve dispatchable engines independently of persisted cache metadata."""

import io
import ipaddress
import socket
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from PIL import Image

from readweb.adapters.pdf.plugins.docling import DoclingParser
from readweb.adapters.pdf.plugins.oxr import OxrParser
from readweb.core.config import OxrEngineConfig, load_config
from readweb.core.store import Store
from readweb.pipeline.scheduler import EngineSpec

ENGINE_NAMES = {
    "oxr-api": "OXR API",
    "docling-std": "Docling Standard",
    "docling-vlm": "Docling VLM",
}

_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
_V4_COMPATIBLE = ipaddress.IPv6Network("::/96")


class EngineRegistry:
    def __init__(self, root: Path, *, private: bool = False):
        self.root = root
        self.private = private

    @staticmethod
    def oxr_namespace(oxr: OxrEngineConfig) -> str:
        return OxrParser(oxr.base_url).info.namespace

    def resolve(self, directory: Path, requested: str = "") -> EngineSpec | None:
        config = load_config(self.root)
        oxr = config.oxr
        name = requested.split("@", 1)[0] or config.default_engine
        if name in {"docling-std", "docling-vlm"} and find_spec("docling") is not None:
            plugin = DoclingParser(name)
            if not requested or requested in {name, plugin.info.namespace}:
                return EngineSpec(plugin.info, lambda: DoclingParser(name))
        if (
            name == "oxr-api"
            and oxr.enabled
            and oxr.privacy_acknowledged_at
            and find_spec("httpx") is not None
        ):

            def factory():
                return OxrParser(
                    oxr.base_url,
                    oxr.api_key,
                    resolve_target=_public_target if self.private else None,
                )

            plugin = factory()
            info = plugin.info.model_copy(
                update={"max_concurrency": oxr.max_concurrency}
            )
            return EngineSpec(
                info,
                factory,
                oxr.allow_background_p2,
                plugin.parse_async,
            )
        if info := Store.read_engine_info(directory, requested):
            return EngineSpec(info, None)
        return None

    def available(self, directory: Path):
        return [
            (name, label)
            for name, label in ENGINE_NAMES.items()
            if (spec := self.resolve(directory, name)) and spec.factory is not None
        ]


def _public_address(address) -> bool:
    if not address.is_global or address.is_multicast:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address in _NAT64 or address in _V4_COMPATIBLE:
            return False
        embedded = (address.ipv4_mapped, address.sixtofour, *(address.teredo or ()))
        return all(
            ip is None or (ip.is_global and not ip.is_multicast) for ip in embedded
        )
    return True


def request_target(base_url: str, private: bool):
    endpoint = base_url + "/parse/sync"
    if not private:
        return endpoint, {}, {}
    url = urlsplit(endpoint)
    host = url.hostname
    if host is None:
        raise ValueError("端点缺少主机名")
    port = url.port or (443 if url.scheme == "https" else 80)
    addresses = {
        ipaddress.ip_address(address[4][0])
        for address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    }
    if not addresses or not all(map(_public_address, addresses)):
        raise ValueError("私有部署仅允许公网解析端点")
    # Connect to the validated IP, while checking TLS against the configured name.
    ip = min(addresses, key=lambda value: (value.version, int(value)))
    netloc = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
    pinned = urlunsplit((url.scheme, netloc, url.path, "", ""))
    return pinned, {"Host": url.netloc}, {"sni_hostname": host}


def _public_target(base_url: str):
    return request_target(base_url, True)


def test_connection(config: OxrEngineConfig, private: bool) -> bool:
    import httpx

    endpoint, headers, extensions = request_target(config.base_url, private)
    with io.BytesIO() as data:
        with Image.new("RGB", (128, 80), "white") as sample:
            from PIL import ImageDraw

            ImageDraw.Draw(sample).text((12, 30), "ReadWeb", fill="black")
            sample.save(data, "PNG")
        with httpx.Client(timeout=15, trust_env=False) as client:
            response = client.post(
                endpoint,
                headers=headers,
                extensions=extensions,
                data={"output_formats": "json", "api_key": config.api_key or "dummy"},
                files={"file": ("test.png", data.getvalue(), "image/png")},
            )
    return response.is_success and response.json().get("code") == 0
