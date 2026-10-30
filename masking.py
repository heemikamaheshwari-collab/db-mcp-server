"""Column masking and protected-column removal.

Instead of masking the output (which an alias like `SELECT email AS e` would get
around), every reference to a table with sensitive columns is rewritten into a
subquery that only exposes safe columns:

    FROM customers c
      ->  FROM (SELECT id, name, mcp_mask(email) AS email, ... FROM customers) AS c

Whatever the query does afterwards - aliases, functions, WHERE, UNION - it can
only ever see masked values. Protected columns are left out of the subquery
entirely, so no role can read them.
"""

import sqlglot
from sqlglot import exp

from access import is_masked, is_protected
from config import PROTECTED_COLUMNS, SENSITIVE_COLUMNS
from db import SQLiteAdapter, quote_identifier

MASK_FUNCTION = "mcp_mask"


def mask_value(value):
    if value is None:
        return None
    s = str(value)
    if "@" in s:
        local, domain = s.split("@", 1)
        return f"{local[:1]}****@{domain}"
    if len(s) <= 4:
        return "*" * len(s)
    return s[:2] + "*" * (len(s) - 4) + s[-2:]


def apply_column_policy(stmt: exp.Expression, role: str, db: SQLiteAdapter) -> exp.Expression:
    policy_tables = {t.lower() for t in (*SENSITIVE_COLUMNS, *PROTECTED_COLUMNS)}
    real_names = {t.lower(): t for t in db.table_names()}

    for table in list(stmt.find_all(exp.Table)):
        key = table.name.lower()
        if key not in policy_tables or key not in real_names:
            continue
        real = real_names[key]
        projections = []
        for col in db.columns(real):
            name = col["name"]
            if is_protected(real, name):
                continue
            q = quote_identifier(name)
            projections.append(f"{MASK_FUNCTION}({q}) AS {q}" if is_masked(role, real, name) else q)

        inner = sqlglot.parse_one(
            f"SELECT {', '.join(projections)} FROM {quote_identifier(real)}", read=db.dialect
        )
        table.replace(inner.subquery(table.alias_or_name))
    return stmt
