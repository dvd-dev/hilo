"""Tests for the Hilo custom integration."""

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
import jwt
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hilo.util import LOCATION_HILO_ID_CLAIM

TEST_EMAIL = "user@example.com"
TEST_LOCATION_HILO_ID = "urn:hilo:test:location-1"
OTHER_LOCATION_HILO_ID = "urn:hilo:test:location-2"
TEST_JWT_SECRET = "test-secret-with-at-least-32-bytes!!"


def make_access_token(
    location_hilo_id: str = TEST_LOCATION_HILO_ID, email: str = TEST_EMAIL
) -> str:
    """Return an access token carrying the claims the integration reads."""
    return jwt.encode(
        {"email": email, LOCATION_HILO_ID_CLAIM: [location_hilo_id]},
        TEST_JWT_SECRET,
        algorithm="HS256",
    )


def make_token(location_hilo_id: str = TEST_LOCATION_HILO_ID) -> dict[str, str | int]:
    """Return OAuth token data as stored in a Hilo config entry."""
    return {
        "access_token": make_access_token(location_hilo_id),
        "refresh_token": "mock-refresh-token",
        "token_type": "Bearer",
        "expires_in": 3600,
    }


@contextmanager
def patch_hilo_setup(
    platforms: list[Platform],
    mock_api: MagicMock,
    graphql_location: dict[str, dict[str, list[dict[str, object]]]] | None = None,
) -> Iterator[None]:
    """Patch Hilo network and platform dependencies for setup and reload."""

    async def _create_api(**_kwargs: object) -> MagicMock:
        mock_api._get_device_callbacks = []
        return mock_api

    graphql_init = (
        patch(
            "custom_components.hilo.GraphQlHelper.async_init",
            autospec=True,
            side_effect=lambda helper: helper._handle_query_result(graphql_location),
        )
        if graphql_location is not None
        else patch(
            "custom_components.hilo.GraphQlHelper.async_init", new_callable=AsyncMock
        )
    )
    with (
        patch("custom_components.hilo.PLATFORMS", platforms),
        patch("custom_components.hilo.API.async_create", side_effect=_create_api),
        patch(
            "custom_components.hilo.Hilo.should_signalr_reconnect",
            new_callable=PropertyMock,
            return_value=False,
        ),
        graphql_init,
        patch(
            "custom_components.hilo.GraphQlHelper.subscribe_to_device_updated",
            new_callable=AsyncMock,
        ),
    ):
        yield


@pytest.mark.usefixtures("mock_api")
async def setup_with_selected_platforms(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    platforms: list[Platform],
    mock_api: MagicMock,
    graphql_location: dict[str, dict[str, list[dict[str, object]]]] | None = None,
) -> None:
    """Set up the Hilo integration with the selected platforms.

    When given, graphql_location is handled as the getLocation query result,
    which is where python-hilo loads device readings such as humidity.
    """
    if not hass.config_entries.async_get_entry(entry.entry_id):
        entry.add_to_hass(hass)
    with patch_hilo_setup(platforms, mock_api, graphql_location):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
