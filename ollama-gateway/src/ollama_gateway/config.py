"""Configuration: pydantic models, YAML file + ``OLLAMA_GW_*`` env overrides, validation.

Precedence (highest first): init kwargs, environment variables, YAML file, defaults.
Env convention: ``OLLAMA_GW_<SECTION>__<KEY>``, e.g. ``OLLAMA_GW_BUSY__REJECT_STATUS=503``.
Lists are comma-separated (a JSON array is also accepted).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

logger = logging.getLogger("ollama_gateway.config")

ENV_PREFIX = "OLLAMA_GW_"
CONFIG_ENV_VAR = "OLLAMA_GW_CONFIG"
DEFAULT_CONFIG_FILE = "gateway.yaml"

# Status codes that common clients retry automatically (see PLAN.md D2).
RETRYABLE_STATUS_CODES = frozenset({408, 409, 429})


def _is_retryable(code: int) -> bool:
    return code in RETRYABLE_STATUS_CODES or code >= 500


def _split_list(value: Any) -> Any:
    """Accept comma-separated strings (env vars) or JSON arrays for list fields."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                pass
        return [part.strip() for part in text.split(",") if part.strip()]
    return value


CommaList = Annotated[list[str], NoDecode]


def _parse_network(entry: str) -> str:
    try:
        return str(ipaddress.ip_network(entry.strip(), strict=True))
    except ValueError as exc:
        raise ValueError(f"invalid IP/CIDR {entry!r}: {exc}") from exc


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UnknownRoutes(str, Enum):
    proxy = "proxy"
    deny = "deny"


class SwapPolicy(str, Enum):
    allow = "allow"
    deny = "deny"
    allowlist_only = "allowlist_only"


class GatewayState(str, Enum):
    IDLE = "IDLE"
    BUSY = "BUSY"
    COLD = "COLD"
    UNKNOWN = "UNKNOWN"


class LogFormat(str, Enum):
    text = "text"
    json = "json"


class ServerConfig(_Section):
    host: str = "tailscale"
    port: int = Field(11434, ge=1, le=65535)
    also_bind_loopback: bool = False
    loopback_port: int = Field(11435, ge=1, le=65535)
    bind_retry_s: float = Field(120, ge=0)

    @field_validator("host")
    @classmethod
    def _check_host(cls, v: str) -> str:
        v = v.strip()
        if v.lower() == "tailscale":
            return "tailscale"
        try:
            ipaddress.ip_address(v)
        except ValueError as exc:
            raise ValueError(f"host must be 'tailscale' or an IP address, got {v!r}") from exc
        return v


