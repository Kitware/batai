from __future__ import annotations

import logging

from django.conf import settings
from django.http import HttpRequest, JsonResponse
from ninja import Form, Router, Schema
import requests

logger = logging.getLogger(__name__)
router = Router()


def request_nabat_tokens(grant: dict[str, str]) -> JsonResponse:
    """POST `grant` to NABat's Keycloak token endpoint and relay the result.

    BatAI is a confidential Keycloak client, so every grant (authorization code or
    refresh) has to go through the backend to attach the client secret. The client
    credentials are applied last so a caller-supplied field can never override them.

    Returns Keycloak's token response unchanged on success, or a generic error with
    Keycloak's status code (500 if Keycloak couldn't be reached or answered garbage).
    """
    grant_type = grant.get("grant_type")
    try:
        response = requests.post(
            f"{settings.BATAI_NABAT_OIDC_BASE_URL}/protocol/openid-connect/token",
            data={
                **grant,
                "client_id": settings.BATAI_NABAT_OIDC_CLIENT_ID,
                "client_secret": settings.BATAI_NABAT_OIDC_CLIENT_SECRET,
            },
            timeout=30,
        )
        response_json = response.json()
        if response.status_code != 200:
            logger.error(
                "Keycloak %s token request rejected: %s - %s",
                grant_type,
                response.status_code,
                response.text,
            )
            return JsonResponse(
                {"error": "Keycloak token exchange failed."}, status=response.status_code
            )
        return JsonResponse(response_json, status=200)
    except Exception:
        logger.exception("Keycloak %s token request failed", grant_type)
        return JsonResponse({"error": "Keycloak token exchange failed"}, status=500)


class NABatTokenRefreshSchema(Schema):
    refresh_token: str


@router.post("/refresh", auth=None)
def refresh_nabat_tokens(request: HttpRequest, payload: Form[NABatTokenRefreshSchema]):
    """Exchange a NABat refresh token for a new access token (and possibly a new refresh token).

    The refresh token itself is the credential here, so no other auth is required. It's
    taken from the form body rather than a query parameter so it never lands in access
    logs. If Keycloak rotates refresh tokens, the response carries a new one and the old
    one stops working, so the caller must replace both tokens.
    """
    return request_nabat_tokens(
        {"grant_type": "refresh_token", "refresh_token": payload.refresh_token}
    )
