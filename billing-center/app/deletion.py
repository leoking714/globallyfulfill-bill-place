"""Permanent deletion for customers and accounts.

Stopped accounts use is_active and keep all history. These helpers are only for
explicit permanent deletion; callers commit the database before removing files.
"""
from __future__ import annotations

from .db import Connection
from . import spreadsheet, storage


def _activity_scope(conn: Connection, user_ids: list, emails: list, bill_ids: list, customer_no: str = "") -> None:
    audit_conditions = []
    audit_params: list = []
    if bill_ids:
        audit_conditions.append("(target_type = 'bill' AND target_id = ANY(%s))")
        audit_params.append(bill_ids)
    if user_ids:
        audit_conditions.append("actor_user_id = ANY(%s)")
        audit_params.append(user_ids)
    if emails:
        audit_conditions.append("(target_type = 'user' AND target_id = ANY(%s))")
        audit_params.append(emails)
    if customer_no:
        audit_conditions.append("(target_type = 'customer' AND target_id = %s)")
        audit_params.append(customer_no)
    if audit_conditions:
        conn.execute("DELETE FROM audit_logs WHERE " + " OR ".join(audit_conditions), audit_params)

    if bill_ids or user_ids:
        conditions = []
        params: list = []
        if bill_ids:
            conditions.append("bill_id = ANY(%s)")
            params.append(bill_ids)
        if user_ids:
            conditions.append("user_id = ANY(%s)")
            params.append(user_ids)
        conn.execute("DELETE FROM download_logs WHERE " + " OR ".join(conditions), params)

    if emails:
        conn.execute("DELETE FROM login_attempts WHERE email = ANY(%s)", (emails,))
    if user_ids:
        conn.execute("DELETE FROM sessions WHERE user_id = ANY(%s)", (user_ids,))


def purge_customer(conn: Connection, customer_id: int) -> list:
    customer = conn.execute("SELECT * FROM customers WHERE id = %s", (customer_id,)).fetchone()
    if customer is None:
        return []
    users = conn.execute(
        "SELECT id, email FROM users WHERE customer_id = %s", (customer_id,)
    ).fetchall()
    user_ids = [int(row["id"]) for row in users]
    emails = [row["email"] for row in users]
    conditions = ["customer_id = %s"]
    params: list = [customer_id]
    if user_ids:
        conditions.append("created_by = ANY(%s)")
        params.append(user_ids)
    bills = conn.execute(
        "SELECT id, file_key FROM bills WHERE " + " OR ".join(conditions), params
    ).fetchall()
    bill_ids = [row["id"] for row in bills]
    file_keys = [row["file_key"] for row in bills]

    _activity_scope(conn, user_ids, emails, bill_ids, customer["customer_no"])
    conn.execute("DELETE FROM bills WHERE id = ANY(%s)", (bill_ids,))
    conn.execute("DELETE FROM users WHERE customer_id = %s", (customer_id,))
    conn.execute("DELETE FROM customers WHERE id = %s", (customer_id,))
    return file_keys


def purge_user(conn: Connection, user_id: int) -> list:
    user = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
    if user is None:
        return []
    user_ids = [int(user_id)]
    emails = [user["email"]]
    bills = conn.execute(
        "SELECT id, file_key FROM bills WHERE created_by = %s", (user_id,)
    ).fetchall()
    bill_ids = [row["id"] for row in bills]
    file_keys = [row["file_key"] for row in bills]

    _activity_scope(conn, user_ids, emails, bill_ids)
    conn.execute("DELETE FROM bills WHERE id = ANY(%s)", (bill_ids,))
    conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
    return file_keys


def purge_legacy_soft_deleted(conn: Connection) -> list:
    """Remove records created by the former soft-delete implementation."""
    file_keys: list = []
    for row in conn.execute("SELECT id FROM customers WHERE deleted_at IS NOT NULL").fetchall():
        file_keys.extend(purge_customer(conn, int(row["id"])))
    for row in conn.execute(
        "SELECT id FROM users WHERE deleted_at IS NOT NULL AND role IN ('customer', 'operator')"
    ).fetchall():
        file_keys.extend(purge_user(conn, int(row["id"])))
    return file_keys


def discard_file_keys(file_keys: list) -> None:
    for file_key in file_keys:
        storage.discard(file_key)
        storage.discard(file_key + spreadsheet.PDF_CACHE_SUFFIX)
