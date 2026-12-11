"""Utility functions for the Hilo integration."""

from __future__ import annotations

import jwt

# TODO: Move these functions to python-hilo and delete this file
LOCATION_HILO_ID_CLAIM = "urn:com:hiloenergie:profile:location_hilo_id"


class InvalidTokenError(Exception):
    """The access token cannot be read or lacks an expected claim."""


def email_from_token(access_token: str) -> str:
    """Return the email claimed by an access token."""
    claims = jwt.decode(access_token, options={"verify_signature": False})
    return claims["email"]


def location_hilo_id_from_token(access_token: str) -> str:
    """Return the location Hilo ID claimed by an access token."""
    try:
        claims = jwt.decode(access_token, options={"verify_signature": False})
        return claims[LOCATION_HILO_ID_CLAIM][0]
    except (jwt.PyJWTError, KeyError, IndexError) as err:
        raise InvalidTokenError from err
