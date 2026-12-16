"""Persistent workbench configuration and origin-bound remote credentials."""

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

from filelock import FileLock
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from .store import write_model

LEGACY_PROVIDER = "oxr-api"
DEFAULT_OXR_URL = "https://free-oxr.somark.cn/api/v1"
log = logging.getLogger(__name__)


def origin(url: str) -> tuple[str, str, int]:
    if any(c.isspace() or ord(c) < 32 for c in url) or "\\" in url:
        raise ValueError("Invalid HTTP origin")
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.port == 0
    ):
        raise ValueError("Expected an HTTP(S) URL without user information")
    return (
        parts.scheme,
        parts.hostname,
        parts.port or (443 if parts.scheme == "https" else 80),
    )


class RemoteEngineConfig(BaseModel):
    enabled: bool = False
    privacy_acknowledged_at: datetime | None = None
    base_url: str
    api_key: str | None = Field(default=None, repr=False)
    max_concurrency: int = Field(default=2, ge=1, le=12)
    allow_background_p2: bool = False
    options: dict[str, str | bool | int] = Field(default_factory=dict)

    def dispatch_identity(self) -> tuple[object, ...]:
        return (
            self.base_url,
            self.api_key,
            self.enabled,
            self.privacy_acknowledged_at is not None,
            tuple(sorted(self.options.items())),
        )

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        origin(value)
        parts = urlsplit(value)
        if parts.query or parts.fragment:
            raise ValueError("The endpoint must not contain a query or fragment")
        return value.rstrip("/")


class OxrEngineConfig(RemoteEngineConfig):
    """Defaults for legacy config files which could omit base_url."""

    base_url: str = DEFAULT_OXR_URL
    max_concurrency: int = Field(default=2, ge=1, le=4)


class AppConfig(BaseModel):
    schema_version: Literal[2] = 2
    default_engine: str = LEGACY_PROVIDER
    remotes: dict[str, RemoteEngineConfig] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def migrate(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        data = cast(dict[str, object], value)
        if "oxr" in data and "remotes" not in data:
            legacy = OxrEngineConfig.model_validate(data["oxr"]).model_dump()
            return {**data, "schema_version": 2, "remotes": {LEGACY_PROVIDER: legacy}}
        return data

    @property
    def oxr(self) -> RemoteEngineConfig:
        return self.remotes.setdefault(LEGACY_PROVIDER, OxrEngineConfig())


class SettingsUpdate(BaseModel):
    provider: str = LEGACY_PROVIDER
    default_engine: str | None = None
    enabled: bool | None = None
    base_url: str | None = None
    max_concurrency: int | None = Field(default=None, ge=1, le=12)
    api_key: str | None = Field(default=None, repr=False)
    allow_background_p2: bool | None = None
    acknowledge_privacy: bool | None = None
    options: dict[str, str | bool | int] | None = None

    def apply(self, old: RemoteEngineConfig, limit: int) -> RemoteEngineConfig:
        url = self.base_url if self.base_url is not None else old.base_url
        moved = origin(old.base_url) != origin(url)
        key = None if moved else old.api_key
        if "api_key" in self.model_fields_set:
            key = (self.api_key or "").strip() or None
        acknowledged = None if moved else old.privacy_acknowledged_at
        if self.acknowledge_privacy is False:
            acknowledged = None
        elif self.acknowledge_privacy and not acknowledged and (not moved or key):
            acknowledged = datetime.now(UTC)
        concurrency = self.max_concurrency or old.max_concurrency
        if concurrency > limit:
            raise ValueError("Provider concurrency exceeded")
        return RemoteEngineConfig(
            enabled=old.enabled if self.enabled is None else self.enabled,
            base_url=url,
            api_key=key,
            max_concurrency=concurrency,
            allow_background_p2=old.allow_background_p2
            if self.allow_background_p2 is None
            else self.allow_background_p2,
            privacy_acknowledged_at=acknowledged,
            options=old.options if self.options is None else self.options,
        )


def load_config(root: Path) -> AppConfig:
    try:
        return AppConfig.model_validate_json((root / "config.json").read_bytes())
    except FileNotFoundError:
        return AppConfig()
    except (OSError, ValidationError):
        log.warning("Unable to read config.json in %s. Remote engines disabled.", root)
        return AppConfig()


def update_settings(
    root: Path, update: SettingsUpdate, defaults: RemoteEngineConfig, limit: int
) -> AppConfig:
    with FileLock(root / ".config.lock"):
        config = load_config(root)
        if update.default_engine is not None:
            config.default_engine = update.default_engine
        if update.model_fields_set - {"provider", "default_engine"}:
            old = config.remotes.get(update.provider, defaults)
            config.remotes[update.provider] = update.apply(old, limit)
        # Even a no-op save upgrades a legacy file and restores mode 0600.
        write_model(root / "config.json", config)
        return config


def public_settings(remote: RemoteEngineConfig) -> dict[str, object]:
    key = remote.api_key
    return {
        "enabled": remote.enabled,
        "base_url": remote.base_url,
        "max_concurrency": remote.max_concurrency,
        "allow_background_p2": remote.allow_background_p2,
        "privacy_acknowledged_at": remote.privacy_acknowledged_at,
        "has_api_key": bool(key),
        "api_key_tail": ("••••" + key[-4:] if len(key) > 4 else "••••") if key else "",
    }
