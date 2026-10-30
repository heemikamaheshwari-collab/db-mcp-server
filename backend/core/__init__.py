"""Shared core used by both doors (REST API and MCP server).

    policy   = load_policy()
    db       = Database(load_settings(policy))
    audit    = AuditLog(db)
    service  = DatabaseService(db, policy, audit, User("rahul", policy.roles["editor"]), door="api")
"""

from backend.core.audit import AuditLog
from backend.core.database import Database
from backend.core.errors import (AccessDeniedError, DatabaseError, QueryTimeoutError, ServiceError,
                                 StaleWriteError, ValidationError, WriteRejectedError)
from backend.core.identity import User
from backend.core.policy import Policy, Role, load_policy
from backend.core.ratelimit import RateLimitedError
from backend.core.service import DatabaseService
from backend.core.settings import Settings, load_settings

__all__ = [
    "AccessDeniedError", "AuditLog", "Database", "DatabaseError", "DatabaseService", "Policy",
    "QueryTimeoutError", "RateLimitedError", "Role", "ServiceError", "Settings", "StaleWriteError", "User",
    "ValidationError", "WriteRejectedError", "load_policy", "load_settings",
]