class UpstreamConfig(_Section):
    base_url: str = "http://127.0.0.1:11434"
    connect_timeout_s: float = Field(5, gt=0)
    read_timeout_s: float = Field(600, gt=0)
    write_timeout_s: float = Field(30, gt=0)
    forward_auth: bool = False

    @field_validator("base_url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return v.rstrip("/")


class SecurityConfig(_Section):
    allowlist: CommaList = Field(default_factory=lambda: ["127.0.0.1/32", "::1/128"])
    admin_allowlist: CommaList = Field(default_factory=list)
    trusted_proxies: CommaList = Field(default_factory=list)
    api_keys: CommaList = Field(default_factory=list)
    unknown_routes: UnknownRoutes = UnknownRoutes.proxy

    @field_validator("allowlist", "admin_allowlist", "trusted_proxies", "api_keys", mode="before")
    @classmethod
    def _split(cls, v: Any) -> Any:
        return _split_list(v)

    @field_validator("allowlist", "admin_allowlist", "trusted_proxies")
    @classmethod
    def _check_networks(cls, v: list[str]) -> list[str]:
        return [_parse_network(str(e)) for e in v]


class BusyConfig(_Section):
    reject_status: int = Field(423, ge=400, le=599)
    send_should_retry_false: bool = True
    sticky_hold_s: float = Field(30, ge=0)
    inference_max_duration_s: float = Field(1800, gt=0)

    @field_validator("reject_status")
    @classmethod
    def _warn_retryable(cls, v: int) -> int:
        if _is_retryable(v):
            logger.warning(
                "busy.reject_status=%d is retried by common clients (OpenAI SDK, Zoo, Continue); "
                "this can cause hidden waiting. Prefer 423.",
                v,
            )
        return v


class ModelsConfig(_Section):
    swap_policy: SwapPolicy = SwapPolicy.allow
    allowed: CommaList = Field(default_factory=list)

    @field_validator("allowed", mode="before")
    @classmethod
    def _split(cls, v: Any) -> Any:
        return _split_list(v)


class StatusConfig(_Section):
    poll_interval_s: float = Field(5, gt=0)
    poll_timeout_s: float = Field(1, gt=0)
    stale_after_s: float = Field(15, gt=0)
    cold_is_available: bool = True
    available_states: Annotated[list[GatewayState], NoDecode] = Field(
        default_factory=lambda: [GatewayState.IDLE, GatewayState.COLD]
    )

    @field_validator("available_states", mode="before")
    @classmethod
    def _split(cls, v: Any) -> Any:
        v = _split_list(v)
        if isinstance(v, list):
            return [x.strip().upper() if isinstance(x, str) else x for x in v]
        return v

    @model_validator(mode="after")
    def _derive(self) -> "StatusConfig":
        # COLD is removed when cold_is_available=false.
        if not self.cold_is_available and GatewayState.COLD in self.available_states:
            self.available_states = [s for s in self.available_states if s != GatewayState.COLD]
        return self


class LoggingConfig(_Section):
    level: str = "INFO"
    format: LogFormat = LogFormat.text
    file: str | None = None
    access_log: bool = True

    @field_validator("level")
    @classmethod
    def _check_level(cls, v: str) -> str:
        v = v.upper()
        if v not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"invalid log level {v!r}")
        return v


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter="__",
        extra="forbid",
    )

    server: ServerConfig = Field(default_factory=ServerConfig)
    upstream: UpstreamConfig = Field(default_factory=UpstreamConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    busy: BusyConfig = Field(default_factory=BusyConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    status: StatusConfig = Field(default_factory=StatusConfig)
    clients: dict[str, str] = Field(default_factory=dict)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)

    @field_validator("clients", mode="before")
    @classmethod
    def _stringify_keys(cls, v: Any) -> Any:
        if isinstance(v, dict):
            return {str(k): val for k, val in v.items()}
        return v

    @field_validator("clients")
    @classmethod
    def _check_clients(cls, v: dict[str, str]) -> dict[str, str]:
        for ip in v:
            try:
                ipaddress.ip_address(ip)
            except ValueError as exc:
                raise ValueError(f"clients key {ip!r} is not an IP address") from exc
        return v

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        if settings_cls.model_config.get("yaml_file"):
            sources.append(YamlConfigSettingsSource(settings_cls))
        return tuple(sources)


def resolve_config_path(path: str | os.PathLike[str] | None = None) -> Path | None:
    """Explicit path > ``OLLAMA_GW_CONFIG`` > ``./gateway.yaml`` if it exists > None."""
    if path:
        return Path(path)
    env = os.environ.get(CONFIG_ENV_VAR)
    if env:
        return Path(env)
    default = Path(DEFAULT_CONFIG_FILE)
    return default if default.is_file() else None


def load_settings(path: str | os.PathLike[str] | None = None) -> Settings:
    """Load settings from the YAML file (if any) with env overrides applied on top."""
    cfg_path = resolve_config_path(path)
    if cfg_path is None:
        return Settings()
    if not cfg_path.is_file():
        raise FileNotFoundError(f"config file not found: {cfg_path}")
    cls = type(
        "FileSettings",
        (Settings,),
        {"model_config": SettingsConfigDict(**{**Settings.model_config, "yaml_file": str(cfg_path)})},
    )
    return cls()  # type: ignore[return-value]
