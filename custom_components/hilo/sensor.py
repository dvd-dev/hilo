"""Support for various Hilo sensors."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.components.utility_meter.const import DATA_UTILITY
from homeassistant.const import (
    CONF_SCAN_INTERVAL,
    CONF_UNIQUE_ID,
    CURRENCY_DOLLAR,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    STATE_UNKNOWN,
    Platform,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfSoundPressure,
    UnitOfTemperature,
)

# This is to add backward compatibility
try:
    from homeassistant.const import UnitOfRatio

    _PARTS_PER_MILLION = UnitOfRatio.PARTS_PER_MILLION
except ImportError:
    from homeassistant.const import CONCENTRATION_PARTS_PER_MILLION

    _PARTS_PER_MILLION = CONCENTRATION_PARTS_PER_MILLION

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import Throttle, slugify
import homeassistant.util.dt as dt_util
from pyhilo.const import UNMONITORED_DEVICES
from pyhilo.device import HiloDevice
from pyhilo.device.climate import Climate
from pyhilo.event import Event
from pyhilo.util import from_utc_timestamp

from . import Hilo, HiloConfigEntry
from .const import (
    CLIMATE_CLASSES,
    CONF_ENERGY_METER_PERIOD,
    CONF_GENERATE_ENERGY_METERS,
    CONF_UNTARIFICATED_DEVICES,
    DEFAULT_ENERGY_METER_PERIOD,
    DEFAULT_GENERATE_ENERGY_METERS,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_UNTARIFICATED_DEVICES,
    EVENT_SCAN_INTERVAL_REDUCTION,
    HILO_ENERGY_TOTAL,
    HILO_SENSOR_CLASSES,
    LOG,
    MAX_SUB_INTERVAL,
    METER_UNIQUE_ID_SUFFIX,
    MIN_SCAN_INTERVAL,
    NOTIFICATION_SCAN_INTERVAL,
    REWARD_SCAN_INTERVAL,
    TARIFF_LIST,
    WEATHER_CONDITIONS,
    WEATHER_SCAN_INTERVAL,
)
from .entity import HiloEntity
from .managers import EnergyManager, UtilityManager
from .reward_history import RewardHistoryStore, RewardSeason

PARALLEL_UPDATES = 0

WIFI_STRENGTH = {
    "Low": 1,
    "Medium": 2,
    "High": 3,
    "Full": 4,
}


# From netatmo integration
def process_wifi(strength: int) -> str:
    """Process Wi-Fi signal strength and return string for display."""
    if strength >= 86:
        return "Low"
    if strength >= 71:
        return "Medium"
    if strength >= 56:
        return "High"
    return "Full"


def validate_tariff_list(tariff_config):
    """Validate the tariff list from the configuration."""
    return TARIFF_LIST


def generate_entities_from_device(
    device,
    hilo,
    scan_interval,
    history_store: RewardHistoryStore,
    history: list[RewardSeason],
):
    """Generate the entities from the device description."""
    entities = []
    if device.type == "Gateway":
        hilo.challenge_sensor = HiloChallengeSensor(hilo, device, scan_interval)
        entities.append(hilo.challenge_sensor)
        entities.append(
            HiloRewardSensor(hilo, device, scan_interval, history_store, history),
        )
        entities.append(
            HiloNotificationSensor(hilo, device, scan_interval),
        )
        entities.append(
            HiloOutdoorTempSensor(hilo, device, scan_interval),
        )
    if device.has_attribute("battery"):
        entities.append(BatterySensor(hilo, device))
    if device.has_attribute("co2"):
        entities.append(Co2Sensor(hilo, device))
    if device.has_attribute("current_temperature"):
        entities.append(TemperatureSensor(hilo, device))
    # The device list advertises Humidity even on models without a sensor
    # (HT402), so only the GraphQL reading tells them apart.
    if device.type in CLIMATE_CLASSES and device.current_humidity is not None:
        entities.append(HumiditySensor(hilo, device))
    if device.type in HILO_SENSOR_CLASSES:
        entities.append(DeviceSensor(hilo, device))
    if device.has_attribute("noise"):
        entities.append(NoiseSensor(hilo, device))
    if device.has_attribute("power") and device.model not in UNMONITORED_DEVICES:
        entities.append(PowerSensor(hilo, device))
    if device.has_attribute("target_temperature"):
        entities.append(TargetTemperatureSensor(hilo, device))
    if device.has_attribute("wifi_status"):
        entities.append(WifiStrengthSensor(hilo, device))
    return entities


# noinspection GrazieInspection
async def async_setup_entry(
    hass: HomeAssistant,
    entry: HiloConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Hilo sensors based on a config entry."""
    hilo = entry.runtime_data
    new_entities = []
    cost_entities = []
    hq_plan_name = hilo.hq_plan_name
    untarificated_devices = entry.options.get(
        CONF_UNTARIFICATED_DEVICES, DEFAULT_UNTARIFICATED_DEVICES
    )
    energy_meter_period = entry.options.get(
        CONF_ENERGY_METER_PERIOD, DEFAULT_ENERGY_METER_PERIOD
    )
    scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    generate_energy_meters = entry.options.get(
        CONF_GENERATE_ENERGY_METERS, DEFAULT_GENERATE_ENERGY_METERS
    )
    tariff_config = hilo.get_tariff_config()
    if untarificated_devices:
        default_tariff_list = ["total"]
    else:
        default_tariff_list = validate_tariff_list(tariff_config)
    if generate_energy_meters:
        energy_manager = await EnergyManager().init(hass, energy_meter_period)
        utility_manager = UtilityManager(
            hass, energy_meter_period, default_tariff_list, hilo._api.urn
        )

    hilo.energy_meter_keys = []
    hilo.energy_meter_unique_ids = {}

    history_store = RewardHistoryStore(hass, entry.entry_id)
    history = await history_store.async_load()

    def create_energy_entity(hilo: Hilo, device: HiloDevice) -> None:
        device._energy_entity = EnergySensor(hilo, device)
        new_entities.append(device._energy_entity)
        energy_entity = f"{slugify(device.name)}_hilo_energy"
        if energy_entity == HILO_ENERGY_TOTAL:
            LOG.error(
                "An hilo entity can't be named 'total' because it conflicts "
                "with the generated name for the smart energy meter"
            )
            return
        tariff_list = default_tariff_list
        # Independent of the device name and the meter key, so the registry can
        # keep entity IDs stable when later releases change how keys are built.
        meter_unique_id = f"{device.identifier.lower()}{METER_UNIQUE_ID_SUFFIX}"
        urn = hilo._api.urn
        if urn:
            # The registry doesn't link these meters to a config entry, so the
            # ID has to say which location they belong to.
            meter_unique_id = f"{urn}-{meter_unique_id}"
        if device.type == "Meter":
            energy_entity = HILO_ENERGY_TOTAL
            tariff_list = validate_tariff_list(tariff_config)
            # A location has one smart meter, and its URN outlives a meter swap.
            if urn:
                meter_unique_id = f"{urn}{METER_UNIQUE_ID_SUFFIX}"
        # utility_meter can't drop a running meter, so after a rename the meter
        # keeps its key until Home Assistant restarts.
        for key, meter in hass.data.get(DATA_UTILITY, {}).items():
            if meter.get(CONF_UNIQUE_ID) == meter_unique_id:
                energy_entity = key
        net_consumption = device.net_consumption
        utility_manager.add_meter(
            energy_entity,
            tariff_list,
            net_consumption,
            unique_id=meter_unique_id,
            source_unique_id=device._energy_entity.unique_id,
        )
        hilo.energy_meter_keys.append(energy_entity)
        # add_meter settles which unique ID a key shared by devices keeps.
        hilo.energy_meter_unique_ids[energy_entity] = utility_manager.meter_configs[
            energy_entity
        ][CONF_UNIQUE_ID]

    for d in hilo.devices.all:
        LOG.debug("Adding device %s", d)
        new_entities.extend(
            generate_entities_from_device(
                d, hilo, scan_interval, history_store, history
            )
        )
        if d.has_attribute("power") and d.model not in UNMONITORED_DEVICES:
            # If we opt out the generation of meters we just create the power sensors
            if generate_energy_meters:
                create_energy_entity(hilo, d)

    async_add_entities(new_entities)
    if not generate_energy_meters:
        return
    # Creating cost sensors based on plan
    # This will generate hilo_cost_(low|medium|high) sensors which can be
    # referred later in the energy dashboard based on the tarif selected
    hilo.cost_sensors = {}
    for tarif, amount in tariff_config.items():
        if amount > 0:
            sensor_name = f"Hilo rate {tarif}"
            sensor = HiloCostSensor(hilo, sensor_name, hq_plan_name, amount)
            cost_entities.append(sensor)
            hilo.cost_sensors[tarif] = sensor  # Stores reference for check_tarif

    initial_current_cost = tariff_config.get("low", 0)
    hilo_rate_current = HiloCostSensor(
        hilo, "Hilo rate current", hq_plan_name, initial_current_cost
    )
    cost_entities.append(hilo_rate_current)

    # Create hilo_rate_current_total sensor that includes access rate per hour
    access_rate = tariff_config.get("access", 0)
    if access_rate > 0:
        hilo_cost_total = HiloCostTotalSensor(
            hilo,
            "Hilo cost total",
            hq_plan_name,
            tariff_config,
            energy_meter_period,
        )
        cost_entities.append(hilo_cost_total)

    hilo.cost_sensors["current"] = hilo_rate_current
    async_add_entities(cost_entities)

    # This setups the utility_meter platform
    await utility_manager.update(async_add_entities)
    # This sends the entities to the energy dashboard
    await energy_manager.update()
    hilo.check_tarif()


