"""Create the database schema, an admin account, and optional demo data.

Usage:
    python -m app.init_db --admin-email admin@example.com [--admin-password '...'] [--demo]
"""
from __future__ import annotations

import argparse
import hashlib
import secrets
import sys
import uuid

from . import config, storage
from .db import connect, init_schema, now_iso
from .security import hash_password

DEMO_PASSWORD = "DemoPass123"


def _escape_pdf(text: str) -> str:
    safe = text.encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(lines):
    """Return a minimal single-page PDF (Helvetica) with one line per entry."""
    stream = "BT\n/F1 10 Tf\n40 800 Td\n14 TL\n"
    for line in lines:
        stream += "({}) Tj\nT*\n".format(_escape_pdf(line))
    stream += "ET"

    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842]"
        " /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Length {} >>\nstream\n{}\nendstream".format(len(stream.encode("latin-1")), stream),
    ]

    out = b"%PDF-1.4\n"
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += "{} 0 obj\n{}\nendobj\n".format(index, body).encode("latin-1")
    xref_at = len(out)
    out += "xref\n0 {}\n".format(len(objects) + 1).encode("latin-1")
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += "{:010d} 00000 n \n".format(offset).encode("latin-1")
    out += "trailer\n<< /Size {} /Root 1 0 R >>\nstartxref\n{}\n%%EOF\n".format(
        len(objects) + 1, xref_at
    ).encode("latin-1")
    return out


DEMO_CUSTOMERS = [
    ("61287", "Globally Fulfill Apparel Inc.", "finance@globally-fulfill.example"),
    ("60103", "Northline Supply Co.", "ap@northline.example"),
    ("DAXUEN", "Daxuen Trading Ltd.", "finance@daxuen.example"),
]

DEMO_BILLS = {
    "61287": [
        ("2026-12-14", "2026-12-20", "2026-12-21", 403049, "USD", 2, "published", None),
        ("2026-12-14", "2026-12-20", "2026-12-21", 405512, "USD", 1, "published", None),
        ("2026-12-07", "2026-12-13", "2026-12-14", 388210, "USD", 1, "published", None),
        ("2026-11-30", "2026-12-06", "2026-12-07", 512040, "USD", 1, "published", None),
        ("2026-11-23", "2026-11-29", "2026-11-30", 298760, "USD", 1, "published", None),
        ("2026-11-16", "2026-11-22", "2026-11-23", 341880, "USD", 1, "published", None),
        ("2025-12-08", "2025-12-14", "2025-12-15", 265300, "USD", 1, "published", None),
    ],
    "60103": [
        ("2026-12-01", "2026-12-15", "2026-12-16", 1028800, "USD", 1, "published", None),
        ("2026-11-16", "2026-11-30", "2026-12-01", 962450, "USD", 1, "published", None),
        ("2026-12-08", "2026-12-14", "2026-12-15", 223400, "USD", 1, "void",
         "Duplicate of the 1–15 December statement; voided before release."),
    ],
    "DAXUEN": [
        ("2026-12-01", "2026-12-31", "2026-12-31", 1780400, "CNY", 1, "published", None),
        ("2026-11-01", "2026-11-30", "2026-11-30", 1920300, "CNY", 1, "published", None),
    ],
}

DEMO_LINES = [
    ("Short-sleeve tee — print & pack", "TEE-100", 220, "US", 42000),
    ("Hoodie — pick, pack & label", "HD-240", 86, "US", 0),
    ("Poly mailer & dunnage", "PKG-12", 306, "US", 12000),
]


def _demo_line_amounts(total_minor: int):
    """Split the bill total into three line amounts that add up exactly."""
    first = int(total_minor * 0.46)
    second = int(total_minor * 0.36)
    third = total_minor - first - second
    return [first, second, third]


def _write_demo_pdf(customer_no, bill):
    period = "{} - {}".format(bill["period_start"], bill["period_end"])
    lines = [
        "Globallyfulfill  |  Billing Statement",
        "Apparel Fulfillment Expert in China",
        "",
        "Customer No.:    {}".format(customer_no),
        "Billing period:  {}".format(period),
        "Bill date:       {}".format(bill["bill_date"]),
        "Version:         v{}".format(bill["version"]),
        "",
        "No.  Description                              Qty     Amount",
        "-" * 68,
    ]
    for index, line in enumerate(bill["lines"], start=1):
        lines.append(
            "{:<4} {:<40} {:<7} {:>10}".format(
                index,
                line["description"][:40],
                line["quantity"],
                "{:,.2f}".format(line["amount_minor"] / 100.0),
            )
        )
    lines.extend(
        [
            "-" * 68,
            "Total: {} {:,.2f}".format(bill["currency"], bill["amount_minor"] / 100.0),
            "",
            "This statement is the customer-version copy. Prices and internal cost",
            "breakdowns are not included.",
        ]
    )
    payload = build_pdf(lines)

    customer_dir = storage.storage_root() / "customers" / customer_no
    customer_dir.mkdir(parents=True, exist_ok=True)
    file_name = "{}.pdf".format(uuid.uuid4().hex)
    path = customer_dir / file_name
    path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    return "customers/{}/{}".format(customer_no, file_name), digest, len(payload)


