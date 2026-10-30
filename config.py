"""Configuration and security policy for the database MCP server.

Runtime settings (paths, role, limits) come from environment variables so that
the MCP client can launch the same server with different roles. The security
policy (permissions, masked and protected columns) lives here as constants so
it is easy to read and review in one place.
"""

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# RBAC: role -> table -> allowed operations. "*" applies to every table.
# ---------------------------------------------------------------------------
PERMISSIONS: dict[str, dict[str, set[str]]] = {
    "viewer": {
        "*": {"select"},
    },
    "editor": {
        "*": {"select"},
        "orders": {"select", "insert", "update"},
        "order_items": {"select", "insert", "update"},
        "products": {"select", "insert", "update"},
    },
    "admin": {
        "*": {"select", "insert", "update", "delete"},
    },
}

# ---------------------------------------------------------------------------
# Data privacy rules
# ---------------------------------------------------------------------------
# Columns shown masked (e.g. r****@gmail.com) to every role not in UNMASKED_ROLES.
SENSITIVE_COLUMNS: dict[str, set[str]] = {
    "customers": {"email", "phone"},
}
UNMASKED_ROLES: set[str] = {"admin"}

# Columns no role can ever read or write through the MCP server.
PROTECTED_COLUMNS: dict[str, set[str]] = {
    "customers": {"password_hash"},
}


@dataclass(frozen=True)
class Settings:
    db_path: Path
    audit_db_path: Path
    role: str = "viewer"
    max_rows: int = 100               # rows returned by a read query
    max_affected_rows: int = 10       # rows a single write may change
    query_timeout_sec: float = 5.0    # reads are interrupted after this
    token_ttl_sec: int = 300          # how long a write preview stays valid

    def __post_init__(self):
        if self.role not in PERMISSIONS:
            raise ValueError(f"Unknown role '{self.role}'. Valid roles: {sorted(PERMISSIONS)}")


def load_settings() -> Settings:
    """Build Settings from environment variables, with project-relative defaults."""
    return Settings(
        db_path=Path(os.environ.get("DB_PATH", PROJECT_DIR / "shop.db")).resolve(),
        audit_db_path=Path(os.environ.get("AUDIT_DB_PATH", PROJECT_DIR / "audit.db")).resolve(),
        role=os.environ.get("DB_ROLE", "viewer").strip().lower(),
        max_rows=int(os.environ.get("MAX_ROWS", 100)),
        max_affected_rows=int(os.environ.get("MAX_AFFECTED_ROWS", 10)),
        query_timeout_sec=float(os.environ.get("QUERY_TIMEOUT_SEC", 5)),
        token_ttl_sec=int(os.environ.get("TOKEN_TTL_SEC", 300)),
    )
