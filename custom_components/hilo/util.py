"""Utility functions for the Hilo integration."""

from __future__ import annotations

import jwt

# TODO: Move these functions to python-hilo and delete this file
LOCATION_HILO_ID_CLAIM = "urn:com:hiloenergie:profile:location_hilo_id"


def email_from_token(access_token: str) -> str:
    """Return the email claimed by an access token."""
    claims = jwt.decode(access_token, options={"verify_signature": False})
    return claims["email"]


def location_hilo_id_from_token(access_token: str) -> str:
    """Return the location Hilo ID claimed by an access token."""
    claims = jwt.decode(access_token, options={"verify_signature": False})
    return claims[LOCATION_HILO_ID_CLAIM][0]
