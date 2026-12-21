from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from reportlab.lib.styles import getSampleStyleSheet

from app.services.pdf.sections_photos import build_photo_link
from app.services.supabase_storage import (
    _extract_signed_url,
    create_signed_storage_url,
    extract_storage_path,
)


def test_extract_storage_path_accepts_raw_object_path():
    assert extract_storage_path("checks/photo-123.jpg") == "checks/photo-123.jpg"


def test_extract_storage_path_accepts_legacy_public_url():
    url = "https://example.supabase.co/storage/v1/object/public/vehicle-checks/checks/photo%201.jpg"
    assert extract_storage_path(url) == "checks/photo 1.jpg"


def test_extract_storage_path_accepts_signed_url_with_token():
    url = "https://example.supabase.co/storage/v1/object/sign/vehicle-checks/signatures/client.png?token=abc"
    assert extract_storage_path(url) == "signatures/client.png"


def test_extract_storage_path_rejects_other_bucket_and_folder():
    assert extract_storage_path(
        "https://example.supabase.co/storage/v1/object/public/other-bucket/checks/a.jpg"
    ) is None
    assert extract_storage_path("avatars/user.png") is None


def test_extract_signed_url_accepts_sdk_string_and_dict_shapes():
    assert _extract_signed_url("https://signed.example/file") == "https://signed.example/file"
    assert _extract_signed_url({"signedURL": "/signed/file"}) == "/signed/file"
    assert _extract_signed_url({"data": {"signedUrl": "/signed/nested"}}) == "/signed/nested"


def test_create_signed_storage_url_uses_resolved_path_and_expiry():
    calls = []

    class FakeBucket:
        def create_signed_url(self, path, expires_in):
            calls.append((path, expires_in))
            return {"signedURL": "https://signed.example/photo"}

    class FakeStorage:
        def from_(self, bucket):
            assert bucket == "vehicle-checks"
            return FakeBucket()

    client = SimpleNamespace(storage=FakeStorage())
    result = create_signed_storage_url(
        "https://example.supabase.co/storage/v1/object/public/vehicle-checks/checks/photo.jpg",
        expires_in=600,
        client=client,
    )

    assert result == "https://signed.example/photo"
    assert calls == [("checks/photo.jpg", 600)]


def test_create_signed_storage_url_returns_none_for_missing_object():
    class MissingObjectError(Exception):
        status_code = 404

    class FakeBucket:
        def create_signed_url(self, path, expires_in):
            raise MissingObjectError("not found")

    class FakeStorage:
        def from_(self, bucket):
            return FakeBucket()

    client = SimpleNamespace(storage=FakeStorage())
    assert create_signed_storage_url("checks/missing.jpg", client=client) is None


def test_pdf_photo_caption_does_not_embed_temporary_url():
    photo = SimpleNamespace(file_url="https://signed.example/photo?token=temporary")
    paragraph = build_photo_link(photo, getSampleStyleSheet())

    assert "Photo intégrée au présent PDF" in paragraph.getPlainText()
    assert "signed.example" not in paragraph.getPlainText()
    assert "<link" not in paragraph.getPlainText()


def test_create_signed_storage_url_rejects_invalid_reference():
    with pytest.raises(HTTPException) as error:
        create_signed_storage_url("https://example.com/not-a-storage-url")
    assert error.value.status_code == 500
