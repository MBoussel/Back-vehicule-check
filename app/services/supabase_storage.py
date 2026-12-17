from __future__ import annotations

import mimetypes
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from supabase import Client, create_client

from app.core.config import settings

SIGNED_URL_TTL_SECONDS = 60 * 60


def get_supabase_client() -> Client:
    if not settings.supabase_url or not settings.supabase_key:
        raise HTTPException(
            status_code=500,
            detail="Supabase configuration is missing in .env",
        )
    return create_client(settings.supabase_url, settings.supabase_key)


def build_storage_path(filename: str, folder: str = "checks") -> str:
    extension = Path(filename).suffix.lower()
    return f"{folder}/{uuid4().hex}{extension}"


def extract_storage_path(reference: str) -> str | None:
    """Resolve object paths from new path values and legacy Supabase URLs."""
    if not reference:
        return None

    parsed = urlparse(reference)
    if not parsed.scheme and not parsed.netloc:
        candidate = unquote(parsed.path).lstrip("/")
        if candidate.startswith(f"{settings.supabase_storage_bucket}/"):
            candidate = candidate[len(settings.supabase_storage_bucket) + 1:]
        return candidate if candidate.startswith(("checks/", "signatures/", "licenses/")) else None

    if "/object/" not in parsed.path:
        return None

    tail = parsed.path.split("/object/", 1)[1]
    parts = tail.split("/", 2)
    if len(parts) != 3:
        return None

    access_mode, bucket, object_path = parts
    if access_mode not in {"public", "sign", "authenticated"}:
        return None
    if bucket != settings.supabase_storage_bucket:
        return None

    object_path = unquote(object_path).lstrip("/")
    if not object_path.startswith(("checks/", "signatures/", "licenses/")):
        return None
    return object_path


def _extract_signed_url(response) -> str:
    if isinstance(response, str) and response:
        return response
    if isinstance(response, dict):
        for key in ("signedURL", "signedUrl", "signed_url"):
            value = response.get(key)
            if isinstance(value, str) and value:
                return value
        if response.get("data") is not None:
            return _extract_signed_url(response["data"])
    raise HTTPException(status_code=502, detail="Could not create a temporary storage URL")


def create_signed_storage_url(
    reference: str | None,
    expires_in: int = SIGNED_URL_TTL_SECONDS,
    client: Client | None = None,
) -> str | None:
    if not reference:
        return None

    storage_path = extract_storage_path(reference)
    if storage_path is None:
        raise HTTPException(status_code=500, detail="Stored file reference is invalid")

    try:
        storage = (client or get_supabase_client()).storage.from_(
            settings.supabase_storage_bucket
        )
        return _extract_signed_url(storage.create_signed_url(storage_path, expires_in))
    except HTTPException:
        raise
    except Exception as error:
        # A few legacy photo rows point to files that no longer exist.
        # Keep the check API usable and let the UI show that image as unavailable.
        status_code = getattr(error, "status_code", None)
        if status_code == 404 or "object not found" in str(error).lower():
            return None
        raise HTTPException(
            status_code=502,
            detail="Unable to create a temporary link for a stored file",
        ) from error


def upload_bytes_to_supabase(
    *,
    file_bytes: bytes,
    filename: str,
    folder: str = "checks",
    content_type: str | None = None,
) -> dict:
    if not filename:
        raise HTTPException(status_code=400, detail="File name is missing")
    if not file_bytes:
        raise HTTPException(status_code=400, detail="File is empty")
    if folder not in {"checks", "signatures", "licenses"}:
        raise HTTPException(status_code=400, detail="Invalid storage folder")

    detected_content_type = (
        content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    )
    storage_path = build_storage_path(filename, folder)
    supabase = get_supabase_client()

    try:
        supabase.storage.from_(settings.supabase_storage_bucket).upload(
            path=storage_path,
            file=file_bytes,
            file_options={
                "content-type": detected_content_type,
                "upsert": "false",
            },
        )
        signed_url = create_signed_storage_url(storage_path, client=supabase)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=502, detail="File upload failed") from error

    return {
        "file_name": filename,
        "storage_path": storage_path,
        "file_url": signed_url,
        "content_type": detected_content_type,
    }


async def upload_file_to_supabase(file: UploadFile, folder: str = "checks") -> dict:
    if not file.filename:
        raise HTTPException(status_code=400, detail="File name is missing")
    return upload_bytes_to_supabase(
        file_bytes=await file.read(),
        filename=file.filename,
        folder=folder,
        content_type=file.content_type,
    )
