"""Door 1: the REST API behind the web UI.

    Browser (React) ──HTTPS + Bearer token──▶ this API ──DatabaseService(user, door="api")──▶ PostgreSQL

Same shared core, same Keycloak tokens and same database roles as the MCP server, so
both doors enforce identical rules. Every endpoint needs a valid access token; the
user's Keycloak group decides their role.

Run:  .venv/bin/python -m backend.api      (or: make api)   ->  http://localhost:8000/docs
"""

import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from backend.auth import AuthenticationError, AuthorizationError, AuthSettings, TokenVerifier
from backend.core import (AccessDeniedError, AuditLog, Database, DatabaseError, DatabaseService,
                          QueryTimeoutError, RateLimitedError, ServiceError, StaleWriteError, User,
                          ValidationError, load_policy, load_settings)
from backend.core.writes import Scalar

log = logging.getLogger("db-api")
DOOR = "api"

# ------------------------------------------------------------------ request bodies


class QueryBody(BaseModel):
    sql: str = Field(min_length=1, max_length=20_000, examples=["SELECT status, count(*) FROM orders GROUP BY status"])


class InsertBody(BaseModel):
    table: str
    values: dict[str, Scalar]


class UpdateBody(BaseModel):
    table: str
    values: dict[str, Scalar]
    where: dict[str, Scalar]


class DeleteBody(BaseModel):
    table: str
    where: dict[str, Scalar]


# ------------------------------------------------------------------ errors

# Core error -> HTTP status. Messages from these are safe to show the user.
STATUS = [
    (RateLimitedError, 429),
    (AccessDeniedError, 403),
    (QueryTimeoutError, 408),
    (StaleWriteError, 409),
    (ValidationError, 422),
    (DatabaseError, 400),     # e.g. a check or foreign-key constraint: the request was wrong
]


def error_body(label: str, detail: str) -> dict:
    return {"error": label, "detail": detail}


# ------------------------------------------------------------------ app


