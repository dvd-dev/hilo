"""Tests for the Hilo reward sensor."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pyhilo.signalr import SignalREvent
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hilo.const import DOMAIN
from custom_components.hilo.reward_history import LEGACY_YAML
from custom_components.hilo.sensor import HiloRewardSensor

from . import OTHER_LOCATION_HILO_ID, make_token, setup_with_selected_platforms

ENTITY_ID = "sensor.recompenses_hilo"
COMPLETED_EVENT = {"id": 378, "phases": {}, "report": {"status": "Success"}}
LEGACY_HISTORY = """\
- season: 2025
  totalReward: 8.5
  events:
  - event_id: 107
    state: 'off'
    reward: 8.5
    last_update: 2026-01-15 12:00:00+00:00
    phases:
      reduction_start: 2026-01-15 11:00:00+00:00
"""

type StoredEvent = dict[str, int | float | str | dict[str, str]]
type StoredSeason = dict[str, int | float | list[StoredEvent]]
type StoredFile = dict[str, int | str | list[StoredSeason]]


def _storage_key(entry: MockConfigEntry) -> str:
    """Return the storage key of an entry's reward history."""
    return f"{DOMAIN}.reward_history.{entry.entry_id}"


def _stored_history(entry: MockConfigEntry, total_reward: float) -> StoredFile:
    """Return an entry's reward history as stored on disk."""
    return {
        "version": 1,
        "minor_version": 1,
        "key": _storage_key(entry),
        "data": [
            {
                "season": 2025,
                "totalReward": total_reward,
                "events": [
                    {
                        "event_id": 107,
                        "state": "off",
                        "reward": total_reward,
                        "last_update": "2026-01-15T12:00:00+00:00",
                        "phases": {"reduction_start": "2026-01-15T11:00:00+00:00"},
                    }
                ],
            }
        ],
    }


@pytest.fixture
def legacy_yaml(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Create the YAML file earlier versions kept the reward history in."""
    hass.config.config_dir = str(tmp_path)
    path = tmp_path / LEGACY_YAML
    path.write_text(LEGACY_HISTORY, encoding="utf-8")
    return path


@pytest.fixture
def second_entry() -> MockConfigEntry:
    """Return a config entry for a second Hilo account."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": DOMAIN,
            "token": make_token(OTHER_LOCATION_HILO_ID),
        },
        unique_id=OTHER_LOCATION_HILO_ID,
        version=2,
        minor_version=2,
    )


async def test_duplicate_event_details_are_ignored(hass: HomeAssistant) -> None:
    """A second details reply for an already processed event does not raise."""
    hilo = MagicMock()
    hilo._hass = hass
    gateway = MagicMock(identifier="gateway123")
    sensor = HiloRewardSensor(
        hilo, gateway, scan_interval=300, history_store=MagicMock(), history=[]
    )
    sensor._events_to_poll = {378: 2025, 377: 2025}

    await sensor.handle_challenge_details_update(COMPLETED_EVENT)
    await sensor.handle_challenge_details_update(COMPLETED_EVENT)

    assert sensor._events_to_poll == {377: 2025}


async def test_history_is_read_from_own_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, StoredFile],
    mock_config_entry: MockConfigEntry,
    second_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """Test each account's sensor shows the history stored for its own entry."""
    hass_storage[_storage_key(mock_config_entry)] = _stored_history(
        mock_config_entry, 1.5
    )
    hass_storage[_storage_key(second_entry)] = _stored_history(second_entry, 2.5)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )
    gateway = mock_api.get_gateway.return_value
    mock_api.get_device_cache.return_value = [{**gateway, "identifier": "200000"}]
    await setup_with_selected_platforms(hass, second_entry, [Platform.SENSOR], mock_api)

    entity_ids = [
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{gateway_id}-recompenses_hilo"
        )
        for gateway_id in (gateway["identifier"], "200000")
    ]
    assert [
        hass.states.get(entity_id).attributes["history"][0]["totalReward"]
        for entity_id in entity_ids
    ] == [1.5, 2.5]


