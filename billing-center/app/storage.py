"""Private bill file storage: validation, atomic writes, safe path resolution."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from fastapi import UploadFile

from . import config

_SAFE_CUSTOMER_NO = re.compile(r"^[A-Za-z0-9_-]{2,32}$")


class UploadError(Exception):
    """Raised when an uploaded PDF fails validation."""


@dataclass
class SavedFile:
    file_key: str
    sha256: str
    size: int
    original_filename: str


def safe_customer_no(customer_no: str) -> str:
    if not _SAFE_CUSTOMER_NO.match(customer_no or ""):
        raise ValueError("customer_no may only contain letters, digits, dash and underscore (2-32).")
    return customer_no


def validate_customer_no(customer_no: str) -> bool:
    return bool(_SAFE_CUSTOMER_NO.match(customer_no or ""))


def storage_root() -> Path:
    root = config.BILL_STORAGE_ROOT
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_path(file_key: str) -> Path:
    """Resolve a stored key inside the private root; reject traversal and absolute paths."""
    if not file_key or file_key.startswith(("/", "\\")) or ".." in Path(file_key).parts:
        raise FileNotFoundError(file_key)
    root = storage_root().resolve()
    path = (root / file_key).resolve()
    if root not in path.parents and path != root:
        raise FileNotFoundError(file_key)
    if not path.is_file():
        raise FileNotFoundError(file_key)
    return path


async def save_pdf(upload: UploadFile, customer_no: str) -> SavedFile:
    """Validate and persist an uploaded customer-version PDF, then return its metadata."""
    filename = (upload.filename or "").strip()
    if not filename:
        raise UploadError("Please choose a PDF file.")
    if not filename.lower().endswith(".pdf"):
        raise UploadError("Only PDF files are accepted (.pdf).")
    if upload.content_type and upload.content_type not in (
        "application/pdf",
        "application/octet-stream",
    ):
        raise UploadError("Only PDF files are accepted (application/pdf).")

    root = storage_root()
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / "{}.part".format(uuid.uuid4().hex)

    total = 0
    header = b""
    try:
        with open(tmp_path, "wb") as handle:
            while True:
                chunk = await upload.read(256 * 1024)
                if not chunk:
                    break
                if not header:
                    header = chunk[:8]
                total += len(chunk)
                if total > config.MAX_UPLOAD_BYTES:
                    raise UploadError(
                        "The PDF is larger than {} MB.".format(config.MAX_UPLOAD_BYTES // (1024 * 1024))
                    )
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())

        if total == 0:
            raise UploadError("The PDF file is empty.")
        if not header.startswith(b"%PDF"):
            raise UploadError("The file is not a valid PDF (missing %PDF header).")

        digest = hashlib.sha256()
        with open(tmp_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)

        customer_dir = root / "customers" / safe_customer_no(customer_no)
        customer_dir.mkdir(parents=True, exist_ok=True)
        file_id = uuid.uuid4().hex
        destination = customer_dir / "{}.pdf".format(file_id)
        os.replace(tmp_path, destination)
        try:
            dir_fd = os.open(str(customer_dir), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

        return SavedFile(
            file_key="customers/{}/{}.pdf".format(customer_no, file_id),
            sha256=digest.hexdigest(),
            size=total,
            original_filename=filename[:200],
        )
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def discard(file_key: Optional[str]) -> None:
    """Remove a stored file when the database write failed."""
    if not file_key:
        return
    try:
        resolve_path(file_key).unlink(missing_ok=True)
    except FileNotFoundError:
        pass


def remove_storage_tree() -> None:
    shutil.rmtree(storage_root(), ignore_errors=True)
