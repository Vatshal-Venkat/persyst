"""Application settings, loaded from environment variables prefixed with PERSYST_."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="PERSYST_", extra="ignore")

    env: Literal["dev", "test", "staging", "prod"] = "dev"

    # Database: the app role is subject to row-level security; the owner role runs migrations.
    database_url: str
    database_migration_url: str | None = None

    # Auth
    jwt_secret: SecretStr
    access_token_ttl_seconds: int = 15 * 60
    refresh_token_ttl_seconds: int = 14 * 24 * 3600
    invite_ttl_seconds: int = 72 * 3600
    password_reset_ttl_seconds: int = 3600
    cookie_secure: bool = True
    cookie_domain: str | None = None

    # Abuse limits (in-memory per process for now; move to Redis before running >1 API task)
    login_max_failures: int = 5
    login_failure_window_seconds: int = 15 * 60
    login_ip_limit_per_minute: int = 30
    signup_ip_limit_per_hour: int = 10
    recovery_ip_limit_per_hour: int = 10

    # Signup
    signup_mode: Literal["open", "invite_code"] = "open"
    signup_invite_codes: list[str] = []

    # Product
    public_app_url: str = "http://localhost:5173"
    default_monthly_token_quota: int = 2_000_000

    # Email & team notifications
    email_backend: Literal["console", "memory", "ses"] = "console"
    email_from: str = "Persyst <no-reply@persyst.local>"
    notify_slack_webhook_url: SecretStr | None = None
    platform_team_email: str | None = None

    log_json: bool = False
    # GET /api/v1/metrics (Prometheus text). Off by default; restrict it at the load balancer.
    metrics_enabled: bool = False

    # Platform admin console (separate DB role that cannot read tenant tables)
    platform_database_url: str | None = None
    platform_token_ttl_seconds: int = 30 * 60

    # Secret encryption: per-tenant data keys wrapped by a key-encryption key.
    # "local" = KEK from PERSYST_MASTER_KEY (base64, 32 bytes). "aws_kms" comes later.
    key_provider: Literal["local", "aws_kms"] = "local"
    master_key: SecretStr

    # Connectors
    connector_timeout_seconds: float = 10.0
    query_timeout_seconds: float = 15.0
    query_max_rows: int = 1000
    # Only for local dev/tests: lets connectors reach private/loopback hosts. Link-local
    # (cloud metadata) and multicast are blocked regardless.
    connector_allow_private_hosts: bool = False
    # Refuse unencrypted connections to customer systems.
    connector_require_tls: bool = True
    # Extra CIDRs to block (e.g. our VPC range).
    connector_denied_cidrs: list[str] = []
    # Static egress IPs customers must allowlist (shown in connector forms).
    egress_ips: list[str] = []
    # HTTP-based engines (REST, MCP): hard cap on one response body, and per-call timeout.
    http_max_response_bytes: int = 5 * 1024 * 1024
    http_timeout_seconds: float = 20.0
    # Only for local dev/tests: allow plain http:// customer URLs (REST/MCP).
    connector_allow_http: bool = False
    # Files engine (CSV/Excel). Local directory for now; S3 later (keyed by tenant_id).
    files_storage_dir: str = "./.data/files"
    files_max_upload_mb: int = 50

    # LLM. Model IDs come from configuration only; check the provider's current model list.
    # "demo" = canned, clearly-labelled answers for local UI work without an API key.
    llm_provider: Literal["openai", "demo", "disabled"] = "openai"
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None  # e.g. an Azure OpenAI / compatible endpoint
    llm_model_primary: str | None = None
    # "responses" is required for tool calling on current OpenAI models (GPT-6.x);
    # "chat_completions" stays for OpenAI-compatible endpoints that lack /responses.
    openai_api_style: Literal["responses", "chat_completions"] = "responses"
    # Reasoning effort for reasoning models (None = provider default).
    llm_reasoning_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = "medium"
    # Includes reasoning tokens on reasoning models, so leave headroom above the visible answer.
    llm_max_output_tokens: int = 8000
    llm_request_timeout_seconds: float = 60.0
    # USD per 1M tokens, for cost estimates on the usage page.
    llm_price_input_per_mtok: float = 0.0
    llm_price_output_per_mtok: float = 0.0

    # Chat limits
    chat_rate_limit_per_minute: int = 20
    chat_max_tool_calls: int = 6
    chat_max_llm_rounds: int = 8
    chat_history_messages: int = 10

    @model_validator(mode="after")
    def _check(self) -> Settings:
        if len(self.jwt_secret.get_secret_value()) < 32:
            raise ValueError("PERSYST_JWT_SECRET must be at least 32 characters")
        if self.env == "prod":
            if not self.cookie_secure:
                raise ValueError("PERSYST_COOKIE_SECURE must be true in prod")
            if self.email_backend != "ses":
                raise ValueError("PERSYST_EMAIL_BACKEND must be 'ses' in prod")
            if (
                self.connector_allow_private_hosts
                or not self.connector_require_tls
                or self.connector_allow_http
            ):
                raise ValueError("Connector network/TLS relaxations are not allowed in prod")
            if self.llm_provider == "demo":
                raise ValueError("The demo LLM provider is not allowed in prod")
        return self

    @property
    def is_dev(self) -> bool:
        return self.env in ("dev", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
