from pathlib import Path
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient

# Ensure local project modules are imported before any globally installed `app` package.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app.main as main_module


def _client_with_payload(monkeypatch, payload: dict) -> TestClient:
    async def mock_health_payload(_):
        return payload

    monkeypatch.setattr(main_module, "_health_payload", mock_health_payload)

    test_app = FastAPI()
    test_app.add_api_route("/ready", main_module.ready_root, methods=["GET"])
    return TestClient(test_app)


def test_ready_endpoint_returns_200_when_critical_services_connected(monkeypatch):
    payload = {
        "status": "healthy",
        "services": {
            "redis": "connected",
            "mongodb": "connected",
            "pubsub": "connected",
            "gcs": "connected",
            "openai": "connected",
        },
    }

    client = _client_with_payload(monkeypatch, payload)
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "services": payload["services"],
    }


def test_ready_endpoint_returns_503_when_any_critical_service_not_connected(monkeypatch):
    payload = {
        "status": "degraded",
        "services": {
            "redis": "connected",
            "mongodb": "connected",
            "pubsub": "disconnected",
            "gcs": "connected",
            "openai": "connected",
        },
    }

    client = _client_with_payload(monkeypatch, payload)
    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "services": payload["services"],
    }
