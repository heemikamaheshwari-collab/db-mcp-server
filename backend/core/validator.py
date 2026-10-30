"""SQL validation for read queries (Postgres). Ported from v1 validator.py.

Every query is parsed into a syntax tree with sqlglot and accepted only if it is:
  - exactly one SELECT (or UNION/INTERSECT/EXCEPT of SELECTs), with no write or admin
    node hidden anywhere inside it;
  - reading only the app.* views it is allowed to name (or its own CTEs), never
    private.*, system catalogs or another database;
  - calling only allowlisted functions, never schema-qualified ones. This blocks e.g.
    set_config('app.user', ...), which would otherwise let a SELECT pretend to be
    another user, as well as pg_sleep, dblink, file access and query_to_xml;
  - free of row locks (FOR UPDATE) and SELECT INTO;
  - not mentioning a protected column (clear "protected" error instead of "not found").

The database still enforces every permission; this layer gives early, clear errors and
closes the gaps a SELECT could otherwise reach.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from backend.core.errors import AccessDeniedError, ValidationError

DIALECT = "postgres"

_FORBIDDEN_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "Command", "Pragma",
    "Attach", "Detach", "Transaction", "Commit", "Rollback", "Use", "Set", "Copy", "Grant",
    "Into", "Lock", "TruncateTable",
)
FORBIDDEN_NODES = tuple(getattr(exp, n) for n in _FORBIDDEN_NAMES if hasattr(exp, n))

# Functions sqlglot does not model itself (exp.Anonymous) must be on this list. Functions
# sqlglot models (COUNT, ROUND, COALESCE, DATE_TRUNC, ...) are standard SQL and allowed.
ALLOWED_FUNCTIONS = frozenset({
    # dates and times
    "age", "date_part", "date_bin", "make_date", "make_time", "make_timestamp", "make_interval",
    "to_date", "to_timestamp", "to_number", "justify_days", "justify_hours", "isfinite",
    # text
    "initcap", "lpad", "rpad", "btrim", "ltrim", "rtrim", "replace", "translate", "reverse",
    "repeat", "left", "right", "strpos", "substr", "concat", "concat_ws", "split_part",
    "regexp_replace", "regexp_match", "regexp_matches", "regexp_like", "starts_with", "md5",
    "char_length", "character_length", "octet_length", "ascii", "chr", "format",
    # numbers
    "ceil", "ceiling", "floor", "trunc", "mod", "power", "sqrt", "cbrt", "exp", "ln", "log",
    "log10", "sign", "width_bucket", "div", "gcd", "lcm", "random", "pi", "degrees", "radians",
    # aggregates and windows
    "array_agg", "string_agg", "bool_and", "bool_or", "every", "mode", "percentile_cont",
    "percentile_disc", "stddev", "stddev_pop", "stddev_samp", "variance", "var_pop", "var_samp",
    "corr", "covar_pop", "covar_samp", "regr_slope", "regr_intercept", "row_number", "rank",
    "dense_rank", "percent_rank", "cume_dist", "ntile", "lag", "lead", "first_value",
    "last_value", "nth_value",
    # arrays and json
    "array_length", "array_to_string", "string_to_array", "cardinality", "unnest", "array_position",
    "to_json", "to_jsonb", "json_agg", "jsonb_agg", "json_build_object", "jsonb_build_object",
    "json_object_agg", "jsonb_object_agg", "jsonb_pretty",
    # misc
    "nullif", "greatest", "least", "num_nulls", "num_nonnulls", "generate_series",
})


def parse_select(sql: str, allowed_tables: set[str], protected_columns: set[str] = frozenset()) -> exp.Expression:
    """Return the statement tree, or raise ValidationError / AccessDeniedError."""
    if not sql or not sql.strip():
        raise ValidationError("Query is empty")
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except ParseError as e:
        raise ValidationError(f"Could not parse SQL: {str(e).splitlines()[0]}") from e

    if len(statements) != 1:
        raise ValidationError(f"Exactly one statement is allowed, got {len(statements)}")
    stmt = statements[0]
    if not isinstance(stmt, (exp.Select, exp.SetOperation)):
        raise ValidationError(f"Only SELECT queries are allowed (got {stmt.key.upper()})")

    for select in stmt.find_all(exp.Select):
        if select.args.get("locks"):
            raise ValidationError("Row locks (FOR UPDATE / FOR SHARE) are not allowed")
        if select.args.get("into"):
            raise ValidationError("SELECT INTO is not allowed")
    for node in stmt.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise ValidationError(f"Forbidden operation inside query: {node.key.upper()}")

    _check_functions(stmt)
    _check_tables(stmt, allowed_tables)
    _check_protected(stmt, protected_columns)
    return stmt


def _check_functions(stmt: exp.Expression) -> None:
    for func in stmt.find_all(exp.Func):
        if isinstance(func.parent, exp.Dot):
            raise ValidationError(f"Schema-qualified function calls are not allowed: {func.parent.sql(DIALECT)}")
        if isinstance(func, exp.Anonymous) and func.name.lower() not in ALLOWED_FUNCTIONS:
            raise ValidationError(f"Function '{func.name}' is not allowed")


def cte_names(stmt: exp.Expression) -> set[str]:
    return {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE)}


def referenced_tables(stmt: exp.Expression) -> set[str]:
    """Names of real tables/views the query reads (CTE names excluded)."""
    ctes = cte_names(stmt)
    return {t.name.lower() for t in stmt.find_all(exp.Table) if t.name and t.name.lower() not in ctes}


def _check_tables(stmt: exp.Expression, allowed_tables: set[str]) -> None:
    ctes = cte_names(stmt)
    for table in stmt.find_all(exp.Table):
        if not table.name:                       # table functions, e.g. generate_series(...)
            continue
        if table.catalog or (table.db and table.db.lower() != "app"):
            raise AccessDeniedError(f"Only the app tables can be queried, not {table.sql(DIALECT)}")
        name = table.name.lower()
        if name not in ctes and name not in allowed_tables:
            raise ValidationError(f"Unknown table '{table.name}'. Available: {', '.join(sorted(allowed_tables))}")


def _check_protected(stmt: exp.Expression, protected_columns: set[str]) -> None:
    for column in stmt.find_all(exp.Column):
        if column.name.lower() in protected_columns:
            raise AccessDeniedError(f"Column '{column.name}' is protected and can never be read")


def apply_row_limit(stmt: exp.Expression, max_rows: int) -> tuple[exp.Expression, bool]:
    """Cap the result size. When capped, LIMIT is max_rows + 1 so truncation can be detected."""
    limit = stmt.args.get("limit")
    if limit is not None:
        value = limit.expression
        if isinstance(value, exp.Literal) and value.is_int and int(value.this) <= max_rows:
            return stmt, False
    return stmt.limit(max_rows + 1), True


def to_sql(stmt: exp.Expression) -> str:
    return stmt.sql(dialect=DIALECT)
