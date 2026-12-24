"""Test bootstrap: point the app at an isolated PostgreSQL database before import."""
import os
import tempfile

import psycopg

TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql://billing:billing_local_password@127.0.0.1:55432/billing_center_test",
)


def _ensure_database() -> None:
    base, _, database = TEST_DATABASE_URL.rpartition("/")
    admin_url = "{}/postgres".format(base)
    with psycopg.connect(admin_url, autocommit=True, connect_timeout=10) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (database,)
        ).fetchone()
        if not exists:
            conn.execute('CREATE DATABASE "{}"'.format(database.replace('"', '""')))


_ensure_database()

os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["BILL_STORAGE_ROOT"] = tempfile.mkdtemp(prefix="billing-test-files-")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["SESSION_COOKIE_SECURE"] = "0"
