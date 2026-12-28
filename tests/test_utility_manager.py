"""Tests for the utility meter manager."""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.utility_meter.const import DATA_UTILITY, DOMAIN
from homeassistant.const import CONF_UNIQUE_ID
from homeassistant.core import HomeAssistant
import pytest

from custom_components.hilo.managers import UtilityManager

TARIFFS = ["low", "medium"]


def _fake_utility_setup(hass: HomeAssistant) -> AsyncMock:
    """Mimic utility_meter.async_setup, which resets its registry of meters."""

    async def setup(hass_arg: HomeAssistant, config: dict) -> bool:
        hass.data[DATA_UTILITY] = {meter: {"new": True} for meter in config[DOMAIN]}
        return True

    return AsyncMock(side_effect=setup)


async def test_existing_meters_are_not_set_up_again(hass: HomeAssistant) -> None:
    """A reload only sets up meters utility_meter doesn't know yet."""
    hass.data[DATA_UTILITY] = {"kitchen_hilo_energy": {"existing": True}}
    manager = UtilityManager(hass, "daily", TARIFFS)
    manager.add_meter("kitchen_hilo_energy", TARIFFS)
    manager.add_meter("office_hilo_energy", TARIFFS)
    fake_setup = _fake_utility_setup(hass)

    with patch("custom_components.hilo.managers.utility_setup", fake_setup):
        await manager.update(MagicMock())

    passed_meters = list(fake_setup.await_args.args[1][DOMAIN])
    assert passed_meters == ["office_hilo_energy"]
    assert hass.data[DATA_UTILITY] == {
        "office_hilo_energy": {"new": True},
        "kitchen_hilo_energy": {"existing": True},
    }


async def test_nothing_new_skips_setup(hass: HomeAssistant) -> None:
    """When every meter already exists, utility_meter is left alone."""
    hass.data[DATA_UTILITY] = {"kitchen_hilo_energy": {"existing": True}}
    manager = UtilityManager(hass, "daily", TARIFFS)
    manager.add_meter("kitchen_hilo_energy", TARIFFS)
    fake_setup = _fake_utility_setup(hass)

    with patch("custom_components.hilo.managers.utility_setup", fake_setup):
        await manager.update(MagicMock())

    fake_setup.assert_not_awaited()


async def test_meter_config_has_unique_id(hass: HomeAssistant) -> None:
    """The unique ID given for a meter is passed on to utility_meter."""
    manager = UtilityManager(hass, "daily", TARIFFS)

    manager.add_meter("kitchen_hilo_energy", TARIFFS, unique_id="abc123-energy-meter")

    assert (
        manager.meter_configs["kitchen_hilo_energy"][CONF_UNIQUE_ID]
        == "abc123-energy-meter"
    )


@pytest.mark.parametrize(
    "unique_ids",
    [
        pytest.param(["aaa-energy-meter", "bbb-energy-meter"], id="first_is_lower"),
        pytest.param(["bbb-energy-meter", "aaa-energy-meter"], id="second_is_lower"),
    ],
)
async def test_shared_meter_key_gets_the_same_unique_id(
    hass: HomeAssistant, unique_ids: list[str]
) -> None:
    """Devices sharing a meter key give it the same unique ID in any order."""
    manager = UtilityManager(hass, "daily", TARIFFS)

    for unique_id in unique_ids:
        manager.add_meter("kitchen_hilo_energy", TARIFFS, unique_id=unique_id)

    assert (
        manager.meter_configs["kitchen_hilo_energy"][CONF_UNIQUE_ID]
        == "aaa-energy-meter"
    )


@pytest.mark.parametrize(
    "devices",
    [
        pytest.param(["aaa", "bbb"], id="first_is_kept"),
        pytest.param(["bbb", "aaa"], id="second_is_kept"),
    ],
)
async def test_shared_meter_key_counts_the_device_it_belongs_to(
    hass: HomeAssistant, devices: list[str]
) -> None:
    """A meter shared by devices counts the one whose unique ID it has."""
    manager = UtilityManager(hass, "daily", TARIFFS)

    for device in devices:
        manager.add_meter(
            "kitchen_hilo_energy",
            TARIFFS,
            unique_id=f"{device}-energy-meter",
            source_unique_id=f"{device}-energy",
        )

    assert manager.source_unique_ids["kitchen_hilo_energy"] == "aaa-energy"
