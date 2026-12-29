"""Test component setup."""

from unittest.mock import MagicMock, patch

from aiohttp import ClientConnectionError, ClientResponseError
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
import jwt
from pyhilo.exceptions import InvalidCredentialsError, RequestError
from pyhilo.signalr import SignalREvent
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.hilo.const import CONF_TRACK_UNKNOWN_SOURCES, DOMAIN
from custom_components.hilo.util import LOCATION_HILO_ID_CLAIM

from . import (
    TEST_EMAIL,
    TEST_JWT_SECRET,
    TEST_LOCATION_HILO_ID,
    make_token,
    setup_with_selected_platforms,
)


async def test_async_setup(hass):
    """Test the component gets setup."""
    assert await async_setup_component(hass, DOMAIN, {}) is True


def _client_response_error(status: int) -> ClientResponseError:
    return ClientResponseError(request_info=MagicMock(), history=(), status=status)


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ConfigEntryNotReady(), id="token_refresh_not_ready"),
        pytest.param(RequestError("boom"), id="hilo_request_error"),
        pytest.param(_client_response_error(503), id="server_error"),
        pytest.param(ClientConnectionError(), id="connection_error"),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
async def test_setup_entry_retries_on_transient_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, error: Exception
) -> None:
    """Test setup is retried when Hilo or the network is unavailable."""
    mock_config_entry.add_to_hass(hass)

    with patch("custom_components.hilo.API.async_create", side_effect=error):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ConfigEntryAuthFailed(), id="token_refresh_auth_failed"),
        pytest.param(InvalidCredentialsError(), id="invalid_credentials"),
        pytest.param(_client_response_error(400), id="token_refresh_bad_request"),
        pytest.param(_client_response_error(401), id="token_refresh_unauthorized"),
    ],
)
async def test_setup_entry_starts_reauth_on_auth_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, error: Exception
) -> None:
    """Test a reauth flow is started when the credentials are rejected."""
    mock_config_entry.add_to_hass(hass)

    with patch("custom_components.hilo.API.async_create", side_effect=error):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert [
        flow["context"]["source"]
        for flow in mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    ] == [SOURCE_REAUTH]


async def test_setup_entry_from_newer_minor_version(
    hass: HomeAssistant, mock_api: MagicMock
) -> None:
    """Test an entry migrated by a newer release still loads after a downgrade."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"auth_implementation": "hilo", "token": "123"},
        unique_id="hilo",
        version=2,
        minor_version=3,
    )

    await setup_with_selected_platforms(hass, entry, [], mock_api)

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (2, 3)


@pytest.mark.parametrize(
    ("identifier", "expected_success"),
    [
        pytest.param("2a3b4c5d6e7f", False, id="device_still_reported"),
        pytest.param("stale-device", True, id="device_no_longer_reported"),
    ],
)
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    mock_api: MagicMock,
    identifier: str,
    expected_success: bool,
) -> None:
    """Test only devices no longer reported by Hilo can be removed."""
    assert await async_setup_component(hass, "config", {})
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SWITCH], mock_api
    )
    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, identifier)},
    )

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "config/device_registry/remove_config_entry",
            "config_entry_id": mock_config_entry.entry_id,
            "device_id": device_entry.id,
        }
    )
    response = await client.receive_json()

    assert response["success"] is expected_success
    assert (device_registry.async_get(device_entry.id) is None) is expected_success


async def test_remove_config_entry_device_unknown_source_tracker(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    mock_api: MagicMock,
) -> None:
    """Test the unknown source tracker device cannot be removed while tracked."""
    assert await async_setup_component(hass, "config", {})
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_TRACK_UNKNOWN_SOURCES: True}
    )
    await setup_with_selected_platforms(hass, mock_config_entry, [], mock_api)
    device_entry = next(
        device
        for device in dr.async_entries_for_config_entry(
            device_registry, mock_config_entry.entry_id
        )
        if (DOMAIN, "hass-hilo-unknown_source_tracker") in device.identifiers
    )

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "config/device_registry/remove_config_entry",
            "config_entry_id": mock_config_entry.entry_id,
            "device_id": device_entry.id,
        }
    )
    response = await client.receive_json()

    assert response["success"] is False
    assert device_registry.async_get(device_entry.id) is not None


async def test_signalr_device_values_update_entity_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """SignalR device values are written to the entity state right away.

    Without the per-device signal, new values would only appear on the next
    coordinator refresh (scan_interval).
    """
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )
    event = SignalREvent(
        event_type_id=1,
        target="DevicesValuesReceived",
        arguments=[
            [
                {
                    "deviceId": 111000,
                    "locationId": 123,
                    "timeStampUTC": "2026-11-01T12:00:00Z",
                    "attribute": "CurrentTemperature",
                    "valueType": "Celsius",
                    "value": 21.5,
                }
            ]
        ],
        invocation=None,
        error=None,
    )

    await mock_config_entry.runtime_data.on_signalr_event(event)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.thermostat_1_temperature")
    assert state is not None
    assert state.state == "21.5"


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("version", "minor_version", "data", "expected"),
    [
        pytest.param(
            2,
            1,
            {"auth_implementation": DOMAIN, "token": make_token()},
            (2, 2, TEST_LOCATION_HILO_ID),
            id="v2.1_with_token_adopts_location_hilo_id",
        ),
        pytest.param(
            2,
            1,
            {"auth_implementation": DOMAIN},
            (2, 1, DOMAIN),
            id="v2.1_without_token_waits_for_reauth",
        ),
        pytest.param(
            1,
            1,
            {CONF_USERNAME: TEST_EMAIL, CONF_PASSWORD: "mock-password"},
            (2, 1, DOMAIN),
            id="v1_password_entry_waits_for_reauth",
        ),
    ],
)
async def test_migrate_entry(
    hass: HomeAssistant,
    version: int,
    minor_version: int,
    data: dict[str, str | dict[str, str | int]],
    expected: tuple[int, int, str],
) -> None:
    """Test entries migrate to a location-based unique ID when a token is stored."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=data,
        unique_id=DOMAIN,
        version=version,
        minor_version=minor_version,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (entry.version, entry.minor_version, entry.unique_id) == expected


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    "access_token",
    [
        pytest.param(
            jwt.encode({"email": TEST_EMAIL}, TEST_JWT_SECRET, algorithm="HS256"),
            id="missing_location_claim",
        ),
        pytest.param(
            jwt.encode(
                {LOCATION_HILO_ID_CLAIM: []}, TEST_JWT_SECRET, algorithm="HS256"
            ),
            id="empty_location_claim",
        ),
        pytest.param("not-a-jwt", id="malformed_token"),
    ],
)
async def test_migrate_entry_with_unreadable_token(
    hass: HomeAssistant, access_token: str
) -> None:
    """Test an unreadable token keeps the legacy unique ID without blocking setup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": DOMAIN,
            "token": {**make_token(), "access_token": access_token},
        },
        unique_id=DOMAIN,
        version=2,
        minor_version=1,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (entry.state, entry.minor_version, entry.unique_id) == (
        ConfigEntryState.LOADED,
        1,
        DOMAIN,
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_migrate_entry_from_future_version(hass: HomeAssistant) -> None:
    """Test an entry from a newer integration version is not downgraded."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"auth_implementation": DOMAIN, "token": make_token()},
        unique_id=TEST_LOCATION_HILO_ID,
        version=3,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
