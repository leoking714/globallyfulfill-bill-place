"""Display formatting shared by templates and admin pages."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from . import config


def money(amount_minor: Optional[int], currency: str) -> str:
    """USD 4,030.49 / −USD 120.00 (spec 7.3)."""
    if amount_minor is None:
        return "—"
    sign = "−" if amount_minor < 0 else ""
    absolute = abs(int(amount_minor))
    whole, cents = divmod(absolute, 100)
    unit = (currency or "").strip().upper()
    return "{}{}{:,}.{:02d}".format(sign, unit + " " if unit else "", whole, cents)


def money_plain(amount_minor: Optional[int]) -> str:
    """4,030.49 without currency, for compact table cells."""
    if amount_minor is None:
        return "—"
    absolute = abs(int(amount_minor))
    whole, cents = divmod(absolute, 100)
    prefix = "−" if amount_minor < 0 else ""
    return "{}{:,}.{:02d}".format(prefix, whole, cents)


def period_label(period_start: str, period_end: str) -> str:
    if period_start == period_end:
        return period_start
    return "{} – {}".format(period_start, period_end)


def date_label(value: Optional[str]) -> str:
    return value or "—"


def version_label(version: Optional[int]) -> str:
    return "v{}".format(version) if version else "—"


def file_size_label(num_bytes: Optional[int]) -> str:
    if not num_bytes:
        return "—"
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return "{:.0f} {}".format(size, unit) if unit == "B" else "{:.1f} {}".format(size, unit)
        size /= 1024
    return "{:.1f} GB".format(size)


def local_datetime(value: Optional[str], with_seconds: bool = False) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    localized = parsed.astimezone(ZoneInfo(config.BUSINESS_TIMEZONE))
    fmt = "%Y-%m-%d %H:%M:%S" if with_seconds else "%Y-%m-%d %H:%M"
    return localized.strftime(fmt)


def today_in_business_tz() -> str:
    """Best-effort Asia/Shanghai date; falls back to local date when tz data is missing."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(config.BUSINESS_TIMEZONE)).strftime("%Y-%m-%d")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d")
