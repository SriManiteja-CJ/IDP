"""Service configuration. Every service extends BaseServiceSettings; values come from env vars."""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    service_name: str = "idp-service"
    environment: str = Field("development", description="development | test | production")
    log_level: str = "INFO"
    log_json: bool = True

    # database (one Postgres cluster, one schema per service)
    database_url: str = "postgresql+asyncpg://idp:idp@localhost:5432/uaq_idp"
    db_schema: str = "public"
    db_pool_size: int = 10
    db_auto_migrate: bool = True

    # OAuth2 / JWT
    auth_issuer: str = "http://auth-service:8000"
    auth_jwks_url: str = "http://auth-service:8000/.well-known/jwks.json"
    auth_token_url: str = "http://auth-service:8000/oauth2/token"
    auth_audience: str = "uaq-idp"
    auth_disabled: bool = False  # only for isolated unit tests
    service_client_id: str = ""
    service_client_secret: str = ""

    # peer services
    sdf_registry_url: str = "http://sdf-registry:8000"
    docintel_url: str = "http://document-intelligence:8000"
    adjudication_url: str = "http://adjudication:8000"
    llm_gateway_url: str = "http://llm-gateway:8000"
    integration_url: str = "http://integration-mock:8000"

    # object storage
    storage_backend: str = "fs"  # fs | s3
    storage_fs_root: str = "/data/objects"
    s3_endpoint: str = "minio:9000"
    s3_access_key: str = "minio"
    s3_secret_key: str = "minio12345"
    s3_bucket: str = "uaq-idp"
    s3_secure: bool = False

    # tracing
    trace_store_payloads: bool = True
    trace_payload_max_chars: int = 8000

    cors_origins: str = "*"


@lru_cache
def base_settings() -> BaseServiceSettings:
    return BaseServiceSettings()
