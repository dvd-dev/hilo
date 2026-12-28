"""Tests for the utility meters Hilo generates, with the real utility_meter."""

from __future__ import annotations

from collections.abc import Callable, Generator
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
    HILO_ENERGY_TOTAL,
    TARIFF_LIST,
)

from . import (
    OTHER_LOCATION_HILO_ID,
    TEST_EMAIL,
    TEST_LOCATION_HILO_ID,
    make_token,
    setup_with_selected_platforms,
)

UTILITY_METER_DOMAIN = "utility_meter"
THERMOSTAT_METER_UNIQUE_ID = f"{TEST_LOCATION_HILO_ID}-1a2b3c4d5e6f-energy-meter"
SMART_METER_METER_UNIQUE_ID = f"{TEST_LOCATION_HILO_ID}-energy-meter"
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


THERMOSTAT_ENERGY_ENTITY_ID = "sensor.thermostat_1_hilo_energy"
THERMOSTAT_SELECT_ENTITY_ID = "select.thermostat_1_hilo_energy"
REPLACED_METER_UNIQUE_ID = f"{TEST_LOCATION_HILO_ID}-0a0b0c0d0e0f-energy-meter"
SMART_PLUG_METER_UNIQUE_ID = f"{TEST_LOCATION_HILO_ID}-2a3b4c5d6e7f-energy-meter"


def _rename_select(entity_registry: er.EntityRegistry) -> None:
    """Register the thermostat's select under the ID a user renamed it to."""
    entity_registry.async_get_or_create(
        "select",
        UTILITY_METER_DOMAIN,
        THERMOSTAT_METER_UNIQUE_ID,
        suggested_object_id="salon_meter",
    )


def _register_meter(
    entity_registry: er.EntityRegistry, unique_id: str, meter_key: str
) -> None:
    """Register the select and tariff sensors of a meter from an earlier run."""
    entity_registry.async_get_or_create(
        "select", UTILITY_METER_DOMAIN, unique_id, suggested_object_id=meter_key
    )
    for tariff in TARIFF_LIST:
        entity_registry.async_get_or_create(
            "sensor",
            UTILITY_METER_DOMAIN,
            f"{unique_id}_{tariff}",
            suggested_object_id=f"{meter_key}_{tariff}",
        )


def _register_replaced_device_meter(entity_registry: er.EntityRegistry) -> None:
    """Register a meter for a device that had the thermostat's name before."""
    _register_meter(
        entity_registry, REPLACED_METER_UNIQUE_ID, "thermostat_1_hilo_energy"
    )


def _pair_replacement_under_other_name(entity_registry: er.EntityRegistry) -> None:
    """Register the thermostat under the name it had before the swap was done."""
    _register_replaced_device_meter(entity_registry)
    _register_meter(
        entity_registry, THERMOSTAT_METER_UNIQUE_ID, "new_thermostat_hilo_energy"
    )


def _swap_device_names(entity_registry: er.EntityRegistry) -> None:
    """Register the thermostat and the smart plug under each other's name."""
    _register_meter(
        entity_registry, SMART_PLUG_METER_UNIQUE_ID, "thermostat_1_hilo_energy"
    )
    _register_meter(
        entity_registry, THERMOSTAT_METER_UNIQUE_ID, "smart_plug_hilo_energy"
    )


def _nothing(entity_registry: er.EntityRegistry) -> None:
    """Leave the registry empty, as on a fresh install."""


@pytest.mark.parametrize(
    "prepare_registry",
    [
        pytest.param(_nothing, id="fresh_install"),
        pytest.param(_rename_select, id="select_renamed_earlier"),
        pytest.param(_register_replaced_device_meter, id="device_replaced"),
        pytest.param(
            _pair_replacement_under_other_name, id="replacement_paired_under_other_name"
        ),
        pytest.param(_swap_device_names, id="device_names_swapped"),
    ],
)
async def test_meter_counts_energy(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    prepare_registry: Callable[[er.EntityRegistry], None],
) -> None:
    """Test the meter's active tariff sensor counts its device's energy."""
    prepare_registry(entity_registry)
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )
    active_tariff = hass.states.get(THERMOSTAT_SELECT_ENTITY_ID).state

    for kwh in ("1.0", "3.0"):
        hass.states.async_set(
            THERMOSTAT_ENERGY_ENTITY_ID, kwh, {"unit_of_measurement": "kWh"}
        )
        await hass.async_block_till_done()

    tariff_state = hass.states.get(f"sensor.thermostat_1_hilo_energy_{active_tariff}")
    assert float(tariff_state.state) > 0


