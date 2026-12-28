from __future__ import annotations

from typing import TYPE_CHECKING

from oauth2_provider.models import AccessToken

if TYPE_CHECKING:
    from django.http import HttpRequest


def authenticate_access_token(request: HttpRequest) -> None:
    """Set `request.user` from a BatAI OAuth bearer token, if there isn't a session user.

    Unknown or expired tokens, and tokens of deactivated users, leave the request anonymous.
    """
    if not request.user.is_anonymous:
        return
    token = request.headers.get("Authorization", "").replace("Bearer ", "")
    if not token:
        return
    access_token = AccessToken.objects.select_related("user").filter(token=token).first()
    if (
        access_token
        and not access_token.is_expired()
        and access_token.user
        and access_token.user.is_active
    ):
        request.user = access_token.user
