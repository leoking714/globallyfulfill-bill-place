"""Private bill file storage: validation, atomic writes, safe path resolution."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from fastapi import UploadFile
from openpyxl import load_workbook

from . import config

_SAFE_CUSTOMER_NO = re.compile(r"^[A-Za-z0-9_-]{2,32}$")
_SUPPORTED_EXTENSIONS = {".pdf", ".xlsx"}
_ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "application/zip",
    "application/x-zip-compressed",
    "application/octet-stream",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_MAX_XLSX_ENTRIES = 2000
_MAX_XLSX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024


class UploadError(Exception):
    """Raised when an uploaded bill file fails validation."""


@dataclass
class SavedFile:
    file_key: str
    sha256: str
    size: int
    original_filename: str
    file_type: str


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


def _validate_pdf(path: Path, header: bytes, size: int) -> None:
    if not header.startswith(b"%PDF"):
        raise UploadError("The file is not a valid PDF (missing %PDF header).")
    with path.open("rb") as handle:
        handle.seek(max(0, size - 2048))
        if b"%%EOF" not in handle.read():
            raise UploadError("The file is not a valid PDF (missing %%EOF marker).")


def _validate_xlsx(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            required = {"[Content_Types].xml", "xl/workbook.xml"}
            if not required.issubset(names):
                raise UploadError("The file is not a valid XLSX workbook.")
            infos = archive.infolist()
            if len(infos) > _MAX_XLSX_ENTRIES:
                raise UploadError("The XLSX workbook contains too many entries.")
            if sum(info.file_size for info in infos) > _MAX_XLSX_UNCOMPRESSED_BYTES:
                raise UploadError("The XLSX workbook is too large after decompression.")
        with path.open("rb") as handle:
            workbook = load_workbook(handle, read_only=True, data_only=False, keep_links=False)
            workbook.close()
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError("The file is not a valid XLSX workbook.") from exc


def save_bill_file(upload: UploadFile, customer_no: str) -> SavedFile:
    """Validate and persist a PDF or XLSX, then return its stored metadata."""
    filename = (upload.filename or "").strip()
    if not filename:
        raise UploadError("Please choose a PDF or XLSX file.")
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    extension = Path(filename).suffix.lower()
    if extension not in _SUPPORTED_EXTENSIONS:
        raise UploadError("Only PDF and XLSX files are accepted.")
    if upload.content_type and upload.content_type not in _ALLOWED_CONTENT_TYPES:
        raise UploadError("Only PDF and XLSX content types are accepted.")

    root = storage_root()
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / "{}.part".format(uuid.uuid4().hex)

    total = 0
    header = b""
    try:
        with open(tmp_path, "wb") as handle:
            while True:
                chunk = upload.file.read(256 * 1024)
                if not chunk:
                    break
                if not header:
                    header = chunk[:8]
                total += len(chunk)
                if total > config.MAX_UPLOAD_BYTES:
                    raise UploadError(
                        "The bill file is larger than {} MB.".format(
                            config.MAX_UPLOAD_BYTES // (1024 * 1024)
                        )
                    )
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())

        if total == 0:
            raise UploadError("The bill file is empty.")
        file_type = extension[1:]
        if file_type == "pdf":
            _validate_pdf(tmp_path, header, total)
        else:
            _validate_xlsx(tmp_path)

        digest = hashlib.sha256()
        with open(tmp_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)

        customer_dir = root / "customers" / safe_customer_no(customer_no)
        customer_dir.mkdir(parents=True, exist_ok=True)
        file_id = uuid.uuid4().hex
        destination = customer_dir / "{}.{}".format(file_id, file_type)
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
            file_key="customers/{}/{}.{}".format(customer_no, file_id, file_type),
            sha256=digest.hexdigest(),
            size=total,
            original_filename=filename[:200],
            file_type=file_type,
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
