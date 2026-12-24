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

from . import auth, config, i18n, storage, web
from . import formatting as fmt
from .db import Connection, get_db, now_iso
from .security import hash_password, verify_password

router = APIRouter(prefix="/admin")
ADMIN_PAGE_SIZE = 25

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
AMOUNT_RE = re.compile(r"^-?\d{1,12}(\.\d{1,2})?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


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

    user = conn.execute("SELECT * FROM users WHERE email = %s", (email_norm,)).fetchone()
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
    bill_date: str = "",
    status: str = "all",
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
            " OR lower(b.bill_no) LIKE %s OR b.period_end LIKE %s)"
        )
        needle = "%{}%".format(q.lower())
        params.extend([needle, needle, needle, "%{}%".format(q)])
    if _parse_date(bill_date):
        where.append("b.bill_date = %s")
        params.append(bill_date)
    if status in ("published", "void"):
        where.append("b.status = %s")
        params.append(status)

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
            "SELECT id, customer_no, name FROM customers WHERE is_active = 1 ORDER BY customer_no"
        ).fetchall()
    else:
        customers = conn.execute(
            "SELECT id, customer_no, name FROM customers"
            " WHERE is_active = 1 AND id = ANY(%s) ORDER BY customer_no",
            (scope,),
        ).fetchall()

    def page_url(target_page: int) -> str:
        return "/admin/bills?" + web.query_string(q=q, bill_date=bill_date, status=status, page=target_page)

    return {
        "bills": bills,
        "total": total,
        "page": page,
        "pages": pages,
        "q": q,
        "bill_date": bill_date,
        "status": status,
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
    bill_date: str = "",
    status: str = "all",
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
        _bills_context(conn, user, request, q=q, bill_date=bill_date, status=status, page=page),
    )


def _collect_lines(
    request: Request,
    descriptions: List[str],
    skus: List[str],
    quantities: List[str],
    countries: List[str],
    shippings: List[str],
    amounts: List[str],
):
    lines = []
    errors = []

    def pick(values: List[str], index: int) -> str:
        return values[index] if index < len(values) else ""

    for index in range(len(descriptions)):
        description = (pick(descriptions, index) or "").strip()
        if not description:
            continue
        amount_minor = _parse_minor(pick(amounts, index))
        if amount_minor is None:
            errors.append(_t(request, "admin.msg.line_amount", n=index + 1))
            continue
        quantity_raw = (pick(quantities, index) or "").strip()
        quantity = None
        if quantity_raw:
            try:
                quantity = int(quantity_raw)
            except ValueError:
                errors.append(_t(request, "admin.msg.line_qty", n=index + 1))
                continue
        shipping_raw = (pick(shippings, index) or "").strip()
        shipping_minor = None
        if shipping_raw:
            shipping_minor = _parse_minor(shipping_raw)
            if shipping_minor is None:
                errors.append(_t(request, "admin.msg.line_shipping", n=index + 1))
                continue
        lines.append(
            {
                "description": description[:300],
                "sku": (pick(skus, index) or "").strip()[:64] or None,
                "quantity": quantity,
                "country": (pick(countries, index) or "").strip()[:64] or None,
                "shipping_minor": shipping_minor,
                "amount_minor": amount_minor,
            }
        )
    return lines, errors