async def test_stored_datetimes_are_restored(
    hass: HomeAssistant,
    hass_storage: dict[str, StoredFile],
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """Test templates still get datetimes although JSON only stores strings."""
    hass_storage[_storage_key(mock_config_entry)] = _stored_history(
        mock_config_entry, 1.5
    )

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    event = hass.states.get(ENTITY_ID).attributes["history"][0]["events"][0]
    assert (event["last_update"], event["phases"]["reduction_start"]) == (
        datetime(2026, 1, 15, 12, tzinfo=UTC),
        datetime(2026, 1, 15, 11, tzinfo=UTC),
    )


async def test_yaml_history_is_imported(
    hass: HomeAssistant,
    hass_storage: dict[str, StoredFile],
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    legacy_yaml: Path,
) -> None:
    """Test the YAML history moves to the storage of the only entry."""
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert hass.states.get(ENTITY_ID).attributes["history"][0]["totalReward"] == 8.5
    assert (
        hass_storage[_storage_key(mock_config_entry)]["data"]
        == (_stored_history(mock_config_entry, 8.5)["data"])
    )
    assert not legacy_yaml.exists()
    assert legacy_yaml.with_name(f"{LEGACY_YAML}.imported").exists()


async def test_invalid_yaml_history_starts_over(
    hass: HomeAssistant,
    hass_storage: dict[str, StoredFile],
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    legacy_yaml: Path,
) -> None:
    """Test a corrupted YAML file doesn't prevent the sensor from loading."""
    legacy_yaml.write_text("- season: [", encoding="utf-8")

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert hass.states.get(ENTITY_ID).attributes["history"] == []
    assert hass_storage[_storage_key(mock_config_entry)]["data"] == []
    assert legacy_yaml.with_name(f"{LEGACY_YAML}.imported").exists()


async def test_yaml_history_is_not_imported_with_several_entries(
    hass: HomeAssistant,
    hass_storage: dict[str, StoredFile],
    mock_config_entry: MockConfigEntry,
    second_entry: MockConfigEntry,
    mock_api: MagicMock,
    legacy_yaml: Path,
) -> None:
    """Test no account takes over a history that may belong to another one."""
    second_entry.add_to_hass(hass)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )

    assert hass.states.get(ENTITY_ID).attributes["history"] == []
    assert _storage_key(mock_config_entry) not in hass_storage
    assert legacy_yaml.exists()


async def test_latest_history_is_saved_on_unload(
    hass: HomeAssistant,
    hass_storage: dict[str, StoredFile],
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
) -> None:
    """Test a reload does not lose history that is still waiting to be saved."""
    mock_api.get_seasons = AsyncMock(
        return_value=[
            {
                "season": 2025,
                "events": [
                    {"id": 107, "startDateUtc": "2026-01-15T11:00:00Z", "reward": 3.5}
                ],
            }
        ]
    )
    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.SENSOR], mock_api
    )
    await mock_config_entry.runtime_data.on_signalr_event(
        SignalREvent(
            event_type_id=1,
            target="EventCHDetailsUpdatedValuesReceived",
            arguments=[{"id": 107, "phases": {}, "consumption": {"currentWh": 5000}}],
            invocation=None,
            error=None,
        )
    )

    with patch("custom_components.hilo.PLATFORMS", [Platform.SENSOR]):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)

    stored = hass_storage[_storage_key(mock_config_entry)]["data"]
    assert stored[0]["events"][0]["used_kWh"] == 5.0


async def test_removing_entry_deletes_only_its_history(
    hass: HomeAssistant,
    hass_storage: dict[str, StoredFile],
    mock_config_entry: MockConfigEntry,
    second_entry: MockConfigEntry,
) -> None:
    """Test removing an account keeps the history of the other one."""
    hass_storage[_storage_key(mock_config_entry)] = _stored_history(
        mock_config_entry, 1.5
    )
    hass_storage[_storage_key(second_entry)] = _stored_history(second_entry, 2.5)
    mock_config_entry.add_to_hass(hass)
    second_entry.add_to_hass(hass)

    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert _storage_key(mock_config_entry) not in hass_storage
    assert _storage_key(second_entry) in hass_storage
