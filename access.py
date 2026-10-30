"""Role-based access control (RBAC)."""

from config import PERMISSIONS, PROTECTED_COLUMNS, SENSITIVE_COLUMNS, UNMASKED_ROLES

AUDIT_ROLES = {"admin"}   # roles allowed to read the audit log


class AccessDeniedError(PermissionError):
    pass


def allowed_operations(role: str, table: str) -> set[str]:
    perms = PERMISSIONS.get(role, {})
    return perms.get("*", set()) | perms.get(table.lower(), set())


def check_permission(role: str, table: str, operation: str) -> None:
    if operation not in allowed_operations(role, table):
        raise AccessDeniedError(f"Role '{role}' is not allowed to {operation.upper()} on table '{table}'")


def check_audit_access(role: str) -> None:
    if role not in AUDIT_ROLES:
        raise AccessDeniedError(f"Role '{role}' is not allowed to view the audit log")


def is_masked(role: str, table: str, column: str) -> bool:
    return role not in UNMASKED_ROLES and column.lower() in SENSITIVE_COLUMNS.get(table.lower(), set())


def is_protected(table: str, column: str) -> bool:
    return column.lower() in PROTECTED_COLUMNS.get(table.lower(), set())


def describe_role(role: str, tables: list[str]) -> dict:
    return {
        "role": role,
        "permissions": {t: sorted(allowed_operations(role, t)) for t in tables},
        "masked_columns": {} if role in UNMASKED_ROLES else {t: sorted(c) for t, c in SENSITIVE_COLUMNS.items()},
        "can_view_audit_log": role in AUDIT_ROLES,
    }
