"""Sessions, CSRF, login throttling, audit and download logging."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Request

from . import config
from .db import Connection
from .db import now_iso
from .security import new_token, tokens_match

LOGIN_WINDOW_MINUTES = 15
LOGIN_MAX_FAILURES = 5


def client_ip(request: Request) -> str:
    """Trust forwarding headers only when the direct peer is a configured proxy."""
    peer = request.client.host if request.client else ""
    if peer in config.TRUSTED_PROXY_IPS:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return peer


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def create_session(conn: Connection, user_id: int) -> tuple:
    session_id = new_token(32)
    csrf_token = new_token(24)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=config.SESSION_TTL_HOURS)
    conn.execute(
        "INSERT INTO sessions (id, user_id, csrf_token, created_at, last_seen, expires_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (session_id, user_id, csrf_token, _iso(now), _iso(now), _iso(expires)),
    )
    conn.execute("DELETE FROM sessions WHERE expires_at < %s", (_iso(now),))
    conn.commit()
    return session_id, csrf_token


def delete_session(conn: Connection, session_id: Optional[str]) -> None:
    if not session_id:
        return
    conn.execute("DELETE FROM sessions WHERE id = %s", (session_id,))
    conn.commit()


def revoke_user_sessions(conn: Connection, user_id: int, *, commit: bool = True) -> None:
    conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
    if commit:
        conn.commit()


def current_user(conn: Connection, request: Request):
    """Return the joined session + user row, or None. Enforces idle expiry and active flags."""
    session_id = request.cookies.get(config.SESSION_COOKIE)
    if not session_id:
        return None
    row = conn.execute(
        "SELECT s.id AS session_id, s.csrf_token, s.expires_at,"
        "       u.id AS user_id, u.email, u.role, u.customer_id, u.is_active AS user_active,"
        "       c.customer_no, c.name AS customer_name, c.is_active AS customer_active,"
        "       c.deleted_at AS customer_deleted_at"
        "  FROM sessions s"
        "  JOIN users u ON u.id = s.user_id"
        "  LEFT JOIN customers c ON c.id = u.customer_id"
        " WHERE s.id = %s AND u.deleted_at IS NULL",
        (session_id,),
    ).fetchone()
    if row is None:
        return None

    expires_at = datetime.fromisoformat(row["expires_at"])
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if expires_at < now or not row["user_active"] or (
        row["role"] == "customer"
        and (not row["customer_active"] or row["customer_deleted_at"] is not None)
    ):
        delete_session(conn, session_id)
        return None

    new_expiry = now + timedelta(hours=config.SESSION_TTL_HOURS)
    conn.execute(
        "UPDATE sessions SET last_seen = %s, expires_at = %s WHERE id = %s",
        (_iso(now), _iso(new_expiry), session_id),
    )
    conn.commit()
    return row


def csrf_ok(request: Request, form_token: Optional[str], user_row) -> bool:
    if user_row is None:
        return False
    return tokens_match(form_token or "", user_row["csrf_token"])


def issue_csrf_cookie(response, token: Optional[str] = None) -> str:
    token = token or new_token(24)
    response.set_cookie(
        config.CSRF_COOKIE,
        token,
        max_age=3600,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return token


def double_submit_ok(request: Request, form_token: Optional[str]) -> bool:
    cookie_token = request.cookies.get(config.CSRF_COOKIE)
    return tokens_match(form_token or "", cookie_token or "")


def login_rate_limited(conn: Connection, email: str, ip: str) -> int:
    """Return remaining seconds of the throttle window, or 0 when not limited."""
    since = _iso(datetime.now(timezone.utc) - timedelta(minutes=LOGIN_WINDOW_MINUTES))
    row = conn.execute(
        "SELECT COUNT(*) AS failures, MAX(attempted_at) AS last_failure"
        "  FROM login_attempts"
        " WHERE email = %s AND ip_address = %s AND success = 0 AND attempted_at >= %s",
        (email, ip, since),
    ).fetchone()
    if row["failures"] < LOGIN_MAX_FAILURES:
        return 0
    last = datetime.fromisoformat(row["last_failure"])
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    unlock = last + timedelta(minutes=LOGIN_WINDOW_MINUTES)
    return max(1, int((unlock - datetime.now(timezone.utc)).total_seconds()))


def record_login_attempt(
    conn: Connection, email: str, ip: str, success: bool
) -> None:
    conn.execute(
        "INSERT INTO login_attempts (email, ip_address, success, attempted_at) VALUES (%s, %s, %s, %s)",
        (email, ip, 1 if success else 0, now_iso()),
    )
    conn.commit()


def log_download(
    conn: Connection, bill_id: str, user_id: int, action: str, request: Request
) -> None:
    conn.execute(
        "INSERT INTO download_logs (bill_id, user_id, action, ip_address, user_agent, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (
            bill_id,
            user_id,
            action,
            client_ip(request),
            (request.headers.get("user-agent") or "")[:400],
            now_iso(),
        ),
    )
    conn.commit()


def log_audit(
    conn: Connection,
    actor_user_id: Optional[int],
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    detail: Optional[dict] = None,
    *,
    commit: bool = True,
) -> None:
    conn.execute(
        "INSERT INTO audit_logs (actor_user_id, action, target_type, target_id, detail_json, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (
            actor_user_id,
            action,
            target_type,
            None if target_id is None else str(target_id),
            json.dumps(detail, ensure_ascii=False) if detail else None,
            now_iso(),
        ),
    )
    if commit:
        conn.commit()
