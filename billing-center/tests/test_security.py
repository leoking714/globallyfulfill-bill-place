"""Permission, storage and session tests for the Billing Center (spec section 11)."""
import hashlib
import re
import tempfile
import uuid
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from app import config, deletion, spreadsheet
from app.admin import _next_bill_no
from app.db import connect, init_schema, now_iso
from app.formatting import local_datetime, today_in_business_tz
from app.main import app
from app.security import hash_password

PASSWORD = "CustomerPass123"
ADMIN_PASSWORD = "AdminPass123"
OPERATOR_PASSWORD = "OperatorPass123"
PASSWORD_HASH = hash_password(PASSWORD)
ADMIN_PASSWORD_HASH = hash_password(ADMIN_PASSWORD)
OPERATOR_PASSWORD_HASH = hash_password(OPERATOR_PASSWORD)
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"


def _xlsx_bytes() -> bytes:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Statement"
    worksheet.append(["Customer", "Memo"])
    worksheet.append(["CUST1", "Excel-only-marker"])
    worksheet.append(["Formula", "=1+1"])
    worksheet.append(["HTML", "<script>alert(1)</script>"])
    worksheet["A1"].font = Font(bold=True, color="FFFFFF")
    worksheet["A1"].fill = PatternFill("solid", fgColor="17365D")
    worksheet.merge_cells("A1:B1")
    other_sheet = workbook.create_sheet("Other")
    other_sheet["A1"] = "OTHER-SHEET-MARKER"
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _write_bill_file(customer_no: str) -> tuple:
    folder = config.BILL_STORAGE_ROOT / "customers" / customer_no
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "{}.pdf".format(uuid.uuid4().hex)
    path.write_bytes(PDF_BYTES)
    return "customers/{}/{}".format(customer_no, path.name), hashlib.sha256(PDF_BYTES).hexdigest(), len(PDF_BYTES)


def _seed(conn):
    for customer_no, name, email in (
        ("CUST1", "Customer One", "one@example.com"),
        ("CUST2", "Customer Two", "two@example.com"),
    ):
        customer_id = conn.execute(
            "INSERT INTO customers (customer_no, name, is_active, created_at)"
            " VALUES (%s, %s, 1, %s) RETURNING id",
            (customer_no, name, now_iso()),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
            " VALUES (%s, %s, 'customer', %s, 1, %s)",
            (email, PASSWORD_HASH, customer_id, now_iso()),
        )
    conn.execute(
        "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
        " VALUES (%s, %s, 'admin', NULL, 1, %s)",
        ("admin@example.com", ADMIN_PASSWORD_HASH, now_iso()),
    )

    customer_ids = {
        row["customer_no"]: row["id"] for row in conn.execute("SELECT id, customer_no FROM customers")
    }
    admin_id = conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchone()["id"]
    operator_id = conn.execute(
        "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
        " VALUES (%s, %s, 'operator', NULL, 1, %s) RETURNING id",
        ("ops@example.com", OPERATOR_PASSWORD_HASH, now_iso()),
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO operator_customers (user_id, customer_id) VALUES (%s, %s)",
        (operator_id, customer_ids["CUST1"]),
    )
    for customer_no, version in (("CUST1", 1), ("CUST2", 1)):
        file_key, digest, size = _write_bill_file(customer_no)
        conn.execute(
            "INSERT INTO bills (id, bill_no, customer_id, period_start, period_end, bill_date, amount_minor,"
            " currency, version, status, file_key, file_sha256, file_size, original_filename,"
            " created_by, created_at, published_at)"
            " VALUES (%s, %s, %s, '2026-12-01', '2026-12-07', '2026-12-08', 12000, 'USD', %s, 'published',"
            " %s, %s, %s, 'bill.pdf', %s, %s, %s)",
            (
                "bill-{}-v{}".format(customer_no.lower(), version),
                _next_bill_no(conn, "2026-12-08"),
                customer_ids[customer_no],
                version,
                file_key,
                digest,
                size,
                admin_id,
                now_iso(),
                now_iso(),
            ),
        )
    conn.commit()


TABLES = (
    "download_logs",
    "audit_logs",
    "bill_lines",
    "bills",
    "sessions",
    "login_attempts",
    "operator_customers",
    "users",
    "customers",
)


def _reset_schema(conn):
    for table in TABLES:
        conn.execute("DROP TABLE IF EXISTS {} CASCADE".format(table))
    conn.commit()
    init_schema(conn)
    conn.execute("ALTER SEQUENCE bill_no_seq RESTART WITH 1")


@pytest.fixture(autouse=True)
def isolated_database():
    """Give every test the same clean schema, sequence and seed data."""
    conn = connect()
    try:
        _reset_schema(conn)
        _seed(conn)
    finally:
        conn.close()
    yield


@pytest.fixture(scope="module")
def client():
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]*)"', html)
    assert match, "csrf token missing"
    return match.group(1)


def _login(client, email: str, password: str, path: str = "/login", next_url: str = "/billing"):
    token = _csrf(client.get(path).text)
    return client.post(
        path,
        data={"csrf_token": token, "email": email, "password": password, "next": next_url},
        follow_redirects=False,
    )


def _customer_client():
    fresh = TestClient(app, raise_server_exceptions=False)
    response = _login(fresh, "one@example.com", PASSWORD)
    assert response.status_code == 302
    return fresh


def _admin_client():
    fresh = TestClient(app, raise_server_exceptions=False)
    response = _login(fresh, "admin@example.com", ADMIN_PASSWORD, path="/admin/login", next_url="/admin/bills")
    assert response.status_code == 302
    return fresh


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}