class BatterySensor(HiloEntity, SensorEntity):
    """Define a Battery sensor entity."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hilo, device):
        """Hilo battery sensor initialization."""
        self._attr_name = f"{device.name} Battery"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = f"{slugify(device.name)}-battery"
        self._attr_unique_id = f"{device.identifier.lower()}-battery"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-battery",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        LOG.debug("Setting up BatterySensor entity: %s", self._attr_name)

    @property
    def state(self):
        """Return the battery level."""
        return str(int(self._device.get_value("battery", 0)))

    @property
    def icon(self):
        """Return the icon representing the battery level."""
        if not self._device.available:
            return "mdi:lan-disconnect"
        level = round(int(self._device.get_value("battery", 0)) / 10) * 10
        if level < 10:
            return "mdi:battery-alert"
        return f"mdi:battery-{level}"


class Co2Sensor(HiloEntity, SensorEntity):
    """Define a Co2 sensor entity."""

    _attr_device_class = SensorDeviceClass.CO2
    _attr_native_unit_of_measurement = _PARTS_PER_MILLION
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hilo, device):
        """Hilo CO2 sensor initialization."""
        self._attr_name = f"{device.name} CO2"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = f"{slugify(device.name)}-co2"
        self._attr_unique_id = f"{device.identifier.lower()}-co2"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-co2", self._attr_unique_id, Platform.SENSOR
        )
        LOG.debug("Setting up CO2Sensor entity: %s", self._attr_name)

    @property
    def state(self):
        """Return the CO2 level."""
        return str(int(self._device.get_value("co2", 0)))

    @property
    def icon(self):
        """Return the icon representing the CO2 level."""
        if not self._device.available:
            return "mdi:lan-disconnect"
        return "mdi:molecule-co2"


_WATT_SECONDS_PER_KWH = Decimal(3_600_000)


class EnergySensor(HiloEntity, RestoreSensor):
    """Define a Hilo energy sensor entity."""

    # TODO: Move Left-Riemann power-to-energy accumulation into pyhilo (HiloDevice)
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:lightning-bolt"

    def __init__(self, hilo: Hilo, device: HiloDevice) -> None:
        """Hilo Energy sensor initialization."""
        super().__init__(hilo, name=f"{device.name} Hilo Energy", device=device)
        if device.type == "Meter":
            self.entity_id = f"sensor.{HILO_ENERGY_TOTAL}"
        old_unique_id = f"hilo_energy_{slugify(device.name)}"
        self._attr_unique_id = f"{device.identifier.lower()}-energy"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-energy",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        self._state: Decimal = Decimal(0)
        self._last_power: Decimal | None = None
        self._last_integration_time: datetime | None = None
        LOG.debug("Setting up EnergySensor entity: %s", self._attr_name)

    @property
    def native_value(self) -> Decimal:
        """Return the cumulative energy in kWh."""
        return round(self._state, 2)

    def _get_current_power(self) -> Decimal | None:
        """Return the current device power in Watts, or None if unavailable/invalid."""
        if not self._device.available:
            return None
        raw_power = self._device.get_value("power", None)
        if (
            raw_power is None
            or raw_power == STATE_UNKNOWN
            or isinstance(raw_power, bool)
        ):
            return None
        try:
            return Decimal(str(raw_power))
        except (InvalidOperation, TypeError, ValueError):
            return None

    @callback
    def _integrate(self, now: datetime | None = None) -> None:
        """Accumulate energy using Left-Riemann integration since the last update."""
        current_time = now if now is not None else dt_util.utcnow()
        current_power = self._get_current_power()
        if (
            current_power is not None
            and self._last_power is not None
            and self._last_integration_time is not None
        ):
            elapsed_seconds = Decimal(
                str((current_time - self._last_integration_time).total_seconds())
            )
            if elapsed_seconds > 0 and self._last_power > 0:
                self._state += (
                    self._last_power * elapsed_seconds
                ) / _WATT_SECONDS_PER_KWH

        self._last_power = current_power
        self._last_integration_time = current_time

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._integrate()
        super()._handle_coordinator_update()

    @callback
    def _update_callback(self) -> None:
        """Handle real-time device updates from SignalR or GraphQL."""
        self._integrate()
        self.async_write_ha_state()

    @callback
    def _async_integrate_on_timer(self, now: datetime) -> None:
        """Integrate periodically so constant loads flush within MAX_SUB_INTERVAL."""
        self._integrate(now)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        LOG.debug("Added to hass: %s", self._attr_name)
        await super().async_added_to_hass()

        if (last_sensor_data := await self.async_get_last_sensor_data()) is not None:
            if last_sensor_data.native_value is not None:
                with contextlib.suppress(InvalidOperation, TypeError, ValueError):
                    self._state = Decimal(str(last_sensor_data.native_value))
            elif (last_extra := await self.async_get_last_extra_data()) is not None:
                last_valid = last_extra.as_dict().get("last_valid_state")
                if last_valid is not None:
                    with contextlib.suppress(InvalidOperation, TypeError, ValueError):
                        self._state = Decimal(str(last_valid))

        self._last_power = self._get_current_power()
        self._last_integration_time = dt_util.utcnow()

        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                self._async_integrate_on_timer,
                timedelta(seconds=MAX_SUB_INTERVAL),
                cancel_on_shutdown=True,
            )
        )


class HumiditySensor(HiloEntity, SensorEntity):
    """Define a Hilo thermostat humidity sensor entity."""

    _attr_device_class = SensorDeviceClass.HUMIDITY
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "humidity"

    def __init__(self, hilo: Hilo, device: Climate) -> None:
        """Hilo Humidity sensor initialization."""
        super().__init__(hilo, device=device)
        self._attr_unique_id = f"{device.identifier.lower()}-humidity"
        LOG.debug("Setting up HumiditySensor entity: %s", device.name)

    @property
    def native_value(self) -> int | None:
        """Return the current humidity."""
        return self._device.current_humidity


class NoiseSensor(HiloEntity, SensorEntity):
    """Define a Netatmo noise sensor entity."""

    _attr_native_unit_of_measurement = UnitOfSoundPressure.DECIBEL
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hilo, device):
        """Hilo Noise sensor initialization."""
        self._attr_name = f"{device.name} Noise"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = f"{slugify(device.name)}-noise"
        self._attr_unique_id = f"{device.identifier.lower()}-noise"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-noise", self._attr_unique_id, Platform.SENSOR
        )
        LOG.debug("Setting up NoiseSensor entity: %s", self._attr_name)

    @property
    def state(self):
        """Return the current noise level."""
        return str(int(self._device.get_value("noise", 0)))

    @property
    def icon(self):
        """Return the icon representing the noise level."""
        if not self._device.available:
            return "mdi:lan-disconnect"
        if int(self._device.get_value("noise", 0)) > 0:
            return "mdi:volume-vibrate"
        return "mdi:volume-mute"


class PowerSensor(HiloEntity, SensorEntity):
    """Define a Hilo power sensor entity."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hilo: Hilo, device: HiloDevice) -> None:
        """Initialize."""
        self._attr_name = f"{device.name} Power"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = f"{slugify(device.name)}-power"
        self._attr_unique_id = f"{device.identifier.lower()}-power"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-power", self._attr_unique_id, Platform.SENSOR
        )
        LOG.debug("Setting up PowerSensor entity: %s", self._attr_name)

    @property
    def state(self):
        """Return the current power state."""
        return str(int(self._device.get_value("power", 0)))

    @property
    def icon(self):
        """Return the icon representing the power state."""
        if not self._device.available:
            return "mdi:lan-disconnect"
        power = int(self._device.get_value("power", 0))
        if power > 0:
            return "mdi:power-plug"
        return "mdi:power-plug-off"


