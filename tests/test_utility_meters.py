"""Tests for the utility meters Hilo generates, with the real utility_meter."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hilo.const import (
    CONF_GENERATE_ENERGY_METERS,
    DOMAIN,
    TARIFF_LIST,
)

from . import (
    TEST_EMAIL,
    TEST_LOCATION_HILO_ID,
    make_token,
    setup_with_selected_platforms,
)

UTILITY_METER_DOMAIN = "utility_meter"
THERMOSTAT_METER_UNIQUE_ID = "1a2b3c4d5e6f-energy-meter"
SMART_METER_METER_UNIQUE_ID = "0x006baa0000000001-smart_meter-energy-meter"
METER_ENTITIES = [
    pytest.param(
        "sensor.thermostat_1_hilo_energy_high",
        f"{THERMOSTAT_METER_UNIQUE_ID}_high",
        id="device_tariff_sensor",
    ),
    pytest.param(
        "select.thermostat_1_hilo_energy",
        THERMOSTAT_METER_UNIQUE_ID,
        id="device_tariff_select",
    ),
    pytest.param(
        "sensor.hilo_energy_total_low",
        f"{SMART_METER_METER_UNIQUE_ID}_low",
        id="smart_meter_tariff_sensor",
    ),
    pytest.param(
        "select.hilo_energy_total",
        SMART_METER_METER_UNIQUE_ID,
        id="smart_meter_tariff_select",
    ),
]


@pytest.fixture(autouse=True)
def stub_polling_and_energy_dashboard(mock_api: MagicMock) -> Generator[None]:
    """Stub the gateway polling endpoints and the energy dashboard."""
    mock_api.get_seasons = AsyncMock(return_value=[])
    mock_api.get_event_notifications = AsyncMock(return_value=[])
    mock_api.get_weather = AsyncMock(return_value={"temperature": 15})
    with (
        patch(
            "custom_components.hilo.sensor.EnergyManager.init", new_callable=AsyncMock
        ),
        patch(
            "custom_components.hilo.sensor.EnergyManager.update", new_callable=AsyncMock
        ),
    ):
        yield


@pytest.fixture
def expected_lingering_timers() -> bool:
    """utility_meter doesn't cancel its scheduled meter resets when HA stops."""
    return True


@pytest.fixture(autouse=True)
async def setup_utility_meter(hass: HomeAssistant) -> None:
    """Set up utility_meter first, as the README's configuration.yaml does."""
    assert await async_setup_component(hass, UTILITY_METER_DOMAIN, {})


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry with energy meter generation enabled."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=TEST_EMAIL,
        data={"auth_implementation": DOMAIN, "token": make_token()},
        options={CONF_GENERATE_ENERGY_METERS: True},
        unique_id=TEST_LOCATION_HILO_ID,
        version=2,
        minor_version=2,
    )


@pytest.mark.parametrize(("entity_id", "unique_id"), METER_ENTITIES)
async def test_meter_entities_are_registered(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    entity_id: str,
    unique_id: str,
) -> None:
    """Test the meter entities keep their entity IDs and get registered."""
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert (
        entity_registry.async_get_entity_id(
            entity_id.split(".")[0], UTILITY_METER_DOMAIN, unique_id
        )
        == entity_id
    )


@pytest.mark.parametrize(
    ("unique_id", "object_id"),
    [
        pytest.param(
            THERMOSTAT_METER_UNIQUE_ID, "thermostat_1_hilo_energy", id="device"
        ),
        pytest.param(
            SMART_METER_METER_UNIQUE_ID, "hilo_energy_total", id="smart_meter"
        ),
    ],
)
async def test_registered_meters_are_set_up_again(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    unique_id: str,
    object_id: str,
) -> None:
    """Test a meter registered by an earlier run is still created at startup."""
    entity_registry.async_get_or_create(
        "select", UTILITY_METER_DOMAIN, unique_id, suggested_object_id=object_id
    )
    for tariff in TARIFF_LIST:
        entity_registry.async_get_or_create(
            "sensor",
            UTILITY_METER_DOMAIN,
            f"{unique_id}_{tariff}",
            suggested_object_id=f"{object_id}_{tariff}",
        )

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert hass.states.get(f"sensor.{object_id}_{TARIFF_LIST[0]}") is not None
