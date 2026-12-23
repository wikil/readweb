"""Single engine catalog for the workbench, reader and CLI."""

import os
from collections.abc import Callable, Collection
from dataclasses import dataclass
from functools import partial
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit

from readweb.adapters.pdf.http_guard import UrlResolver, resolve_public_url
from readweb.adapters.pdf.plugin_base import RemotePdfParser
from readweb.adapters.pdf.plugins.deepseek_ocr import (
    DEFAULT_BASE_URL,
    DeepSeekOcrParser,
)
from readweb.adapters.pdf.plugins.docling import DoclingParser
from readweb.adapters.pdf.plugins.oxr import ENDPOINT, OxrParser
from readweb.core.config import (
    LEGACY_PROVIDER,
    AppConfig,
    RemoteEngineConfig,
    load_config,
    public_settings,
)
from readweb.core.store import Store
from readweb.pipeline.scheduler import EngineSpec

LOCAL_ENGINES = {"docling-std": "Docling Standard", "docling-vlm": "Docling VLM"}


@dataclass(frozen=True)
class RemoteProviderSpec:
    id: str
    label: str
    default_base_url: str
    requires_api_key: bool
    default_concurrency: int
    max_concurrency_limit: int
    privacy_summary: str
    build: Callable[[RemoteEngineConfig, UrlResolver | None], RemotePdfParser]
    key_env: str
    url_env: str
    test_notice: str = ""
    summary: str = ""
    data_use: str = ""
    price_label: str = ""
    price_per_1k_pages: float | None = None
    key_url: str | None = None

    def defaults(self):
        return RemoteEngineConfig(
            base_url=self.default_base_url, max_concurrency=self.default_concurrency
        )

    def settings(self, config: AppConfig):
        return config.remotes.get(self.id) or self.defaults()

    def ready(self, remote: RemoteEngineConfig) -> bool:
        return bool(
            remote.enabled
            and remote.privacy_acknowledged_at
            and remote.max_concurrency <= self.max_concurrency_limit
            and (not self.requires_api_key or (remote.api_key or "").strip())
        )

    def state(
        self,
        config: AppConfig,
        remote: RemoteEngineConfig,
        error_namespaces: Collection[str] = (),
    ) -> str:
        if not remote.enabled:
            return "disabled"
        if not self.ready(remote):
            return "needs_setup"
        prefix = f"{self.id}@"
        if any(ns.startswith(prefix) for ns in error_namespaces):
            return "error"
        if config.default_engine == self.id:
            return "default"
        return "ready"

    def cli_plugin(self):
        key = os.environ.get(self.key_env, "").strip()
        if self.requires_api_key and not key:
            raise ValueError(f"请先设置 {self.key_env} 以使用 {self.label}")
        try:
            remote = RemoteEngineConfig(
                base_url=os.environ.get(self.url_env, self.default_base_url),
                api_key=key,
            )
        except ValueError:
            raise ValueError(f"{self.url_env} 地址无效") from None
        return self.build(remote, None)