class TemperatureSensor(HiloEntity, SensorEntity):
    """Define a Hilo temperature sensor entity."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hilo, device):
        """Hilo Temperature sensor initialization."""
        self._attr_name = f"{device.name} Temperature"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = f"{slugify(device.name)}-temperature"
        self._attr_unique_id = f"{device.identifier.lower()}-temperature"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-temperature",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        LOG.debug("Setting up TemperatureSensor entity: %s", self._attr_name)

    @property
    def state(self):
        """Return the current temperature."""
        return str(float(self._device.get_value("current_temperature", 0)))

    @property
    def icon(self):
        """Return the icon representing the current temperature."""
        current_temperature = int(self._device.get_value("current_temperature", 0))
        if not self._device.available:
            thermometer = "off"
        elif current_temperature >= 22:
            thermometer = "high"
        elif current_temperature >= 18:
            thermometer = "low"
        else:
            thermometer = "alert"
        return f"mdi:thermometer-{thermometer}"


class TargetTemperatureSensor(HiloEntity, SensorEntity):
    """Define a Hilo target temperature sensor entity."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hilo, device):
        """Hilo Target Temperature sensor initialization."""
        self._attr_name = f"{device.name} Target Temperature"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = f"{slugify(device.name)}-target-temperature"
        self._attr_unique_id = f"{device.identifier.lower()}-target-temperature"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-target-temperature",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        LOG.debug("Setting up TargetTemperatureSensor entity: %s", self._attr_name)

    @property
    def state(self):
        """Return the target temperature."""
        return str(float(self._device.get_value("target_temperature", 0)))

    @property
    def icon(self):
        """Return the icon representing the target temperature."""
        target_temperature = int(self._device.get_value("target_temperature", 0))
        if not self._device.available:
            thermometer = "off"
        elif target_temperature >= 22:
            thermometer = "high"
        elif target_temperature >= 18:
            thermometer = "low"
        else:
            thermometer = "alert"
        return f"mdi:thermometer-{thermometer}"