async def test_renamed_select_gets_its_entity_id_back(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """Test a select renamed in an earlier run is named after its meter again."""
    _rename_select(entity_registry)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert (
        entity_registry.async_get_entity_id(
            "select", UTILITY_METER_DOMAIN, THERMOSTAT_METER_UNIQUE_ID
        )
        == THERMOSTAT_SELECT_ENTITY_ID
    )


@pytest.mark.parametrize(
    ("entity_id", "unique_id"),
    [
        pytest.param(
            THERMOSTAT_SELECT_ENTITY_ID, THERMOSTAT_METER_UNIQUE_ID, id="select"
        ),
        pytest.param(
            "sensor.thermostat_1_hilo_energy_low",
            f"{THERMOSTAT_METER_UNIQUE_ID}_low",
            id="tariff_sensor",
        ),
    ],
)
async def test_replaced_device_meter_keeps_entity_ids(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    entity_id: str,
    unique_id: str,
) -> None:
    """Test a new device takes over the entries of the meter it replaces."""
    _register_replaced_device_meter(entity_registry)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert (
        entity_registry.async_get_entity_id(
            entity_id.split(".")[0], UTILITY_METER_DOMAIN, unique_id
        )
        == entity_id
    )


async def test_replacement_leaves_no_meter_under_its_other_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """Test the entries a replacement had under its earlier name are removed."""
    _pair_replacement_under_other_name(entity_registry)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert not [
        entity_id
        for entity_id in entity_registry.entities
        if "new_thermostat_hilo_energy" in entity_id
    ]


@pytest.mark.parametrize(
    ("entity_id", "unique_id"),
    [
        pytest.param(
            "sensor.thermostat_1_hilo_energy_low",
            f"{THERMOSTAT_METER_UNIQUE_ID}_low",
            id="thermostat",
        ),
        pytest.param(
            "sensor.smart_plug_hilo_energy_low",
            f"{SMART_PLUG_METER_UNIQUE_ID}_low",
            id="smart_plug",
        ),
    ],
)
async def test_swapped_devices_meters_follow_their_names(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    entity_id: str,
    unique_id: str,
) -> None:
    """Test both meters exist under their devices' new names after a swap."""
    _swap_device_names(entity_registry)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert (
        entity_registry.async_get_entity_id("sensor", UTILITY_METER_DOMAIN, unique_id)
        == entity_id
    )


async def test_other_integration_entities_are_left_alone(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """Test entities of another integration at a meter's IDs keep their IDs."""
    for tariff in TARIFF_LIST:
        entity_registry.async_get_or_create(
            "sensor",
            "template",
            f"my-own-{tariff}",
            suggested_object_id=f"thermostat_1_hilo_energy_{tariff}",
        )

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert (
        entity_registry.async_get_entity_id("sensor", "template", "my-own-low")
        == "sensor.thermostat_1_hilo_energy_low"
    )


@pytest.mark.parametrize(
    ("unique_id", "meter_key"),
    [
        pytest.param(
            f"{OTHER_LOCATION_HILO_ID}-0a0b0c0d0e0f-energy-meter",
            "thermostat_1_hilo_energy",
            id="device",
        ),
        pytest.param(
            f"{OTHER_LOCATION_HILO_ID}-energy-meter",
            "hilo_energy_total",
            id="smart_meter",
        ),
    ],
)
@pytest.mark.parametrize(
    ("domain", "suffix"),
    [
        pytest.param("select", "", id="select"),
        pytest.param("sensor", "_low", id="tariff_sensor"),
    ],
)
async def test_other_location_meters_are_left_alone(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    unique_id: str,
    meter_key: str,
    domain: str,
    suffix: str,
) -> None:
    """Test a meter doesn't take over the entries of another home's meter."""
    _register_meter(entity_registry, unique_id, meter_key)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert (
        entity_registry.async_get_entity_id(
            domain, UTILITY_METER_DOMAIN, f"{unique_id}{suffix}"
        )
        == f"{domain}.{meter_key}{suffix}"
    )


@pytest.mark.parametrize(
    "meter_key",
    [
        pytest.param("thermostat_1_hilo_energy", id="device"),
        pytest.param(HILO_ENERGY_TOTAL, id="smart_meter"),
    ],
)
async def test_tariff_sensor_entity_id_follows_rename(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    meter_key: str,
) -> None:
    """Test tariff sensors are found by unique ID after a rename in the UI."""
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )
    entity_registry.async_update_entity(
        f"sensor.{meter_key}_low", new_entity_id="sensor.renamed"
    )

    hilo = mock_config_entry.runtime_data
    assert hilo.tariff_sensor_entity_id(meter_key, "low") == "sensor.renamed"


async def test_tariff_sensor_entity_id_of_unknown_meter(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Test a meter without a known unique ID keeps the ID built from its key."""
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    hilo = mock_config_entry.runtime_data
    assert (
        hilo.tariff_sensor_entity_id("unknown_hilo_energy", "low")
        == "sensor.unknown_hilo_energy_low"
    )


THERMOSTAT_ENERGY_UNIQUE_ID = "1a2b3c4d5e6f-energy"


def _rename_device(
    entity_registry: er.EntityRegistry, config_entry: MockConfigEntry
) -> None:
    """Register the thermostat's energy sensor and meter under an earlier name."""
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        THERMOSTAT_ENERGY_UNIQUE_ID,
        suggested_object_id="earlier_name_hilo_energy",
        config_entry=config_entry,
    )
    _register_meter(
        entity_registry, THERMOSTAT_METER_UNIQUE_ID, "earlier_name_hilo_energy"
    )


def _replace_device(
    entity_registry: er.EntityRegistry, config_entry: MockConfigEntry
) -> None:
    """Register the device that had the thermostat's name before."""
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "0a0b0c0d0e0f-energy",
        suggested_object_id="thermostat_1_hilo_energy",
        config_entry=config_entry,
    )
    _register_replaced_device_meter(entity_registry)


