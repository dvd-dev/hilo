"""Tests that a Hilo entry leaves the entities of other Hilo entries alone."""

from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hilo import Hilo
from custom_components.hilo.const import DOMAIN

from . import OTHER_LOCATION_HILO_ID, setup_with_selected_platforms

THERMOSTAT_DEVICE_ID = 111000
THERMOSTAT_TEMPERATURE = "sensor.thermostat_1_temperature"


@pytest.fixture
def other_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return another Hilo entry, disabled so it is never set up."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OTHER_LOCATION_HILO_ID,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    return entry


async def test_device_update_signal_is_scoped_to_its_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    other_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """Test another entry's device update never reaches this entry's entities.

    Device hilo_ids are only unique within a Hilo account.
    """
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )
    state_before = hass.states.get(THERMOSTAT_TEMPERATURE).state
    device = mock_config_entry.runtime_data.devices.find_device(THERMOSTAT_DEVICE_ID)
    device.update(CurrentTemperature={"value": 30.5})
    other_hilo = MagicMock(_hass=hass, entry=other_entry)

    Hilo.handle_subscription_result(other_hilo, device.hilo_id)
    await hass.async_block_till_done()

    assert hass.states.get(THERMOSTAT_TEMPERATURE).state == state_before


@pytest.mark.parametrize(
    "legacy_entity_id",
    [
        pytest.param("sensor.meter00_hilo_energy_total", id="energy_total"),
        pytest.param("sensor.hilo_gateway_defi_hilo", id="gateway"),
    ],
)
async def test_legacy_entity_id_of_other_entry_is_not_renamed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    other_entry: MockConfigEntry,
    mock_api: MagicMock,
    legacy_entity_id: str,
) -> None:
    """Test setup only renames legacy entity IDs of its own entry."""
    entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        "other-entry-entity",
        config_entry=other_entry,
        suggested_object_id=legacy_entity_id.removeprefix("sensor."),
    )

    await setup_with_selected_platforms(hass, mock_config_entry, [], mock_api)

    assert entity_registry.async_get(legacy_entity_id) is not None


async def test_legacy_unique_id_of_other_entry_is_not_migrated(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    other_entry: MockConfigEntry,
) -> None:
    """Test a legacy name-derived unique ID of another entry is left as is."""
    mock_config_entry.add_to_hass(hass)
    other_entity = entity_registry.async_get_or_create(
        Platform.SENSOR, DOMAIN, "defi_hilo", config_entry=other_entry
    )
    hilo = MagicMock(_hass=hass, entry=mock_config_entry)

    Hilo.async_migrate_unique_id(
        hilo, "defi_hilo", "gateway-defi_hilo", Platform.SENSOR
    )

    assert entity_registry.async_get(other_entity.entity_id).unique_id == "defi_hilo"
