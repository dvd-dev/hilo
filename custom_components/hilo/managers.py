"""Utility and Energy Manager classes for Hilo integration."""

from collections import OrderedDict
from datetime import timedelta

from homeassistant.components.energy.data import async_get_manager
from homeassistant.components.utility_meter import async_setup as utility_setup
from homeassistant.components.utility_meter.const import (
    CONF_TARIFFS,
    DATA_UTILITY,
    DOMAIN as UTILITY_DOMAIN,
)
from homeassistant.const import CONF_UNIQUE_ID, Platform
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, HILO_ENERGY_TOTAL, LOG, METER_UNIQUE_ID_SUFFIX


def _is_location_meter_unique_id(unique_id: str, location_urn: str) -> bool:
    """Return whether Hilo generated a utility_meter unique ID for a location."""
    return unique_id.startswith(f"{location_urn}-") and (
        unique_id.endswith(METER_UNIQUE_ID_SUFFIX)
        or f"{METER_UNIQUE_ID_SUFFIX}_" in unique_id
    )


class UtilityManager:
    """Class that maps to the utility_meters."""

    def __init__(self, hass, period, tariffs, location_urn: str | None = None):
        """Initialize the utility manager."""
        self.location_urn = location_urn
        self.tariffs = tariffs
        self.hass = hass
        self.period = period
        self.meter_configs = OrderedDict()
        self.source_unique_ids: dict[str, str] = {}
        self.meter_entities = {}
        self.new_entities = 0

    def add_meter(
        self,
        entity,
        tariff_list,
        net_consumption=False,
        unique_id: str | None = None,
        source_unique_id: str | None = None,
    ):
        """Add meter."""
        self.add_meter_entity(entity, tariff_list)
        self.add_meter_config(entity, tariff_list, net_consumption, unique_id)
        # When devices share a key, count the one whose unique ID the meter has.
        if (
            source_unique_id is not None
            and self.meter_configs[entity].get(CONF_UNIQUE_ID) == unique_id
        ):
            self.source_unique_ids[entity] = source_unique_id

    def add_meter_entity(self, entity, tariff_list):
        """Add meter entity."""
        if entity in self.hass.data.get(DATA_UTILITY, {}):
            LOG.debug("Entity %s is already in the utility meters", entity)
            return
        self.new_entities += 1
        for tarif in tariff_list:
            name = f"{entity}_{self.period}"
            meter_name = f"{name} {tarif}"
            LOG.debug("Creating UtilityMeter entity for %s : %s", entity, meter_name)
            self.meter_entities[meter_name] = {
                "meter": entity,
                "name": meter_name,
                "tariff": tarif,
            }

    def add_meter_config(
        self, entity, tariff_list, net_consumption, unique_id: str | None = None
    ):
        """Add meter configuration."""
        name = f"{entity}_{self.period}"
        previous_unique_id = self.meter_configs.get(entity, {}).get(CONF_UNIQUE_ID)
        if (
            previous_unique_id is not None
            and unique_id is not None
            and previous_unique_id != unique_id
        ):
            LOG.warning(
                "Several devices make an energy meter named %s and only one of "
                "them gets it; give them different names in the Hilo app",
                name,
            )
            # Devices load in no set order, so pick the same one every run.
            unique_id = min(previous_unique_id, unique_id)
        LOG.debug(
            "Creating UtilityMeter config: %s %s (Net Consumption: %s)",
            name,
            tariff_list,
            net_consumption,
        )
        self.meter_configs[entity] = OrderedDict(
            {
                "source": f"sensor.{entity}",
                "name": name,
                "cycle": self.period,
                CONF_TARIFFS: tariff_list,
                "net_consumption": net_consumption,
                "utility_meter_sensors": [],
                "offset": timedelta(0),
                "delta_values": False,
                "periodically_resetting": True,
                "always_available": True,
            }
        )
        if unique_id is not None:
            self.meter_configs[entity][CONF_UNIQUE_ID] = unique_id

    @callback
    def _async_claim_registry_entries(
        self, registry: er.EntityRegistry, meter: str, config: OrderedDict
    ) -> None:
        """Line up a meter's registry entries with the IDs utility_meter uses."""
        if (unique_id := config.get(CONF_UNIQUE_ID)) is None:
            return
        tariffs = config[CONF_TARIFFS]
        wanted = {
            f"{Platform.SENSOR}.{meter}_{tariff}": f"{unique_id}_{tariff}"
            for tariff in tariffs
        }
        if tariffs:
            wanted[f"{Platform.SELECT}.{meter}"] = unique_id
        for entity_id, wanted_unique_id in wanted.items():
            self._async_take_over_entry(registry, entity_id, wanted_unique_id)
        if tariffs:
            self._async_restore_select_entity_id(registry, meter, unique_id)

    @callback
    def _async_take_over_entry(
        self, registry: er.EntityRegistry, entity_id: str, unique_id: str
    ) -> None:
        """Give this meter an entry Hilo registered for a meter it replaces."""
        entry = registry.async_get(entity_id)
        # A replaced device or a changed identifier leaves the old meter's
        # entries at these IDs, which would otherwise keep the meter from
        # being created. Another location's entries hold that home's history.
        if (
            entry is None
            or self.location_urn is None
            or entry.platform != UTILITY_DOMAIN
            or entry.unique_id == unique_id
            or not _is_location_meter_unique_id(entry.unique_id, self.location_urn)
        ):
            return
        # A replacement paired under another name, or devices that swapped
        # names, left this meter's own entry elsewhere. The one at the ID the
        # meter uses now has the history to keep.
        if stale_entity_id := registry.async_get_entity_id(
            entry.domain, UTILITY_DOMAIN, unique_id
        ):
            registry.async_remove(stale_entity_id)
            LOG.info("Removed %s, its meter now uses %s", stale_entity_id, entity_id)
        registry.async_update_entity(entity_id, new_unique_id=unique_id)
        # Unique IDs can hold the location URN, which identifies the customer
        # account, so they stay out of the logs users paste into issues.
        LOG.info("Gave %s to the meter that replaces its old one", entity_id)
        LOG.debug(
            "Moved %s from unique ID %s to %s", entity_id, entry.unique_id, unique_id
        )

    @callback
    def _async_restore_select_entity_id(
        self, registry: er.EntityRegistry, meter: str, unique_id: str
    ) -> None:
        """Keep a meter's tariff select at the entity ID its sensors follow."""
        select_entity_id = f"{Platform.SELECT}.{meter}"
        current = registry.async_get_entity_id(
            Platform.SELECT, UTILITY_DOMAIN, unique_id
        )
        if current is None or current == select_entity_id:
            return
        # utility_meter links the tariff sensors to select.<meter> by entity ID
        # only, so under another ID they stop counting.
        try:
            registry.async_update_entity(current, new_entity_id=select_entity_id)
        except ValueError:
            LOG.error(
                "%s must be named %s for its meter to count, but that entity ID is taken",
                current,
                select_entity_id,
            )
            return
        LOG.warning(
            "Renamed %s back to %s, the only entity ID its meter's sensors follow",
            current,
            select_entity_id,
        )

    @callback
    def _async_find_source(
        self, registry: er.EntityRegistry, meter: str, config: OrderedDict
    ) -> None:
        """Point a meter at its energy sensor, whatever its entity ID is."""
        # The sensor of a renamed device keeps its entity ID, and the one of a
        # replacement gets a suffix while the old device is still registered.
        if (source_unique_id := self.source_unique_ids.get(meter)) and (
            source := registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, source_unique_id
            )
        ):
            config["source"] = source

    async def update(self, async_add_entities):
        """Update the entities."""
        LOG.debug("=== UtilityManager.update() called ===")
        LOG.debug("Setting up UtilityMeter entities %s", UTILITY_DOMAIN)
        LOG.debug("new_entities count: %d", self.new_entities)

        if self.new_entities == 0:
            LOG.debug("No new entities, not setting up again")
            return

        # Get the entity registry
        registry = er.async_get(self.hass)

        # Filter out entities that already exist
        filtered_configs = OrderedDict()
        existing_meters = dict(self.hass.data.get(DATA_UTILITY, {}))

        for source_entity, config in self.meter_configs.items():
            if source_entity in existing_meters:
                LOG.debug(
                    "Entity %s already exists in utility meters, skipping config",
                    source_entity,
                )
                continue
            self._async_claim_registry_entries(registry, source_entity, config)
            self._async_find_source(registry, source_entity, config)
            # Check if any of the tariff entities for this source already exist
            name = config["name"]
            should_include = False

            for tariff in config[CONF_TARIFFS]:
                # Remove period from name to match actual entity ID, this is why the check was failing
                name_without_period = name.replace(f"_{self.period}", "")
                entity_id = f"sensor.{name_without_period.lower().replace(' ', '_')}_{tariff.lower()}"

                registry_entry = registry.async_get(entity_id)
                # Meters with a unique ID stay in the registry between runs, so
                # only an entry that isn't this meter's means the ID is taken.
                if registry_entry is None or (
                    CONF_UNIQUE_ID in config
                    and registry_entry.platform == UTILITY_DOMAIN
                    and registry_entry.unique_id == f"{config[CONF_UNIQUE_ID]}_{tariff}"
                ):
                    should_include = True
                    LOG.debug(
                        "Entity %s is free or already this meter's, will create config for %s",
                        entity_id,
                        source_entity,
                    )
                    break
                LOG.debug("Entity %s already exists", entity_id)

            if should_include:
                filtered_configs[source_entity] = config

        if not filtered_configs:
            LOG.debug("All entities already exist, skipping setup")
            self.new_entities = 0
            return

        LOG.debug("Creating utility meter config for %d sources", len(filtered_configs))
        config = {
            UTILITY_DOMAIN: filtered_configs,
            CONF_TARIFFS: self.tariffs,
        }

        # Replaced utility_setup_platform call
        await utility_setup(self.hass, config)
        for meter, meter_info in existing_meters.items():
            self.hass.data[DATA_UTILITY].setdefault(meter, meter_info)
        self.new_entities = 0
        LOG.debug("=== UtilityManager.update() completed ===")


