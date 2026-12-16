"""Single engine catalog for the workbench, reader and CLI."""

import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from importlib.util import find_spec
from pathlib import Path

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
            label="OXR API",
            default_base_url=ENDPOINT,
            requires_api_key=False,
            default_concurrency=2,
            max_concurrency_limit=4,
            privacy_summary="免费端点无需密钥，服务可能将页面数据用于模型改进。",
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

    def describe(self, config: AppConfig):
        providers = []
        for spec in PROVIDERS.values():
            remote = spec.settings(config)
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
                )
            )
        return {
            # Older bookshelf clients still read the flat settings.
            **public_settings(PROVIDERS[LEGACY_PROVIDER].settings(config)),
            "default_engine": config.default_engine,
            "providers": providers,
            "local_engines": LOCAL_ENGINES if find_spec("docling") is not None else {},
        }