def create_app(db: Database | None = None, verifier: TokenVerifier | None = None) -> FastAPI:
    """Build the API. Tests pass their own database; production uses .env settings."""
    policy = load_policy()
    owns_db = db is None
    state: dict[str, Any] = {"db": db}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if state["db"] is None:
            state["db"] = Database(load_settings(policy))
        state["audit"] = AuditLog(state["db"])
        yield
        if owns_db:
            state["db"].close()

    app = FastAPI(
        title="Shop Database API",
        version="2.0.0",
        description="Door 1 of the secure database platform. Every call runs as the logged-in "
                    "user's database role; the database enforces table, column and row rules.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in os.environ.get("UI_ORIGINS", "http://localhost:5173").split(",")],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        max_age=600,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Cache-Control", "no-store")     # responses contain personal data
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    # -------------------------------------------------------------- auth

    verifier = verifier or TokenVerifier(AuthSettings.from_env(), policy)
    bearer = HTTPBearer(auto_error=False)

    def current_user(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
        # Plain `def`: FastAPI runs it in a worker thread (key fetch may hit the network).
        return verifier.authenticate(credentials.credentials if credentials else "")

    app.state.current_user = current_user      # tests override this dependency

    def service(user: Annotated[User, Depends(current_user)]) -> DatabaseService:
        return DatabaseService(state["db"], policy, state["audit"], user, door=DOOR)

    Service = Annotated[DatabaseService, Depends(service)]

    @app.exception_handler(AuthenticationError)
    async def unauthenticated(_: Request, e: AuthenticationError):
        return JSONResponse(error_body("Not authenticated", str(e)), status_code=401,
                            headers={"WWW-Authenticate": 'Bearer realm="shop-api"'})

    @app.exception_handler(AuthorizationError)
    async def no_role(_: Request, e: AuthorizationError):
        return JSONResponse(error_body("Permission denied", str(e)), status_code=403)

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, e: ServiceError):
        status = next((code for cls, code in STATUS if isinstance(e, cls)), 500)
        headers = {"Retry-After": str(e.retry_after)} if isinstance(e, RateLimitedError) else None
        return JSONResponse(error_body(e.label, str(e)), status_code=status, headers=headers)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, e: Exception):
        log.exception("Unexpected error")
        return JSONResponse(error_body("Internal error", "Something went wrong; it has been logged."),
                            status_code=500)

    # -------------------------------------------------------------- routes
    # Plain `def` handlers: FastAPI runs them in a thread pool, so blocking database
    # calls never stall the event loop.

    @app.get("/api/health", tags=["system"])
    def health() -> dict:
        """Liveness check (no login needed)."""
        return {"status": "ok"}

    @app.get("/api/me", tags=["account"])
    def me(svc: Service) -> dict:
        """Who is logged in, their role, permissions per table, masked columns and limits."""
        return svc.get_my_permissions()

    @app.get("/api/tables", tags=["tables"])
    def tables(svc: Service) -> dict:
        """Tables this user can read, with the number of rows visible to them."""
        return svc.list_tables()

    @app.get("/api/tables/{table}", tags=["tables"])
    def describe(svc: Service, table: Annotated[str, Path(max_length=63)]) -> dict:
        """Columns (type, key, nullable, masked), foreign keys, indexes and row count."""
        return svc.describe_table(table)

    @app.get("/api/tables/{table}/rows", tags=["tables"])
    def rows(svc: Service, table: Annotated[str, Path(max_length=63)],
             limit: Annotated[int, Query(ge=1, le=100)] = 25,
             offset: Annotated[int, Query(ge=0)] = 0,
             order_by: Annotated[str | None, Query(max_length=63)] = None,
             desc: bool = False) -> dict:
        """One page of a table (sorted, masked and row-filtered for this user)."""
        return svc.browse_table(table, limit=limit, offset=offset, order_by=order_by, descending=desc)

    @app.post("/api/query", tags=["query"])
    def query(svc: Service, body: QueryBody) -> dict:
        """Run one validated, read-only SELECT."""
        return svc.run_query(body.sql)

    @app.post("/api/query/explain", tags=["query"])
    def explain(svc: Service, body: QueryBody) -> dict:
        """PostgreSQL query plan: index scans vs full table scans."""
        return svc.explain_query(body.sql)

    @app.post("/api/writes/insert", tags=["writes"])
    def insert(svc: Service, body: InsertBody) -> dict:
        """Prepare an insert. Returns a preview and confirm_token; nothing is written yet."""
        return svc.insert_row(body.table, body.values)

    @app.post("/api/writes/update", tags=["writes"])
    def update(svc: Service, body: UpdateBody) -> dict:
        """Prepare an update (equality conditions, AND). Nothing is written yet."""
        return svc.update_rows(body.table, body.values, body.where)

    @app.post("/api/writes/delete", tags=["writes"])
    def delete(svc: Service, body: DeleteBody) -> dict:
        """Prepare a delete (equality conditions, AND). Nothing is deleted yet."""
        return svc.delete_rows(body.table, body.where)

    @app.post("/api/writes/{token}/confirm", tags=["writes"])
    def confirm(svc: Service, token: Annotated[str, Path(max_length=64)]) -> dict:
        """Apply a prepared write (only by the user who prepared it, before it expires)."""
        return svc.confirm_write(token)

    @app.delete("/api/writes/{token}", tags=["writes"])
    def cancel(svc: Service, token: Annotated[str, Path(max_length=64)]) -> dict:
        """Discard a prepared write."""
        return svc.cancel_write(token)

    @app.get("/api/audit/events", tags=["audit"])
    def audit_events(svc: Service, limit: Annotated[int, Query(ge=1, le=100)] = 50) -> dict:
        """Recent calls through both doors, allowed and blocked (admin only)."""
        return svc.view_audit_log(limit)

    @app.get("/api/audit/changes", tags=["audit"])
    def audit_changes(svc: Service, limit: Annotated[int, Query(ge=1, le=100)] = 50) -> dict:
        """Recent row changes with old and new values (admin only)."""
        return svc.view_data_changes(limit)

    return app


def user_dependency(app: FastAPI) -> Callable:
    """The dependency tests override to act as a given user."""
    return app.state.current_user
