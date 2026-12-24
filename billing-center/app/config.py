"""Runtime configuration, read once from environment variables."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Minimal .env loader so local runs need no extra dependency."""
    env_file = BASE_DIR / ".env"
    if not env_file.is_file():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_path(name: str, default: Path) -> Path:
    raw = os.getenv(name)
    if not raw:
        return default
    path = Path(raw)
    return path if path.is_absolute() else (BASE_DIR / path)


SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-insecure-secret-change-me")
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://billing:billing_local_password@127.0.0.1:55432/billing_center",
)
BILL_STORAGE_ROOT = _env_path("BILL_STORAGE_ROOT", BASE_DIR / "storage")

SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "8"))
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "20")) * 1024 * 1024
COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", False)
BUSINESS_TIMEZONE = os.getenv("BUSINESS_TIMEZONE", "Asia/Shanghai")

SESSION_COOKIE = "gf_billing_session"
CSRF_COOKIE = "gf_billing_csrf"

APP_NAME = "Billing Center"
DEFAULT_CURRENCY = "USD"