@router.post("/bills/publish")
async def publish_bill(
    request: Request,
    customer_id: str = Form(""),
    period_start: str = Form(""),
    period_end: str = Form(""),
    bill_date: str = Form(""),
    amount: str = Form(""),
    currency: str = Form(config.DEFAULT_CURRENCY),
    version: str = Form(""),
    notes: str = Form(""),
    csrf_token: str = Form(""),
    pdf: Optional[UploadFile] = File(None),
    line_description: List[str] = Form([]),
    line_sku: List[str] = Form([]),
    line_quantity: List[str] = Form([]),
    line_country: List[str] = Form([]),
    line_shipping: List[str] = Form([]),
    line_amount: List[str] = Form([]),
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")

    total_minor = _parse_minor(amount)
    lines, line_errors = _collect_lines(
        request,
        line_description,
        line_sku,
        line_quantity,
        line_country,
        line_shipping,
        line_amount,
    )
    form = {
        "customer_id": customer_id,
        "period_start": period_start,
        "period_end": period_end,
        "bill_date": bill_date or fmt.today_in_business_tz(),
        "amount": amount,
        "currency": (currency or config.DEFAULT_CURRENCY).upper(),
        "version": version,
        "notes": notes,
    }
    errors = list(line_errors)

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
        elif not customer["is_active"]:
            errors.append(_t(request, "admin.msg.customer_inactive"))

    start = _parse_date(period_start)
    end = _parse_date(period_end)
    issued = _parse_date(bill_date)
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

    if total_minor is None:
        errors.append(_t(request, "admin.msg.amount"))
    elif total_minor <= 0:
        errors.append(_t(request, "admin.msg.amount_positive"))

    if not CURRENCY_RE.match((currency or "").strip().upper()):
        errors.append(_t(request, "admin.msg.currency"))

    if lines and total_minor is not None:
        difference = sum(line["amount_minor"] for line in lines) - total_minor
        if difference != 0:
            errors.append(
                _t(
                    request,
                    "admin.msg.line_total",
                    sum=fmt.money_plain(sum(line["amount_minor"] for line in lines)),
                    total=fmt.money_plain(total_minor),
                    diff=fmt.money_plain(difference),
                )
            )

    next_version = None
    if customer is not None and start and end:
        row = conn.execute(
            "SELECT MAX(version) AS v FROM bills"
            " WHERE customer_id = %s AND period_start = %s AND period_end = %s",
            (customer["id"], start, end),
        ).fetchone()
        max_version = int(row["v"] or 0)
        next_version = max_version + 1
        if version.strip():
            if not version.strip().isdigit():
                errors.append(_t(request, "admin.msg.version_number"))
            else:
                manual = int(version.strip())
                if manual <= max_version:
                    errors.append(
                        _t(
                            request,
                            "admin.msg.version_conflict",
                            v=manual,
                            next=next_version,
                        )
                    )
                else:
                    next_version = manual

    if pdf is None or not (pdf.filename or "").strip():
        errors.append(_t(request, "admin.msg.choose_pdf"))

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
                lines=[
                    {
                        "description": d,
                        "sku": s,
                        "quantity": q,
                        "country": c,
                        "shipping": sh,
                        "amount": a,
                    }
                    for d, s, q, c, sh, a in zip(
                        line_description,
                        line_sku + [""] * len(line_description),
                        line_quantity + [""] * len(line_description),
                        line_country + [""] * len(line_description),
                        line_shipping + [""] * len(line_description),
                        line_amount + [""] * len(line_description),
                    )
                ],
                open_drawer=True,
            ),
            status_code=400,
        )

    saved = None
    try:
        saved = await storage.save_pdf(pdf, customer["customer_no"])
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
    bill_no = _next_bill_no(conn, issued)
    try:
        conn.execute(
            "INSERT INTO bills (id, bill_no, customer_id, period_start, period_end, bill_date, amount_minor,"
            " currency, version, status, file_key, file_sha256, file_size, original_filename, notes,"
            " created_by, created_at, published_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'published', %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                bill_id,
                bill_no,
                customer["id"],
                start,
                end,
                issued,
                total_minor,
                (currency or "").strip().upper(),
                next_version,
                saved.file_key,
                saved.sha256,
                saved.size,
                saved.original_filename,
                notes.strip()[:1000] or None,
                user["user_id"],
                now_iso(),
                now_iso(),
            ),
        )
        for index, line in enumerate(lines, start=1):
            conn.execute(
                "INSERT INTO bill_lines (bill_id, line_no, description, sku, quantity, country,"
                " shipping_minor, amount_minor) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    bill_id,
                    index,
                    line["description"],
                    line["sku"],
                    line["quantity"],
                    line["country"],
                    line["shipping_minor"],
                    line["amount_minor"],
                ),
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
                publish_error=_t(request, "admin.msg.concurrent"),
                form=form,
                open_drawer=True,
            ),
            status_code=409,
        )
    except Exception:
        conn.rollback()
        storage.discard(saved.file_key)
        raise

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
            "amount": fmt.money(total_minor, currency),
        },
    )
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
    conn.commit()
    auth.log_audit(
        conn,
        user["user_id"],
        "void_bill",
        "bill",
        bill_id,
        {"period": "{} – {}".format(bill["period_start"], bill["period_end"]), "reason": reason.strip()[:500]},
    )
    return web.redirect("/admin/bills?msg=voided")