def test_unauthenticated_billing_redirects_to_login(client):
    response = client.get("/billing", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"].startswith("/login?next=%2Fbilling")


def test_login_success_and_own_bills_only():
    customer = _customer_client()
    page = customer.get("/billing")
    assert page.status_code == 200
    assert "Customer One" in page.text
    assert "Customer No. CUST1" not in page.text
    assert "bill-cust1-v1" in page.text
    assert "bill-cust2-v1" not in page.text


def test_cross_customer_detail_and_file_return_404():
    customer = _customer_client()
    assert customer.get("/billing/bill-cust2-v1").status_code == 404
    assert customer.get("/billing/bill-cust2-v1/file").status_code == 404


def test_customer_cannot_reach_admin(client):
    customer = _customer_client()
    assert customer.get("/admin/bills").status_code == 404


def test_void_bill_is_hidden_from_customer_and_admin_can_void():
    admin = _admin_client()
    customer = _customer_client()

    token = _csrf(admin.get("/admin/bills").text)
    response = admin.post(
        "/admin/bills/bill-cust1-v1/void",
        data={"csrf_token": token, "reason": "Replaced by corrected version"},
        follow_redirects=False,
    )
    assert response.status_code == 302

    assert customer.get("/billing/bill-cust1-v1").status_code == 404
    assert customer.get("/billing/bill-cust1-v1/file").status_code == 404
    listing = customer.get("/billing")
    assert "bill-cust1-v1" not in listing.text

    admin_preview = admin.get("/billing/bill-cust1-v1")
    assert admin_preview.status_code == 200
    assert "data-admin-preview" in admin_preview.text


def test_download_logs_are_written():
    customer = TestClient(app, raise_server_exceptions=False)
    assert _login(customer, "two@example.com", PASSWORD).status_code == 302
    assert customer.get("/billing/bill-cust2-v1/file").status_code == 200
    assert customer.get("/billing/bill-cust2-v1/file?disposition=attachment").status_code == 200

    conn = connect()
    try:
        actions = [
            row["action"]
            for row in conn.execute(
                "SELECT action FROM download_logs WHERE bill_id = 'bill-cust2-v1' ORDER BY id"
            )
        ]
    finally:
        conn.close()
    assert "preview" in actions and "download" in actions


def test_logout_invalidates_session():
    customer = _customer_client()
    token = _csrf(customer.get("/billing").text)
    assert customer.post("/logout", data={"csrf_token": token}, follow_redirects=False).status_code == 302
    assert customer.get("/billing", follow_redirects=False).status_code == 302


def test_publish_requires_supported_file():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    response = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "2026-12-01",
            "period_end": "2026-12-07",
            "bill_date": "2026-12-08",
            "amount": "100.00",
            "currency": "USD",
        },
        files={"bill_file": ("notes.txt", b"not a pdf", "text/plain")},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "Only PDF and XLSX files" in response.text


