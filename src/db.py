from __future__ import annotations

import psycopg2

from .config import load_settings


def connect() -> psycopg2.extensions.connection:
    """Open a new PostgreSQL connection using the settings from .env."""
    s = load_settings()
    return psycopg2.connect(
        host=s.postgres_host,
        port=s.postgres_port,
        dbname=s.postgres_db,
        user=s.postgres_user,
        password=s.postgres_password,
    )
