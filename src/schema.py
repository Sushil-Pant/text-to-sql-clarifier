from __future__ import annotations

from dataclasses import dataclass, field

from psycopg2 import sql

from .db import connect

SAMPLE_ROWS_PER_TABLE = 3
MAX_SAMPLE_VALUE_CHARS = 60


@dataclass
class ColumnInfo:
    name: str
    data_type: str
    nullable: bool
    comment: str | None = None
    is_pk: bool = False
    fk_target: str | None = None  # e.g. "customers.id"


@dataclass
class TableInfo:
    name: str
    columns: list[ColumnInfo] = field(default_factory=list)
    sample_rows: list[dict[str, str]] = field(default_factory=list)


@dataclass
class SchemaSnapshot:
    schema_name: str
    tables: list[TableInfo]

    def table_names(self) -> set[str]:
        return {t.name for t in self.tables}

    def to_prompt(self) -> str:
        """Render a compact, LLM-friendly description of the schema."""
        lines = [
            f"Database schema (PostgreSQL, schema '{self.schema_name}'):", ""]

        for table in self.tables:
            lines.append(f"TABLE {table.name}")
            for col in table.columns:
                flags = []
                if col.is_pk:
                    flags.append("PK")
                if col.fk_target:
                    flags.append(f"FK -> {col.fk_target}")
                flags.append("NULL" if col.nullable else "NOT NULL")
                line = f"  - {col.name} {col.data_type} [{', '.join(flags)}]"
                if col.comment:
                    line += f" -- {col.comment}"
                lines.append(line)

            if table.sample_rows:
                lines.append(f"  Sample rows ({len(table.sample_rows)}):")
                for row in table.sample_rows:
                    rendered = ", ".join(f"{k}={v}" for k, v in row.items())
                    lines.append(f"    {{{rendered}}}")
            lines.append("")

        return "\n".join(lines).rstrip() + "\n"


class SchemaIntrospector:
    """Reads tables, columns, keys, comments, and sample rows from information_schema."""

    def __init__(self, schema_name: str = "public", sample_rows: int = SAMPLE_ROWS_PER_TABLE):
        self.schema_name = schema_name
        self.sample_rows = sample_rows

    def introspect(self) -> SchemaSnapshot:
        conn = connect()
        try:
            # Read-only session: introspection must never write.
            conn.set_session(readonly=True, autocommit=True)
            with conn.cursor() as cur:
                columns = self._fetch_columns(cur)
                primary_keys = self._fetch_primary_keys(cur)
                foreign_keys = self._fetch_foreign_keys(cur)
                comments = self._fetch_comments(cur)

                tables: list[TableInfo] = []
                for table_name, col_rows in columns.items():
                    table = TableInfo(name=table_name)
                    for col_name, data_type, nullable in col_rows:
                        table.columns.append(ColumnInfo(
                            name=col_name,
                            data_type=data_type,
                            nullable=nullable,
                            comment=comments.get((table_name, col_name)),
                            is_pk=(table_name, col_name) in primary_keys,
                            fk_target=foreign_keys.get((table_name, col_name)),
                        ))
                    table.sample_rows = self._fetch_samples(cur, table_name)
                    tables.append(table)
        finally:
            conn.close()

        return SchemaSnapshot(schema_name=self.schema_name, tables=tables)

    # ----- queries ---------------------------------------------------------

    def _fetch_columns(self, cur) -> dict[str, list[tuple[str, str, bool]]]:
        cur.execute(
            """
            SELECT c.table_name, c.column_name, c.data_type,
                   c.character_maximum_length, c.numeric_precision, c.numeric_scale,
                   c.is_nullable
            FROM information_schema.columns c
            JOIN information_schema.tables t
              ON t.table_schema = c.table_schema AND t.table_name = c.table_name
            WHERE c.table_schema = %s AND t.table_type = 'BASE TABLE'
            ORDER BY c.table_name, c.ordinal_position
            """,
            (self.schema_name,),
        )
        result: dict[str, list[tuple[str, str, bool]]] = {}
        for table, column, dtype, char_len, precision, scale, nullable in cur.fetchall():
            result.setdefault(table, []).append(
                (column, _render_type(dtype, char_len,
                 precision, scale), nullable == "YES")
            )
        return result

    def _fetch_primary_keys(self, cur) -> set[tuple[str, str]]:
        cur.execute(
            """
            SELECT kcu.table_name, kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON kcu.constraint_name = tc.constraint_name
             AND kcu.constraint_schema = tc.constraint_schema
             AND kcu.table_name = tc.table_name
            WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = %s
            """,
            (self.schema_name,),
        )
        return {(t, c) for t, c in cur.fetchall()}

    def _fetch_foreign_keys(self, cur) -> dict[tuple[str, str], str]:
        cur.execute(
            """
            SELECT kcu.table_name, kcu.column_name, ccu.table_name, ccu.column_name
            FROM information_schema.referential_constraints rc
            JOIN information_schema.key_column_usage kcu
              ON kcu.constraint_name = rc.constraint_name
             AND kcu.constraint_schema = rc.constraint_schema
            JOIN information_schema.key_column_usage ccu
              ON ccu.constraint_name = rc.unique_constraint_name
             AND ccu.constraint_schema = rc.unique_constraint_schema
             AND ccu.ordinal_position = kcu.position_in_unique_constraint
            WHERE kcu.table_schema = %s
            """,
            (self.schema_name,),
        )
        return {(t, c): f"{rt}.{rc}" for t, c, rt, rc in cur.fetchall()}

    def _fetch_comments(self, cur) -> dict[tuple[str, str], str]:
        # Column comments live in pg_description; they carry the business context.
        cur.execute(
            """
            SELECT c.relname, a.attname, d.description
            FROM pg_description d
            JOIN pg_class c ON c.oid = d.objoid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = d.objsubid
            WHERE n.nspname = %s
              AND d.classoid = 'pg_class'::regclass
              AND d.objsubid > 0
            """,
            (self.schema_name,),
        )
        return {(t, c): desc for t, c, desc in cur.fetchall()}

    def _fetch_samples(self, cur, table_name: str) -> list[dict[str, str]]:
        if self.sample_rows <= 0:
            return []
        query = sql.SQL("SELECT * FROM {}.{} LIMIT %s").format(
            sql.Identifier(self.schema_name), sql.Identifier(table_name)
        )
        cur.execute(query, (self.sample_rows,))
        col_names = [d.name for d in cur.description]
        return [
            {name: _format_value(value) for name, value in zip(col_names, row)}
            for row in cur.fetchall()
        ]


# ----- helpers -------------------------------------------------------------

def _render_type(dtype: str, char_len, precision, scale) -> str:
    if char_len:
        return f"{dtype}({char_len})"
    if dtype == "numeric" and precision is not None:
        return f"numeric({precision},{scale})"
    return dtype


def _format_value(value) -> str:
    if value is None:
        return "NULL"
    text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    if len(text) > MAX_SAMPLE_VALUE_CHARS:
        text = text[: MAX_SAMPLE_VALUE_CHARS - 3] + "..."
    return f"'{text}'" if isinstance(value, str) else text


if __name__ == "__main__":
    print(SchemaIntrospector().introspect().to_prompt())
