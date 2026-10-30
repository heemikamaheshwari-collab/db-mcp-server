"""Table metadata for describe_table and writes.

Visible columns come from the app.* view (so protected columns never appear); types,
NOT NULL, keys and indexes come from the matching private.* table via pg_catalog,
which every role can read without being able to touch the table itself.
"""

import psycopg

_BASE_TABLE = """
    SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'private' AND c.relname = %s
"""


def view_columns(conn: psycopg.Connection, table: str) -> list[str]:
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'app' AND table_name = %s ORDER BY ordinal_position", (table,)
    ).fetchall()
    return [r[0] for r in rows]


def base_columns(conn: psycopg.Connection, table: str) -> dict[str, dict]:
    rows = conn.execute(f"""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               pg_get_expr(d.adbin, d.adrelid), a.attidentity <> ''
        FROM pg_attribute a
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attrelid = ({_BASE_TABLE}) AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum""", (table,)).fetchall()
    return {name: {"type": typ, "nullable": not notnull, "default": "identity" if ident else default}
            for name, typ, notnull, default, ident in rows}


def primary_key(conn: psycopg.Connection, table: str) -> list[str]:
    rows = conn.execute(f"""
        SELECT a.attname FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)
        WHERE i.indrelid = ({_BASE_TABLE}) AND i.indisprimary
        ORDER BY a.attnum""", (table,)).fetchall()
    return [r[0] for r in rows]


def foreign_keys(conn: psycopg.Connection, table: str) -> list[dict]:
    rows = conn.execute(f"""
        SELECT a.attname, rt.relname, ra.attname
        FROM pg_constraint k
        JOIN pg_class rt     ON rt.oid = k.confrelid
        JOIN pg_attribute a  ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
        JOIN pg_attribute ra ON ra.attrelid = k.confrelid AND ra.attnum = k.confkey[1]
        WHERE k.conrelid = ({_BASE_TABLE}) AND k.contype = 'f'
        ORDER BY a.attname""", (table,)).fetchall()
    return [{"column": c, "references_table": t, "references_column": rc} for c, t, rc in rows]


def indexes(conn: psycopg.Connection, table: str) -> list[str]:
    rows = conn.execute(f"""
        SELECT ic.relname FROM pg_index i JOIN pg_class ic ON ic.oid = i.indexrelid
        WHERE i.indrelid = ({_BASE_TABLE}) AND NOT i.indisprimary
        ORDER BY ic.relname""", (table,)).fetchall()
    return [r[0] for r in rows]