class WifiStrengthSensor(HiloEntity, SensorEntity):
    """Define a Wi-Fi strength sensor entity."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hilo, device):
        """Hilo Wi-Fi strength sensor initialization."""
        self._attr_name = f"{device.name} WifiStrength"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = f"{slugify(device.name)}-wifistrength"
        self._attr_unique_id = f"{device.identifier.lower()}-wifistrength"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        LOG.debug("Setting up WifiStrengthSensor entity: %s", self._attr_name)

    @property
    def state(self):
        """Return the Wi-Fi signal strength."""
        return process_wifi(self._device.get_value("wifi_status", 0))

    @property
    def icon(self):
        """Return the icon representing the Wi-Fi strength."""
        if not self._device.available or self._device.get_value("wifi_status", 0) == 0:
            return "mdi:wifi-strength-off"
        return f"mdi:wifi-strength-{WIFI_STRENGTH[self.state]}"

    @property
    def extra_state_attributes(self):
        """Return the Wi-Fi signal strength."""
        return {"wifi_signal": self._device.get_value("wifi_status", 0)}


class HiloNotificationSensor(HiloEntity, RestoreEntity, SensorEntity):
    """Hilo Notification sensor.

    Its state will be the number of notification waiting in the Hilo app.
    Notifications only used for OneLink's alerts & Low-battery warnings.
    We should consider having this sensor enabled only if a smoke detector is in use.
    """

    def __init__(self, hilo, device, scan_interval):
        """Hilo Notification sensor initialization."""
        self._attr_name = "Notifications Hilo"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = slugify(self._attr_name)
        self._attr_unique_id = f"{device.identifier.lower()}-{slugify(self._attr_name)}"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-{slugify(self._attr_name)}",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        LOG.debug("Setting up NotificationSensor entity: %s", self._attr_name)
        self.scan_interval = timedelta(seconds=NOTIFICATION_SCAN_INTERVAL)
        self._state = 0
        self._notifications = []
        self.async_update = Throttle(self.scan_interval)(self._async_update)

    @property
    def state(self):
        """Return the number of notifications."""
        try:
            return int(self._state)
        except ValueError:
            return 0

    @property
    def icon(self):
        """Return the icon based on the notification state."""
        if not self._device.available:
            return "mdi:lan-disconnect"
        if self.state > 0:
            return "mdi:bell-alert"
        return "mdi:bell-outline"

    @property
    def should_poll(self):
        """Enable polling."""
        return True

    @property
    def extra_state_attributes(self):
        """Return the notifications."""
        return {"notifications": self._notifications}

    async def async_added_to_hass(self):
        """Handle entity about to be added to hass event."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state:
            self._last_update = dt_util.utcnow()
            self._state = last_state.state

    async def _async_update(self):
        self._notifications = []
        for notification in await self._hilo._api.get_event_notifications(
            self._hilo.devices.location_id
        ):
            if notification.get("viewed"):
                continue
            self._notifications.append(
                {
                    "type_id": notification.get("eventTypeId"),
                    "event_id": notification.get("eventId"),
                    "device_id": notification.get("deviceId"),
                    "date": from_utc_timestamp(notification.get("notificationDateUTC")),
                    "title": notification.get("notificationTitle"),
                    "body": notification.get("notificationBody"),
                }
            )
        self._state = len(self._notifications)


