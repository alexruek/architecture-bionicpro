"""Настройки reports-api читаются только из переменных окружения.

Значения для стенда задает docker-compose.yaml, они совпадают
с config/defaults.toml (проверяется тестами).
"""

import os
from dataclasses import dataclass


class ConfigError(RuntimeError):
    pass


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"environment variable {name} is not set")
    return value


def _int(name: str) -> int:
    try:
        return int(_required(name))
    except ValueError as exc:
        raise ConfigError(f"environment variable {name} must be an integer") from exc


@dataclass(frozen=True)
class Settings:
    keycloak_public_url: str
    keycloak_internal_url: str
    keycloak_realm: str
    token_audience: str
    authorized_party: str
    required_role: str
    clickhouse_url: str
    clickhouse_user: str
    clickhouse_password: str
    clickhouse_database: str
    default_period_days: int
    max_period_days: int
    slow_response_ms: int
    mart_state_ttl_seconds: int
    s3_endpoint_url: str
    s3_access_key: str
    s3_secret_key: str
    s3_bucket: str
    cdn_public_url: str
    cdn_link_secret: str
    cdn_link_ttl_seconds: int

    @property
    def issuer(self) -> str:
        return f"{self.keycloak_public_url}/realms/{self.keycloak_realm}"

    @property
    def jwks_uri(self) -> str:
        return f"{self.keycloak_internal_url}/realms/{self.keycloak_realm}/protocol/openid-connect/certs"


def load_settings() -> Settings:
    settings = Settings(
        keycloak_public_url=_required("KEYCLOAK_PUBLIC_URL").rstrip("/"),
        keycloak_internal_url=_required("KEYCLOAK_INTERNAL_URL").rstrip("/"),
        keycloak_realm=_required("KEYCLOAK_REALM"),
        token_audience=_required("TOKEN_AUDIENCE"),
        authorized_party=_required("TOKEN_AUTHORIZED_PARTY"),
        required_role=_required("REQUIRED_ROLE"),
        clickhouse_url=_required("CLICKHOUSE_URL").rstrip("/"),
        clickhouse_user=_required("CLICKHOUSE_USER"),
        clickhouse_password=_required("CLICKHOUSE_PASSWORD"),
        clickhouse_database=_required("CLICKHOUSE_DATABASE"),
        default_period_days=_int("REPORT_DEFAULT_PERIOD_DAYS"),
        max_period_days=_int("REPORT_MAX_PERIOD_DAYS"),
        slow_response_ms=_int("SLOW_RESPONSE_MS"),
        mart_state_ttl_seconds=_int("MART_STATE_TTL_SECONDS"),
        s3_endpoint_url=_required("S3_ENDPOINT_URL").rstrip("/"),
        s3_access_key=_required("S3_ACCESS_KEY"),
        s3_secret_key=_required("S3_SECRET_KEY"),
        s3_bucket=_required("S3_BUCKET"),
        cdn_public_url=_required("CDN_PUBLIC_URL").rstrip("/"),
        cdn_link_secret=_required("CDN_LINK_SECRET"),
        cdn_link_ttl_seconds=_int("CDN_LINK_TTL_SECONDS"),
    )
    if not 0 < settings.default_period_days <= settings.max_period_days:
        raise ConfigError("REPORT_DEFAULT_PERIOD_DAYS must be between 1 and REPORT_MAX_PERIOD_DAYS")
    if settings.mart_state_ttl_seconds < 0:
        raise ConfigError("MART_STATE_TTL_SECONDS must not be negative")
    if settings.cdn_link_ttl_seconds <= 0:
        raise ConfigError("CDN_LINK_TTL_SECONDS must be positive")
    return settings