PROVIDERS = {
    spec.id: spec
    for spec in (
        RemoteProviderSpec(
            id="oxr-api",
            label="免费云端识别 (OXR)",
            default_base_url=ENDPOINT,
            requires_api_key=False,
            default_concurrency=2,
            max_concurrency_limit=4,
            privacy_summary="免费端点无需密钥，服务可能将页面数据用于模型改进。",
            summary="免费，不需要密钥。高峰期可能排队限流。",
            data_use="服务方可能将发送的页面用于改进模型",
            price_label="免费",
            price_per_1k_pages=None,
            key_url=None,
            key_env="READWEB_OXR_API_KEY",
            url_env="READWEB_OXR_BASE_URL",
            build=lambda cfg, resolver: OxrParser(
                cfg.base_url, cfg.api_key, resolve_target=resolver
            ),
        ),
        RemoteProviderSpec(
            id="deepseek-ocr",
            label="DeepSeek OCR",
            default_base_url=DEFAULT_BASE_URL,
            requires_api_key=True,
            default_concurrency=4,
            max_concurrency_limit=12,
            privacy_summary="DeepSeek 官方按成功页数计费，每千页 1.5 元。文件不存入 Files API，不用于对话模型。",
            summary="每千页 ¥1.5，需要 API 密钥。不存入 Files API，不用于对话模型。",
            data_use="不存入 Files API，不用于对话模型",
            price_label="每千页 ¥1.5",
            price_per_1k_pages=1.5,
            key_url="https://platform.deepseek.com/api_keys",
            test_notice="测试连接将发送一张 128×80 测试图，消耗 1 页识别配额（约 ¥0.0015）。",
            key_env="DEEPSEEK_API_KEY",
            url_env="READWEB_DEEPSEEK_BASE_URL",
            build=lambda cfg, resolver: DeepSeekOcrParser(
                cfg.base_url, cfg.api_key, resolve_target=resolver
            ),
        ),
    )
}
ENGINE_NAMES = {
    **LOCAL_ENGINES,
    **{name: spec.label for name, spec in PROVIDERS.items()},
}


def _url_host(url: str) -> str:
    return urlsplit(url).netloc or url


def engine_price(engine_id: str) -> tuple[str, float | None]:
    if engine_id in LOCAL_ENGINES:
        return "本地运行", None
    spec = PROVIDERS.get(engine_id)
    if spec is None:
        return "", None
    return spec.price_label, spec.price_per_1k_pages


def short_engine_label(engine_id: str) -> str:
    if engine_id == "oxr-api":
        return "识别服务：免费版"
    if engine_id == "deepseek-ocr":
        return "识别服务：DeepSeek"
    if engine_id in LOCAL_ENGINES:
        return "识别服务：本地 Docling"
    spec = PROVIDERS.get(engine_id)
    if spec is not None:
        return f"识别服务：{spec.label}"
    return "开启识别服务"