class HiloRewardSensor(HiloEntity, RestoreEntity, SensorEntity):
    """Hilo Reward sensor.

    Its state will be either 0 or the total amount rewarded this season.
    """

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _entity_component_unrecorded_attributes = frozenset({"history"})

    def __init__(
        self,
        hilo,
        device,
        scan_interval,
        history_store: RewardHistoryStore,
        history: list[RewardSeason],
    ):
        """Hilo Reward sensor initialization."""
        self._attr_name = "Recompenses Hilo"

        # Check if currency is configured, set a default if not
        currency = hilo._hass.config.currency
        if currency:
            self._attr_native_unit_of_measurement = currency
        else:
            self._attr_native_unit_of_measurement = "CAD"

        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = slugify(self._attr_name)
        self._attr_unique_id = f"{device.identifier.lower()}-{slugify(self._attr_name)}"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-{slugify(self._attr_name)}",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        LOG.debug("Setting up RewardSensor entity: %s", self._attr_name)
        self._history_store = history_store
        self.scan_interval = timedelta(seconds=REWARD_SCAN_INTERVAL)
        self._state = 0
        self._history = history
        self._events_to_poll = dict()
        self.async_update = Throttle(self.scan_interval)(self._async_update)

    @property
    def state(self):
        """Return the total reward amount for the current season."""
        return self._state

    @property
    def icon(self):
        """Set the icon based on the current state."""
        if not self._device.available:
            return "mdi:lan-disconnect"
        return "mdi:cash-plus"

    @property
    def should_poll(self):
        """Enable polling."""
        return True

    @property
    def extra_state_attributes(self):
        """Return the history attributes."""
        return {"history": self._history}

    async def async_added_to_hass(self):
        """Handle entity about to be added to hass event."""
        await super().async_added_to_hass()
        self.async_on_remove(self._hilo.register_signalr_listener(self))
        last_state = await self.async_get_last_state()
        if last_state:
            self._last_update = dt_util.utcnow()
            self._state = last_state.state
        if not self._history:
            await self._async_update()

    async def async_will_remove_from_hass(self) -> None:
        """Save the history before a reload creates a new store that reads it."""
        await super().async_will_remove_from_hass()
        if self._history:
            await self._history_store.async_save(self._history)

    async def handle_challenge_details_update(self, challenge):
        """Handle challenge details update from websocket."""
        challenge = challenge[0] if isinstance(challenge, list) else challenge
        LOG.debug("UPDATING challenge in reward: %s", challenge)

        # We're getting events but didn't request any, do not process them
        if len(self._events_to_poll.items()) == 0:
            return

        # Only process events that contain an id and phases
        if challenge.get("id") is None or challenge.get("phases") is None:
            return

        # Skip messages about upcoming events since they don't contain useful info about rewards
        report = challenge.get("report")
        if report and report.get("status") == "Upcoming":
            LOG.debug(
                "Skipping upcoming challenge event in reward: %s", challenge.get("id")
            )
            return

        event = Event(**challenge).as_dict()
        corresponding_season = self._events_to_poll.pop(event["event_id"], None)
        if corresponding_season is None:
            return

        for season in self._history:
            if season.get("season") == corresponding_season:
                for i, season_event in enumerate(season["events"]):
                    if season_event["event_id"] == event["event_id"]:
                        LOG.debug(
                            "ChallengeId matched, replacing: %s", event["event_id"]
                        )

                        # Some events from the websocket don't contain reward info. Copying it from history (API) if it's there
                        event["reward"] = season_event.get("reward", 0.0)
                        season["events"][i] = event  # On update
                        season["events"] = [
                            item
                            for item in sorted(
                                season["events"], key=lambda x: int(x["event_id"])
                            )
                        ]
                        self._history_store.async_delay_save(self._history)
                        return
                LOG.debug("ChallengeId did not match, appending: %s", event["event_id"])
                season["events"].append(event)
                season["events"] = [
                    item
                    for item in sorted(
                        season["events"], key=lambda x: int(x["event_id"])
                    )
                ]

        self._history_store.async_delay_save(self._history)

    async def _async_update(self):
        seasons = await self._hilo._api.get_seasons(self._hilo.devices.location_id)
        self._events_to_poll = dict()
        seasons = sorted(seasons, key=lambda x: x["season"], reverse=True)

        # Re-add the totalReward that was present in the legacy API
        for season_data in seasons:
            total = sum(
                event["reward"]
                for event in season_data["events"]
                if "reward" in event and not event.get("isPreseasonEvent")
            )
            season_data["totalReward"] = total

        if seasons:
            current_history = self._history
            new_history = []

            for idx, season in enumerate(seasons):
                current_history_season = next(
                    (
                        item
                        for item in current_history
                        if item.get("season") == season.get("season")
                    ),
                    None,
                )

                if idx == 0:
                    self._state = season.get("totalReward", 0)
                events = []
                for raw_event in season.get("events", []):
                    current_history_event = None
                    event = None

                    if current_history_season:
                        current_history_event = next(
                            (
                                ev
                                for ev in current_history_season["events"]
                                if ev["event_id"] == raw_event["id"]
                            ),
                            None,
                        )

                    start_date_utc = datetime.fromisoformat(raw_event["startDateUtc"])
                    event_age = datetime.now(UTC) - start_date_utc
                    if (
                        current_history_event
                        and current_history_event.get("state") == "off"
                        and event_age > timedelta(days=1)
                    ):
                        # No point updating events for previously completed events, they won't change.
                        event = current_history_event
                    else:
                        # Save the event to poll in a dict so that we can easily lookup the season when the websocket event comes in
                        self._events_to_poll[raw_event["id"]] = season.get("season")
                        event = Event(**raw_event).as_dict()

                        # details = await self._hilo.get_event_details(raw_event["id"])
                        # event = Event(**details).as_dict()

                    if event:
                        events.append(event)

                season["events"] = events
                new_history.append(season)

            self._history = new_history
            self._history_store.async_delay_save(self._history)
            for event_id in self._events_to_poll:
                await self._hilo.subscribe_to_challenge(event_id)


