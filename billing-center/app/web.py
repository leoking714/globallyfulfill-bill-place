"""Shared web helpers: templates, rendering, guards and flash messages."""
from __future__ import annotations

from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from . import auth, config, i18n
from .db import Connection
from . import formatting as fmt

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters["money"] = fmt.money
templates.env.filters["money_plain"] = fmt.money_plain
templates.env.filters["period"] = lambda b: fmt.period_label(b["period_start"], b["period_end"])
templates.env.filters["version"] = fmt.version_label
templates.env.filters["file_size"] = fmt.file_size_label
templates.env.filters["local_dt"] = fmt.local_datetime
templates.env.globals.update(
    app_name=config.APP_NAME,
    max_upload_mb=config.MAX_UPLOAD_BYTES // (1024 * 1024),
)

FLASH_MESSAGES = {
    "published": ("success", "flash.published"),
    "voided": ("success", "flash.voided"),
    "bill_deleted": ("success", "flash.bill_deleted"),
    "customer_created": ("success", "flash.customer_created"),
    "customer_updated": ("success", "flash.customer_updated"),
    "customer_deleted": ("success", "flash.customer_deleted"),
    "user_created": ("success", "flash.user_created"),
    "user_updated": ("success", "flash.user_updated"),
    "user_deleted": ("success", "flash.user_deleted"),
    "operator_created": ("success", "flash.operator_created"),
    "operator_updated": ("success", "flash.operator_updated"),
    "operator_deleted": ("success", "flash.operator_deleted"),
    "logged_out": ("neutral", "flash.logged_out"),
    "session_expired": ("warning", "flash.session_expired"),
    "void_reason": ("error", "flash.void_reason"),
    "not_found": ("warning", "flash.not_found"),
}


def render(request: Request, template_name: str, context: Optional[dict] = None, status_code: int = 200):
    lang = i18n.lang_of(request)
    target = request.url.path
    if request.url.query:
        target = "{}?{}".format(target, request.url.query)
    payload = {
        "request": request,
        "flash": flash_messages(request, lang),
        "current_path": request.url.path,
        "lang": lang,
        "t": lambda key, **params: i18n.translate(lang, key, **params),
        "lang_other": i18n.other_lang(lang),
        "lang_next": target,
        "lang_switch_label": "中文" if lang == "en" else "EN",
        "today": fmt.today_in_business_tz(),
        "i18n_js": {
            "rateLimit": i18n.translate(lang, "login.rate_limit"),
            "minUnit": i18n.translate(lang, "time.min"),
            "secUnit": i18n.translate(lang, "time.sec"),
            "showPassword": i18n.translate(lang, "login.show_password"),
            "hidePassword": i18n.translate(lang, "login.hide_password"),
            "onlyPdf": i18n.translate(lang, "js.only_pdf"),
            "tooLarge": i18n.translate(lang, "js.too_large"),
            "billAmount": i18n.translate(lang, "js.bill_amount"),
            "thisBill": i18n.translate(lang, "js.this_bill"),
            "dangerTitle": i18n.translate(lang, "common.danger_title"),
            "dangerNote": i18n.translate(lang, "common.danger_note"),
            "dangerCountdown": i18n.translate(lang, "common.danger_countdown"),
            "frameSessionExpired": i18n.translate(lang, "js.frame_session_expired"),
            "frameLoadFailed": i18n.translate(lang, "js.frame_load_failed"),
        },
    }
    if context:
        payload.update(context)
    return templates.TemplateResponse(request, template_name, payload, status_code=status_code)


def flash_messages(request: Request, lang: str = "en") -> list:
    messages = []
    for key in request.query_params.getlist("msg"):
        entry = FLASH_MESSAGES.get(key)
        if entry:
            text = entry[1]
            if text.startswith("flash."):
                text = i18n.translate(lang, text)
            messages.append({"kind": entry[0], "text": text})
    if request.query_params.get("expired") == "1":
        messages.append(
            {"kind": "warning", "text": i18n.translate(lang, "flash.session_expired")}
        )
    return messages


def safe_next(raw: Optional[str], fallback: str = "/billing") -> str:
    """Only allow same-site absolute paths as post-login targets."""
    if not raw or not raw.startswith("/") or raw.startswith("//") or raw.startswith("/\\"):
        return fallback
    if raw.startswith("/admin") and fallback.startswith("/billing"):
        return fallback
    return raw


def redirect(url: str, status_code: int = 302) -> RedirectResponse:
    return RedirectResponse(url, status_code=status_code)


def login_redirect(request: Request, admin: bool = False) -> RedirectResponse:
    target = "/admin/login" if admin else "/login"
    next_path = request.url.path
    if request.url.query:
        next_path = "{}?{}".format(next_path, request.url.query)
    params = {}
    if next_path not in ("/login", "/admin/login"):
        params["next"] = next_path
    if request.cookies.get(config.SESSION_COOKIE):
        params["expired"] = "1"
    return redirect("{}?{}".format(target, urlencode(params)) if params else target)


def customer_scope(conn: Connection, user):
    """None means unrestricted (super admin); otherwise the operator's customer ids."""
    if user["role"] == "admin":
        return None
    if user["role"] == "operator":
        rows = conn.execute(
            "SELECT oc.customer_id FROM operator_customers oc"
            " JOIN customers c ON c.id = oc.customer_id"
            " WHERE oc.user_id = %s AND c.deleted_at IS NULL", (user["user_id"],)
        ).fetchall()
        return [int(row["customer_id"]) for row in rows]
    return []


def can_access_customer(conn: Connection, user, customer_id) -> bool:
    scope = customer_scope(conn, user)
    return scope is None or int(customer_id) in scope


def customer_guard(conn: Connection, request: Request):
    """Return (user, redirect_response). Console users are sent to the admin console."""
    user = auth.current_user(conn, request)
    if user is None:
        return None, login_redirect(request)
    if user["role"] in ("admin", "operator"):
        return user, redirect("/admin/bills")
    return user, None


def bill_guard(conn: Connection, request: Request):
    """Login required, but both customers and admins may open a bill."""
    user = auth.current_user(conn, request)
    if user is None:
        return None, login_redirect(request)
    return user, None


def admin_guard(conn: Connection, request: Request):
    user = auth.current_user(conn, request)
    if user is None:
        return None, login_redirect(request, admin=True)
    if user["role"] not in ("admin", "operator"):
        raise HTTPException(status_code=404)
    return user, None


def super_guard(conn: Connection, request: Request):
    user = auth.current_user(conn, request)
    if user is None:
        return None, login_redirect(request, admin=True)
    if user["role"] != "admin":
        raise HTTPException(status_code=404)
    return user, None


def load_bill(conn: Connection, bill_id: str, user):
    row = conn.execute(
        "SELECT b.*, c.customer_no, c.name AS customer_name"
        "  FROM bills b JOIN customers c ON c.id = b.customer_id"
        " WHERE b.id = %s",
        (bill_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404)
    if user["role"] == "operator":
        if not can_access_customer(conn, user, row["customer_id"]):
            raise HTTPException(status_code=404)
    elif user["role"] != "admin":
        if row["customer_id"] != user["customer_id"] or row["status"] != "published":
            raise HTTPException(status_code=404)
    return row


def query_string(**params) -> str:
    clean = {key: value for key, value in params.items() if value not in (None, "")}
    return urlencode(clean)
