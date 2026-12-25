"""Customer-facing application: login, billing center, bill detail and PDF streaming."""
from __future__ import annotations

import logging
import math
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from zipfile import BadZipFile

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from openpyxl.utils.exceptions import InvalidFileException
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from . import auth, config, deletion, i18n, spreadsheet, storage, web
from .admin import router as admin_router
from .db import Connection, close_pool, connect, get_db, init_schema, now_iso
from .security import verify_password

logger = logging.getLogger("billing")

STATIC_DIR = Path(__file__).resolve().parent / "static"
PAGE_SIZE = 10

def _startup() -> None:
    config.validate_config()
    config.BILL_STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        init_schema(conn)
        legacy_files = deletion.purge_legacy_soft_deleted(conn)
        conn.commit()
        deletion.discard_file_keys(legacy_files)
    finally:
        conn.close()
    if config.SECRET_KEY.startswith("dev-only"):
        logger.warning("SECRET_KEY is using the insecure development default; set it before deploying.")


@asynccontextmanager
async def lifespan(_: FastAPI):
    _startup()
    yield
    close_pool()


app = FastAPI(
    title="Globallyfulfill Billing Center",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
# The spreadsheet viewer ships as static scripts; compressing them keeps the first preview quick.
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.include_router(admin_router)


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


def _clear_session_cookie(response) -> None:
    response.delete_cookie(config.SESSION_COOKIE, path="/")


def _login_context(
    request: Request,
    error: Optional[str] = None,
    status_code: int = 200,
    email: str = "",
    csrf_token: str = "",
    retry_after: int = 0,
):
    return web.render(
        request,
        "login.html",
        {
            "next": web.safe_next(request.query_params.get("next")),
            "error": error,
            "email": email,
            "csrf_form": csrf_token,
            "error_status": status_code,
            "retry_after": retry_after,
        },
        status_code=status_code,
    )


# ---------------------------------------------------------------- auth pages


@app.get("/")
def index(request: Request, conn: Connection = Depends(get_db)):
    user = auth.current_user(conn, request)
    if user is None:
        return web.redirect("/login")
    return web.redirect("/admin/bills" if user["role"] in ("admin", "operator") else "/billing")


@app.post("/lang/{code}")
async def switch_language(code: str, request: Request):
    if code not in i18n.SUPPORTED:
        code = "en"
    if request.headers.get("x-lang-switch") == "1":
        response = Response(status_code=204)
    else:
        form = await request.form()
        target = web.safe_next(str(form.get("next") or ""), "/billing")
        response = web.redirect(target)
    response.set_cookie(
        i18n.LANG_COOKIE,
        code,
        max_age=365 * 24 * 3600,
        httponly=False,
        secure=config.COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return response


@app.get("/login")
def login_page(request: Request, conn: Connection = Depends(get_db)):
    user = auth.current_user(conn, request)
    if user is not None:
        return web.redirect("/admin/bills" if user["role"] in ("admin", "operator") else "/billing")
    token = auth.new_token(24)
    response = _login_context(request, csrf_token=token)
    auth.issue_csrf_cookie(response, token)
    return response


@app.post("/login")
def login_submit(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    next: str = Form("/billing"),
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    email_norm = email.strip().lower()
    target = web.safe_next(next)
    lang = i18n.lang_of(request)
    if not auth.double_submit_ok(request, csrf_token):
        token = request.cookies.get(config.CSRF_COOKIE, "")
        response = _login_context(
            request, i18n.translate(lang, "login.error_csrf"), 400, csrf_token=token
        )
        auth.issue_csrf_cookie(response, token)
        return response

    ip = auth.client_ip(request)
    wait = auth.login_rate_limited(conn, email_norm, ip)
    if wait:
        remaining = max(1, int(math.ceil(wait)))
        error = i18n.translate(
            lang, "login.rate_limit", time=i18n.duration(lang, remaining)
        )
        response = _login_context(
            request,
            error,
            429,
            csrf_token=request.cookies.get(config.CSRF_COOKIE, ""),
            retry_after=remaining,
        )
        response.headers["Retry-After"] = str(remaining)
        auth.issue_csrf_cookie(response, request.cookies.get(config.CSRF_COOKIE, ""))
        return response

    user = conn.execute(
        "SELECT * FROM users WHERE email = %s AND deleted_at IS NULL", (email_norm,)
    ).fetchone()
    if user is None or not verify_password(user["password_hash"], password):
        auth.record_login_attempt(conn, email_norm, ip, False)
        token = request.cookies.get(config.CSRF_COOKIE, "")
        response = _login_context(
            request,
            i18n.translate(lang, "login.error_invalid"),
            401,
            email_norm,
            token,
        )
        auth.issue_csrf_cookie(response, token)
        return response

    if not user["is_active"]:
        auth.record_login_attempt(conn, email_norm, ip, False)
        token = request.cookies.get(config.CSRF_COOKIE, "")
        response = _login_context(
            request,
            i18n.translate(lang, "login.error_inactive"),
            403,
            email_norm,
            token,
        )
        auth.issue_csrf_cookie(response, token)
        return response

    # Admins may sign in from either entry point; always land in the console.
    if user["role"] in ("admin", "operator"):
        auth.record_login_attempt(conn, email_norm, ip, True)
        session_id, _ = auth.create_session(conn, user["id"])
        conn.execute("UPDATE users SET last_login_at = %s WHERE id = %s", (now_iso(), user["id"]))
        conn.commit()
        response = web.redirect("/admin/bills")
        _set_session_cookie(response, session_id)
        response.delete_cookie(config.CSRF_COOKIE, path="/")
        return response

    customer = conn.execute(
        "SELECT customer_no, is_active, deleted_at FROM customers WHERE id = %s", (user["customer_id"],)
    ).fetchone()
    if customer is None or not customer["is_active"] or customer["deleted_at"] is not None:
        auth.record_login_attempt(conn, email_norm, ip, False)
        token = request.cookies.get(config.CSRF_COOKIE, "")
        response = _login_context(
            request, "Your access is inactive. Contact your account manager.", 403, email_norm, token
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


@app.post("/logout")
def logout(
    request: Request,
    csrf_token: str = Form(""),
    conn: Connection = Depends(get_db),
):
    user = auth.current_user(conn, request)
    if user is None:
        return web.redirect("/login")
    if not auth.csrf_ok(request, csrf_token, user):
        raise HTTPException(status_code=400, detail="Invalid form token")
    auth.delete_session(conn, user["session_id"])
    response = web.redirect("/login?msg=logged_out")
    _clear_session_cookie(response)
    return response


# -------------------------------------------------------------- billing pages


def _visible_bills_filter():
    return (
        " b.customer_id = %s AND b.status = 'published'"
        " AND b.version = (SELECT MAX(b3.version) FROM bills b3"
        "                  WHERE b3.customer_id = b.customer_id"
        "                    AND b3.period_start = b.period_start"
        "                    AND b3.period_end = b.period_end"
        "                    AND b3.status = 'published')"
    )


@app.get("/billing")
def billing_center(
    request: Request,
    year: str = "",
    q: str = "",
    period_date: str = "",
    page: int = 1,
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.customer_guard(conn, request)
    if redirect_response:
        return redirect_response

    page = max(1, page)
    year = year if year.isdigit() else ""
    q = q.strip()[:100]
    period_date = period_date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", period_date) else ""
    where = _visible_bills_filter()
    params = [user["customer_id"]]
    if year:
        where += " AND substr(b.period_end, 1, 4) = %s"
        params.append(year)
    if q:
        where += (
            " AND (lower(coalesce(b.display_title, '') || ' ' || coalesce(b.original_filename, '')"
            " || ' ' || b.bill_no) LIKE %s)"
        )
        params.append("%{}%".format(q.lower()))
    if period_date:
        # A bill matches when its billing period contains the chosen date.
        where += " AND b.period_start <= %s AND b.period_end >= %s"
        params.extend([period_date, period_date])
    filtering = bool(year or q or period_date)

    total = conn.execute(
        "SELECT COUNT(*) AS c FROM bills b WHERE" + where, params
    ).fetchone()["c"]
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(page, pages)
    offset = (page - 1) * PAGE_SIZE

    rows = conn.execute(
        "SELECT b.*, c.customer_no,"
        "  (SELECT COUNT(*) FROM bills b2"
        "    WHERE b2.customer_id = b.customer_id"
        "      AND b2.period_start = b.period_start"
        "      AND b2.period_end = b.period_end"
        "      AND b2.status = 'published' AND b2.version < b.version) AS previous_versions"
        " FROM bills b JOIN customers c ON c.id = b.customer_id"
        " WHERE" + where +
        " ORDER BY b.period_end DESC, b.version DESC LIMIT %s OFFSET %s",
        params + [PAGE_SIZE, offset],
    ).fetchall()

    summary = conn.execute(
        "SELECT period_end, amount_minor, currency, period_start FROM bills b"
        " WHERE" + where +
        " ORDER BY b.period_end DESC, b.version DESC LIMIT 1",
        params,
    ).fetchone()

    years = [
        row["y"]
        for row in conn.execute(
            "SELECT DISTINCT substr(period_end, 1, 4) AS y FROM bills"
            " WHERE customer_id = %s AND status = 'published' ORDER BY y DESC",
            (user["customer_id"],),
        ).fetchall()
    ]

    latest = conn.execute(
        "SELECT b.id FROM bills b WHERE" + _visible_bills_filter() +
        " ORDER BY b.period_end DESC, b.version DESC LIMIT 1",
        [user["customer_id"]],
    ).fetchone()
    latest_id = latest["id"] if latest else None

    def page_url(target_page: int) -> str:
        return "/billing?" + web.query_string(year=year, q=q, period_date=period_date, page=target_page)

    year_urls = {
        "all": "/billing?page=1",
        "items": [
            {"value": y, "url": "/billing?" + web.query_string(year=y, q=q, period_date=period_date)} for y in years
        ],
        "current": year,
    }

    return web.render(
        request,
        "billing_center.html",
        {
            "user": user,
            "bills": rows,
            "total": total,
            "filtering": filtering,
            "page": page,
            "pages": pages,
            "offset": offset,
            "summary": summary,
            "latest_id": latest_id,
            "year": year,
            "q": q,
            "period_date": period_date,
            "year_urls": year_urls,
            "page_url": page_url,
            "csrf_token": user["csrf_token"],
        },
    )


@app.get("/billing/{bill_id}")
def bill_detail(
    bill_id: str,
    request: Request,
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.bill_guard(conn, request)
    if redirect_response:
        return redirect_response
    bill = web.load_bill(conn, bill_id, user)
    try:
        file_available = storage.resolve_path(bill["file_key"]).is_file()
    except (FileNotFoundError, OSError, ValueError):
        file_available = False
    lines = conn.execute(
        "SELECT * FROM bill_lines WHERE bill_id = %s ORDER BY line_no ASC", (bill_id,)
    ).fetchall()
    lines_total = sum(int(line["amount_minor"]) for line in lines)
    uploader = None
    if bill["created_by"] is not None:
        row = conn.execute("SELECT email FROM users WHERE id = %s", (bill["created_by"],)).fetchone()
        uploader = row["email"] if row else None
    return web.render(
        request,
        "bill_detail.html",
        {
            "user": user,
            "bill": bill,
            "lines": lines,
            "lines_total": lines_total,
            "file_available": file_available,
            "uploader": uploader,
            "csrf_token": user["csrf_token"],
        },
    )


def _file_missing_response(request: Request):
    """Explain a lost bill file instead of showing a generic error inside the preview frame."""
    lang = i18n.lang_of(request)
    return web.render(
        request,
        "error.html",
        {
            "status_code": 404,
            "title": i18n.translate(lang, "error.file_missing_title"),
            "message": i18n.translate(lang, "error.file_missing_text"),
            "action_url": "/billing",
            "action_label": i18n.translate(lang, "error.back"),
        },
        status_code=404,
    )


@app.get("/billing/{bill_id}/preview")
def bill_preview(
    bill_id: str,
    request: Request,
    embedded: bool = False,
    fallback: bool = False,
    view: str = "",
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.bill_guard(conn, request)
    if redirect_response:
        return redirect_response
    bill = web.load_bill(conn, bill_id, user)
    snapshot = None
    preview = None
    try:
        path = storage.resolve_path(bill["file_key"])
    except (FileNotFoundError, OSError, ValueError):
        return _file_missing_response(request)
    if bill["file_type"] != "xlsx":
        raise HTTPException(status_code=404)
    mode = "fallback" if fallback else ("sheet" if view == "sheet" else "pdf")
    try:
        if mode == "fallback":
            preview = spreadsheet.build_xlsx_preview(path)
        elif mode == "sheet":
            snapshot = spreadsheet.build_workbook_snapshot(
                path, bill["display_title"] or bill["original_filename"] or bill["bill_no"]
            )
        else:
            # The document is generated once and reused; without LibreOffice the sheet viewer is shown instead.
            if spreadsheet.cached_xlsx_pdf(path) is None:
                mode = "sheet"
            if mode == "sheet":
                snapshot = spreadsheet.build_workbook_snapshot(
                    path, bill["display_title"] or bill["original_filename"] or bill["bill_no"]
                )
    except spreadsheet.SnapshotError:
        snapshot = None
    except (FileNotFoundError, OSError, ValueError, KeyError, BadZipFile, InvalidFileException) as exc:
        raise HTTPException(status_code=404) from exc
    if mode == "sheet" and snapshot is None:
        mode = "fallback"
    if mode == "fallback" and preview is None:
        try:
            preview = spreadsheet.build_xlsx_preview(storage.resolve_path(bill["file_key"]))
        except (FileNotFoundError, OSError, ValueError, KeyError, BadZipFile, InvalidFileException) as exc:
            raise HTTPException(status_code=404) from exc

    auth.log_download(conn, bill["id"], user["user_id"], "preview", request)
    context = {"user": user, "bill": bill, "preview": preview, "snapshot": snapshot, "embedded": embedded}
    context["mode"] = mode
    context["fallback"] = mode == "fallback"
    response = web.render(request, "xlsx_preview.html", context)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/billing/{bill_id}/preview.pdf")
def bill_preview_pdf(
    bill_id: str,
    request: Request,
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.bill_guard(conn, request)
    if redirect_response:
        return redirect_response
    bill = web.load_bill(conn, bill_id, user)
    if bill["file_type"] != "xlsx":
        raise HTTPException(status_code=404)
    try:
        pdf_path = spreadsheet.cached_xlsx_pdf(storage.resolve_path(bill["file_key"]))
    except (FileNotFoundError, OSError, ValueError) as exc:
        if isinstance(exc, FileNotFoundError):
            return _file_missing_response(request)
        raise HTTPException(status_code=404) from exc
    if pdf_path is None:
        raise HTTPException(status_code=404)

    auth.log_download(conn, bill["id"], user["user_id"], "preview", request)
    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/billing/{bill_id}/file")
def bill_file(
    bill_id: str,
    request: Request,
    disposition: str = "inline",
    conn: Connection = Depends(get_db),
):
    user, redirect_response = web.bill_guard(conn, request)
    if redirect_response:
        return redirect_response
    bill = web.load_bill(conn, bill_id, user)
    try:
        path = storage.resolve_path(bill["file_key"])
    except FileNotFoundError:
        raise HTTPException(status_code=404)

    file_type = bill["file_type"] or "pdf"
    is_pdf = file_type == "pdf"
    action = "download" if disposition == "attachment" or not is_pdf else "preview"
    auth.log_download(conn, bill["id"], user["user_id"], action, request)

    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    return FileResponse(
        path,
        media_type=(
            "application/pdf"
            if is_pdf
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        filename=bill["original_filename"] or "{}.{}".format(bill["id"], file_type),
        content_disposition_type="inline" if is_pdf and action == "preview" else "attachment",
        headers=headers,
    )


# ------------------------------------------------------------------ errors


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        lang = i18n.lang_of(request)
        return web.render(
            request,
            "error.html",
            {
                "status_code": 404,
                "title": i18n.translate(lang, "error.404_title"),
                "message": i18n.translate(lang, "error.404_text"),
                "action_url": "/billing",
                "action_label": i18n.translate(lang, "error.back"),
            },
            status_code=404,
        )
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s", request.url.path)
    lang = i18n.lang_of(request)
    return web.render(
        request,
        "error.html",
        {
            "status_code": 500,
            "title": i18n.translate(lang, "error.500_title"),
            "message": i18n.translate(lang, "error.500_text"),
            "action_url": "/billing",
            "action_label": i18n.translate(lang, "error.back"),
        },
        status_code=500,
    )


@app.get("/healthz")
def healthz():
    return {"ok": True}