class HiloChallengeSensor(HiloEntity, SensorEntity):
    """Hilo challenge sensor.

    Its state will be either:
    - off: no ongoing or scheduled challenge
    - scheduled: A challenge is scheduled, details in the next_events
                 extra attribute
    - pre_cold: optional phase to cool further before appreciation
    - appreciation: optional phase to pre-heat more before challenge
    - pre_heat: Currently in the pre-heat phase
    - reduction or on: Challenge is currently active, heat is lowered
    - recovery: Challenge is completed, we're reheating.
    """

    def __init__(self, hilo, device, scan_interval):
        """Hilo Challenge sensor initialization."""
        self._attr_name = "Defi Hilo"
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_options = [
            "off",
            "scheduled",
            "pre_cold",
            "appreciation",
            "pre_heat",
            "reduction",
            "recovery",
            "completed",
            "unknown",
        ]
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = slugify(self._attr_name)
        self._attr_unique_id = f"{device.identifier.lower()}-{slugify(self._attr_name)}"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-{slugify(self._attr_name)}",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        LOG.debug("Setting up ChallengeSensor entity: %s", self._attr_name)
        self.scan_interval = timedelta(seconds=EVENT_SCAN_INTERVAL_REDUCTION)
        self._state = "off"
        self._next_events = []
        self._events = {}  # Store active events
        self.async_update = Throttle(timedelta(seconds=MIN_SCAN_INTERVAL))(
            self._async_update
        )

    async def handle_challenge_added(self, event_data):
        """Handle new challenge event."""
        LOG.debug("handle_challenge_added running")
        if event_data.get("progress") == "scheduled":
            event_id = event_data.get("id")
            if event_id:
                event = Event(**event_data)
                if self._hilo.appreciation > 0:
                    event.appreciation(self._hilo.appreciation)
                if self._hilo.pre_cold > 0:
                    event.pre_cold(self._hilo.pre_cold)
                self._events[event_id] = event
                self._update_next_events()

    async def handle_challenge_list_initial(self, challenges):
        """Handle initial challenge list."""
        LOG.debug("handle_challenge_list_initial challenges: %s", challenges)
        self._events.clear()
        LOG.debug("handle_challenge_list_initial events: %s", self._events)
        for challenge in challenges:
            event_id = challenge.get("id")
            progress = challenge.get("progress")
            LOG.debug("handle_challenge_list_initial progress is %s", progress)
            if challenge.get("progress") in ["scheduled", "inProgress"]:
                event_id = challenge.get("id")
                if event_id:
                    event = Event(**challenge)
                    if self._hilo.appreciation > 0:
                        event.appreciation(self._hilo.appreciation)
                    if self._hilo.pre_cold > 0:
                        event.pre_cold(self._hilo.pre_cold)
                    self._events[event_id] = event
        self._update_next_events()

    async def handle_challenge_list_update(self, challenges):
        """Handle challenge list updates."""
        LOG.debug("handle_challenge_list_update is running")
        for challenge in challenges:
            event_id = challenge.get("id")
            progress = challenge.get("progress")
            baseline_wh = challenge.get("baselineWh")
            LOG.debug("handle_challenge_list_update progress is %s", progress)
            LOG.debug("handle_challenge_list_update baselineWh is %s", baseline_wh)
            if event_id in self._events:
                if challenge.get("progress") == "completed":
                    # Find the oldest event based on recovery_end datetime
                    oldest_event_id = min(
                        self._events.keys(),
                        key=lambda key: (
                            self._events[key]
                            .as_dict()
                            .get("phases", {})
                            .get("recovery_end", "")
                        ),
                    )
                    await asyncio.sleep(300)
                    del self._events[oldest_event_id]
                    break
                current_event = self._events[event_id]
                LOG.debug(
                    "handle_challenge_list_update current event is: %s",
                    current_event,
                )
                updated_event = Event(**{**current_event.as_dict(), **challenge})
                if self._hilo.appreciation > 0:
                    updated_event.appreciation(self._hilo.appreciation)
                if self._hilo.pre_cold > 0:
                    updated_event.pre_cold(self._hilo.pre_cold)
                self._events[event_id] = updated_event
        self._update_next_events()

    async def handle_challenge_details_update(self, challenge):
        """Handle challenge detail updates."""
        LOG.debug("handle_challenge_details_update challenge is %s", challenge)
        challenge = challenge[0] if isinstance(challenge, list) else challenge
        event_id = challenge.get("id")
        event_has_id = event_id is not None

        # In case we get a consumption update (there is no event id),
        # get the event id of the next event so that we can update it
        if event_id is None and len(self._next_events) > 0:
            event_id = self._next_events[0]["event_id"]

        progress = challenge.get("progress", "unknown")

        baseline_points = challenge.get("cumulativeBaselinePoints", [])

        if not baseline_points:
            consumption = challenge.get("consumption", {})
            baseline_points = consumption.get("cumulativeBaselinePoints", [])
        if baseline_points:
            baseline_wh = baseline_points[-1]["wh"]
        else:
            baseline_wh = 0
        allowed_kwh = baseline_wh / 1000 if baseline_wh > 0 else 0

        used_wh = challenge.get("currentWh", 0)
        if used_wh is not None and used_wh > 0:
            used_kwh = used_wh / 1000
        else:
            used_kwh = 0

        LOG.debug("handle_challenge_details_update progress is %s", progress)
        LOG.debug("handle_challenge_details_update baselineWh is %s", baseline_wh)
        LOG.debug("handle_challenge_details_update used_kwh is %s", used_kwh)
        LOG.debug("handle_challenge_details_update allowed_kwh is %s", allowed_kwh)

        if event_id in self._events:
            if challenge.get("progress") == "completed":
                # ajout d'un asyncio sleep ici pour avoir l'état completed avant le retrait du challenge
                await asyncio.sleep(300)
                self._events.pop(event_id, None)

            # Consumption update
            elif used_wh is not None and used_wh > 0:
                current_event = self._events[event_id]
                current_event.update_wh(used_wh)
                if baseline_wh > 0:
                    current_event.update_allowed_wh(baseline_wh)
            # For non consumption updates, we need an event id
            elif event_has_id:
                current_event = self._events[event_id]
                updated_event = Event(**{**current_event.as_dict(), **challenge})
                if self._hilo.appreciation > 0:
                    updated_event.appreciation(self._hilo.appreciation)
                if self._hilo.pre_cold > 0:
                    updated_event.pre_cold(self._hilo.pre_cold)
                if baseline_wh > 0:
                    updated_event.update_allowed_wh(baseline_wh)
                elif current_event.allowed_kWh > 0:
                    updated_event.allowed_kWh = current_event.allowed_kWh
                self._events[event_id] = updated_event
            self._update_next_events()

    def _update_next_events(self):
        """Update the next_events list based on current events."""
        LOG.debug("_update_next_events sorting events")
        # Sort events by start time
        sorted_events = sorted(self._events.values(), key=lambda x: x.preheat_start)

        self._next_events = [event.as_dict() for event in sorted_events]

        # Force an update of the entity
        self.async_write_ha_state()

    @property
    def state(self):
        """Return the current state based on next events."""
        if len(self._next_events) > 0:
            event = Event(**{"id": 0, **self._next_events[0]})
            return event.state
        return "off"

    @property
    def icon(self):
        """Set the icon based on the current state."""
        if not self._device.available:
            return "mdi:lan-disconnect"
        if self.state == "appreciation":
            return "mdi:glass-cocktail"
        if self.state == "off":
            return "mdi:lightning-bolt"
        if self.state == "scheduled":
            return "mdi:progress-clock"
        if self.state == "pre_heat":
            return "mdi:radiator"
        if self.state in ["reduction", "on"]:
            return "mdi:power-plug-off"
        if self.state == "recovery":
            return "mdi:calendar-check"
        if self.state == "pre_cold":
            return "mdi:radiator-off"
        return "mdi:battery-alert"

    @property
    def should_poll(self):
        """Don't poll with websockets. Poll to update allowed_wh in pre_heat phrase and consumption in reduction phase."""
        return self.state in ["recovery", "reduction", "pre_heat"]

    @property
    def extra_state_attributes(self):
        """Return the next events attribute."""
        return {"next_events": self.next_events}

    @property
    def next_events(self) -> list[dict]:
        """Return the scheduled and ongoing challenges."""
        return self._next_events

    async def async_added_to_hass(self):
        """Handle entity about to be added to hass event."""
        await super().async_added_to_hass()
        self.async_on_remove(self._hilo.register_signalr_listener(self))

        await self._hilo.subscribe_to_challengelist()

    async def _async_update(self):
        """Update fallback, but not needed with websockets."""
        for event_id in self._events:
            event = self._events.get(event_id)
            if event.should_check_for_allowed_wh():
                LOG.debug("ASYNC UPDATE SUB: EVENT: %s", event_id)
                await self._hilo.subscribe_to_challenge(event_id)
                await self._hilo.request_challenge_consumption_update(event_id)
            elif self.state == "reduction":
                LOG.debug("ASYNC UPDATE: EVENT: %s", event_id)
                await self._hilo.request_challenge_consumption_update(event_id)


