from fastapi.testclient import TestClient

from drx import __version__
from drx.api import app


def test_root_reports_release_version() -> None:
    response = TestClient(app).get("/")
    assert response.status_code == 200
    assert response.json() == {"name": "DevRelay-X", "version": __version__}
    assert app.version == __version__


def test_health_endpoint() -> None:
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
