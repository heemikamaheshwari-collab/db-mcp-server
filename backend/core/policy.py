"""Load and validate policy/policy.yaml, the single source of truth for permissions.

Used by db/generate_grants.py (database grants) and by the shared core (early, friendly
permission errors). The database stays the final authority.
"""

from dataclasses import dataclass, field
from pathlib import Path

import yaml

POLICY_PATH = Path(__file__).resolve().parents[2] / "policy" / "policy.yaml"
OPERATIONS = ("select", "insert", "update", "delete")

# Masking and row scoping are implemented in SQL against these specific roles
# (security.is_unmasked / security.is_row_scoped in 004_security.sql).
UNMASKED_DB_ROLE = "app_admin"
ROW_SCOPED_DB_ROLE = "app_regional"


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Role:
    name: str
    db_role: str
    group: str
    tables: dict[str, frozenset[str]]       # table -> operations ("*" already expanded)
    unmasked: bool = False
    audit: bool = False
    row_scope: str | None = None

    def allows(self, table: str, operation: str) -> bool:
        return operation in self.tables.get(table, frozenset())


@dataclass(frozen=True)
class Policy:
    tables: tuple[str, ...]
    roles: dict[str, Role]
    masked_columns: dict[str, frozenset[str]] = field(default_factory=dict)
    protected_columns: dict[str, frozenset[str]] = field(default_factory=dict)
    limits: dict[str, int] = field(default_factory=dict)

    def role_for_db_role(self, db_role: str) -> Role:
        return next(r for r in self.roles.values() if r.db_role == db_role)


def load_policy(path: Path = POLICY_PATH) -> Policy:
    raw = yaml.safe_load(path.read_text())
    tables = tuple(raw["tables"])
    roles = {}
    for name, spec in raw["roles"].items():
        ops: dict[str, frozenset[str]] = {}
        default = set(spec["tables"].get("*", []))
        for table in tables:
            ops[table] = frozenset(default | set(spec["tables"].get(table, [])))
        unknown_tables = set(spec["tables"]) - set(tables) - {"*"}
        if unknown_tables:
            raise PolicyError(f"Role '{name}' names unknown tables: {sorted(unknown_tables)}")
        for table, allowed in ops.items():
            if bad := allowed - set(OPERATIONS):
                raise PolicyError(f"Role '{name}' has unknown operations on '{table}': {sorted(bad)}")
            if allowed - {"select"} and "select" not in allowed:
                raise PolicyError(f"Role '{name}' can write '{table}' without select")
        role = Role(name=name, db_role=spec["db_role"], group=spec["group"], tables=ops,
                    unmasked=bool(spec.get("unmasked")), audit=bool(spec.get("audit")),
                    row_scope=spec.get("row_scope"))
        if role.unmasked and role.db_role != UNMASKED_DB_ROLE:
            raise PolicyError(f"unmasked is only implemented for {UNMASKED_DB_ROLE}")
        if role.row_scope and (role.row_scope != "region" or role.db_role != ROW_SCOPED_DB_ROLE):
            raise PolicyError(f"row_scope: region is only implemented for {ROW_SCOPED_DB_ROLE}")
        roles[name] = role

    def column_map(key: str) -> dict[str, frozenset[str]]:
        result = {t: frozenset(cols) for t, cols in (raw.get(key) or {}).items()}
        if unknown := set(result) - set(tables):
            raise PolicyError(f"{key} names unknown tables: {sorted(unknown)}")
        return result

    return Policy(tables=tables, roles=roles, masked_columns=column_map("masked_columns"),
                  protected_columns=column_map("protected_columns"), limits=dict(raw.get("limits") or {}))
