"""Runtime settings: connection details from .env, safety limits from policy.yaml."""

import os
from dataclasses import dataclass, replace
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from backend.core.policy import Policy

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    gateway_user: str
    gateway_password: str
    max_rows: int = 100
    max_affected_rows: int = 10
    statement_timeout_ms: int = 5000
    token_ttl_sec: int = 300
    requests_per_minute: int = 120
    pool_min: int = 1
    pool_max: int = 10

    def conninfo(self) -> str:
        return psycopg.conninfo.make_conninfo(
            host=self.db_host, port=self.db_port, dbname=self.db_name,
            user=self.gateway_user, password=self.gateway_password,
            application_name="db-platform-core", connect_timeout=5,
        )

    def with_(self, **changes) -> "Settings":
        return replace(self, **changes)


def load_settings(policy: Policy, **overrides) -> Settings:
    """Settings for the svc_gateway login. Environment variables win over .env."""
    load_dotenv(ROOT / ".env")
    limits = policy.limits
    settings = Settings(
        db_host=os.environ.get("DB_HOST", "127.0.0.1"),
        db_port=int(os.environ.get("DB_PORT", 5432)),
        db_name=os.environ.get("DB_NAME", "shop"),
        gateway_user=os.environ.get("DB_GATEWAY_USER", "svc_gateway"),
        gateway_password=os.environ["DB_GATEWAY_PASSWORD"],
        max_rows=int(limits.get("max_rows", 100)),
        max_affected_rows=int(limits.get("max_affected_rows", 10)),
        statement_timeout_ms=int(limits.get("statement_timeout_ms", 5000)),
        token_ttl_sec=int(limits.get("confirm_token_ttl_sec", 300)),
        requests_per_minute=int(limits.get("requests_per_minute", 120)),
    )
    return settings.with_(**overrides) if overrides else settings