# --------------------------------------------------------------- customers


def _customers_context(
    conn: Connection,
    user,
    error: Optional[str] = None,
    new_password: Optional[dict] = None,
    form: Optional[dict] = None,
) -> dict:
    scope = web.customer_scope(conn, user)
    if scope is None:
        customers = conn.execute(
            "SELECT c.*,"
            "  (SELECT COUNT(*) FROM users u WHERE u.customer_id = c.id AND u.role = 'customer') AS user_count,"
            "  (SELECT COUNT(*) FROM bills b WHERE b.customer_id = c.id AND b.status = 'published') AS bill_count"
            " FROM customers c ORDER BY c.customer_no"
        ).fetchall()
        users = conn.execute(
            "SELECT u.*, c.customer_no, c.name AS customer_name"
            " FROM users u LEFT JOIN customers c ON c.id = u.customer_id"
            " WHERE u.role = 'customer'"
            " ORDER BY c.customer_no, u.email"
        ).fetchall()
    else:
        customers = conn.execute(
            "SELECT c.*,"
            "  (SELECT COUNT(*) FROM users u WHERE u.customer_id = c.id AND u.role = 'customer') AS user_count,"
            "  (SELECT COUNT(*) FROM bills b WHERE b.customer_id = c.id AND b.status = 'published') AS bill_count"
            " FROM customers c WHERE c.id = ANY(%s) ORDER BY c.customer_no",
            (scope,),
        ).fetchall()
        users = conn.execute(
            "SELECT u.*, c.customer_no, c.name AS customer_name"
            " FROM users u LEFT JOIN customers c ON c.id = u.customer_id"
            " WHERE u.role = 'customer' AND u.customer_id = ANY(%s)"
            " ORDER BY c.customer_no, u.email",
            (scope,),
        ).fetchall()
    return {
        "customers": customers,
        "users": users,
        "error": error,
        "new_password": new_password,
        "form": form or {},
        "is_super": user["role"] == "admin",
        "admin_nav": "customers",
    }


@router.get("/customers")
def admin_customers(request: Request, conn: Connection = Depends(get_db)):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response
    return _render(request, "admin/customers.html", user, _customers_context(conn, user))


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
            _customers_context(conn, user, error=" ".join(errors), form={"customer_no": customer_no, "name": name}),
            status_code=400,
        )

    try:
        conn.execute(
            "INSERT INTO customers (customer_no, name, is_active, created_at) VALUES (%s, %s, 1, %s)",
            (customer_no, name[:200], now_iso()),
        )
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
            ),
            status_code=400,
        )

    auth.log_audit(conn, user["user_id"], "create_customer", "customer", customer_no, {"name": name})
    return web.redirect("/admin/customers?msg=customer_created")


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

    customer = conn.execute("SELECT * FROM customers WHERE id = %s", (customer_id,)).fetchone()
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


