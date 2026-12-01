"""s3_key로 받는 경로. 실제 S3 대신 가짜 boto3 클라이언트를 쓴다."""

from types import SimpleNamespace

import pytest

from app.services import storage


class NoSuchKey(Exception):
    pass


class FakeBody:
    def __init__(self, data: bytes | None = None, error: Exception | None = None):
        self.data, self.error, self.closed = data, error, False

    def read(self):
        if self.error:
            raise self.error
        return self.data

    def close(self):
        self.closed = True


class FakeS3:
    exceptions = SimpleNamespace(NoSuchKey=NoSuchKey)

    def __init__(self, body: FakeBody | None = None, error: Exception | None = None):
        self.body, self.error = body, error

    def get_object(self, Bucket, Key):
        if self.error:
            raise self.error
        return {"Body": self.body, "ContentType": "application/pdf"}


@pytest.fixture
def use_s3(monkeypatch):
    settings = SimpleNamespace(s3_bucket="test-bucket", aws_region="ap-northeast-2",
                               aws_access_key_id="", aws_secret_access_key="")
    monkeypatch.setattr(storage, "get_settings", lambda: settings)

    def make(fake: FakeS3) -> FakeS3:
        monkeypatch.setattr(storage.boto3, "client", lambda *a, **kw: fake)
        return fake

    return make


def test_ocr_from_s3_key(client, use_s3, pdf_bytes):
    body = FakeBody(pdf_bytes)
    use_s3(FakeS3(body))
    res = client.post("/ocr", data={"s3_key": "contracts/1.pdf"})
    assert res.status_code == 200, res.text
    assert res.json()["page_count"] == 2
    assert body.closed


def test_body_read_failure_returns_502(client, use_s3):
    body = FakeBody(error=ConnectionResetError("connection reset"))
    use_s3(FakeS3(body))
    res = client.post("/ocr", data={"s3_key": "contracts/1.pdf"})
    assert res.status_code == 502
    assert "본문을 읽지 못했습니다" in res.json()["detail"]
    assert body.closed  # 실패해도 연결은 닫는다


def test_missing_key_returns_502(client, use_s3):
    use_s3(FakeS3(error=NoSuchKey()))
    res = client.post("/ocr", data={"s3_key": "contracts/none.pdf"})
    assert res.status_code == 502 and "파일이 없습니다" in res.json()["detail"]


def test_get_object_failure_returns_502(client, use_s3):
    use_s3(FakeS3(error=PermissionError("AccessDenied")))
    res = client.post("/ocr", data={"s3_key": "contracts/1.pdf"})
    assert res.status_code == 502 and "받지 못했습니다" in res.json()["detail"]