class EngineRegistry:
    def __init__(self, root: Path, *, private: bool = False):
        self.root = root
        self.resolver = partial(resolve_public_url, private=private)

    def resolve(self, directory: Path, requested: str = "") -> EngineSpec | None:
        config = load_config(self.root)
        name = requested.split("@", 1)[0] or config.default_engine
        if name in LOCAL_ENGINES and find_spec("docling") is not None:
            plugin = DoclingParser(name)
            if not requested or requested in {name, plugin.info.namespace}:
                return EngineSpec(plugin.info, lambda: DoclingParser(name))
        provider = PROVIDERS.get(name)
        if provider and provider.ready(remote := provider.settings(config)):
            factory = partial(provider.build, remote, self.resolver)
            parser = factory()
            info = parser.info.model_copy(
                update={"max_concurrency": remote.max_concurrency}
            )
            return EngineSpec(
                info, factory, remote.allow_background_p2, parser.parse_async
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

    def available_providers(self, directory: Path, config: AppConfig, error_namespaces: Collection[str] = ()):
        items = []
        has_local = find_spec("docling") is not None
        for name, label in ENGINE_NAMES.items():
            spec = self.resolve(directory, name)
            if spec is None or spec.factory is None:
                continue
            if name in LOCAL_ENGINES and has_local:
                items.append(
                    {
                        "id": name,
                        "label": label,
                        "price_label": "本地运行",
                        "price_per_1k_pages": None,
                        "summary": "在本机运行，页面不外发。",
                        "data_use": "仅在本机处理，不上传到第三方",
                        "state": "default" if config.default_engine == name else "ready",
                        "available": True,
                    }
                )
            elif prov := PROVIDERS.get(name):
                remote = prov.settings(config)
                items.append(
                    {
                        "id": name,
                        "label": label,
                        "price_label": prov.price_label,
                        "price_per_1k_pages": prov.price_per_1k_pages,
                        "summary": prov.summary,
                        "data_use": prov.data_use,
                        "state": prov.state(config, remote, error_namespaces),
                        "available": True,
                    }
                )
        return items

    def describe(
        self, config: AppConfig, *, error_namespaces: Collection[str] = ()
    ):
        providers = []
        has_local = find_spec("docling") is not None
        local_items = [
            {
                "id": name,
                "label": label,
                "state": "default" if config.default_engine == name else "ready",
            }
            for name, label in LOCAL_ENGINES.items()
            if has_local
        ]
        for spec in PROVIDERS.values():
            remote = spec.settings(config)
            st = spec.state(config, remote, error_namespaces)
            providers.append(
                dict(
                    id=spec.id,
                    label=spec.label,
                    requires_api_key=spec.requires_api_key,
                    default_base_url=spec.default_base_url,
                    max_concurrency_limit=spec.max_concurrency_limit,
                    privacy_summary=spec.privacy_summary,
                    test_notice=spec.test_notice,
                    available=spec.ready(remote),
                    settings=public_settings(remote),
                    summary=spec.summary,
                    data_use=spec.data_use,
                    price_label=spec.price_label,
                    price_per_1k_pages=spec.price_per_1k_pages,
                    key_url=spec.key_url,
                    state=st,
                    host=_url_host(remote.base_url),
                    default_host=_url_host(spec.default_base_url),
                )
            )
        has_available = bool(local_items) or any(p["available"] for p in providers)
        has_error = any(p["state"] == "error" for p in providers)
        default_provider = next(
            (p for p in providers if p["id"] == config.default_engine), None
        )
        default_local = next(
            (item for item in local_items if item["id"] == config.default_engine), None
        )
        if default_provider and default_provider["state"] in {"default", "error"}:
            status_state = default_provider["state"]
            status_id = default_provider["id"]
            status_label = default_provider["label"]
            status_short = (
                "识别服务异常"
                if status_state == "error"
                else short_engine_label(status_id)
            )
            status_price = default_provider["price_label"]
            status_price_num = default_provider["price_per_1k_pages"]
        elif default_local:
            status_state = "default"
            status_id = default_local["id"]
            status_label = default_local["label"]
            status_short = short_engine_label(status_id)
            status_price = "本地运行"
            status_price_num = None
        elif has_error:
            err = next(p for p in providers if p["state"] == "error")
            status_state = "error"
            status_id = err["id"]
            status_label = err["label"]
            status_short = "识别服务异常"
            status_price = err["price_label"]
            status_price_num = err["price_per_1k_pages"]
        elif has_available:
            ready_one = next((p for p in providers if p["available"]), None)
            if ready_one:
                status_state = "ready"
                status_id = ready_one["id"]
                status_label = ready_one["label"]
                status_short = short_engine_label(status_id)
                status_price = ready_one["price_label"]
                status_price_num = ready_one["price_per_1k_pages"]
            else:
                local_one = local_items[0]
                status_state = "ready"
                status_id = local_one["id"]
                status_label = local_one["label"]
                status_short = short_engine_label(status_id)
                status_price = "本地运行"
                status_price_num = None
        elif any(p["state"] == "needs_setup" for p in providers):
            pending_one = next(p for p in providers if p["state"] == "needs_setup")
            status_state = "needs_setup"
            status_id = pending_one["id"]
            status_label = pending_one["label"]
            status_short = "待完成服务设置"
            status_price = pending_one["price_label"]
            status_price_num = pending_one["price_per_1k_pages"]
        else:
            status_state = "disabled"
            status_id = ""
            status_label = "开启识别服务"
            status_short = "开启识别服务"
            status_price = ""
            status_price_num = None
        engine_status = {
            "state": status_state,
            "id": status_id,
            "label": status_label,
            "short_label": status_short,
            "price_label": status_price,
            "price_per_1k_pages": status_price_num,
            "has_available": has_available,
            "has_error": has_error,
        }
        return {
            # Older bookshelf clients still read the flat settings.
            **public_settings(PROVIDERS[LEGACY_PROVIDER].settings(config)),
            "default_engine": config.default_engine,
            "providers": providers,
            "local_engines": LOCAL_ENGINES if has_local else {},
            "local_engine_items": local_items,
            "engine_status": engine_status,
        }