def test_publish_rejects_fake_xlsx():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    response = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "2026-12-01",
            "period_end": "2026-12-07",
            "bill_date": "2026-12-08",
        },
        files={
            "bill_file": (
                "fake.xlsx",
                b"not a workbook",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "valid XLSX workbook" in response.text


def test_publish_rejects_xlsx_with_corrupted_xml():
    payload = BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("[Content_Types].xml", "<broken")
        archive.writestr("xl/workbook.xml", "<broken")

    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    response = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "2026-12-01",
            "period_end": "2026-12-07",
        },
        files={
            "bill_file": (
                "broken.xlsx",
                payload.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "valid XLSX workbook" in response.text


def test_publish_creates_version_two_automatically():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    payload = {
        "csrf_token": token,
        "customer_id": "1",
        "period_start": "2026-12-01",
        "period_end": "2026-12-07",
        "bill_date": "2026-12-08",
        "amount": "120.00",
        "currency": "USD",
    }
    files = {"bill_file": ("bill.pdf", PDF_BYTES, "application/pdf")}

    first = admin.post("/admin/bills/publish", data=payload, files=files, follow_redirects=False)
    assert first.status_code == 302, first.text

    conn = connect()
    try:
        versions = [
            row["version"]
            for row in conn.execute(
                "SELECT version FROM bills WHERE customer_id = 1 AND period_start = '2026-12-01'"
                " ORDER BY version"
            )
        ]
        new_bill_no = conn.execute(
            "SELECT bill_no FROM bills WHERE customer_id = 1 AND period_start = '2026-12-01' AND version = 2"
        ).fetchone()["bill_no"]
    finally:
        conn.close()
    assert versions == [1, 2]
    assert new_bill_no == "INV-202612-000003"


def test_xlsx_upload_preview_and_original_download_with_optional_fields():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    xlsx_payload = _xlsx_bytes()
    response = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "2026-12-01",
            "period_end": "2026-12-07",
            "amount": "",
            "currency": "",
            "bill_date": "",
            "display_title": "",
            "line_description": "Ignored historical input",
            "line_amount": "999.00",
        },
        files={
            "bill_file": (
                "statement.xlsx",
                xlsx_payload,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text

    conn = connect()
    try:
        bill = conn.execute(
            "SELECT * FROM bills WHERE original_filename = 'statement.xlsx'"
        ).fetchone()
        line_count = conn.execute(
            "SELECT COUNT(*) AS c FROM bill_lines WHERE bill_id = %s", (bill["id"],)
        ).fetchone()["c"]
    finally:
        conn.close()

    assert bill["amount_minor"] is None
    assert bill["currency"] is None
    assert bill["bill_date"] == today_in_business_tz()
    assert bill["display_title"] == "statement.xlsx"
    assert bill["file_type"] == "xlsx"
    assert bill["file_size"] == len(xlsx_payload)
    assert len(bill["file_sha256"]) == 64
    assert bill["version"] == 2
    assert bill["status"] == "published"
    assert bill["created_by"] is not None
    assert bill["created_at"] and bill["published_at"]
    assert line_count == 0

    customer = _customer_client()
    detail = customer.get("/billing/{}".format(bill["id"]))
    assert detail.status_code == 200
    assert "statement.xlsx" in detail.text
    assert '<dd class="money">—</dd>' in detail.text

    # Default preview: a centred PDF document when LibreOffice is available, otherwise the sheet viewer.
    preview = customer.get("/billing/{}/preview".format(bill["id"]))
    assert preview.status_code == 200
    assert preview.headers["content-type"].startswith("text/html")
    assert "OTHER-SHEET-MARKER" not in preview.text
    assert "cdn.jsdelivr.net" not in preview.text
    assert "unpkg.com" not in preview.text
    assert "/file?disposition=attachment" in preview.text
    if spreadsheet.find_libreoffice():
        assert "data-pdf-viewer" in preview.text
        assert "/preview.pdf" in preview.text
        assert "/static/vendor/pdfjs/pdf.min.js" in preview.text
        document = customer.get("/billing/{}/preview.pdf".format(bill["id"]))
        assert document.status_code == 200
        assert document.headers["content-type"].startswith("application/pdf")
        assert document.content.startswith(b"%PDF")
    else:
        assert "data-xlsx-viewer" in preview.text

    # Spreadsheet viewer: first sheet only, with styles, merge, formula and local (non-CDN) assets.
    sheet_view = customer.get("/billing/{}/preview?view=sheet".format(bill["id"]))
    assert sheet_view.status_code == 200
    assert "data-xlsx-viewer" in sheet_view.text
    assert "Excel-only-marker" in sheet_view.text
    assert "OTHER-SHEET-MARKER" not in sheet_view.text
    assert '"sheetCount": 2' in sheet_view.text
    assert '"bl": 1' in sheet_view.text
    assert '"rgb": "#17365D"' in sheet_view.text
    assert '"startColumn": 0' in sheet_view.text
    assert '"f": "=1+1"' in sheet_view.text  # the file stores no cached result, so Univer calculates it
    assert "<script>alert(1)</script>" not in sheet_view.text
    assert "\\u003cscript\\u003ealert(1)\\u003c/script\\u003e" in sheet_view.text
    assert "/static/vendor/univer/@univerjs/core@1.7.0/lib/umd/index.min.js" in sheet_view.text

    embedded = customer.get("/billing/{}/preview?embedded=1".format(bill["id"]))
    assert embedded.status_code == 200
    assert "Excel-only-marker" not in embedded.text or "data-xlsx-viewer" in embedded.text
    assert "OTHER-SHEET-MARKER" not in embedded.text
    assert "/file?disposition=attachment" not in embedded.text

    # Dependency-free table used when the viewer is unavailable or explicitly requested.
    basic = customer.get("/billing/{}/preview?fallback=1".format(bill["id"]))
    assert basic.status_code == 200
    assert "data-xlsx-viewer" not in basic.text
    assert "Excel-only-marker" in basic.text
    assert "OTHER-SHEET-MARKER" not in basic.text
    assert "font-weight:700" in basic.text
    assert "background-color:#17365D" in basic.text
    assert 'colspan="2"' in basic.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in basic.text
    assert "<script>alert(1)</script>" not in basic.text

    download = customer.get("/billing/{}/file?disposition=attachment".format(bill["id"]))
    assert download.status_code == 200
    assert download.content == xlsx_payload
    assert download.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    other_customer = TestClient(app, raise_server_exceptions=False)
    assert _login(other_customer, "two@example.com", PASSWORD).status_code == 302
    assert other_customer.get("/billing/{}/preview".format(bill["id"])).status_code == 404
    assert other_customer.get("/billing/{}/file".format(bill["id"])).status_code == 404


def test_private_files_are_not_served_statically():
    customer = _customer_client()
    assert customer.get("/static/../storage/customers/CUST1/x.pdf").status_code == 404
    assert customer.get("/storage/customers/CUST1/x.pdf").status_code == 404


def test_login_is_rate_limited():
    fresh = TestClient(app, raise_server_exceptions=False)
    for _ in range(5):
        _login(fresh, "one@example.com", "wrong-password")
    blocked = _login(fresh, "one@example.com", PASSWORD)
    assert blocked.status_code == 429
    assert "Too many attempts" in blocked.text


def _operator_client():
    fresh = TestClient(app, raise_server_exceptions=False)
    response = _login(
        fresh,
        "ops@example.com",
        OPERATOR_PASSWORD,
        path="/admin/login",
        next_url="/admin/bills",
    )
    assert response.status_code == 302
    return fresh


def test_operator_only_sees_assigned_customers():
    operator = _operator_client()
    page = operator.get("/admin/bills")
    assert page.status_code == 200
    assert "bill-cust1-v1" in page.text
    assert "bill-cust2-v1" not in page.text

    customers = operator.get("/admin/customers")
    assert "CUST1" in customers.text
    assert "CUST2" not in customers.text
    accounts = operator.get("/admin/customers?board=accounts&view=list")
    assert "one@example.com" in accounts.text
    assert "two@example.com" not in accounts.text
    assert "two@example.com" not in customers.text


def test_operator_cannot_open_or_void_other_customer_bill():
    operator = _operator_client()
    assert operator.get("/billing/bill-cust2-v1").status_code == 404
    assert operator.get("/billing/bill-cust1-v1").status_code == 200

    token = _csrf(operator.get("/admin/bills").text)
    response = operator.post(
        "/admin/bills/bill-cust2-v1/void",
        data={"csrf_token": token, "reason": "not allowed"},
        follow_redirects=False,
    )
    assert response.status_code == 404


def test_operator_cannot_publish_for_unassigned_customer():
    conn = connect()
    try:
        cust2 = conn.execute("SELECT id FROM customers WHERE customer_no = 'CUST2'").fetchone()["id"]
    finally:
        conn.close()

    operator = _operator_client()
    token = _csrf(operator.get("/admin/bills").text)
    response = operator.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": str(cust2),
            "period_start": "2026-12-01",
            "period_end": "2026-12-07",
            "bill_date": "2026-12-08",
            "amount": "100.00",
            "currency": "USD",
        },
        files={"bill_file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "do not have access" in response.text


def test_operator_can_create_account_only_for_assigned_customer():
    conn = connect()
    try:
        cust1 = conn.execute("SELECT id FROM customers WHERE customer_no = 'CUST1'").fetchone()["id"]
        cust2 = conn.execute("SELECT id FROM customers WHERE customer_no = 'CUST2'").fetchone()["id"]
    finally:
        conn.close()

    operator = _operator_client()
    token = _csrf(operator.get("/admin/customers").text)
    blocked = operator.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "blocked@example.com",
            "password": "TempPass123",
            "customer_id": str(cust2),
        },
        follow_redirects=False,
    )
    assert blocked.status_code == 400
    assert "do not have access" in blocked.text

    allowed = operator.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "allowed@example.com",
            "password": "TempPass123",
            "customer_id": str(cust1),
        },
        follow_redirects=False,
    )
    assert allowed.status_code == 302


def test_operator_cannot_manage_operations_accounts():
    operator = _operator_client()
    assert operator.get("/admin/operators").status_code == 404


