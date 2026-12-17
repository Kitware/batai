from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
import requests

from bats_ai.core.views.nabat.nabat_token import request_nabat_tokens

if TYPE_CHECKING:
    from django.test import Client

REFRESH_URL = "/api/v1/nabat/token/refresh"
KEYCLOAK_BASE_URL = "https://keycloak.example.com/auth/realms/NABAT"


@pytest.fixture(autouse=True)
def nabat_oidc_settings(settings):
    settings.BATAI_NABAT_OIDC_BASE_URL = KEYCLOAK_BASE_URL
    settings.BATAI_NABAT_OIDC_CLIENT_ID = "batai"
    settings.BATAI_NABAT_OIDC_CLIENT_SECRET = "test-secret"


def _keycloak_response(status_code: int, body: dict) -> MagicMock:
    response = MagicMock(status_code=status_code, text=str(body))
    response.json.return_value = body
    return response


@pytest.fixture
def keycloak_post():
    with patch("bats_ai.core.views.nabat.nabat_token.requests.post") as mock_post:
        yield mock_post


@pytest.mark.django_db
def test_refresh_returns_keycloak_tokens(client: Client, keycloak_post: MagicMock):
    tokens = {
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "expires_in": 900,
        "refresh_expires_in": 1800,
        "token_type": "Bearer",
    }
    keycloak_post.return_value = _keycloak_response(200, tokens)

    resp = client.post(REFRESH_URL, {"refresh_token": "old-refresh"})

    assert resp.status_code == 200
    assert resp.json() == tokens
    keycloak_post.assert_called_once()
    args, kwargs = keycloak_post.call_args
    assert args[0] == f"{KEYCLOAK_BASE_URL}/protocol/openid-connect/token"
    assert kwargs["data"] == {
        "grant_type": "refresh_token",
        "refresh_token": "old-refresh",
        "client_id": "batai",
        "client_secret": "test-secret",
    }


@pytest.mark.django_db
def test_refresh_rejected_by_keycloak(client: Client, keycloak_post: MagicMock):
    keycloak_post.return_value = _keycloak_response(
        400, {"error": "invalid_grant", "error_description": "Session not active"}
    )

    resp = client.post(REFRESH_URL, {"refresh_token": "expired-refresh"})

    # Keycloak's status is passed through so the client can tell a dead session (4xx)
    # from a transient failure (5xx), but its error details are not.
    assert resp.status_code == 400
    assert resp.json() == {"error": "Keycloak token exchange failed."}


@pytest.mark.django_db
def test_refresh_keycloak_unreachable(client: Client, keycloak_post: MagicMock):
    keycloak_post.side_effect = requests.ConnectionError("connection refused")

    resp = client.post(REFRESH_URL, {"refresh_token": "some-refresh"})

    assert resp.status_code == 500
    assert resp.json() == {"error": "Keycloak token exchange failed"}


@pytest.mark.django_db
def test_refresh_requires_refresh_token(client: Client, keycloak_post: MagicMock):
    resp = client.post(REFRESH_URL, {})

    assert resp.status_code == 422
    keycloak_post.assert_not_called()


def test_grant_cannot_override_client_credentials(keycloak_post: MagicMock):
    keycloak_post.return_value = _keycloak_response(200, {"access_token": "a"})

    request_nabat_tokens(
        {
            "grant_type": "refresh_token",
            "refresh_token": "r",
            "client_id": "other-client",
            "client_secret": "other-secret",
        }
    )

    data = keycloak_post.call_args.kwargs["data"]
    assert data["client_id"] == "batai"
    assert data["client_secret"] == "test-secret"
