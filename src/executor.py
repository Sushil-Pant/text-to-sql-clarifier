"""
Read-only SQL execution with layered guardrails.

Layers, outermost first:
1. sqlglot AST check: exactly one statement, root must be a query, and no write,
   DDL, locking, or SELECT INTO nodes anywhere in the tree (including inside CTEs).
2. Read-only transaction session (PostgreSQL rejects writes even if the AST check misses one).
3. SET LOCAL statement_timeout so runaway queries are cancelled.
4. A row cap so one query cannot flood memory or the UI.

Parse failures are reported as syntax errors, not as policy violations. The engine can
repair those with one LLM retry. A parse failure never executes anything.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import psycopg2
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from .config import load_settings
from .db import connect

MAX_RETURNED_ROWS = 200

ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Except,
                 exp.Intersect, exp.Subquery)

FORBIDDEN_TYPES = tuple(
    node_type
    for node_type in (
        getattr(exp, name, None)
        for name in (
            "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter",
            "TruncateTable", "Command", "Into", "Lock", "Set", "Grant", "Revoke",
            "Commit", "Rollback",
        )
    )
    if node_type is not None
)

# PostgreSQL error codes the LLM can plausibly fix from the error text alone.
REPAIRABLE_PG_CODES = {
    "42601",  # syntax_error
    "42703",  # undefined_column
    "42P01",  # undefined_table
    "42883",  # undefined_function
    "42804",  # datatype_mismatch
    "42803",  # grouping_error
}
TIMEOUT_PG_CODE = "57014"  # query_canceled (statement_timeout)


class UnsafeSQLError(ValueError):
    """The SQL violates the read-only policy. Never retried."""


class SQLExecutionError(RuntimeError):
    """The SQL could not run. `kind` decides whether the engine may repair it."""

    def __init__(self, message: str, kind: str, pgcode: str | None = None):
        super().__init__(message)
        self.kind = kind  # "parse" | "repairable" | "timeout" | "database"
        self.pgcode = pgcode

    @property
    def retryable(self) -> bool:
        return self.kind in ("parse", "repairable")


@dataclass
class QueryResult:
    sql: str
    columns: list[str]
    rows: list[tuple]
    truncated: bool
    elapsed_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)


def validate_readonly_sql(sql: str) -> str:
    """Return the cleaned SQL if it passes every static check, or raise."""
    cleaned = (sql or "").strip().rstrip(";").strip()
    if not cleaned:
        raise UnsafeSQLError("The query is empty.")

    try:
        statements = [s for s in sqlglot.parse(
            cleaned, read="postgres") if s is not None]
    except ParseError as exc:
        raise SQLExecutionError(
            f"SQL syntax error: {exc}", kind="parse") from exc

    if len(statements) != 1:
        raise UnsafeSQLError("Only one SQL statement is allowed per request.")

    tree = statements[0]
    if not isinstance(tree, ALLOWED_ROOTS):
        raise UnsafeSQLError(
            f"Only SELECT or WITH queries are allowed (got {type(tree).__name__})."
        )

    forbidden = tree.find(*FORBIDDEN_TYPES)
    if forbidden is not None:
        raise UnsafeSQLError(
            f"Forbidden operation detected: {forbidden.key.upper()}.")

    return cleaned


def run_readonly_query(sql: str, timeout_ms: int | None = None) -> QueryResult:
    """Validate, then execute inside a read-only transaction with a statement timeout."""
    cleaned = validate_readonly_sql(sql)
    timeout = int(timeout_ms or load_settings().statement_timeout_ms)

    conn = connect()
    started = time.perf_counter()
    try:
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as cur:
            # SET LOCAL scopes the timeout to this transaction only.
            cur.execute(f"SET LOCAL statement_timeout = {timeout}")
            cur.execute(cleaned)
            columns = [
                d.name for d in cur.description] if cur.description else []
            fetched = cur.fetchmany(MAX_RETURNED_ROWS + 1)
        conn.rollback()
    except psycopg2.Error as exc:
        _safe_rollback(conn)
        raise _classify_db_error(exc) from exc
    finally:
        conn.close()

    elapsed_ms = (time.perf_counter() - started) * 1000
    truncated = len(fetched) > MAX_RETURNED_ROWS
    return QueryResult(
        sql=cleaned,
        columns=columns,
        rows=[tuple(r) for r in fetched[:MAX_RETURNED_ROWS]],
        truncated=truncated,
        elapsed_ms=elapsed_ms,
    )


def _classify_db_error(exc: psycopg2.Error) -> SQLExecutionError:
    code = getattr(exc, "pgcode", None)
    message = (exc.pgerror or str(exc)).strip()
    if code == TIMEOUT_PG_CODE:
        return SQLExecutionError(
            f"Query exceeded the statement timeout: {message}", kind="timeout", pgcode=code
        )
    if code in REPAIRABLE_PG_CODES:
        return SQLExecutionError(message, kind="repairable", pgcode=code)
    return SQLExecutionError(message, kind="database", pgcode=code)


def _safe_rollback(conn) -> None:
    try:
        conn.rollback()
    except psycopg2.Error:
        pass


if __name__ == "__main__":
    # Static guardrail self-test. No database or API key needed.
    allowed = [
        "SELECT 1",
        "select * from orders;",
        "WITH t AS (SELECT customer_id FROM orders) SELECT COUNT(*) FROM t",
    ]
    blocked = [
        "DROP TABLE customers",
        "DELETE FROM orders",
        "UPDATE orders SET status = 'x'",
        "INSERT INTO customers (email) VALUES ('a')",
        "SELECT 1; DROP TABLE customers",
        "SELECT * INTO new_table FROM orders",
        "SELECT * FROM orders FOR UPDATE",
        "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d",
    ]

    for sql in allowed:
        validate_readonly_sql(sql)
        print(f"  allowed  : {sql}")

    for sql in blocked:
        try:
            validate_readonly_sql(sql)
            print(f"  BUG, passed: {sql}")
        except (UnsafeSQLError, SQLExecutionError) as exc:
            print(f"  blocked  : {sql}  ({type(exc).__name__})")