class DeviceSensor(HiloEntity, SensorEntity):
    """Simple device entity.

    Devices like the gateway or Smoke Detectors don't have many attributes,
    except for the "disconnected" attribute. These entities are monitoring
    this state.
    """

    def __init__(self, hilo, device):
        """Initialize."""
        self._attr_name = device.name
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = slugify(device.name)
        self._attr_unique_id = f"{device.identifier.lower()}-{slugify(device.name)}"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-{slugify(device.name)}",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        LOG.debug("Setting up DeviceSensor entity: %s", self._attr_name)

    @property
    def state(self):
        """Return the connection state."""
        return "on" if self._device.available else "off"

    @property
    def extra_state_attributes(self):
        """Return the extra state attributes."""
        return {k: self._device.get_value(k) for k in self._device.attributes}

    @property
    def icon(self):
        """Set the icon based on the connection state."""
        if not self._device.available:
            return "mdi:lan-disconnect"
        if self.state == "off":
            return "mdi:access-point-network-off"
        return "mdi:access-point-network"


class HiloCostSensor(HiloEntity, SensorEntity):
    """This sensor generates cost entities."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = (
        f"{CURRENCY_DOLLAR}/{UnitOfEnergy.KILO_WATT_HOUR}"
    )
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:cash"

    def __init__(self, hilo, name, plan_name, amount=0):
        """Initialize."""
        for d in hilo.devices.all:
            if d.type == "Gateway":
                device = d
        if "low_threshold" in name:
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        elif "access" in name.lower():
            # Access fee is a fixed daily cost, not per kWh
            self._attr_native_unit_of_measurement = f"{CURRENCY_DOLLAR}/day"
        self.data = None
        self._attr_name = name
        self.plan_name = plan_name
        self._last_update = dt_util.utcnow()
        self._cost = amount
        old_unique_id = slugify(self._attr_name)
        self._attr_unique_id = f"{device.identifier.lower()}-{slugify(self._attr_name)}"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-{slugify(self._attr_name)}",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        self._last_update = dt_util.utcnow()
        super().__init__(hilo, name=self._attr_name, device=device)
        LOG.info(
            "Initializing energy cost sensor %s %s Amount: %s", name, plan_name, amount
        )

    @property
    def state(self):
        """Return the cost."""
        return self._cost

    @property
    def should_poll(self) -> bool:
        """Disable polling."""
        return False

    @property
    def extra_state_attributes(self):
        """Return the cost sensor attributes."""
        return {
            "Cost": self._cost,
            "Plan": self.plan_name,
            "last_update": self._last_update,
        }

    async def async_added_to_hass(self):
        """Handle entity about to be added to hass event."""
        await super().async_added_to_hass()

    async def async_update(self):
        """Update the state."""
        self._last_update = dt_util.utcnow()


class HiloCostTotalSensor(HiloEntity, SensorEntity):
    """Sensor that totals all electricity costs including access fee.

    Calculates: (low_kwh × low_rate) + (medium_kwh × medium_rate)
                + (high_kwh × high_rate) + access_fee_prorated_today

    All values in dollars. Updates on poll via should_poll + scan_interval.
    """

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:cash-register"

    def __init__(self, hilo, name, plan_name, tariff_config, energy_meter_period):
        """Initialize."""
        for d in hilo.devices.all:
            if d.type == "Gateway":
                device = d
        # Check if currency is configured, set a default if not
        currency = hilo._hass.config.currency
        if currency:
            self._attr_native_unit_of_measurement = currency
        else:
            self._attr_native_unit_of_measurement = "CAD"
        self._attr_name = name
        self.plan_name = plan_name
        self._access_rate = tariff_config.get("access", 0)
        self._last_update = dt_util.utcnow()
        old_unique_id = slugify(self._attr_name)
        self._attr_unique_id = (
            f"{slugify(device.identifier)}-{slugify(self._attr_name)}"
        )
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        super().__init__(hilo, name=self._attr_name, device=device)
        LOG.info(
            "Initializing total cost sensor %s %s access_rate: %s",
            name,
            plan_name,
            self._access_rate,
        )

    def _update_callback(self):
        """Gateway value updates don't need to trigger a cost refresh."""
        return

    @property
    def last_reset(self) -> datetime:
        """Return the start of the current cost cycle (midnight today).

        The total restarts at midnight: the daily energy meters reset and
        the prorated access fee starts over. Without last_reset, Home
        Assistant reads that drop as a negative cost.
        """
        return dt_util.start_of_local_day()

    @property
    def tariff_config(self):
        """Return the active tariff configuration."""
        return self._hilo.get_tariff_config()

    @property
    def state(self):
        """Return the total cost in dollars."""
        total = 0.0
        for tarif in ["low", "medium", "high"]:
            rate = self.tariff_config.get(tarif, 0)
            if rate <= 0:
                continue
            energy_entity = self._hilo.tariff_sensor_entity_id(HILO_ENERGY_TOTAL, tarif)
            energy_state = self._hilo._hass.states.get(energy_entity)
            if energy_state is None or energy_state.state in ("unknown", "unavailable"):
                continue
            try:
                total += float(energy_state.state) * rate
            except (ValueError, TypeError):
                LOG.debug(
                    "Could not parse energy state for %s: %s",
                    energy_entity,
                    energy_state.state,
                )
        # Access fee: prorated based on time elapsed today
        now = dt_util.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        seconds_today = (now - midnight).total_seconds()
        total += self._access_rate * (seconds_today / 86400)
        return round(total, 2)

    @property
    def suggested_display_precision(self) -> int:
        """Return the suggested display precision."""
        return 2

    @property
    def should_poll(self) -> bool:
        """Enable polling to update the cost periodically."""
        return True

    @property
    def extra_state_attributes(self):
        """Return the cost breakdown attributes."""
        attrs = {
            "Plan": self.plan_name,
            "Access Rate ($/day)": self._access_rate,
            "last_update": self._last_update,
        }
        for tarif in ["low", "medium", "high"]:
            rate = self.tariff_config.get(tarif, 0)
            if rate > 0:
                energy_entity = self._hilo.tariff_sensor_entity_id(
                    HILO_ENERGY_TOTAL, tarif
                )
                energy_state = self._hilo._hass.states.get(energy_entity)
                kwh = 0.0
                if energy_state is not None and energy_state.state not in (
                    "unknown",
                    "unavailable",
                ):
                    with contextlib.suppress(ValueError, TypeError):
                        kwh = float(energy_state.state)
                attrs[f"{tarif}_kwh"] = round(kwh, 3)
                attrs[f"{tarif}_rate"] = rate
                attrs[f"{tarif}_cost"] = round(kwh * rate, 2)
        now = dt_util.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        seconds_today = (now - midnight).total_seconds()
        attrs["access_cost_today"] = round(
            self._access_rate * (seconds_today / 86400), 4
        )
        return attrs

    async def async_added_to_hass(self):
        """Handle entity about to be added to hass event."""
        await super().async_added_to_hass()

    async def async_update(self):
        """Update the state."""
        self._last_update = dt_util.utcnow()


