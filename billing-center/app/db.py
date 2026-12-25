"""PostgreSQL access layer: connection pool, schema and small utilities."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterator, Optional

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config

Connection = psycopg.Connection

SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS customers (
        id          BIGSERIAL PRIMARY KEY,
        customer_no TEXT NOT NULL UNIQUE,
        name        TEXT NOT NULL,
        is_active   INTEGER NOT NULL DEFAULT 1,
        created_at  TEXT NOT NULL,
        deleted_at  TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS users (
        id            BIGSERIAL PRIMARY KEY,
        email         TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        role          TEXT NOT NULL CHECK (role IN ('customer', 'admin', 'operator')),
        customer_id   BIGINT REFERENCES customers(id),
        is_active     INTEGER NOT NULL DEFAULT 1,
        last_login_at TEXT,
        created_at    TEXT NOT NULL,
        deleted_at    TEXT
    )
    """,
    """
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_role_check') THEN
            ALTER TABLE users DROP CONSTRAINT users_role_check;
        END IF;
        ALTER TABLE users ADD CONSTRAINT users_role_check
            CHECK (role IN ('customer', 'admin', 'operator'));
    END $$;
    """,
    """
    ALTER TABLE customers ADD COLUMN IF NOT EXISTS deleted_at TEXT
    """,
    """
    ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_at TEXT
    """,
    """
    CREATE TABLE IF NOT EXISTS operator_customers (
        user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        customer_id BIGINT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
        PRIMARY KEY (user_id, customer_id)
    )
    """,
    """
    CREATE SEQUENCE IF NOT EXISTS bill_no_seq
    """,
    """
    CREATE TABLE IF NOT EXISTS bills (
        id                TEXT PRIMARY KEY,
        bill_no           TEXT NOT NULL,
        customer_id       BIGINT NOT NULL REFERENCES customers(id),
        period_start      TEXT NOT NULL,
        period_end        TEXT NOT NULL,
        bill_date         TEXT NOT NULL,
        amount_minor      BIGINT,
        currency          TEXT,
        version           INTEGER NOT NULL,
        status            TEXT NOT NULL DEFAULT 'published' CHECK (status IN ('published', 'void')),
        void_reason       TEXT,
        file_key          TEXT NOT NULL,
        file_sha256       TEXT NOT NULL,
        file_size         BIGINT NOT NULL,
        original_filename TEXT,
        display_title     TEXT,
        file_type         TEXT NOT NULL DEFAULT 'pdf' CHECK (file_type IN ('pdf', 'xlsx')),
        notes             TEXT,
        created_by        BIGINT REFERENCES users(id),
        created_at        TEXT NOT NULL,
        published_at      TEXT,
        voided_at         TEXT,
        UNIQUE (customer_id, period_start, period_end, version)
    )
    """,
    """
    ALTER TABLE bills ALTER COLUMN amount_minor DROP NOT NULL
    """,
    """
    ALTER TABLE bills ALTER COLUMN currency DROP NOT NULL
    """,
    """
    ALTER TABLE bills ADD COLUMN IF NOT EXISTS display_title TEXT
    """,
    """
    ALTER TABLE bills ADD COLUMN IF NOT EXISTS file_type TEXT NOT NULL DEFAULT 'pdf'
    """,
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'bills_file_type_check') THEN
            ALTER TABLE bills ADD CONSTRAINT bills_file_type_check
                CHECK (file_type IN ('pdf', 'xlsx'));
        END IF;
    END $$;
    """,
    """
    DO $$
    DECLARE
        row RECORD;
    BEGIN
        ALTER TABLE bills ADD COLUMN IF NOT EXISTS bill_no TEXT;
        FOR row IN SELECT id, bill_date FROM bills WHERE bill_no IS NULL ORDER BY id LOOP
            UPDATE bills
               SET bill_no = 'INV-' || to_char(row.bill_date::date, 'YYYYMM') || '-'
                   || lpad(nextval('bill_no_seq')::text, 6, '0')
             WHERE id = row.id;
        END LOOP;
        ALTER TABLE bills ALTER COLUMN bill_no SET NOT NULL;
    END $$;
    """,
    """
    CREATE TABLE IF NOT EXISTS bill_lines (
        id             BIGSERIAL PRIMARY KEY,
        bill_id        TEXT NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
        line_no        INTEGER NOT NULL,
        description    TEXT NOT NULL,
        sku            TEXT,
        quantity       INTEGER,
        country        TEXT,
        shipping_minor BIGINT,
        amount_minor   BIGINT NOT NULL,
        note           TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id         TEXT PRIMARY KEY,
        user_id    BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        csrf_token TEXT NOT NULL,
        created_at TEXT NOT NULL,
        last_seen  TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS download_logs (
        id         BIGSERIAL PRIMARY KEY,
        bill_id    TEXT NOT NULL REFERENCES bills(id),
        user_id    BIGINT NOT NULL REFERENCES users(id),
        action     TEXT NOT NULL CHECK (action IN ('preview', 'download')),
        ip_address TEXT,
        user_agent TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_logs (
        id            BIGSERIAL PRIMARY KEY,
        actor_user_id BIGINT REFERENCES users(id),
        action        TEXT NOT NULL,
        target_type   TEXT,
        target_id     TEXT,
        detail_json   TEXT,
        created_at    TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS login_attempts (
        id           BIGSERIAL PRIMARY KEY,
        email        TEXT NOT NULL,
        ip_address   TEXT,
        success      INTEGER NOT NULL DEFAULT 0,
        attempted_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_bills_customer_status_period ON bills (customer_id, status, period_end, version)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bills_bill_no ON bills (bill_no)",
    "CREATE INDEX IF NOT EXISTS idx_bill_lines_bill ON bill_lines (bill_id, line_no)",
    "CREATE INDEX IF NOT EXISTS idx_users_email ON users (email)",
    "CREATE INDEX IF NOT EXISTS idx_download_logs_created ON download_logs (created_at)",
    "CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs (created_at)",
    "CREATE INDEX IF NOT EXISTS idx_login_attempts_lookup ON login_attempts (email, ip_address, attempted_at)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions (expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_operator_customers_user ON operator_customers (user_id)",
]

_pool: Optional[ConnectionPool] = None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> Connection:
    """Standalone connection for CLI scripts and startup checks; caller closes it."""
    return psycopg.connect(config.DATABASE_URL, row_factory=dict_row, connect_timeout=10)


def _get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            conninfo=config.DATABASE_URL,
            min_size=1,
            max_size=10,
            timeout=10,
            kwargs={"row_factory": dict_row},
            open=True,
        )
    return _pool


def init_schema(conn: Connection) -> None:
    for statement in SCHEMA_STATEMENTS:
        conn.execute(statement)
    conn.commit()


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_db() -> Iterator[Connection]:
    """FastAPI dependency: pooled connection, committed or rolled back per request."""
    with _get_pool().connection() as conn:
        yield conn
