"""SQL validation for read queries.

Every query from the AI is parsed into a syntax tree with sqlglot. Only a single
SELECT (or UNION/INTERSECT/EXCEPT of SELECTs) is accepted, and the tree is
searched for any write or administrative node hidden inside it.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class ValidationError(ValueError):
    pass


_FORBIDDEN_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "Command",
    "Pragma", "Attach", "Detach", "Transaction", "Commit", "Rollback", "Use",
)
FORBIDDEN_NODES = tuple(getattr(exp, n) for n in _FORBIDDEN_NAMES if hasattr(exp, n))


def parse_select(sql: str, dialect: str = "sqlite") -> exp.Expression:
    """Parse sql and return its tree, or raise ValidationError if it is not a safe SELECT."""
    if not sql or not sql.strip():
        raise ValidationError("Query is empty")
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except ParseError as e:
        raise ValidationError(f"Could not parse SQL: {str(e).splitlines()[0]}") from e

    if len(statements) != 1:
        raise ValidationError(f"Exactly one statement is allowed, got {len(statements)}")
    stmt = statements[0]
    if not isinstance(stmt, (exp.Select, exp.SetOperation)):
        raise ValidationError(f"Only SELECT queries are allowed (got {stmt.key.upper()})")

    for node in stmt.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise ValidationError(f"Forbidden operation inside query: {node.key.upper()}")
    return stmt


def referenced_tables(stmt: exp.Expression) -> set[str]:
    return {t.name for t in stmt.find_all(exp.Table) if t.name}


def apply_row_limit(stmt: exp.Expression, max_rows: int) -> tuple[exp.Expression, bool]:
    """Cap the result size.

    Returns (statement, capped). When capped, the LIMIT is max_rows + 1 so the
    caller can tell whether the result was truncated.
    """
    limit = stmt.args.get("limit")
    if limit is not None:
        value = limit.expression
        if isinstance(value, exp.Literal) and value.is_int and int(value.this) <= max_rows:
            return stmt, False
    return stmt.limit(max_rows + 1), True
