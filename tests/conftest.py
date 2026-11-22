import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        secret_key="x" * 48,
        admin_username="admin",
        admin_password="s3cret-pass",
        data_dir=tmp_path,
        panos_timeout=5,
        backup_interval_hours=0,
    )


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        c.post("/login", data={"username": "admin", "password": "s3cret-pass"})
        yield c


def pdf_text(response) -> str:
    """The text of a PDF report download, with line breaks flattened."""
    import io

    from pypdf import PdfReader

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    reader = PdfReader(io.BytesIO(response.content))
    return " ".join(" ".join((page.extract_text() or "").split()) for page in reader.pages)