class HiloOutdoorTempSensor(HiloEntity, SensorEntity):
    """Hilo outdoor temperature sensor.

    Its state will be the current outdoor weather as reported by the Hilo App
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hilo, device, scan_interval):
        """Initialize."""
        self._attr_name = "Outdoor Weather Hilo"
        super().__init__(hilo, name=self._attr_name, device=device)
        old_unique_id = slugify(self._attr_name)
        self._attr_unique_id = f"{device.identifier.lower()}-{slugify(self._attr_name)}"
        hilo.async_migrate_unique_id(
            old_unique_id, self._attr_unique_id, Platform.SENSOR
        )
        hilo.async_migrate_unique_id(
            f"{slugify(device.identifier)}-{slugify(self._attr_name)}",
            self._attr_unique_id,
            Platform.SENSOR,
        )
        LOG.debug("Setting up OutdoorWeatherSensor entity: %s", self._attr_name)
        self.scan_interval = timedelta(seconds=WEATHER_SCAN_INTERVAL)
        self._state = STATE_UNKNOWN
        self._weather = {}
        self.async_update = Throttle(self.scan_interval)(self._async_update)

    @property
    def state(self):
        """Return the current outdoor temperature."""
        try:
            return int(self._state)
        except ValueError:
            return STATE_UNKNOWN

    @property
    def icon(self):
        """Set the icon based on weather condition."""
        condition = self._weather.get("condition", "").lower()
        LOG.debug("Current condition: %s", condition)
        if not condition:
            return "mdi:lan-disconnect"
        return WEATHER_CONDITIONS.get(self._weather.get("condition", "Unknown"))

    @property
    def should_poll(self):
        """Poll needed to update weather data."""
        return True

    @property
    def extra_state_attributes(self):
        """Add weather attributes."""
        LOG.debug("Adding weather %s", self._weather)
        return {
            key: self._weather[key]
            for key in self._weather
            if key not in ["temperature", "icon"]
        }

    def _update_callback(self):
        """Gateway value updates don't need to trigger a weather refresh."""
        return

    async def async_added_to_hass(self):
        """Handle entity about to be added to hass event."""
        await super().async_added_to_hass()

    async def _async_update(self):
        self._weather = {}
        self._weather = await self._hilo._api.get_weather(
            self._hilo.devices.location_id
        )
        self._state = self._weather.get("temperature")
