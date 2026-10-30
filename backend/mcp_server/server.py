"""Door 2: the MCP server for Claude, over Streamable HTTP with OAuth (Keycloak).

    Claude ──HTTP + Bearer token──▶ this server ──DatabaseService(user, door="mcp")──▶ PostgreSQL

The server is an OAuth *resource server*: Keycloak does the login. A request without a
valid token gets 401 plus a pointer to /.well-known/oauth-protected-resource/mcp, which
tells the client where to log in (MCP authorization spec). Every tool call then runs
as the logged-in user's role, so the database enforces their rights.

Run:  .venv/bin/python -m backend.mcp_server        (or: make mcp)
Connect Claude Code:  claude mcp add --transport http shop-db http://localhost:8001/mcp
"""

import logging
import os
from collections.abc import Callable
from typing import Any

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings as MCPAuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from backend.auth import AuthenticationError, AuthorizationError, AuthSettings, TokenVerifier
from backend.core import AuditLog, Database, DatabaseService, ServiceError, User, load_policy, load_settings
from backend.core.policy import Policy
from backend.core.writes import Scalar

log = logging.getLogger("db-mcp")

DOOR = "mcp"
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False)
PREVIEW = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

INSTRUCTIONS = """\
You are connected to a shop database (PostgreSQL) as the user who logged in. Their role decides
what you can see and do; the database itself enforces it, including which rows are visible.
- Call get_my_permissions first, then list_tables / describe_table before writing SQL.
- run_query accepts exactly one PostgreSQL SELECT. Results are capped at {max_rows} rows.
- Tables are views: with GROUP BY, list every non-aggregated column (GROUP BY c.id alone is not enough).
- Values shown with **** are masked on purpose for this role. Do not try to get around masking,
  permissions or row restrictions; such attempts are blocked and recorded in the audit log.
- Writes are two-step: insert_row / update_rows / delete_rows only return a preview and a confirm_token.
  Show the preview to the user and call confirm_write only after the user explicitly agrees.
"""


class KeycloakTokenVerifier:
    """Adapts backend.auth.TokenVerifier to the MCP SDK's TokenVerifier protocol."""

    def __init__(self, verifier: TokenVerifier):
        self.verifier = verifier

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            # Signature check may fetch Keycloak's keys (network): keep it off the event loop.
            claims = await anyio.to_thread.run_sync(self.verifier.verify, token)
        except AuthenticationError as e:
            log.info("Rejected bearer token: %s", e)
            return None        # -> 401, and the client starts the OAuth login
        return AccessToken(
            token=token, client_id=claims.get("azp", ""), scopes=(claims.get("scope") or "").split(),
            expires_at=claims.get("exp"), subject=claims.get("sub"), claims=claims,
        )


def user_from_request(verifier: TokenVerifier) -> Callable[[], User]:
    """The current request's user, from the token the SDK already verified."""
    def current_user() -> User:
        token = get_access_token()
        if token is None or not token.claims:
            raise ToolError("Not authenticated")
        try:
            return verifier.user_from_claims(token.claims)
        except AuthorizationError as e:
            raise ToolError(f"Permission denied: {e}") from e
    return current_user