def _rename_replacement(
    entity_registry: er.EntityRegistry, config_entry: MockConfigEntry
) -> None:
    """Register a thermostat that got the name of the one it replaces later on."""
    _replace_device(entity_registry, config_entry)
    _rename_device(entity_registry, config_entry)


@pytest.mark.parametrize(
    ("prepare_registry", "energy_entity_id"),
    [
        pytest.param(
            _rename_device, "sensor.earlier_name_hilo_energy", id="device_renamed"
        ),
        pytest.param(
            _replace_device,
            "sensor.thermostat_1_hilo_energy_2",
            id="replacement_with_same_name",
        ),
        pytest.param(
            _rename_replacement,
            "sensor.earlier_name_hilo_energy",
            id="replacement_renamed",
        ),
    ],
)
async def test_meter_follows_its_device_energy_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    prepare_registry: Callable[[er.EntityRegistry, MockConfigEntry], None],
    energy_entity_id: str,
) -> None:
    """Test a meter counts its device's energy sensor under any entity ID."""
    mock_config_entry.add_to_hass(hass)
    prepare_registry(entity_registry, mock_config_entry)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    active_tariff = hass.states.get(THERMOSTAT_SELECT_ENTITY_ID).state

    for kwh in ("1.0", "3.0"):
        hass.states.async_set(energy_entity_id, kwh, {"unit_of_measurement": "kWh"})
        await hass.async_block_till_done()

    tariff_sensor = entity_registry.async_get_entity_id(
        "sensor", UTILITY_METER_DOMAIN, f"{THERMOSTAT_METER_UNIQUE_ID}_{active_tariff}"
    )
    assert float(hass.states.get(tariff_sensor).state) > 0


async def test_meter_switches_tariff_after_rename_and_reload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """Test a running meter follows tariff changes once its device is renamed."""
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    thermostat = next(
        device
        for device in mock_api.get_device_cache.return_value
        if device["name"] == "Thermostat 1"
    )
    thermostat["name"] = "Living Room"
    with patch("custom_components.hilo.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    # Usage over the plan's threshold switches the meters to the medium tariff.
    hass.states.async_set(f"sensor.{HILO_ENERGY_TOTAL}_low", "1000")
    mock_config_entry.runtime_data.check_tarif()
    await hass.async_block_till_done()

    for kwh in ("1.0", "3.0"):
        hass.states.async_set(
            THERMOSTAT_ENERGY_ENTITY_ID, kwh, {"unit_of_measurement": "kWh"}
        )
        await hass.async_block_till_done()

    tariff_sensor = entity_registry.async_get_entity_id(
        "sensor", UTILITY_METER_DOMAIN, f"{THERMOSTAT_METER_UNIQUE_ID}_medium"
    )
    assert float(hass.states.get(tariff_sensor).state) > 0