class EnergyManager:
    """Class that manages the energy dashboard configuration."""

    def __init__(self):
        """Initialize the energy manager."""
        self.updated = False

    @property
    def msg(self):
        """Return the message payload for the energy manager."""
        return {
            "energy_sources": self.src,
            "device_consumption": self.dev,
        }

    @property
    def default_flows(self):
        """Return the default grid flow configuration."""
        return {
            "type": "grid",
            "flow_from": [],
            "flow_to": [],
            "cost_adjustment_day": 0.0,
        }

    async def init(self, hass, period):
        """Initialize the energy manager."""
        self.period = period
        self._manager = await async_get_manager(hass)
        data = self._manager.data or self._manager.default_preferences()
        self.prefs = data.copy()
        self.src = self.prefs.get("energy_sources", [])
        self.dev = self.prefs.get("device_consumption", [])
        if not self.src:
            self.src.append(self.default_flows)
        return self

    def add_flow_from(self, sensor, rate):
        """Add grid source flow_from sensor."""
        sensor = f"sensor.{sensor}"
        if any(d["stat_energy_from"] == sensor for d in self.src[0]["flow_from"]):
            return
        self.updated = True
        flow = {
            "stat_energy_from": sensor,
            "stat_cost": None,
            "entity_energy_from": sensor,
            "entity_energy_price": f"sensor.{rate}",
            "number_energy_price": None,
        }
        LOG.debug("Adding %s / %s to grid source", sensor, rate)
        self.src[0]["flow_from"].append(flow)

    def add_device(self, sensor):
        """Add device consumption sensor."""
        sensor = f"sensor.{sensor}"
        if any(d["stat_consumption"] == sensor for d in self.dev):
            return
        LOG.debug("Adding %s to individual device consumption", sensor)
        self.updated = True
        self.dev.append({"stat_consumption": sensor})

    def add_to_dashboard(self, entity, tariff_list):
        """Add entity to the energy dashboard."""
        for tarif in tariff_list:
            name = f"{entity}_{self.period}"
            if entity == HILO_ENERGY_TOTAL:
                self.add_flow_from(f"{name}_{tarif}", f"hilo_rate_{tarif}")
            else:
                self.add_device(f"{name}_{tarif}")

    async def update(self):
        """Push updates to the energy dashboard."""
        if not self.updated:
            return
        LOG.debug("Pushing config to the energy dashboard")
        await self._manager.async_update(self.msg)
        self.updated = False