@router.post("/users")
def create_customer_user(
    request: Request,
    email: str = Form(""),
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

    email_norm = email.strip().lower()
    form = {"email": email_norm, "customer_id": customer_id}
    errors = []
    if not EMAIL_RE.match(email_norm):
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
        elif not customer["is_active"]:
            errors.append(_t(request, "admin.msg.active_customer"))
    if errors:
        return _render(
            request,
            "admin/customers.html",
            user,
            _customers_context(conn, user, error=" ".join(errors), form=form),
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
    return web.redirect("/admin/customers?msg=user_created")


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

    target = conn.execute("SELECT * FROM users WHERE id = %s", (target_user_id,)).fetchone()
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
    conn.commit()
    auth.revoke_user_sessions(conn, target_user_id)
    auth.log_audit(conn, user["user_id"], "reset_password", "user", target["email"])
    return _render(
        request,
        "admin/customers.html",
        user,
        _customers_context(
            conn,
            user,
            new_password={"email": target["email"], "password": temporary},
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

    target = conn.execute("SELECT * FROM users WHERE id = %s", (target_user_id,)).fetchone()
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
    return web.redirect("/admin/customers?msg=user_updated")


# -------------------------------------------------------------------- logs


@router.get("/audit")
def admin_audit(
    request: Request,
    days: str = "30",
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.admin_guard(conn, request)
    if redirect_response:
        return redirect_response

    days_value = int(days) if days in ("30", "90") else 0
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

    audits = []
    if user["role"] == "admin":
        audits = conn.execute(
            "SELECT a.*, u.email FROM audit_logs a LEFT JOIN users u ON u.id = a.actor_user_id"
            " ORDER BY a.id DESC LIMIT 200"
        ).fetchall()

    return _render(
        request,
        "admin/audit.html",
        user,
        {
            "downloads": downloads,
            "audits": audits,
            "show_audit": user["role"] == "admin",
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
) -> dict:
    operators = conn.execute(
        "SELECT u.*,"
        "  (SELECT COUNT(*) FROM operator_customers oc WHERE oc.user_id = u.id) AS customer_count"
        " FROM users u WHERE u.role = 'operator' ORDER BY u.email"
    ).fetchall()
    rows = conn.execute(
        "SELECT oc.user_id, oc.customer_id, c.customer_no, c.name"
        "  FROM operator_customers oc JOIN customers c ON c.id = oc.customer_id"
        " ORDER BY c.customer_no"
    ).fetchall()
    assignments: dict = {}
    assigned_ids: dict = {}
    for row in rows:
        assignments.setdefault(row["user_id"], []).append(row)
        assigned_ids.setdefault(row["user_id"], set()).add(int(row["customer_id"]))
    customers = conn.execute(
        "SELECT id, customer_no, name FROM customers WHERE is_active = 1 ORDER BY customer_no"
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
        "admin_nav": "operators",
    }


def _validate_operator_customers(conn: Connection, request: Request, customer_ids):
    ids = sorted({int(value) for value in customer_ids if str(value).isdigit()})
    if not ids:
        return [], _t(request, "admin.msg.operator_customers")
    rows = conn.execute(
        "SELECT id FROM customers WHERE id = ANY(%s) AND is_active = 1", (ids,)
    ).fetchall()
    valid = [int(row["id"]) for row in rows]
    if len(valid) != len(ids):
        return valid, _t(request, "admin.msg.invalid_customers")
    return valid, None


@router.get("/operators")
def admin_operators(request: Request, conn: Connection = Depends(get_db)):
    user, redirect_response = web.super_guard(conn, request)
    if redirect_response:
        return redirect_response
    return _render(request, "admin/operators.html", user, _operators_context(conn, user))


@router.post("/operators")
def create_operator(
    request: Request,
    email: str = Form(""),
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

    email_norm = email.strip().lower()
    errors = []
    if not EMAIL_RE.match(email_norm):
        errors.append(_t(request, "admin.msg.email"))
    if len(password) < 8:
        errors.append(_t(request, "admin.msg.password"))
    valid_ids, scope_error = _validate_operator_customers(conn, request, customer_ids)
    if scope_error:
        errors.append(scope_error)
    form = {"email": email_norm, "customer_ids": sorted({int(v) for v in customer_ids})}
    if errors:
        return _render(
            request,
            "admin/operators.html",
            user,
            _operators_context(conn, user, error=" ".join(errors), form=form, selected=valid_ids or form["customer_ids"]),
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
    return web.redirect("/admin/operators?msg=operator_created")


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

    target = conn.execute("SELECT * FROM users WHERE id = %s", (operator_id,)).fetchone()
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

    target = conn.execute("SELECT * FROM users WHERE id = %s", (operator_id,)).fetchone()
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

    target = conn.execute("SELECT * FROM users WHERE id = %s", (operator_id,)).fetchone()
    if target is None or target["role"] != "operator":
        raise HTTPException(status_code=404)

    temporary = secrets.token_urlsafe(9)
    conn.execute(
        "UPDATE users SET password_hash = %s WHERE id = %s",
        (hash_password(temporary), operator_id),
    )
    conn.commit()
    auth.revoke_user_sessions(conn, operator_id)
    auth.log_audit(conn, user["user_id"], "reset_password", "user", target["email"])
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
