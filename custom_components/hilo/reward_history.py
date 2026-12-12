"""Persistent storage for the Hilo reward history."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TypedDict

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
import yaml

from .const import DOMAIN, LOG

STORAGE_VERSION = 1
SAVE_DELAY = 5
LEGACY_YAML = "hilo_eventhistory_state.yaml"


class RewardEvent(TypedDict, total=False):
    """A challenge event."""

    event_id: int
    state: str
    reward: float
    last_update: datetime | str | None
    phases: dict[str, datetime | str | None]


class RewardSeason(TypedDict):
    """A season and its challenge events."""

    season: int
    totalReward: float
    events: list[RewardEvent]


class RewardHistoryStore:
    """Store the reward history of a single config entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialize the store."""
        self._hass = hass
        self._store: Store[list[RewardSeason]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.reward_history.{entry_id}"
        )
        self.history: list[RewardSeason] = []

    async def async_load(self) -> None:
        """Load the stored history, importing the legacy YAML file if needed."""
        history = await self._store.async_load()
        if history is None:
            self.history = await self._async_import_yaml()
            return
        for season in history:
            for event in season["events"]:
                _restore_datetimes(event)
        self.history = history

    @callback
    def async_delay_save(self, history: list[RewardSeason]) -> None:
        """Save the history shortly, grouping bursts of updates in one write."""
        self._store.async_delay_save(lambda: history, SAVE_DELAY)

    async def async_save(self, history: list[RewardSeason]) -> None:
        """Save the history now."""
        await self._store.async_save(history)

    async def async_remove(self) -> None:
        """Delete the stored history."""
        await self._store.async_remove()

    async def _async_import_yaml(self) -> list[RewardSeason]:
        """Import the YAML file shared by all entries in earlier versions."""
        # The file doesn't say whose history it holds, so it can only be
        # attributed safely while there is a single entry.
        if len(self._hass.config_entries.async_entries(DOMAIN)) != 1:
            return []
        path = Path(self._hass.config.path(LEGACY_YAML))
        history = await self._hass.async_add_executor_job(_read_yaml, path)
        if history is None:
            return []
        await self._store.async_save(history)
        await self._hass.async_add_executor_job(
            path.replace, path.with_name(f"{LEGACY_YAML}.imported")
        )
        LOG.info("Imported the reward history from %s", path)
        return history


def _read_yaml(path: Path) -> list[RewardSeason] | None:
    """Return the history in a YAML file, or None if there is no such file."""
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        history = yaml.safe_load(content)
    except yaml.YAMLError:
        history = None
    if not isinstance(history, list):
        LOG.error("Reward history in %s is invalid, starting over", path)
        return []
    return history


def _restore_datetimes(event: RewardEvent) -> None:
    """Turn the datetimes JSON stored as strings back into datetimes."""
    if "last_update" in event:
        event["last_update"] = _as_datetime(event["last_update"])
    if "phases" in event:
        event["phases"] = {k: _as_datetime(v) for k, v in event["phases"].items()}


def _as_datetime(value: datetime | str | None) -> datetime | str | None:
    """Parse a datetime, returning the value unchanged if it isn't one."""
    if not isinstance(value, str):
        return value
    return dt_util.parse_datetime(value) or value
