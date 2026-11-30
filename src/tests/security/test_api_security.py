from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from src.adapters.rest.fastapi_app import app


@pytest.mark.parametrize(
    "payload",
    [
        {
            "id": "identity-123",
            "provider": "unsupported-provider",
            "email": "valid@example.com",
            "name": "Test User",
        },
        {
            "id": "identity-123",
            "provider": "google",
            "email": "not-an-email",
            "name": "Test User",
        },
    ],
)
def test_invalid_identity_payloads_are_rejected_before_handler(payload, monkeypatch):
    handler = Mock()
    monkeypatch.setattr(
        "src.adapters.rest.fastapi_routes.UserIdentityHandler", handler
    )

    with TestClient(app) as client:
        response = client.post("/user/get-or-create-by-identity", json=payload)

    assert response.status_code == 422
    handler.assert_not_called()


def test_unexpected_handler_error_details_are_not_returned_to_client(monkeypatch):
    class ExplodingHandler:
        def __init__(self, _logger):
            pass

        def get_or_create_user_by_identity(self, *_args):
            raise RuntimeError("internal database credential detail")

    monkeypatch.setattr(
        "src.adapters.rest.fastapi_routes.UserIdentityHandler", ExplodingHandler
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/user/get-or-create-by-identity",
            json={
                "id": "identity-123",
                "provider": "google",
                "email": "valid@example.com",
                "name": "Test User",
            },
        )

    assert response.status_code == 500
    assert "internal database credential detail" not in response.text
