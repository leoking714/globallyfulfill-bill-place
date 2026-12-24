"""Permission, storage and session tests for the Billing Center (spec section 11)."""
import hashlib
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from app import config
from app.db import connect, init_schema, now_iso
from app.main import app
from app.security import hash_password

PASSWORD = "CustomerPass123"
ADMIN_PASSWORD = "AdminPass123"
OPERATOR_PASSWORD = "OperatorPass123"
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"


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
            (email, hash_password(PASSWORD), customer_id, now_iso()),
        )
    conn.execute(
        "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
        " VALUES (%s, %s, 'admin', NULL, 1, %s)",
        ("admin@example.com", hash_password(ADMIN_PASSWORD), now_iso()),
    )

    customer_ids = {
        row["customer_no"]: row["id"] for row in conn.execute("SELECT id, customer_no FROM customers")
    }
    admin_id = conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchone()["id"]
    operator_id = conn.execute(
        "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
        " VALUES (%s, %s, 'operator', NULL, 1, %s) RETURNING id",
        ("ops@example.com", hash_password(OPERATOR_PASSWORD), now_iso()),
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
                "INV-202612-00000{}".format(1 if customer_no == "CUST1" else 2),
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


@pytest.fixture(scope="module")
def client():
    conn = connect()
    try:
        _reset_schema(conn)
        _seed(conn)
    finally:
        conn.close()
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
    assert "Customer No. CUST1" in page.text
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


def test_publish_requires_pdf():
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
        files={"pdf": ("notes.txt", b"not a pdf", "text/plain")},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "Only PDF files" in response.text


def test_publish_rejects_line_total_mismatch():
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
            "line_description": "Service",
            "line_amount": "90.00",
        },
        files={"pdf": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "does not match the bill amount" in response.text


def test_publish_creates_version_two_and_rejects_duplicate():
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
    files = {"pdf": ("bill.pdf", PDF_BYTES, "application/pdf")}

    first = admin.post("/admin/bills/publish", data=payload, files=files, follow_redirects=False)
    assert first.status_code == 302

    conn = connect()
    try:
        versions = [
            row["version"]
            for row in conn.execute(
                "SELECT version FROM bills WHERE customer_id = 1 AND period_start = '2026-12-01'"
                " ORDER BY version"
            )
        ]
    finally:
        conn.close()
    assert versions == [1, 2]

    duplicate = admin.post(
        "/admin/bills/publish",
        data=dict(payload, version="1"),
        files={"pdf": ("bill.pdf", PDF_BYTES, "application/pdf")},
        follow_redirects=False,
    )
    assert duplicate.status_code == 400
    assert "already exists" in duplicate.text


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
    assert "one@example.com" in customers.text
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
        files={"pdf": ("bill.pdf", PDF_BYTES, "application/pdf")},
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
