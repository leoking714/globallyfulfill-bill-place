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


APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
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
TRUSTED_PROXY_IPS = frozenset(
    value.strip()
    for value in os.getenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1").split(",")
    if value.strip()
)

SESSION_COOKIE = "gf_billing_session"
CSRF_COOKIE = "gf_billing_csrf"

APP_NAME = "Billing Center"
DEFAULT_CURRENCY = "USD"


def validate_config() -> None:
    """Reject insecure production settings before opening the database or storage."""
    if APP_ENV != "production":
        return
    if len(SECRET_KEY) < 32 or SECRET_KEY.startswith(("dev-only", "change-me")):
        raise RuntimeError("Production requires a strong, non-default SECRET_KEY.")
    if not COOKIE_SECURE:
        raise RuntimeError("Production requires SESSION_COOKIE_SECURE=1.")