def test_admin_can_create_operator_with_customer_scope():
    conn = connect()
    try:
        cust1 = conn.execute("SELECT id FROM customers WHERE customer_no = 'CUST1'").fetchone()["id"]
    finally:
        conn.close()

    admin = _admin_client()
    token = _csrf(admin.get("/admin/operators").text)
    response = admin.post(
        "/admin/operators",
        data={
            "csrf_token": token,
            "email": "ops2@example.com",
            "password": "OpsPass12345",
            "customer_ids": [str(cust1)],
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert response.headers["location"].startswith("/admin/operators")

    fresh = TestClient(app, raise_server_exceptions=False)
    login = _login(
        fresh,
        "ops2@example.com",
        "OpsPass12345",
        path="/admin/login",
        next_url="/admin/bills",
    )
    assert login.status_code == 302
    page = fresh.get("/admin/bills")
    assert "bill-cust1-v1" in page.text
    assert "bill-cust2-v1" not in page.text


def test_inactive_account_cannot_sign_in():
    conn = connect()
    try:
        conn.execute("UPDATE users SET is_active = 0 WHERE email = 'two@example.com'")
        conn.commit()
    finally:
        conn.close()

    fresh = TestClient(app, raise_server_exceptions=False)
    response = _login(fresh, "two@example.com", PASSWORD)
    assert response.status_code == 403
    assert "inactive" in response.text


def test_local_datetime_uses_business_timezone():
    assert local_datetime("2026-12-24T06:06:00+00:00") == "2026-12-24 14:06"
    assert local_datetime("2026-12-24T16:00:00+00:00") == "2026-12-25 00:00"
    assert local_datetime("2026-12-24T06:06:00") == "2026-12-24 14:06"


def test_customer_bill_counts_distinguish_published_and_void():
    conn = connect()
    try:
        conn.execute("UPDATE bills SET status = 'void' WHERE id = 'bill-cust1-v1'")
        conn.commit()
    finally:
        conn.close()

    for console in (_admin_client(), _operator_client()):
        page = console.get("/admin/customers")
        assert page.status_code == 200
        assert "Published bills" in page.text
        assert "Void bills" in page.text
        match = re.search(
            r'<tr>\s*<td><span class="table-primary">CUST1</span></td>.*?</tr>',
            page.text,
            re.DOTALL,
        )
        assert match, "CUST1 row missing"
        assert re.findall(r'<td class="num">(\d+)</td>', match.group(0)) == ["1", "0", "1"]


def test_console_preview_is_labelled_without_changing_customer_view():
    for console in (_admin_client(), _operator_client()):
        page = console.get("/billing/bill-cust1-v1")
        assert page.status_code == 200
        assert "data-admin-preview" in page.text
        assert "Admin preview" in page.text
        assert "Operations preview" in page.text

    customer = _customer_client()
    page = customer.get("/billing/bill-cust1-v1")
    assert page.status_code == 200
    assert "data-admin-preview" not in page.text
    assert "only visible to your account." in page.text


def test_forwarded_ip_is_ignored_for_untrusted_direct_clients():
    fresh = TestClient(app, raise_server_exceptions=False)
    token = _csrf(fresh.get("/login").text)
    response = fresh.post(
        "/login",
        data={
            "csrf_token": token,
            "email": "one@example.com",
            "password": "wrong-password",
            "next": "/billing",
        },
        headers={"X-Forwarded-For": "203.0.113.10"},
    )
    assert response.status_code == 401

    conn = connect()
    try:
        attempt = conn.execute(
            "SELECT ip_address FROM login_attempts WHERE email = 'one@example.com'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    assert attempt["ip_address"] == "testclient"


def test_production_config_rejects_insecure_defaults(monkeypatch):
    monkeypatch.setattr(config, "APP_ENV", "production")
    monkeypatch.setattr(config, "SECRET_KEY", "dev-only-insecure-secret-change-me")
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        config.validate_config()

    monkeypatch.setattr(config, "SECRET_KEY", "a-strong-production-secret-with-at-least-32-chars")
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    with pytest.raises(RuntimeError, match="SESSION_COOKIE_SECURE"):
        config.validate_config()

    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    config.validate_config()


def test_password_reset_rolls_back_if_audit_write_fails(monkeypatch):
    customer = _customer_client()
    admin = _admin_client()
    token = _csrf(admin.get("/admin/customers").text)
    conn = connect()
    try:
        target = conn.execute(
            "SELECT id, password_hash FROM users WHERE email = 'one@example.com'"
        ).fetchone()
    finally:
        conn.close()

    def fail_audit(*args, **kwargs):
        raise RuntimeError("simulated audit failure")

    monkeypatch.setattr("app.admin.auth.log_audit", fail_audit)
    response = admin.post(
        "/admin/users/{}/reset-password".format(target["id"]),
        data={"csrf_token": token},
    )
    assert response.status_code == 500

    conn = connect()
    try:
        persisted = conn.execute(
            "SELECT password_hash FROM users WHERE id = %s", (target["id"],)
        ).fetchone()
        session_count = conn.execute(
            "SELECT COUNT(*) AS c FROM sessions WHERE user_id = %s", (target["id"],)
        ).fetchone()["c"]
    finally:
        conn.close()
    assert persisted["password_hash"] == target["password_hash"]
    assert session_count == 1
    assert customer.get("/billing").status_code == 200


def test_schema_upgrade_preserves_legacy_bill_data():
    conn = connect()
    try:
        conn.execute("ALTER TABLE bills DROP COLUMN display_title")
        conn.execute("ALTER TABLE bills DROP COLUMN file_type")
        conn.execute("ALTER TABLE bills ALTER COLUMN amount_minor SET NOT NULL")
        conn.execute("ALTER TABLE bills ALTER COLUMN currency SET NOT NULL")
        conn.commit()

        init_schema(conn)
        legacy = conn.execute(
            "SELECT id, amount_minor, currency, file_key, file_type, display_title"
            " FROM bills WHERE id = 'bill-cust1-v1'"
        ).fetchone()
    finally:
        conn.close()

    assert legacy["amount_minor"] == 12000
    assert legacy["currency"] == "USD"
    assert legacy["file_key"].endswith(".pdf")
    assert legacy["file_type"] == "pdf"
    assert legacy["display_title"] is None


def test_upload_enforces_configured_size_limit(monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_BYTES", 16)
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    response = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "2026-12-01",
            "period_end": "2026-12-07",
        },
        files={"bill_file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "The bill file is larger than" in response.text


def test_custom_confirmation_dialog_is_present():
    admin = _admin_client()
    page = admin.get("/admin/customers")
    assert page.status_code == 200
    assert "data-confirm-modal" in page.text
    assert 'role="alertdialog"' in page.text
    assert "data-confirm-message" in page.text
    assert "data-confirm-accept" in page.text
    assert "data-confirm-cancel" in page.text


def test_flash_messages_are_configured_for_auto_dismiss():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/customers").text)
    response = admin.post(
        "/admin/customers/1/toggle",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "data-flash" in response.text
    assert 'data-dismiss-after="30000"' in response.text


def test_admin_permanently_deletes_customer_and_all_records():
    customer = _customer_client()
    admin = _admin_client()
    token = _csrf(admin.get("/admin/customers").text)
    conn = connect()
    try:
        file_key = conn.execute(
            "SELECT file_key FROM bills WHERE id = 'bill-cust1-v1'"
        ).fetchone()["file_key"]
    finally:
        conn.close()
    file_path = config.BILL_STORAGE_ROOT / file_key

    response = admin.post(
        "/admin/customers/1/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert response.status_code == 302

    conn = connect()
    try:
        deleted_customer = conn.execute("SELECT * FROM customers WHERE id = 1").fetchone()
        deleted_user = conn.execute(
            "SELECT * FROM users WHERE email = 'one@example.com'"
        ).fetchone()
        bill_count = conn.execute(
            "SELECT COUNT(*) AS c FROM bills WHERE customer_id = 1"
        ).fetchone()["c"]
        audit_count = conn.execute(
            "SELECT COUNT(*) AS c FROM audit_logs"
        ).fetchone()["c"]
    finally:
        conn.close()

    assert deleted_customer is None
    assert deleted_user is None
    assert bill_count == 0
    assert audit_count == 0
    assert not file_path.exists()
    assert customer.get("/billing", follow_redirects=False).status_code == 302
    assert admin.get("/billing/bill-cust1-v1").status_code == 404

    recreated = admin.post(
        "/admin/customers",
        data={"csrf_token": token, "customer_no": "CUST1", "name": "Customer Rebuilt"},
        follow_redirects=False,
    )
    assert recreated.status_code == 302


def test_only_super_admin_can_delete_customer_account():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/customers").text)
    response = admin.post(
        "/admin/users/2/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert response.status_code == 302

    conn = connect()
    try:
        target = conn.execute("SELECT * FROM users WHERE id = 2").fetchone()
        customer = conn.execute("SELECT * FROM customers WHERE id = 1").fetchone()
        other_operator = conn.execute(
            "SELECT id FROM users WHERE email = 'ops@example.com'"
        ).fetchone()
    finally:
        conn.close()
    assert target is None
    assert customer is not None

    operator = _operator_client()
    operator_token = _csrf(operator.get("/admin/bills").text)
    denied = operator.post(
        "/admin/operators/{}/delete".format(other_operator["id"]),
        data={"csrf_token": operator_token},
    )
    assert denied.status_code == 404


def test_admin_deletes_operator_and_revokes_access():
    operator = _operator_client()
    admin = _admin_client()
    token = _csrf(admin.get("/admin/operators").text)
    conn = connect()
    try:
        target_id = conn.execute(
            "SELECT id FROM users WHERE email = 'ops@example.com'"
        ).fetchone()["id"]
    finally:
        conn.close()

    response = admin.post(
        "/admin/operators/{}/delete".format(target_id),
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert operator.get("/admin/bills", follow_redirects=False).status_code == 302
    assert "ops@example.com" not in admin.get("/admin/operators").text


def test_publish_with_custom_bill_number():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills?view=publish").text)
    payload = {"csrf_token": token, "customer_id": "2", "period_start": "2026-11-01", "period_end": "2026-11-30"}

    created = admin.post(
        "/admin/bills/publish",
        data=dict(payload, bill_no="61287261222119"),
        files={"bill_file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert created.status_code == 302, created.text
    conn = connect()
    try:
        stored = conn.execute("SELECT bill_no FROM bills WHERE bill_no = '61287261222119'").fetchone()
    finally:
        conn.close()
    assert stored is not None
    assert "61287261222119" in admin.get("/admin/bills").text

    # A number already in use is rejected with a clear message and no second bill.
    duplicate = admin.post(
        "/admin/bills/publish",
        data=dict(payload, bill_no="61287261222119"),
        files={"bill_file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert duplicate.status_code == 400
    assert "61287261222119 already exists" in duplicate.text
    assert 'value="61287261222119"' in duplicate.text  # the form keeps what was typed

    invalid = admin.post(
        "/admin/bills/publish",
        data=dict(payload, bill_no="INV-2026-001"),
        files={"bill_file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert invalid.status_code == 400
    assert "Bill No. may only contain digits" in invalid.text

    # Leaving it empty still generates the next number in the sequence.
    automatic = admin.post(
        "/admin/bills/publish",
        data=payload,
        files={"bill_file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert automatic.status_code == 302
    conn = connect()
    try:
        generated = conn.execute(
            "SELECT bill_no FROM bills WHERE customer_id = 2 AND period_start = '2026-11-01' ORDER BY version DESC LIMIT 1"
        ).fetchone()["bill_no"]
    finally:
        conn.close()
    assert re.fullmatch(r"INV-\d{6}-\d{6}", generated)


def test_missing_bill_file_shows_a_clear_notice_instead_of_a_nested_page():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills?view=publish").text)
    created = admin.post(
        "/admin/bills/publish",
        data={"csrf_token": token, "customer_id": "1", "period_start": "2026-10-01", "period_end": "2026-10-02"},
        files={"bill_file": ("lost.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert created.status_code == 302
    conn = connect()
    try:
        row = conn.execute(
            "SELECT id, file_key FROM bills WHERE period_start = '2026-10-01' AND customer_id = 1"
        ).fetchone()
    finally:
        conn.close()
    config.BILL_STORAGE_ROOT.joinpath(row["file_key"]).unlink()

    customer = _customer_client()
    detail = customer.get("/billing/{}".format(row["id"]))
    assert detail.status_code == 200
    assert "data-file-missing" in detail.text
    assert "The original file for this bill is missing" in detail.text
    assert "pdf-frame" not in detail.text  # no frame, so no page inside the page

    preview = customer.get("/billing/{}/preview?embedded=1".format(row["id"]))
    assert preview.status_code == 404
    assert "The bill file is no longer available" in preview.text
    assert "data-error-page" in preview.text
    assert "error-card" not in preview.text  # the frame variant has no logo card of its own

    download = customer.get("/billing/{}/file".format(row["id"]))
    assert download.status_code == 404


def test_customer_billing_search_by_name_and_date():
    customer = _customer_client()

    def found(page):
        return "bill-cust1-v1" in page.text and "No matching bills" not in page.text

    by_name = customer.get("/billing?q=BILL.PDF")
    assert by_name.status_code == 200
    assert found(by_name) and "bill(s) found" in by_name.text

    assert found(customer.get("/billing?q=INV-202612"))  # bill number
    assert found(customer.get("/billing?period_date=2026-12-03"))  # date inside the period
    assert found(customer.get("/billing?period_date=2026-12-01"))  # first day
    assert found(customer.get("/billing?period_date=2026-12-07"))  # last day

    outside = customer.get("/billing?period_date=2026-12-08")
    assert "No matching bills" in outside.text
    assert "bill-cust1-v1" not in outside.text
    assert "No matching bills" in customer.get("/billing?q=no-such-file").text

    assert found(customer.get("/billing?q=bill.pdf&period_date=2026-12-07&year=2026"))
    assert "No matching bills" in customer.get("/billing?q=bill.pdf&year=2025").text

    # Invalid input is ignored instead of causing an error.
    assert found(customer.get("/billing?period_date=not-a-date"))

    # Another customer's bills never appear in search results.
    fresh = TestClient(app, raise_server_exceptions=False)
    assert _login(fresh, "two@example.com", PASSWORD).status_code == 302
    other = fresh.get("/billing?q=bill.pdf&period_date=2026-12-03")
    assert other.status_code == 200
    assert "bill-cust1" not in other.text


def test_customer_and_operator_search_and_status_filters():
    admin = _admin_client()
    page = admin.get("/admin/customers?q=two@example.com")
    listing = page.text.split('id="customer-list-card"', 1)[1]
    assert "Customer Two" in listing
    assert "Customer One" not in listing

    token = _csrf(admin.get("/admin/customers").text)
    admin.post("/admin/customers/1/toggle", data={"csrf_token": token})
    inactive = admin.get("/admin/customers?status=inactive")
    inactive_listing = inactive.text.split('id="customer-list-card"', 1)[1]
    assert "Customer One" in inactive_listing
    assert "Customer Two" not in inactive_listing

    assert "ops@example.com" in admin.get("/admin/operators?status=active").text
    empty = admin.get("/admin/operators?q=no-such-account")
    assert "No operations accounts yet." in empty.text


def test_operator_audit_only_contains_own_and_assigned_customer_activity():
    customer_one = _customer_client()
    assert customer_one.get("/billing/bill-cust1-v1/file").status_code == 200
    customer_two = TestClient(app, raise_server_exceptions=False)
    assert _login(customer_two, "two@example.com", PASSWORD).status_code == 302
    assert customer_two.get("/billing/bill-cust2-v1/file").status_code == 200

    operator = _operator_client()
    assert operator.get("/billing/bill-cust1-v1/file").status_code == 200
    admin = _admin_client()
    assert admin.get("/billing/bill-cust1-v1/file").status_code == 200

    page = operator.get("/admin/audit?days=all")
    assert page.status_code == 200
    assert "one@example.com" in page.text
    assert "ops@example.com" in page.text
    assert "two@example.com" not in page.text
    assert "admin@example.com" not in page.text

    admin_page = admin.get("/admin/audit?days=all")
    assert "one@example.com" in admin_page.text
    assert "two@example.com" in admin_page.text
    assert "ops@example.com" in admin_page.text


def test_create_accounts_with_optional_suffix_and_sign_in():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/customers").text)
    first = admin.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "plainuser",
            "email_suffix": "@globallyfulfill.com",
            "customer_id": "1",
            "password": "NewPass123",
        },
        follow_redirects=False,
    )
    assert first.status_code == 302
    second = admin.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "seconduser",
            "email_suffix": "none",
            "customer_id": "1",
            "password": "NewPass123",
        },
        follow_redirects=False,
    )
    assert second.status_code == 302

    conn = connect()
    try:
        account_rows = conn.execute(
            "SELECT email FROM users WHERE email IN ('plainuser@globallyfulfill.com', 'seconduser')"
            " ORDER BY email"
        ).fetchall()
    finally:
        conn.close()
    assert {row["email"] for row in account_rows} == {
        "plainuser@globallyfulfill.com",
        "seconduser",
    }

    for account in ("plainuser@globallyfulfill.com", "seconduser"):
        client = TestClient(app, raise_server_exceptions=False)
        assert _login(client, account, "NewPass123").status_code == 302
        assert client.get("/billing").status_code == 200

    operator = admin.post(
        "/admin/operators",
        data={
            "csrf_token": token,
            "email": "opsplain",
            "email_suffix": "@globallyfulfill.com",
            "password": "NewPass123",
            "customer_ids": "1",
        },
        follow_redirects=False,
    )
    assert operator.status_code == 302
    conn = connect()
    try:
        created = conn.execute(
            "SELECT email FROM users WHERE email = 'opsplain@globallyfulfill.com'"
        ).fetchone()
    finally:
        conn.close()
    assert created is not None


def test_bill_type_filter_and_currency_choices():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    xlsx_payload = _xlsx_bytes()
    published = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "2026-12-08",
            "period_end": "2026-12-14",
            "currency": "EUR",
        },
        files={
            "bill_file": (
                "statement.xlsx",
                xlsx_payload,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        follow_redirects=False,
    )
    assert published.status_code == 302

    xlsx_page = admin.get("/admin/bills?file_type=xlsx")
    assert "statement.xlsx" in xlsx_page.text
    assert "bill.pdf" not in xlsx_page.text
    pdf_page = admin.get("/admin/bills?file_type=pdf")
    assert "bill.pdf" in pdf_page.text
    assert "statement.xlsx" not in pdf_page.text

    form_page = admin.get("/admin/bills")
    assert 'value="CNY"' in form_page.text
    assert 'value="USD"' in form_page.text
    assert 'value="EUR"' in form_page.text
    assert 'value="GBP"' not in form_page.text

    invalid = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "2026-12-15",
            "period_end": "2026-12-21",
            "currency": "GBP",
        },
        files={"bill_file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert invalid.status_code == 400
    assert "Choose CNY, USD or EUR" in invalid.text


def test_bill_detail_has_clear_back_navigation_and_customer_name():
    customer = _customer_client()
    page = customer.get("/billing/bill-cust1-v1")
    assert "Back to bills" in page.text
    assert "Customer One" in page.text
    assert "Customer No. CUST1" not in page.text
    assert 'class="btn btn-secondary" href="/billing"' in page.text

    admin = _admin_client()
    admin_page = admin.get("/billing/bill-cust1-v1")
    assert 'class="btn btn-secondary" href="/admin/bills"' in admin_page.text


def test_customer_function_switch_views():
    admin = _admin_client()
    default = admin.get("/admin/customers")
    assert "Switch function" in default.text
    assert "<h2>Customers</h2>" in default.text
    assert "<h2>Accounts</h2>" not in default.text
    assert 'data-create-modal="customer" hidden' in default.text
    assert 'data-open-create-modal="customer"' in default.text
    assert 'id="user_email"' not in default.text

    create_customer = admin.get("/admin/customers?board=customers&view=create")
    assert 'id="customer_no"' in create_customer.text
    assert 'data-create-modal="customer" >' in create_customer.text
    assert 'id="user_email"' not in create_customer.text

    accounts = admin.get("/admin/customers?board=accounts&view=list")
    assert "<h2>Accounts</h2>" in accounts.text
    assert "<h2>Customers</h2>" not in accounts.text
    assert "one@example.com" in accounts.text
    assert 'data-create-modal="account" hidden' in accounts.text
    assert 'data-open-create-modal="account"' in accounts.text

    create_account = admin.get("/admin/customers?board=accounts&view=create")
    assert 'id="user_email"' in create_account.text
    assert 'data-create-modal="account" >' in create_account.text
    assert 'id="customer_no"' not in create_account.text

    operator = _operator_client()
    denied_create = operator.get("/admin/customers?board=customers&view=create")
    assert 'data-create-modal="customer" hidden' in denied_create.text
    assert 'data-open-create-modal="customer"' not in denied_create.text
    assert 'id="user_email"' not in denied_create.text

    operator_create = operator.get("/admin/customers?board=accounts&view=create")
    assert 'id="user_email"' in operator_create.text

    operator_page = admin.get("/admin/operators?view=create")
    assert 'id="operator_email"' in operator_page.text
    assert 'data-create-modal="operator" >' in operator_page.text
    operator_list = admin.get("/admin/operators")
    assert 'data-create-modal="operator" hidden' in operator_list.text
    assert 'data-open-create-modal="operator"' in operator_list.text

    publish = admin.get("/admin/bills?view=publish")
    assert 'data-drawer  role="dialog"' in publish.text
    audit = admin.get("/admin/audit?days=all&view=audit")
    assert "<h2>Activity history</h2>" in audit.text
    assert "<h2>Download logs</h2>" not in audit.text


def test_create_customer_opens_account_page_with_new_customer_selected():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/customers?board=customers&view=create").text)
    response = admin.post(
        "/admin/customers",
        data={"csrf_token": token, "customer_no": "NEWCO", "name": "New Customer"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert "board=accounts" in response.headers["location"]
    assert "view=create" in response.headers["location"]

    conn = connect()
    try:
        customer_id = conn.execute(
            "SELECT id FROM customers WHERE customer_no = 'NEWCO'"
        ).fetchone()["id"]
    finally:
        conn.close()

    page = admin.get(response.headers["location"])
    assert page.status_code == 200
    assert 'id="user_email"' in page.text
    assert '<option value="{}" selected>'.format(customer_id) in page.text
    assert "New Customer" in page.text


def test_bill_single_date_filter_matches_containing_period():
    admin = _admin_client()
    cases = (
        ("2026-12-01", True),
        ("2026-12-07", True),
        ("2026-12-08", False),
        ("", True),
    )
    for period_date, expected in cases:
        page = admin.get("/admin/bills?period_date={}".format(period_date))
        assert ("bill-cust1-v1" in page.text) is expected


def test_admin_deletes_void_bill_file_and_keeps_audit():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    assert admin.post(
        "/admin/bills/bill-cust1-v1/delete", data={"csrf_token": token}
    ).status_code == 404
    voided = admin.post(
        "/admin/bills/bill-cust1-v1/void",
        data={"csrf_token": token, "reason": "Incorrect bill"},
        follow_redirects=False,
    )
    assert voided.status_code == 302

    conn = connect()
    try:
        file_key = conn.execute(
            "SELECT file_key FROM bills WHERE id = 'bill-cust1-v1'"
        ).fetchone()["file_key"]
    finally:
        conn.close()
    file_path = config.BILL_STORAGE_ROOT / file_key
    preview_cache = file_path.with_name(file_path.name + spreadsheet.PDF_CACHE_SUFFIX)
    preview_cache.write_bytes(b"%PDF-1.4\n%%EOF\n")
    assert file_path.exists()

    response = admin.post(
        "/admin/bills/bill-cust1-v1/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert response.status_code == 302
    assert not file_path.exists()
    assert not preview_cache.exists()

    conn = connect()
    try:
        bill_count = conn.execute(
            "SELECT COUNT(*) AS c FROM bills WHERE id = 'bill-cust1-v1'"
        ).fetchone()["c"]
        audit_count = conn.execute(
            "SELECT COUNT(*) AS c FROM audit_logs WHERE action = 'delete_void_bill'"
        ).fetchone()["c"]
        log_count = conn.execute(
            "SELECT COUNT(*) AS c FROM download_logs WHERE bill_id = 'bill-cust1-v1'"
        ).fetchone()["c"]
    finally:
        conn.close()
    assert bill_count == 0
    assert audit_count == 0
    assert log_count == 0
    assert admin.get("/billing/bill-cust1-v1").status_code == 404


def test_only_uploader_or_admin_can_delete_void_bill():
    operator = _operator_client()
    token = _csrf(operator.get("/admin/bills").text)
    assert operator.post(
        "/admin/bills/bill-cust1-v1/delete", data={"csrf_token": token}
    ).status_code == 404

    conn = connect()
    try:
        operator_id = conn.execute(
            "SELECT id FROM users WHERE email = 'ops@example.com'"
        ).fetchone()["id"]
        conn.execute(
            "UPDATE bills SET status = 'void', created_by = %s WHERE id = 'bill-cust1-v1'",
            (operator_id,),
        )
        conn.commit()
    finally:
        conn.close()

    response = operator.post(
        "/admin/bills/bill-cust1-v1/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert response.status_code == 302
    assert operator.get("/billing/bill-cust1-v1").status_code == 404

    conn = connect()
    try:
        conn.execute("UPDATE bills SET status = 'void', created_by = %s WHERE id = 'bill-cust2-v1'", (operator_id,))
        conn.commit()
    finally:
        conn.close()
    denied = operator.post(
        "/admin/bills/bill-cust2-v1/delete", data={"csrf_token": token}
    )
    assert denied.status_code == 404


def test_legacy_soft_deleted_records_are_purged_and_names_released():
    conn = connect()
    try:
        file_key = conn.execute(
            "SELECT file_key FROM bills WHERE id = 'bill-cust1-v1'"
        ).fetchone()["file_key"]
        conn.execute("UPDATE customers SET deleted_at = '2026-01-01' WHERE id = 1")
        conn.execute("UPDATE users SET deleted_at = '2026-01-01' WHERE email = 'one@example.com'")
        conn.execute(
            "INSERT INTO audit_logs (actor_user_id, action, target_type, target_id, created_at)"
            " VALUES (1, 'legacy', 'customer', 'CUST1', '2026-01-01')"
        )
        conn.execute(
            "INSERT INTO login_attempts (email, ip_address, success, attempted_at)"
            " VALUES ('one@example.com', 'test', 1, '2026-01-01')"
        )
        conn.commit()
        removed_files = deletion.purge_legacy_soft_deleted(conn)
        conn.commit()
    finally:
        conn.close()
    deletion.discard_file_keys(removed_files)

    conn = connect()
    try:
        customer = conn.execute("SELECT id FROM customers WHERE id = 1").fetchone()
        user = conn.execute("SELECT id FROM users WHERE email = 'one@example.com'").fetchone()
        bill = conn.execute("SELECT id FROM bills WHERE id = 'bill-cust1-v1'").fetchone()
        audit = conn.execute("SELECT id FROM audit_logs WHERE action = 'legacy'").fetchone()
        attempt = conn.execute(
            "SELECT id FROM login_attempts WHERE email = 'one@example.com'"
        ).fetchone()
    finally:
        conn.close()
    assert customer is None and user is None and bill is None
    assert audit is None and attempt is None
    assert not (config.BILL_STORAGE_ROOT / file_key).exists()


def test_deleting_operator_also_removes_uploaded_bills_and_files():
    operator = _operator_client()
    admin = _admin_client()
    token = _csrf(admin.get("/admin/operators").text)
    conn = connect()
    try:
        operator_id = conn.execute(
            "SELECT id FROM users WHERE email = 'ops@example.com'"
        ).fetchone()["id"]
        file_key = conn.execute(
            "SELECT file_key FROM bills WHERE id = 'bill-cust1-v1'"
        ).fetchone()["file_key"]
        conn.execute(
            "UPDATE bills SET created_by = %s WHERE id = 'bill-cust1-v1'", (operator_id,)
        )
        conn.execute(
            "INSERT INTO audit_logs (actor_user_id, action, target_type, target_id, created_at)"
            " VALUES (%s, 'publish_bill', 'bill', 'bill-cust1-v1', '2026-01-01')",
            (operator_id,),
        )
        conn.commit()
    finally:
        conn.close()

    response = admin.post(
        "/admin/operators/{}/delete".format(operator_id),
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert not (config.BILL_STORAGE_ROOT / file_key).exists()

    conn = connect()
    try:
        user = conn.execute("SELECT id FROM users WHERE id = %s", (operator_id,)).fetchone()
        bill = conn.execute("SELECT id FROM bills WHERE id = 'bill-cust1-v1'").fetchone()
        audit = conn.execute(
            "SELECT id FROM audit_logs WHERE target_id = 'bill-cust1-v1'"
        ).fetchone()
    finally:
        conn.close()
    assert user is None and bill is None and audit is None


def test_disabling_customer_or_operator_keeps_all_records():
    admin = _admin_client()
    customer_token = _csrf(admin.get("/admin/customers").text)
    assert admin.post(
        "/admin/customers/1/toggle", data={"csrf_token": customer_token}
    ).status_code == 200
    operator_token = _csrf(admin.get("/admin/operators").text)
    assert admin.post(
        "/admin/operators/4/toggle", data={"csrf_token": operator_token}
    ).status_code == 200

    conn = connect()
    try:
        customer = conn.execute("SELECT * FROM customers WHERE id = 1").fetchone()
        operator = conn.execute("SELECT * FROM users WHERE id = 4").fetchone()
        bill_count = conn.execute("SELECT COUNT(*) AS c FROM bills WHERE customer_id = 1").fetchone()["c"]
    finally:
        conn.close()
    assert customer["is_active"] == 0
    assert customer["deleted_at"] is None
    assert operator["is_active"] == 0
    assert operator["deleted_at"] is None
    assert bill_count == 1


def test_single_day_period_and_plain_language_audit():
    admin = _admin_client()
    token = _csrf(admin.get("/admin/bills").text)
    response = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "2026-12-01",
            "period_end": "",
        },
        files={"bill_file": ("single-day.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 302

    conn = connect()
    try:
        bill = conn.execute(
            "SELECT * FROM bills WHERE original_filename = 'single-day.pdf'"
        ).fetchone()
    finally:
        conn.close()
    assert bill["period_start"] == bill["period_end"] == "2026-12-01"

    end_only = admin.post(
        "/admin/bills/publish",
        data={
            "csrf_token": token,
            "customer_id": "1",
            "period_start": "",
            "period_end": "2026-12-03",
        },
        files={"bill_file": ("end-only.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert end_only.status_code == 302
    conn = connect()
    try:
        end_bill = conn.execute(
            "SELECT period_start, period_end FROM bills WHERE original_filename = 'end-only.pdf'"
        ).fetchone()
    finally:
        conn.close()
    assert end_bill["period_start"] == end_bill["period_end"] == "2026-12-03"

    audit = admin.get("/admin/audit?days=all&view=audit")
    assert "Published a bill" in audit.text
    assert bill["bill_no"] in audit.text
    assert "publish_bill" not in audit.text
    assert '{"customer_no"' not in audit.text


def test_xlsx_snapshot_number_formats_and_theme_colors():
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append([1, 2.5, datetime(2026, 12, 22), "=1+1"])
    worksheet["B1"].number_format = "\\$#,##0.00;\\-\\$#,##0.00"
    worksheet["A1"].font = Font(bold=True)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "formats.xlsx"
        path.write_bytes(output.getvalue())
        snapshot = spreadsheet.build_workbook_snapshot(path)

    styles = snapshot["styles"]
    cells = snapshot["sheets"]["sheet-1"]["cellData"][0]
    assert "n" not in styles[cells[0]["s"]]  # a plain number keeps General, not a date pattern
    assert styles[cells[1]["s"]]["n"]["pattern"] == "\\$#,##0.00;\\-\\$#,##0.00"
    assert styles[cells[2]["s"]]["n"]["pattern"] == "yyyy-mm-dd h:mm:ss"  # kept from the file
    assert cells[3]["f"] == "=1+1" and "v" not in cells[3]
    # Excel theme index 1 is "Text 1" (scheme slot 0) and index 0 is "Background 1" (slot 1).
    assert spreadsheet.color_hex(type("C", (), {"type": "theme", "theme": 1, "tint": 0.0})(), ["101010"]) == "101010"
    assert spreadsheet.color_hex(type("C", (), {"type": "theme", "theme": 0, "tint": 0.0})(), ["101010", "F0F0F0"]) == "F0F0F0"


def test_file_name_tooltip_and_menu_order():
    admin = _admin_client()
    page = admin.get("/admin/bills")
    assert 'id="file-name-tooltip"' in page.text
    assert "data-full-name=" in page.text
    detail = admin.get("/billing/bill-cust1-v1").text
    assert detail.count("data-full-name=") >= 1  # the file name stays on the preview tab
    # The summary carries business information, not file bookkeeping.
    assert "Customer One" in detail and "Customer No. CUST1" in detail
    assert "Uploaded by" in detail and "admin@example.com" in detail
    assert "v1 · Published" in detail
    assert "File type" not in detail

    operators_index = page.text.index('href="/admin/operators"')
    audit_index = page.text.index('href="/admin/audit"')
    assert operators_index < audit_index
