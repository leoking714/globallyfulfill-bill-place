"""Operations console: admin login, bill publishing, customers, audit logs."""
from __future__ import annotations

import math
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import List, Optional

import psycopg
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from . import auth, config, deletion, i18n, storage, web
from . import formatting as fmt
from .db import Connection, get_db, now_iso
from .security import hash_password, verify_password

router = APIRouter(prefix="/admin")
ADMIN_PAGE_SIZE = 25

ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}(?:@[a-z0-9-]+(?:\.[a-z0-9-]+)+)?$")
ACCOUNT_SUFFIXES = {"", "@globallyfulfill.com"}
AMOUNT_RE = re.compile(r"^-?\d{1,12}(\.\d{1,2})?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _normalize_account(raw: str, suffix: str) -> str:
    account = (raw or "").strip().lower()
    suffix = "@globallyfulfill.com" if suffix is None else suffix.strip().lower()
    if suffix == "none":
        suffix = ""
    if suffix not in ACCOUNT_SUFFIXES:
        return ""
    if account and "@" not in account:
        account += suffix
    return account


def _parse_minor(raw: Optional[str]) -> Optional[int]:
    value = (raw or "").strip().replace(",", "").replace("−", "-")
    if not AMOUNT_RE.match(value):
        return None
    try:
        return int((Decimal(value) * 100).to_integral_value(rounding=ROUND_HALF_UP))
    except InvalidOperation:
        return None


def _parse_date(raw: Optional[str]) -> Optional[str]:
    value = (raw or "").strip()
    if not DATE_RE.match(value):
        return None
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None
    return value


def _t(request: Request, key: str, **params) -> str:
    return i18n.translate(i18n.lang_of(request), key, **params)


def _next_bill_no(conn: Connection, bill_date: str) -> str:
    sequence = conn.execute("SELECT nextval('bill_no_seq') AS value").fetchone()["value"]
    month = (bill_date or now_iso()[:10])[:7].replace("-", "")
    return "INV-{}-{:06d}".format(month, int(sequence))


def _render(request: Request, template: str, user, context: Optional[dict] = None, status_code: int = 200):
    payload = {"user": user, "csrf_token": user["csrf_token"], "admin_nav": ""}
    if context:
        payload.update(context)
    return web.render(request, template, payload, status_code=status_code)


def _admin_login_context(
    request: Request,
    error: Optional[str] = None,
    status_code: int = 200,
    csrf_token: str = "",
    retry_after: int = 0,
):
    return web.render(
        request,
        "admin/login.html",
        {
            "error": error,
            "email": "",
            "csrf_form": csrf_token,
            "retry_after": retry_after,
        },
        status_code=status_code,
    )


def _set_session_cookie(response, session_id: str) -> None:
    response.set_cookie(
        config.SESSION_COOKIE,
        session_id,
        max_age=config.SESSION_TTL_HOURS * 3600,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite="lax",
        path="/",
    )


# ------------------------------------------------------------------- login


@router.get("")
def admin_root(request: Request, conn: Connection = Depends(get_db)):
    return web.redirect("/admin/bills")


@router.get("/login")
def admin_login_page(request: Request, conn: Connection = Depends(get_db)):
    user = auth.current_user(conn, request)
    if user is not None and user["role"] in ("admin", "operator"):
        return web.redirect("/admin/bills")
    token = auth.new_token(24)
    response = _admin_login_context(request, csrf_token=token)
    auth.issue_csrf_cookie(response, token)
    return response


@router.post("/login")
def admin_login_submit(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    next: str = Form("/admin/bills"),
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    target = next if next.startswith("/admin") and not next.startswith("//") else "/admin/bills"
    email_norm = email.strip().lower()
    if not auth.double_submit_ok(request, csrf_token):
        token = request.cookies.get(config.CSRF_COOKIE, "")
        response = _admin_login_context(
            request, _t(request, "login.error_csrf"), 400, token
        )
        auth.issue_csrf_cookie(response, token)
        return response

    ip = auth.client_ip(request)
    wait = auth.login_rate_limited(conn, email_norm, ip)
    if wait:
        remaining = max(1, int(math.ceil(wait)))
        error = _t(
            request,
            "login.rate_limit",
            time=i18n.duration(i18n.lang_of(request), remaining),
        )
        response = _admin_login_context(
            request,
            error,
            429,
            request.cookies.get(config.CSRF_COOKIE, ""),
            retry_after=remaining,
        )
        response.headers["Retry-After"] = str(remaining)
        auth.issue_csrf_cookie(response, request.cookies.get(config.CSRF_COOKIE, ""))
        return response

    user = conn.execute(
        "SELECT * FROM users WHERE email = %s AND deleted_at IS NULL", (email_norm,)
    ).fetchone()
    if user is None or user["role"] not in ("admin", "operator") or not verify_password(user["password_hash"], password):
        auth.record_login_attempt(conn, email_norm, ip, False)
        token = request.cookies.get(config.CSRF_COOKIE, "")
        response = _admin_login_context(
            request, _t(request, "login.error_invalid"), 401, token
        )
        auth.issue_csrf_cookie(response, token)
        return response
    if not user["is_active"]:
        auth.record_login_attempt(conn, email_norm, ip, False)
        token = request.cookies.get(config.CSRF_COOKIE, "")
        response = _admin_login_context(
            request, _t(request, "admin.login.inactive"), 403, token
        )
        auth.issue_csrf_cookie(response, token)
        return response

    auth.record_login_attempt(conn, email_norm, ip, True)
    session_id, _ = auth.create_session(conn, user["id"])
    conn.execute("UPDATE users SET last_login_at = %s WHERE id = %s", (now_iso(), user["id"]))
    conn.commit()

    response = web.redirect(target)
    _set_session_cookie(response, session_id)
    response.delete_cookie(config.CSRF_COOKIE, path="/")
    return response


# ------------------------------------------------------------------- bills


def _bills_context(
    conn: Connection,
    user,
    request: Request,
    q: str = "",
    period_date: str = "",
    status: str = "all",
    file_type: str = "all",
    view: str = "list",
    page: int = 1,
    publish_error: Optional[str] = None,
    upload_error: Optional[str] = None,
    form: Optional[dict] = None,
    lines: Optional[list] = None,
    open_drawer: bool = False,
) -> dict:
    where = ["1 = 1"]
    params: list = []
    q = (q or "").strip()
    if q:
        where.append(
            "(lower(c.customer_no) LIKE %s OR lower(c.name) LIKE %s"
            " OR lower(b.bill_no) LIKE %s OR lower(b.original_filename) LIKE %s"
            " OR lower(b.display_title) LIKE %s OR b.period_end LIKE %s)"
        )
        needle = "%{}%".format(q.lower())
        params.extend([needle, needle, needle, needle, needle, "%{}%".format(q)])
    period_on = _parse_date(period_date)
    if period_on:
        where.append("b.period_start <= %s AND b.period_end >= %s")
        params.extend([period_on, period_on])
    if status in ("published", "void"):
        where.append("b.status = %s")
        params.append(status)
    file_type = file_type if file_type in ("all", "pdf", "xlsx") else "all"
    view = view if view in ("list", "publish") else "list"
    open_drawer = open_drawer or view == "publish"
    if file_type != "all":
        where.append("b.file_type = %s")
        params.append(file_type)

    scope = web.customer_scope(conn, user)
    if scope is not None:
        where.append("b.customer_id = ANY(%s)")
        params.append(scope)

    clause = " WHERE " + " AND ".join(where)
    total = conn.execute(
        "SELECT COUNT(*) AS c FROM bills b JOIN customers c ON c.id = b.customer_id" + clause,
        params,
    ).fetchone()["c"]
    pages = max(1, math.ceil(total / ADMIN_PAGE_SIZE))
    page = max(1, min(page, pages))

    bills = conn.execute(
        "SELECT b.*, c.customer_no, c.name AS customer_name"
        "  FROM bills b JOIN customers c ON c.id = b.customer_id"
        + clause
        + " ORDER BY b.period_end DESC, c.customer_no ASC, b.version DESC LIMIT %s OFFSET %s",
        params + [ADMIN_PAGE_SIZE, (page - 1) * ADMIN_PAGE_SIZE],
    ).fetchall()

    if scope is None:
        customers = conn.execute(
            "SELECT id, customer_no, name FROM customers WHERE is_active = 1 AND deleted_at IS NULL ORDER BY customer_no"
        ).fetchall()
    else:
        customers = conn.execute(
            "SELECT id, customer_no, name FROM customers"
            " WHERE is_active = 1 AND deleted_at IS NULL AND id = ANY(%s) ORDER BY customer_no",
            (scope,),
        ).fetchall()

    def page_url(target_page: int) -> str:
        return "/admin/bills?" + web.query_string(q=q, period_date=period_date, status=status, file_type=file_type, page=target_page)

    def type_url(target_type: str) -> str:
        return "/admin/bills?" + web.query_string(q=q, period_date=period_date, status=status, file_type=target_type, page=1)

    return {
        "bills": bills,
        "total": total,
        "page": page,
        "pages": pages,
        "q": q,
        "period_date": period_date,
        "status": status,
        "file_type": file_type,
        "type_urls": {"all": type_url("all"), "pdf": type_url("pdf"), "xlsx": type_url("xlsx")},
        "view": "publish" if open_drawer else view,
        "view_urls": {
            "list": "/admin/bills?" + web.query_string(q=q, period_date=period_date, status=status, file_type=file_type, page=1),
            "publish": "/admin/bills?view=publish",
        },
        "customers": customers,
        "publish_error": publish_error,
        "upload_error": upload_error,
        "form": form or {},
        "lines": lines or [],
        "open_drawer": open_drawer,
        "page_url": page_url,
        "page_size": ADMIN_PAGE_SIZE,
        "admin_nav": "bills",
    }


@router.get("/bills")
def admin_bills(
    request: Request,
    q: str = "",
    period_date: str = "",
    status: str = "all",
    file_type: str = "all",
    view: str = "list",
    page: int = 1,
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    return _render(
        request,
        "admin/bills.html",
        user,
        _bills_context(conn, user, request, q=q, period_date=period_date, status=status, file_type=file_type, view=view, page=page),
    )


# New uploads archive only the original file; historical bill_lines remain readable.


@router.post("/bills/publish")
def publish_bill(
    request: Request,
    customer_id: str = Form(""),
    period_start: str = Form(""),
    period_end: str = Form(""),
    bill_date: str = Form(""),
    amount: str = Form(""),
    currency: str = Form(""),
    display_title: str = Form(""),
    bill_no: str = Form(""),
    notes: str = Form(""),
    csrf_token: str = Form(""),
    bill_file: Optional[UploadFile] = File(None),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    total_minor = _parse_minor(amount) if amount.strip() else None
    currency_value = (currency or "").strip().upper() or None
    form = {
        "customer_id": customer_id,
        "period_start": period_start,
        "period_end": period_end,
        "bill_date": bill_date,
        "amount": amount,
        "currency": currency_value or "",
        "display_title": display_title,
        "bill_no": bill_no.strip(),
        "notes": notes,
    }
    errors = []

    customer = None
    if not customer_id.isdigit():
        errors.append(_t(request, "admin.msg.select_customer"))
    else:
        customer = conn.execute(
            "SELECT * FROM customers WHERE id = %s", (int(customer_id),)
        ).fetchone()
        if customer is None:
            errors.append(_t(request, "admin.msg.select_valid_customer"))
        elif not web.can_access_customer(conn, user, customer["id"]):
            errors.append(_t(request, "admin.msg.customer_forbidden"))
        elif not customer["is_active"] or customer["deleted_at"] is not None:
            errors.append(_t(request, "admin.msg.customer_inactive"))

    start = _parse_date(period_start)
    end = _parse_date(period_end)
    if start and not end:
        end = start
    elif end and not start:
        start = end
    issued = _parse_date(bill_date) if bill_date.strip() else fmt.today_in_business_tz()
    if not start:
        errors.append(_t(request, "admin.msg.period_start"))
    if not end:
        errors.append(_t(request, "admin.msg.period_end"))
    if start and end and start > end:
        errors.append(_t(request, "admin.msg.period_order"))
    if not issued:
        errors.append(_t(request, "admin.msg.bill_date"))
    elif issued > fmt.today_in_business_tz():
        errors.append(_t(request, "admin.msg.bill_date_future"))

    if amount.strip() and total_minor is None:
        errors.append(_t(request, "admin.msg.amount"))
    if currency_value and currency_value not in ("CNY", "USD", "EUR"):
        errors.append(_t(request, "admin.msg.currency"))

    # A bill number typed in is used as is; otherwise the next number in the sequence is generated.
    bill_no_value = bill_no.strip()[:40]
    if bill_no_value and not re.fullmatch(r"[0-9]+", bill_no_value):
        errors.append(_t(request, "admin.msg.bill_no_invalid"))
    elif bill_no_value and conn.execute(
        "SELECT 1 FROM bills WHERE bill_no = %s", (bill_no_value,)
    ).fetchone():
        errors.append(_t(request, "admin.msg.bill_no_exists", no=bill_no_value))

    next_version = None
    if customer is not None and start and end:
        row = conn.execute(
            "SELECT MAX(version) AS v FROM bills"
            " WHERE customer_id = %s AND period_start = %s AND period_end = %s",
            (customer["id"], start, end),
        ).fetchone()
        max_version = int(row["v"] or 0)
        next_version = max_version + 1

    if bill_file is None or not (bill_file.filename or "").strip():
        errors.append(_t(request, "admin.msg.choose_file"))

    if errors:
        return _render(
            request,
            "admin/bills.html",
            user,
            _bills_context(
                conn,
                user,
                request,
                publish_error=" ".join(errors),
                form=form,
                open_drawer=True,
            ),
            status_code=400,
        )

    saved = None
    try:
        saved = storage.save_bill_file(bill_file, customer["customer_no"])
    except storage.UploadError as exc:
        return _render(
            request,
            "admin/bills.html",
            user,
            _bills_context(
                conn,
                user,
                request,
                upload_error=str(exc),
                form=form,
                open_drawer=True,
            ),
            status_code=400,
        )

    bill_id = str(uuid.uuid4())
    try:
        bill_no = bill_no_value or _next_bill_no(conn, issued)
        uploaded_at = now_iso()
        conn.execute(
            "INSERT INTO bills (id, bill_no, customer_id, period_start, period_end, bill_date, amount_minor,"
            " currency, version, status, file_key, file_sha256, file_size, original_filename, display_title,"
            " file_type, notes, created_by, created_at, published_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'published', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                bill_id,
                bill_no,
                customer["id"],
                start,
                end,
                issued,
                total_minor,
                currency_value,
                next_version,
                saved.file_key,
                saved.sha256,
                saved.size,
                saved.original_filename,
                display_title.strip()[:200] or saved.original_filename,
                saved.file_type,
                notes.strip()[:1000] or None,
                user["user_id"],
                uploaded_at,
                uploaded_at,
            ),
        )
        auth.log_audit(
            conn,
            user["user_id"],
            "publish_bill",
            "bill",
            bill_id,
            {
                "customer_no": customer["customer_no"],
                "period": "{} – {}".format(start, end),
                "version": next_version,
                "file_type": saved.file_type,
                "original_filename": saved.original_filename,
            },
            commit=False,
        )
        conn.commit()
    except psycopg.errors.UniqueViolation:
        conn.rollback()
        storage.discard(saved.file_key)
        return _render(
            request,
            "admin/bills.html",
            user,
            _bills_context(
                conn,
                user,
                request,
                publish_error=(
                    _t(request, "admin.msg.bill_no_exists", no=bill_no_value)
                    if bill_no_value
                    else _t(request, "admin.msg.concurrent")
                ),
                form=form,
                open_drawer=True,
            ),
            status_code=409,
        )
    except Exception:
        conn.rollback()
        storage.discard(saved.file_key)
        raise

    return web.redirect("/admin/bills?msg=published")


@router.post("/bills/{bill_id}/void")
def void_bill(
    bill_id: str,
    request: Request,
    reason: str = Form(""),
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    bill = conn.execute("SELECT * FROM bills WHERE id = %s", (bill_id,)).fetchone()
    if bill is None:
        raise HTTPException(status_code=404)
    if not web.can_access_customer(conn, user, bill["customer_id"]):
        raise HTTPException(status_code=404)
    if bill["status"] == "void":
        return web.redirect("/admin/bills?msg=voided")
    if len((reason or "").strip()) < 3:
        return web.redirect("/admin/bills?msg=void_reason")

    conn.execute(
        "UPDATE bills SET status = 'void', void_reason = %s, voided_at = %s WHERE id = %s",
        (reason.strip()[:500], now_iso(), bill_id),
    )
    auth.log_audit(
        conn,
        user["user_id"],
        "void_bill",
        "bill",
        bill_id,
        {"period": "{} – {}".format(bill["period_start"], bill["period_end"]), "reason": reason.strip()[:500]},
        commit=False,
    )
    conn.commit()
    return web.redirect("/admin/bills?msg=voided")


@router.post("/bills/{bill_id}/delete")
def delete_void_bill(
    bill_id: str,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")
    bill = conn.execute("SELECT * FROM bills WHERE id = %s", (bill_id,)).fetchone()
    if bill is None or bill["status"] != "void":
        raise HTTPException(status_code=404)
    if not web.can_access_customer(conn, user, bill["customer_id"]):
        raise HTTPException(status_code=404)
    is_owner = bill["created_by"] is not None and int(bill["created_by"]) == int(user["user_id"])
    if user["role"] != "admin" and not is_owner:
        raise HTTPException(status_code=404)

    conn.execute("DELETE FROM download_logs WHERE bill_id = %s", (bill_id,))
    conn.execute(
        "DELETE FROM audit_logs WHERE target_type = 'bill' AND target_id = %s", (bill_id,)
    )
    conn.execute("DELETE FROM bills WHERE id = %s AND status = 'void'", (bill_id,))
    conn.commit()
    deletion.discard_file_keys([bill["file_key"]])
    return web.redirect("/admin/bills?msg=bill_deleted")


# --------------------------------------------------------------- customers


def _customers_context(
    conn: Connection,
    user,
    error: Optional[str] = None,
    new_password: Optional[dict] = None,
    form: Optional[dict] = None,
    q: str = "",
    status: str = "all",
    board: str = "customers",
    view: str = "list",
    selected_customer_id: int = 0,
) -> dict:
    q = (q or "").strip()
    status = status if status in ("all", "active", "inactive") else "all"
    board = board if board in ("customers", "accounts") else "customers"
    view = view if view in ("list", "create") else "list"
    if user["role"] != "admin" and board == "customers" and view == "create":
        view = "list"
    scope = web.customer_scope(conn, user)
    needle = "%{}%".format(q.lower())

    customer_where = ["c.deleted_at IS NULL"]
    customer_params: list = []
    user_where = ["u.role = 'customer'", "u.deleted_at IS NULL"]
    user_params: list = []
    if scope is not None:
        customer_where.append("c.id = ANY(%s)")
        customer_params.append(scope)
        user_where.append("u.customer_id = ANY(%s)")
        user_params.append(scope)
    if q:
        customer_where.append(
            "(lower(c.customer_no) LIKE %s OR lower(c.name) LIKE %s"
            " OR EXISTS (SELECT 1 FROM users uq WHERE uq.customer_id = c.id"
            " AND uq.deleted_at IS NULL AND lower(uq.email) LIKE %s))"
        )
        customer_params.extend([needle, needle, needle])
        user_where.append(
            "(lower(u.email) LIKE %s OR lower(c.customer_no) LIKE %s OR lower(c.name) LIKE %s)"
        )
        user_params.extend([needle, needle, needle])
    if status != "all":
        active = 1 if status == "active" else 0
        customer_where.append("c.is_active = %s")
        customer_params.append(active)
        user_where.append("u.is_active = %s")
        user_params.append(active)

    customers = conn.execute(
        "SELECT c.*,"
        "  (SELECT COUNT(*) FROM users u WHERE u.customer_id = c.id AND u.role = 'customer'"
        "    AND u.deleted_at IS NULL) AS user_count,"
        "  (SELECT COUNT(*) FROM bills b WHERE b.customer_id = c.id AND b.status = 'published') AS bill_count,"
        "  (SELECT COUNT(*) FROM bills b WHERE b.customer_id = c.id AND b.status = 'void') AS void_count"
        " FROM customers c WHERE " + " AND ".join(customer_where) + " ORDER BY c.customer_no",
        customer_params,
    ).fetchall()
    users = conn.execute(
        "SELECT u.*, c.customer_no, c.name AS customer_name"
        " FROM users u LEFT JOIN customers c ON c.id = u.customer_id"
        " WHERE " + " AND ".join(user_where) + " ORDER BY c.customer_no, u.email",
        user_params,
    ).fetchall()

    option_where = "deleted_at IS NULL AND is_active = 1"
    option_params: list = []
    if scope is not None:
        option_where += " AND id = ANY(%s)"
        option_params.append(scope)
    customer_options = conn.execute(
        "SELECT id, customer_no, name FROM customers WHERE " + option_where + " ORDER BY customer_no",
        option_params,
    ).fetchall()
    return {
        "customers": customers,
        "users": users,
        "customer_options": customer_options,
        "q": q,
        "status": status,
        "error": error,
        "new_password": new_password,
        "form": form or ({"customer_id": str(selected_customer_id)} if board == "accounts" and view == "create" else {}),
        "is_super": user["role"] == "admin",
        "board": board,
        "view": view,
        "board_urls": {
            "customers": "/admin/customers?board=customers&view=list",
            "accounts": "/admin/customers?board=accounts&view=list",
        },
        "view_urls": {
            "list": "/admin/customers?" + web.query_string(board=board, view="list", q=q, status=status),
            "create": "/admin/customers?" + web.query_string(board=board, view="create"),
        },
        "admin_nav": "customers",
    }


@router.get("/customers")
def admin_customers(request: Request, q: str = "", status: str = "all", board: str = "customers", view: str = "list", customer_id: int = 0, conn: Connection = Depends(get_db)):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    return _render(request, "admin/customers.html", user, _customers_context(conn, user, q=q, status=status, board=board, view=view, selected_customer_id=customer_id))


@router.post("/customers")
def create_customer(
    request: Request,
    customer_no: str = Form(""),
    name: str = Form(""),
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    customer_no = customer_no.strip().upper()
    name = name.strip()
    errors = []
    if not storage.validate_customer_no(customer_no):
        errors.append(_t(request, "admin.msg.customer_no"))
    if len(name) < 2:
        errors.append(_t(request, "admin.msg.customer_name"))
    if errors:
        return _render(
            request,
            "admin/customers.html",
            user,
            _customers_context(conn, user, error=" ".join(errors), form={"customer_no": customer_no, "name": name}, board="customers", view="create"),
            status_code=400,
        )

    try:
        new_customer_id = conn.execute(
            "INSERT INTO customers (customer_no, name, is_active, created_at) VALUES (%s, %s, 1, %s) RETURNING id",
            (customer_no, name[:200], now_iso()),
        ).fetchone()["id"]
        conn.commit()
    except psycopg.errors.UniqueViolation:
        conn.rollback()
        return _render(
            request,
            "admin/customers.html",
            user,
            _customers_context(
                conn,
                user,
                error=_t(request, "admin.msg.customer_exists", no=customer_no),
                form={"customer_no": customer_no, "name": name},
                board="customers", view="create",
            ),
            status_code=400,
        )

    auth.log_audit(conn, user["user_id"], "create_customer", "customer", customer_no, {"name": name})
    return web.redirect("/admin/customers?msg=customer_created&board=accounts&view=create&customer_id={}".format(new_customer_id))


@router.post("/customers/{customer_id}/toggle")
def toggle_customer(
    customer_id: int,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    customer = conn.execute(
        "SELECT * FROM customers WHERE id = %s AND deleted_at IS NULL", (customer_id,)
    ).fetchone()
    if customer is None:
        raise HTTPException(status_code=404)
    new_state = 0 if customer["is_active"] else 1
    conn.execute("UPDATE customers SET is_active = %s WHERE id = %s", (new_state, customer_id))
    if not new_state:
        conn.execute(
            "DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE customer_id = %s)",
            (customer_id,),
        )
    conn.commit()
    auth.log_audit(
        conn,
        user["user_id"],
        "activate_customer" if new_state else "deactivate_customer",
        "customer",
        customer["customer_no"],
    )
    return web.redirect("/admin/customers?msg=customer_updated")


@router.post("/customers/{customer_id}/delete")
def delete_customer(
    customer_id: int,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")
    customer = conn.execute(
        "SELECT * FROM customers WHERE id = %s AND deleted_at IS NULL", (customer_id,)
    ).fetchone()
    if customer is None:
        raise HTTPException(status_code=404)

    file_keys = deletion.purge_customer(conn, customer_id)
    conn.commit()
    deletion.discard_file_keys(file_keys)
    return web.redirect("/admin/customers?msg=customer_deleted&board=customers&view=list")


@router.post("/users")
def create_customer_user(
    request: Request,
    email: str = Form(""),
    email_suffix: Optional[str] = Form(None),
    customer_id: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    raw_account = email.strip().lower()
    email_norm = _normalize_account(raw_account, email_suffix)
    form = {"email": raw_account, "email_suffix": email_suffix, "customer_id": customer_id}
    errors = []
    if not ACCOUNT_RE.match(email_norm):
        errors.append(_t(request, "admin.msg.email"))
    if len(password) < 8:
        errors.append(_t(request, "admin.msg.password"))
    customer = None
    if not customer_id.isdigit():
        errors.append(_t(request, "admin.msg.select_customer"))
    else:
        customer = conn.execute(
            "SELECT * FROM customers WHERE id = %s", (int(customer_id),)
        ).fetchone()
        if customer is None:
            errors.append(_t(request, "admin.msg.select_valid_customer"))
        elif not web.can_access_customer(conn, user, customer["id"]):
            errors.append(_t(request, "admin.msg.customer_forbidden"))
        elif not customer["is_active"] or customer["deleted_at"] is not None:
            errors.append(_t(request, "admin.msg.active_customer"))
    if errors:
        return _render(
            request,
            "admin/customers.html",
            user,
            _customers_context(conn, user, error=" ".join(errors), form=form, board="accounts", view="create"),
            status_code=400,
        )

    try:
        conn.execute(
            "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
            " VALUES (%s, %s, 'customer', %s, 1, %s)",
            (email_norm, hash_password(password), customer["id"], now_iso()),
        )
        conn.commit()
    except psycopg.errors.UniqueViolation:
        conn.rollback()
        return _render(
            request,
            "admin/customers.html",
            user,
            _customers_context(
                conn, user, error=_t(request, "admin.msg.account_exists"), form=form
            ),
            status_code=400,
        )

    auth.log_audit(
        conn,
        user["user_id"],
        "create_user",
        "user",
        email_norm,
        {"customer_no": customer["customer_no"]},
    )
    return web.redirect("/admin/customers?msg=user_created&board=accounts&view=list")


@router.post("/users/{target_user_id}/reset-password")
def reset_password(
    target_user_id: int,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    target = conn.execute("SELECT * FROM users WHERE id = %s AND deleted_at IS NULL", (target_user_id,)).fetchone()
    if target is None:
        raise HTTPException(status_code=404)
    if target["role"] != "customer":
        if not (user["role"] == "admin" and target["id"] == user["user_id"]):
            raise HTTPException(status_code=404)
    elif not web.can_access_customer(conn, user, target["customer_id"]):
        raise HTTPException(status_code=404)

    temporary = secrets.token_urlsafe(9)
    conn.execute(
        "UPDATE users SET password_hash = %s WHERE id = %s", (hash_password(temporary), target_user_id)
    )
    auth.revoke_user_sessions(conn, target_user_id, commit=False)
    auth.log_audit(
        conn, user["user_id"], "reset_password", "user", target["email"], commit=False
    )
    conn.commit()
    return _render(
        request,
        "admin/customers.html",
        user,
        _customers_context(
            conn,
            user,
            new_password={"email": target["email"], "password": temporary},
            board="accounts",
        ),
    )


@router.post("/users/{target_user_id}/toggle")
def toggle_user(
    target_user_id: int,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    target = conn.execute("SELECT * FROM users WHERE id = %s AND deleted_at IS NULL", (target_user_id,)).fetchone()
    if target is None or target["role"] != "customer":
        raise HTTPException(status_code=404)
    if not web.can_access_customer(conn, user, target["customer_id"]):
        raise HTTPException(status_code=404)

    new_state = 0 if target["is_active"] else 1
    conn.execute("UPDATE users SET is_active = %s WHERE id = %s", (new_state, target_user_id))
    conn.commit()
    if not new_state:
        auth.revoke_user_sessions(conn, target_user_id)
    auth.log_audit(
        conn,
        user["user_id"],
        "activate_user" if new_state else "deactivate_user",
        "user",
        target["email"],
    )
    return web.redirect("/admin/customers?msg=user_updated&board=accounts&view=list")


@router.post("/users/{target_user_id}/delete")
def delete_customer_user(
    target_user_id: int,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")
    target = conn.execute(
        "SELECT * FROM users WHERE id = %s AND role = 'customer' AND deleted_at IS NULL",
        (target_user_id,),
    ).fetchone()
    if target is None:
        raise HTTPException(status_code=404)

    file_keys = deletion.purge_user(conn, target_user_id)
    conn.commit()
    deletion.discard_file_keys(file_keys)
    return web.redirect("/admin/customers?msg=user_deleted&board=accounts&view=list")


# -------------------------------------------------------------------- logs


@router.get("/audit")
def admin_audit(
    request: Request,
    days: str = "30",
    view: str = "downloads",
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response

    days_value = int(days) if days in ("30", "90") else 0
    view = view if view in ("downloads", "audit") else "downloads"
    since = None
    if days_value:
        since = (datetime.now(timezone.utc) - timedelta(days=days_value)).isoformat(timespec="seconds")

    scope = web.customer_scope(conn, user)
    conditions = []
    params = []
    if since:
        conditions.append("d.created_at >= %s")
        params.append(since)
    if scope is not None:
        conditions.append("b.customer_id = ANY(%s)")
        params.append(scope)
        conditions.append("(d.user_id = %s OR u.role = 'customer')")
        params.append(user["user_id"])
    clause = " WHERE " + " AND ".join(conditions) if conditions else ""
    downloads = conn.execute(
        "SELECT d.*, u.email, b.period_start, b.period_end, c.customer_no"
        "  FROM download_logs d"
        "  JOIN users u ON u.id = d.user_id"
        "  JOIN bills b ON b.id = d.bill_id"
        "  JOIN customers c ON c.id = b.customer_id"
        + clause
        + " ORDER BY d.id DESC LIMIT 200",
        params,
    ).fetchall()

    audit_select = (
        "SELECT a.*, u.email, b.bill_no, b.period_start, b.period_end,"
        " c.customer_no, c.name AS customer_name"
        " FROM audit_logs a LEFT JOIN users u ON u.id = a.actor_user_id"
        " LEFT JOIN bills b ON a.target_type = 'bill' AND a.target_id = b.id"
        " LEFT JOIN customers c ON (a.target_type = 'customer' AND a.target_id = c.customer_no)"
        " OR (b.customer_id = c.id)"
    )
    if user["role"] == "admin":
        audits = conn.execute(
            audit_select + " ORDER BY a.id DESC LIMIT 200"
        ).fetchall()
    else:
        audits = conn.execute(
            audit_select + " WHERE a.actor_user_id = %s ORDER BY a.id DESC LIMIT 200",
            (user["user_id"],),
        ).fetchall()

    return _render(
        request,
        "admin/audit.html",
        user,
        {
            "downloads": downloads,
            "audits": audits,
            "show_audit": True,
            "view": view,
            "view_urls": {
                "downloads": "/admin/audit?days={}&view=downloads".format(days_value or "all"),
                "audit": "/admin/audit?days={}&view=audit".format(days_value or "all"),
            },
            "days": str(days_value or "all"),
            "admin_nav": "audit",
        },
    )


# --------------------------------------------------------------- operators


def _operators_context(
    conn: Connection,
    user,
    error: Optional[str] = None,
    new_password: Optional[dict] = None,
    form: Optional[dict] = None,
    selected: Optional[list] = None,
    q: str = "",
    status: str = "all",
    view: str = "list",
) -> dict:
    q = (q or "").strip()
    status = status if status in ("all", "active", "inactive") else "all"
    view = view if view in ("list", "create") else "list"
    conditions = ["u.role = 'operator'", "u.deleted_at IS NULL"]
    params: list = []
    if q:
        conditions.append("lower(u.email) LIKE %s")
        params.append("%{}%".format(q.lower()))
    if status != "all":
        conditions.append("u.is_active = %s")
        params.append(1 if status == "active" else 0)
    operators = conn.execute(
        "SELECT u.*,"
        "  (SELECT COUNT(*) FROM operator_customers oc WHERE oc.user_id = u.id) AS customer_count"
        " FROM users u WHERE " + " AND ".join(conditions) + " ORDER BY u.email",
        params,
    ).fetchall()
    rows = conn.execute(
        "SELECT oc.user_id, oc.customer_id, c.customer_no, c.name"
        "  FROM operator_customers oc JOIN customers c ON c.id = oc.customer_id"
        " WHERE c.deleted_at IS NULL ORDER BY c.customer_no"
    ).fetchall()
    assignments: dict = {}
    assigned_ids: dict = {}
    for row in rows:
        assignments.setdefault(row["user_id"], []).append(row)
        assigned_ids.setdefault(row["user_id"], set()).add(int(row["customer_id"]))
    customers = conn.execute(
        "SELECT id, customer_no, name FROM customers WHERE is_active = 1 AND deleted_at IS NULL ORDER BY customer_no"
    ).fetchall()
    return {
        "operators": operators,
        "assignments": assignments,
        "assigned_ids": assigned_ids,
        "customers": customers,
        "error": error,
        "new_password": new_password,
        "form": form or {},
        "selected": set(selected or []),
        "q": q,
        "status": status,
        "view": view,
        "view_urls": {
            "list": "/admin/operators?" + web.query_string(q=q, status=status),
            "create": "/admin/operators?view=create",
        },
        "admin_nav": "operators",
    }


def _validate_operator_customers(conn: Connection, request: Request, customer_ids):
    ids = sorted({int(value) for value in customer_ids if str(value).isdigit()})
    if not ids:
        return [], _t(request, "admin.msg.operator_customers")
    rows = conn.execute(
        "SELECT id FROM customers WHERE id = ANY(%s) AND is_active = 1 AND deleted_at IS NULL", (ids,)
    ).fetchall()
    valid = [int(row["id"]) for row in rows]
    if len(valid) != len(ids):
        return valid, _t(request, "admin.msg.invalid_customers")
    return valid, None


@router.get("/operators")
def admin_operators(request: Request, q: str = "", status: str = "all", view: str = "list", conn: Connection = Depends(get_db)):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    return _render(request, "admin/operators.html", user, _operators_context(conn, user, q=q, status=status, view=view))


@router.post("/operators")
def create_operator(
    request: Request,
    email: str = Form(""),
    email_suffix: Optional[str] = Form(None),
    password: str = Form(""),
    customer_ids: List[int] = Form([]),
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    raw_account = email.strip().lower()
    email_norm = _normalize_account(raw_account, email_suffix)
    errors = []
    if not ACCOUNT_RE.match(email_norm):
        errors.append(_t(request, "admin.msg.email"))
    if len(password) < 8:
        errors.append(_t(request, "admin.msg.password"))
    valid_ids, scope_error = _validate_operator_customers(conn, request, customer_ids)
    if scope_error:
        errors.append(scope_error)
    form = {"email": raw_account, "email_suffix": email_suffix, "customer_ids": sorted({int(v) for v in customer_ids})}
    if errors:
        return _render(
            request,
            "admin/operators.html",
            user,
            _operators_context(conn, user, error=" ".join(errors), form=form, selected=valid_ids or form["customer_ids"], view="create"),
            status_code=400,
        )

    try:
        operator_id = conn.execute(
            "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
            " VALUES (%s, %s, 'operator', NULL, 1, %s) RETURNING id",
            (email_norm, hash_password(password), now_iso()),
        ).fetchone()["id"]
        for customer_id in valid_ids:
            conn.execute(
                "INSERT INTO operator_customers (user_id, customer_id) VALUES (%s, %s)",
                (operator_id, customer_id),
            )
        conn.commit()
    except psycopg.errors.UniqueViolation:
        conn.rollback()
        return _render(
            request,
            "admin/operators.html",
            user,
            _operators_context(
                conn,
                user,
                error=_t(request, "admin.msg.account_exists"),
                form=form,
                selected=valid_ids,
                view="create",
            ),
            status_code=400,
        )

    auth.log_audit(
        conn,
        user["user_id"],
        "create_operator",
        "user",
        email_norm,
        {"customer_ids": valid_ids},
    )
    return web.redirect("/admin/operators?msg=operator_created&view=list")


@router.post("/operators/{operator_id}/access")
def update_operator_access(
    operator_id: int,
    request: Request,
    customer_ids: List[int] = Form([]),
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    target = conn.execute("SELECT * FROM users WHERE id = %s AND deleted_at IS NULL", (operator_id,)).fetchone()
    if target is None or target["role"] != "operator":
        raise HTTPException(status_code=404)

    valid_ids, scope_error = _validate_operator_customers(conn, request, customer_ids)
    if scope_error:
        return _render(
            request,
            "admin/operators.html",
            user,
            _operators_context(conn, user, error=scope_error, selected=valid_ids),
            status_code=400,
        )

    conn.execute("DELETE FROM operator_customers WHERE user_id = %s", (operator_id,))
    for customer_id in valid_ids:
        conn.execute(
            "INSERT INTO operator_customers (user_id, customer_id) VALUES (%s, %s)",
            (operator_id, customer_id),
        )
    conn.commit()
    auth.log_audit(
        conn,
        user["user_id"],
        "update_operator_access",
        "user",
        target["email"],
        {"customer_ids": valid_ids},
    )
    return web.redirect("/admin/operators?msg=operator_updated")


@router.post("/operators/{operator_id}/toggle")
def toggle_operator(
    operator_id: int,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    target = conn.execute("SELECT * FROM users WHERE id = %s AND deleted_at IS NULL", (operator_id,)).fetchone()
    if target is None or target["role"] != "operator":
        raise HTTPException(status_code=404)

    new_state = 0 if target["is_active"] else 1
    conn.execute("UPDATE users SET is_active = %s WHERE id = %s", (new_state, operator_id))
    conn.commit()
    if not new_state:
        auth.revoke_user_sessions(conn, operator_id)
    auth.log_audit(
        conn,
        user["user_id"],
        "activate_operator" if new_state else "deactivate_operator",
        "user",
        target["email"],
    )
    return web.redirect("/admin/operators?msg=operator_updated")


@router.post("/operators/{operator_id}/delete")
def delete_operator(
    operator_id: int,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")
    target = conn.execute(
        "SELECT * FROM users WHERE id = %s AND role = 'operator' AND deleted_at IS NULL",
        (operator_id,),
    ).fetchone()
    if target is None:
        raise HTTPException(status_code=404)

    file_keys = deletion.purge_user(conn, operator_id)
    conn.commit()
    deletion.discard_file_keys(file_keys)
    return web.redirect("/admin/operators?msg=operator_deleted&view=list")


@router.post("/operators/{operator_id}/reset-password")
def reset_operator_password(
    operator_id: int,
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    target = conn.execute("SELECT * FROM users WHERE id = %s AND deleted_at IS NULL", (operator_id,)).fetchone()
    if target is None or target["role"] != "operator":
        raise HTTPException(status_code=404)

    temporary = secrets.token_urlsafe(9)
    conn.execute(
        "UPDATE users SET password_hash = %s WHERE id = %s",
        (hash_password(temporary), operator_id),
    )
    auth.revoke_user_sessions(conn, operator_id, commit=False)
    auth.log_audit(
        conn, user["user_id"], "reset_password", "user", target["email"], commit=False
    )
    conn.commit()
    return _render(
        request,
        "admin/operators.html",
        user,
        _operators_context(
            conn,
            user,
            new_password={"email": target["email"], "password": temporary},
        ),
    )
