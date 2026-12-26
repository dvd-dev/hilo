"""Tests for the optional phases the challenge sensor adds to Hilo's events."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from pyhilo.signalr import SignalREvent
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hilo.const import (
    CONF_APPRECIATION_PHASE,
    CONF_APPRECIATION_PHASE_PM,
    CONF_PRE_COLD_PHASE,
)

from . import setup_with_selected_platforms

CHALLENGE_ENTITY_ID = "sensor.defi_hilo"
PHASES = {
    "AM": {
        "preheatStartDateUTC": "2026-01-04T09:00:00Z",
        "preheatEndDateUTC": "2026-01-04T11:00:00Z",
        "reductionStartDateUTC": "2026-01-04T11:00:00Z",
        "reductionEndDateUTC": "2026-01-04T15:00:00Z",
        "recoveryStartDateUTC": "2026-01-04T15:00:00Z",
        "recoveryEndDateUTC": "2026-01-04T16:00:00Z",
    },
    "PM": {
        "preheatStartDateUTC": "2026-01-04T19:00:00Z",
        "preheatEndDateUTC": "2026-01-04T21:00:00Z",
        "reductionStartDateUTC": "2026-01-04T21:00:00Z",
        "reductionEndDateUTC": "2026-01-05T01:00:00Z",
        "recoveryStartDateUTC": "2026-01-05T01:00:00Z",
        "recoveryEndDateUTC": "2026-01-05T02:00:00Z",
    },
}


@pytest.fixture(autouse=True)
def before_challenge(freezer: FrozenDateTimeFactory, mock_api: MagicMock) -> None:
    """Freeze time the day before the challenge and stub the polled endpoints."""
    freezer.move_to("2026-01-03T12:00:00Z")
    mock_api.get_seasons = AsyncMock(return_value=[])
    mock_api.get_event_notifications = AsyncMock(return_value=[])
    mock_api.get_weather = AsyncMock(return_value={"temperature": 15})


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    mock_api: MagicMock,
    options: dict[str, int],
) -> None:
    """Set up the sensors with the given options."""
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=options)
    await setup_with_selected_platforms(hass, entry, [Platform.SENSOR], mock_api)


async def _receive(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    target: str,
    challenge: dict[str, object],
) -> None:
    """Receive a challenge message from Hilo."""
    await entry.runtime_data.on_signalr_event(
        SignalREvent(
            event_type_id=1,
            target=target,
            arguments=[challenge],
            invocation=None,
            error=None,
        )
    )
    await hass.async_block_till_done()


def _challenge(period: str) -> dict[str, object]:
    """Return a scheduled challenge as Hilo announces it."""
    return {
        "id": 354,
        "period": period,
        "phases": PHASES[period],
        "progress": "scheduled",
    }


def _phases(hass: HomeAssistant) -> dict[str, datetime]:
    """Return the phases of the next challenge."""
    return hass.states.get(CHALLENGE_ENTITY_ID).attributes["next_events"][0]["phases"]


@pytest.mark.parametrize(
    ("options", "period", "hours"),
    [
        pytest.param(
            {CONF_APPRECIATION_PHASE: 3, CONF_APPRECIATION_PHASE_PM: 2},
            "AM",
            3,
            id="am",
        ),
        pytest.param(
            {CONF_APPRECIATION_PHASE: 3, CONF_APPRECIATION_PHASE_PM: 2},
            "PM",
            2,
            id="pm",
        ),
        pytest.param({CONF_APPRECIATION_PHASE: 3}, "PM", 3, id="pm_never_set"),
    ],
)
async def test_appreciation_lasts_the_hours_set_for_the_period(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    options: dict[str, int],
    period: str,
    hours: int,
) -> None:
    """Test AM and PM challenges get their own appreciation duration."""
    await _setup(hass, mock_config_entry, mock_api, options)

    await _receive(hass, mock_config_entry, "EventAdded", _challenge(period))

    phases = _phases(hass)
    assert phases["preheat_start"] - phases["appreciation_start"] == timedelta(
        hours=hours
    )


async def test_appreciation_can_be_off_for_one_period(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Test 0 hours adds no appreciation phase, whatever the other period has."""
    await _setup(
        hass,
        mock_config_entry,
        mock_api,
        {CONF_APPRECIATION_PHASE: 3, CONF_APPRECIATION_PHASE_PM: 0},
    )

    await _receive(hass, mock_config_entry, "EventAdded", _challenge("PM"))

    assert "appreciation_start" not in _phases(hass)


async def test_appreciation_is_kept_when_the_challenge_is_updated(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Test an update that doesn't repeat the period keeps the PM duration."""
    await _setup(
        hass,
        mock_config_entry,
        mock_api,
        {CONF_APPRECIATION_PHASE: 3, CONF_APPRECIATION_PHASE_PM: 2},
    )
    await _receive(hass, mock_config_entry, "EventAdded", _challenge("PM"))

    await _receive(
        hass,
        mock_config_entry,
        "EventCHDetailsUpdatedValuesReceived",
        {"id": 354, "progress": "scheduled", "isParticipating": True},
    )

    phases = _phases(hass)
    assert phases["preheat_start"] - phases["appreciation_start"] == timedelta(hours=2)


async def test_cooldown_without_appreciation_ends_at_preheat(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Test the cooldown phase runs right before preheat without appreciation."""
    await _setup(
        hass,
        mock_config_entry,
        mock_api,
        {
            CONF_APPRECIATION_PHASE: 3,
            CONF_APPRECIATION_PHASE_PM: 0,
            CONF_PRE_COLD_PHASE: 1,
        },
    )

    await _receive(hass, mock_config_entry, "EventAdded", _challenge("PM"))

    phases = _phases(hass)
    assert phases["preheat_start"] - phases["pre_cold_start"] == timedelta(hours=1)