def seed_admin(conn, email: str, password: str, reset: bool = False) -> None:
    email = email.strip().lower()
    existing = conn.execute("SELECT * FROM users WHERE email = %s", (email,)).fetchone()
    if existing:
        if reset:
            conn.execute(
                "UPDATE users SET password_hash = %s, is_active = 1, role = 'admin' WHERE id = %s",
                (hash_password(password), existing["id"]),
            )
            conn.execute("DELETE FROM sessions WHERE user_id = %s", (existing["id"],))
            conn.commit()
            print("Admin password reset for {}".format(email))
        else:
            print("Admin {} already exists (use --reset-admin to reset the password).".format(email))
        return
    conn.execute(
        "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
        " VALUES (%s, %s, 'admin', NULL, 1, %s)",
        (email, hash_password(password), now_iso()),
    )
    conn.commit()
    print("Admin account created: {}".format(email))


def seed_demo(conn) -> None:
    if conn.execute("SELECT COUNT(*) AS c FROM customers").fetchone()["c"]:
        print("Demo data skipped: customers already exist.")
        return

    customer_ids = {}
    for customer_no, name, email in DEMO_CUSTOMERS:
        customer_id = conn.execute(
            "INSERT INTO customers (customer_no, name, is_active, created_at)"
            " VALUES (%s, %s, 1, %s) RETURNING id",
            (customer_no, name, now_iso()),
        ).fetchone()["id"]
        customer_ids[customer_no] = customer_id
        conn.execute(
            "INSERT INTO users (email, password_hash, role, customer_id, is_active, created_at)"
            " VALUES (%s, %s, 'customer', %s, 1, %s)",
            (email, hash_password(DEMO_PASSWORD), customer_id, now_iso()),
        )

    admin = conn.execute("SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1").fetchone()
    created_by = admin["id"] if admin else None

    for customer_no, bills in DEMO_BILLS.items():
        for period_start, period_end, bill_date, amount_minor, currency, version, status, void_reason in bills:
            amounts = _demo_line_amounts(amount_minor)
            lines = []
            for index, (description, sku, quantity, country, shipping_minor) in enumerate(DEMO_LINES):
                lines.append(
                    {
                        "description": description,
                        "sku": sku,
                        "quantity": quantity,
                        "country": country,
                        "shipping_minor": shipping_minor,
                        "amount_minor": amounts[index],
                    }
                )
            bill = {
                "period_start": period_start,
                "period_end": period_end,
                "bill_date": bill_date,
                "version": version,
                "currency": currency,
                "amount_minor": amount_minor,
                "lines": lines,
            }
            file_key, sha256, size = _write_demo_pdf(customer_no, bill)
            bill_id = str(uuid.uuid4())
            sequence = conn.execute("SELECT nextval('bill_no_seq') AS value").fetchone()["value"]
            bill_no = "INV-{}-{:06d}".format(bill_date[:7].replace("-", ""), int(sequence))
            published_at = "{}T02:15:00+00:00".format(bill_date)
            conn.execute(
                "INSERT INTO bills (id, bill_no, customer_id, period_start, period_end, bill_date, amount_minor,"
                " currency, version, status, void_reason, file_key, file_sha256, file_size,"
                " original_filename, notes, created_by, created_at, published_at, voided_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, %s, %s, %s, %s)",
                (
                    bill_id,
                    bill_no,
                    customer_ids[customer_no],
                    period_start,
                    period_end,
                    bill_date,
                    amount_minor,
                    currency,
                    version,
                    status,
                    void_reason,
                    file_key,
                    sha256,
                    size,
                    "{}-{}-{}.pdf".format(customer_no, period_end, version),
                    created_by,
                    published_at,
                    published_at,
                    published_at if status == "void" else None,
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

    print("Demo data created:")
    for customer_no, name, email in DEMO_CUSTOMERS:
        print("  customer {} · {} · login {}".format(customer_no, name, email))
    print("  demo password for all customer accounts: {}".format(DEMO_PASSWORD))


def _database_label() -> str:
    """Hide credentials when printing the connection target."""
    try:
        from urllib.parse import urlsplit

        parts = urlsplit(config.DATABASE_URL)
        return "{}:{}{}".format(parts.hostname, parts.port or 5432, parts.path)
    except ValueError:
        return "postgresql (configured via DATABASE_URL)"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Initialize the Billing Center database.")
    parser.add_argument("--admin-email", default="admin@globallyfulfill.com")
    parser.add_argument("--admin-password", default=None)
    parser.add_argument("--reset-admin", action="store_true", help="Reset the admin password.")
    parser.add_argument("--demo", action="store_true", help="Seed demo customers and bills.")
    args = parser.parse_args(argv)

    config.BILL_STORAGE_ROOT.mkdir(parents=True, exist_ok=True)

    password = args.admin_password or secrets.token_urlsafe(12)
    generated = args.admin_password is None

    conn = connect()
    try:
        init_schema(conn)
        seed_admin(conn, args.admin_email, password, reset=args.reset_admin)
        if args.demo:
            seed_demo(conn)
        tables = conn.execute(
            "SELECT COUNT(*) AS c FROM customers"
        ).fetchone()["c"]
    finally:
        conn.close()

    print("Database: {}".format(_database_label()))
    print("Private storage: {}".format(config.BILL_STORAGE_ROOT))
    print("Customers: {}".format(tables))
    if generated:
        print("Generated admin password (store it safely): {}".format(password))
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