def create_server(db: Database, policy: Policy, current_user: Callable[[], User],
                  auth: MCPAuthSettings | None = None, token_verifier: Any = None) -> MCPServer:
    """Build the MCP server. Tests pass their own current_user and no auth (in-process)."""
    audit = AuditLog(db)
    mcp = MCPServer(
        name="shop-database",
        version="2.0.0",
        instructions=INSTRUCTIONS.format(max_rows=db.settings.max_rows),
        auth=auth,
        token_verifier=token_verifier,
    )

    async def call(method: str, *args, **kwargs):
        """Run one DatabaseService method as the current user, off the event loop."""
        service = DatabaseService(db, policy, audit, current_user(), door=DOOR)
        try:
            return await anyio.to_thread.run_sync(lambda: getattr(service, method)(*args, **kwargs))
        except ServiceError as e:
            raise ToolError(f"{e.label}: {e}") from e

    # ------------------------------------------------------------------ reads

    @mcp.tool(annotations=READ_ONLY)
    async def get_my_permissions() -> dict:
        """Show who you are logged in as, your role, what it may do per table, masked columns and limits."""
        return await call("get_my_permissions")

    @mcp.tool(annotations=READ_ONLY)
    async def list_tables() -> dict:
        """List the tables you can read, with the number of rows visible to you."""
        return await call("list_tables")

    @mcp.tool(annotations=READ_ONLY)
    async def describe_table(table: str) -> dict:
        """Describe a table: columns (type, primary key, nullable, masked), foreign keys, indexes, row count."""
        return await call("describe_table", table)

    @mcp.tool(annotations=READ_ONLY)
    async def run_query(sql: str) -> dict:
        """Run one read-only PostgreSQL SELECT and return the rows.

        WITH, JOIN, UNION and window functions are allowed. Results are capped at the
        server's row limit; 'truncated' is true when more rows existed.
        """
        return await call("run_query", sql)

    @mcp.tool(annotations=READ_ONLY)
    async def explain_query(sql: str) -> dict:
        """Show how PostgreSQL will run a SELECT: 'Index Scan' uses an index, 'Seq Scan' reads the whole table."""
        return await call("explain_query", sql)

    @mcp.tool(annotations=READ_ONLY)
    async def view_audit_log(limit: int = 20) -> dict:
        """Recent calls through every door (UI and MCP), allowed and blocked. Admin only."""
        return await call("view_audit_log", limit)

    @mcp.tool(annotations=READ_ONLY)
    async def view_data_changes(limit: int = 20) -> dict:
        """Recent row changes with old and new values, recorded by the database. Admin only."""
        return await call("view_data_changes", limit)

    # ----------------------------------------------------------------- writes

    @mcp.tool(annotations=PREVIEW)
    async def insert_row(table: str, values: dict[str, Scalar]) -> dict:
        """Prepare inserting one row. Returns a preview and confirm_token; nothing is written yet.

        values: column -> value, e.g. {"name": "USB Cable", "category": "Electronics", "price": 199, "stock": 50}
        """
        return await call("insert_row", table, values)

    @mcp.tool(annotations=PREVIEW)
    async def update_rows(table: str, values: dict[str, Scalar], where: dict[str, Scalar]) -> dict:
        """Prepare an UPDATE. Returns a preview and confirm_token; nothing is written yet.

        values: columns to change, e.g. {"status": "shipped"}
        where:  equality conditions joined with AND, e.g. {"id": 42}. Required.
        """
        return await call("update_rows", table, values, where)

    @mcp.tool(annotations=PREVIEW)
    async def delete_rows(table: str, where: dict[str, Scalar]) -> dict:
        """Prepare a DELETE. Returns a preview and confirm_token; nothing is deleted yet.

        where: equality conditions joined with AND, e.g. {"id": 42}. Required.
        """
        return await call("delete_rows", table, where)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def confirm_write(confirm_token: str) -> dict:
        """Apply a prepared insert/update/delete. Call ONLY after the user has approved the preview."""
        return await call("confirm_write", confirm_token)

    @mcp.tool(annotations=READ_ONLY)
    async def cancel_write(confirm_token: str) -> dict:
        """Discard a prepared write without applying it."""
        return await call("cancel_write", confirm_token)

    # -------------------------------------------------------------- resources

    @mcp.resource("schema://database", name="database_schema", mime_type="text/plain")
    async def schema_resource() -> str:
        """Readable schema of every table you can see, with masked columns marked."""
        service = DatabaseService(db, policy, audit, current_user(), door=DOOR)
        return await anyio.to_thread.run_sync(service.schema_text)

    return mcp


def create_http_app(db: Database | None = None, public_url: str | None = None):
    """The production app: Streamable HTTP at /mcp, OAuth via Keycloak.

    public_url is this server's address as clients see it (the OAuth resource identifier).
    """
    policy = load_policy()
    db = db or Database(load_settings(policy))
    auth_settings = AuthSettings.from_env()
    verifier = TokenVerifier(auth_settings, policy)
    public_url = public_url or os.environ.get("MCP_PUBLIC_URL", "http://localhost:8001/mcp")
    mcp = create_server(
        db, policy, user_from_request(verifier),
        auth=MCPAuthSettings(
            issuer_url=auth_settings.issuer,
            resource_server_url=public_url,
            # Our verifier checks aud == shop-api itself (Keycloak does not bind tokens to
            # the RFC 8707 resource), so the SDK should not compare the resource as well.
            validate_token_resource=False,
        ),
        token_verifier=KeycloakTokenVerifier(verifier),
    )
    return mcp.streamable_http_app(host=os.environ.get("MCP_HOST", "127.0.0.1"))
