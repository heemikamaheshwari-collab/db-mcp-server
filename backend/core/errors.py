"""Errors the core raises. Each carries the audit status and a label the doors show.

Database errors are translated here, so a door never needs to know about psycopg.
"""

import psycopg
from psycopg import errors as pg_errors


class ServiceError(Exception):
    status = "error"            # audit status: ok | denied | rejected | error
    label = "Error"

    def __str__(self) -> str:
        return self.args[0] if self.args else self.label


class AccessDeniedError(ServiceError):
    status, label = "denied", "Permission denied"


class ValidationError(ServiceError):
    status, label = "rejected", "Rejected"


class WriteRejectedError(ValidationError):
    pass


class QueryTimeoutError(ValidationError):
    pass


class StaleWriteError(ValidationError):
    """The data changed between preview and confirm; the write was rolled back."""


class DatabaseError(ServiceError):
    status, label = "error", "Database error"


def translate(e: psycopg.Error) -> ServiceError:
    """Turn a psycopg error into a ServiceError with a short, safe message."""
    message = (str(e).strip().splitlines() or [type(e).__name__])[0]
    if isinstance(e, pg_errors.InsufficientPrivilege):
        return AccessDeniedError(message)
    if isinstance(e, pg_errors.QueryCanceled):
        return QueryTimeoutError("Query exceeded the time limit and was stopped")
    if isinstance(e, pg_errors.GroupingError):
        # Tables are views, so Postgres cannot infer that grouping by id covers other columns.
        return ValidationError(f"{message}. Hint: list every non-aggregated column in GROUP BY.")
    if isinstance(e, (pg_errors.UndefinedTable, pg_errors.UndefinedColumn, pg_errors.UndefinedFunction,
                      pg_errors.AmbiguousColumn, pg_errors.DatatypeMismatch, pg_errors.SyntaxError,
                      pg_errors.DataError)):
        return ValidationError(message)
    return DatabaseError(message)
