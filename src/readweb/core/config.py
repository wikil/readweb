"""Persistent workbench configuration and origin-bound remote credentials."""

import logging
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from filelock import FileLock
from pydantic import BaseModel, Field, ValidationError, field_validator

from .store import write_model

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
    ):
        raise ValueError("Expected an HTTP(S) URL without user information")
    return (
        parts.scheme,
        parts.hostname,
        parts.port or (443 if parts.scheme == "https" else 80),
    )


class OxrEngineConfig(BaseModel):
    enabled: bool = False
    privacy_acknowledged_at: datetime | None = None
    base_url: str = DEFAULT_OXR_URL
    api_key: str | None = Field(default=None, repr=False)
    max_concurrency: int = Field(default=2, ge=1, le=4)
    allow_background_p2: bool = False

    def dispatch_identity(self) -> tuple[str, str | None, bool, bool]:
        return (
            self.base_url,
            self.api_key,
            self.enabled,
            self.privacy_acknowledged_at is not None,
        )

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        origin(value)
        parts = urlsplit(value)
        if parts.query or parts.fragment:
            raise ValueError("The endpoint must not contain a query or fragment")
        return value.rstrip("/")


class AppConfig(BaseModel):
    default_engine: str = "oxr-api"
    oxr: OxrEngineConfig = Field(default_factory=OxrEngineConfig)


class SettingsUpdate(BaseModel):
    enabled: bool
    base_url: str
    api_key: str | None = Field(default=None, repr=False)
    max_concurrency: int = Field(ge=1, le=4)
    allow_background_p2: bool = False
    acknowledge_privacy: bool = False


def _read_config(root: Path) -> tuple[AppConfig, bool]:
    try:
        return AppConfig.model_validate_json((root / "config.json").read_bytes()), True
    except FileNotFoundError:
        return AppConfig(), True
    except (OSError, ValidationError):
        log.warning(
            "Unable to read config.json in %s. Using disabled OXR defaults.", root
        )
        return AppConfig(), False


def load_config(root: Path) -> AppConfig:
    config, _ = _read_config(root)
    return config


def update_settings(root: Path, update: SettingsUpdate) -> AppConfig:
    with FileLock(root / ".config.lock"):
        config, valid = _read_config(root)
        old = config.oxr
        moved = origin(old.base_url) != origin(update.base_url)
        secret = (
            update.api_key
            if "api_key" in update.model_fields_set
            else None
            if moved
            else old.api_key
        )
        acknowledged = None if moved else old.privacy_acknowledged_at
        if (
            "acknowledge_privacy" in update.model_fields_set
            and not update.acknowledge_privacy
        ):
            acknowledged = None
        elif (
            acknowledged is None
            and update.acknowledge_privacy
            and (not moved or bool(update.api_key))
        ):
            acknowledged = datetime.now(UTC)
        config.oxr = OxrEngineConfig(
            enabled=update.enabled,
            base_url=update.base_url,
            api_key=secret or None,
            max_concurrency=update.max_concurrency,
            allow_background_p2=update.allow_background_p2,
            privacy_acknowledged_at=acknowledged,
        )
        if not valid or old != config.oxr:
            write_model(root / "config.json", config)
        return config


def public_settings(config: AppConfig) -> dict[str, object]:
    oxr = config.oxr
    key = oxr.api_key
    return {
        "enabled": oxr.enabled,
        "base_url": oxr.base_url,
        "max_concurrency": oxr.max_concurrency,
        "allow_background_p2": oxr.allow_background_p2,
        "privacy_acknowledged_at": oxr.privacy_acknowledged_at,
        "has_api_key": bool(key),
        "api_key_tail": ("••••" + key[-4:] if len(key) > 4 else "••••") if key else "",
    }
