"""Sensor platform for JustNimbus MQTT."""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfLength,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_DEVICE_NAME,
    CONF_RESERVOIR_VOLUME,
    CONF_TOPIC_PREFIX,
    DOMAIN,
    signal_message,
)

_LOGGER = logging.getLogger(__name__)


def _monotonic() -> float:
    """Monotonic clock, indirected so tests can drive the throttle timing."""
    return time.monotonic()


def _is_valid_native_value(value: float | str | None) -> bool:
    """Reject non-finite floats (nan/inf); any other value is fine.

    The device publishes "nan" on its statistic topics until a window (e.g.
    used-per-hour) has accumulated data — typically for hours after a power
    cycle. float("nan") parses without error, but a non-finite value on a
    TOTAL_INCREASING sensor makes HA core raise on every state write, so such
    values must never reach the entity state (live or restored).
    """
    return not (isinstance(value, float) and not math.isfinite(value))


@dataclass(frozen=True, kw_only=True)
class JustNimbusSensorDescription(SensorEntityDescription):
    """Describes a JustNimbus MQTT sensor."""

    topic_suffix: str
    # True: store the raw string payload (status/mode/actuator topics).
    text: bool = False
    # True: start at 0 instead of "unknown" — for flow rates the device
    # only publishes while active, so "no message" genuinely means 0.
    default_zero: bool = False
    # Minimum seconds between stored readings for fast MEASUREMENT sensors
    # that the device emits every ~2s; None = store every change. The throttle
    # is message-driven (drops readings that arrive too soon), so emission —
    # and therefore the reservoir-temperature liveness signal — still stops
    # the instant the device goes silent, while cutting stored points 15-60x.
    min_interval: float | None = None


SENSOR_DESCRIPTIONS: tuple[JustNimbusSensorDescription, ...] = (
    JustNimbusSensorDescription(
        key="pump_pressure",
        translation_key="pump_pressure",
        topic_suffix="sensor/water/pressure",
        native_unit_of_measurement=UnitOfPressure.BAR,
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Pressure swings fastest and matters most for diagnostics; keep finer.
        min_interval=15,
    ),
    JustNimbusSensorDescription(
        key="reservoir_temp",
        translation_key="reservoir_temp",
        topic_suffix="sensor/water/temp",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Doubles as the liveness heartbeat: one reading/min still gives the
        # 15-min offline check a wide margin (~15 points per window).
        min_interval=60,
    ),
    JustNimbusSensorDescription(
        key="water_volume",
        translation_key="water_volume",
        topic_suffix="sensor/water/volume",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        min_interval=60,
    ),
    JustNimbusSensorDescription(
        key="water_height",
        translation_key="water_height",
        topic_suffix="sensor/water/height",
        native_unit_of_measurement=UnitOfLength.MILLIMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        min_interval=60,
    ),
    JustNimbusSensorDescription(
        key="waterflow_in",
        translation_key="waterflow_in",
        topic_suffix="sensor/waterflow/in",
        native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        default_zero=True,
    ),
    JustNimbusSensorDescription(
        key="waterflow_out",
        translation_key="waterflow_out",
        topic_suffix="sensor/waterflow/out",
        native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        default_zero=True,
    ),
    JustNimbusSensorDescription(
        key="water_used_hour",
        translation_key="water_used_hour",
        topic_suffix="stats/water/used/hour",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    JustNimbusSensorDescription(
        key="water_used_24h",
        translation_key="water_used_24h",
        topic_suffix="stats/water/used/24h",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    JustNimbusSensorDescription(
        key="water_used_total",
        translation_key="water_used_total",
        topic_suffix="stats/water/used/total",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    JustNimbusSensorDescription(
        key="water_added_hour",
        translation_key="water_added_hour",
        topic_suffix="stats/water/added/hour",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    JustNimbusSensorDescription(
        key="water_added_24h",
        translation_key="water_added_24h",
        topic_suffix="stats/water/added/24h",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    JustNimbusSensorDescription(
        key="water_added_total",
        translation_key="water_added_total",
        topic_suffix="stats/water/added/total",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    # --- Pump statistics ---
    JustNimbusSensorDescription(
        key="pump_starts_hour",
        translation_key="pump_starts_hour",
        topic_suffix="stats/pump/starts/hour",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    JustNimbusSensorDescription(
        key="pump_starts_24h",
        translation_key="pump_starts_24h",
        topic_suffix="stats/pump/starts/24h",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    JustNimbusSensorDescription(
        key="pump_starts_total",
        translation_key="pump_starts_total",
        topic_suffix="stats/pump/starts/total",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Documented by JustNimbus but not published by current firmware:
        # disabled by default so new installs don't show a dead entity.
        entity_registry_enabled_default=False,
    ),
    JustNimbusSensorDescription(
        key="pump_runtime_total",
        translation_key="pump_runtime_total",
        topic_suffix="stats/pump/totalminutes",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Documented by JustNimbus but not published by current firmware:
        # disabled by default so new installs don't show a dead entity.
        entity_registry_enabled_default=False,
    ),
    # --- System state (string payloads, e.g. "System Just Right!") ---
    JustNimbusSensorDescription(
        key="system_status",
        translation_key="system_status",
        topic_suffix="system/status",
        text=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    JustNimbusSensorDescription(
        key="system_mode",
        translation_key="system_mode",
        topic_suffix="system/mode",
        text=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up JustNimbus MQTT sensors."""
    prefix = entry.data[CONF_TOPIC_PREFIX]
    device_name = entry.data[CONF_DEVICE_NAME]
    # No default: an unconfigured / "unknown" reservoir means no capacity,
    # so the fill sensor stays unavailable rather than guessing.
    capacity_l = entry.options.get(CONF_RESERVOIR_VOLUME)
    entities: list[SensorEntity] = [
        JustNimbusMqttSensor(
            entry_id=entry.entry_id,
            device_name=device_name,
            topic_prefix=prefix,
            description=desc,
        )
        for desc in SENSOR_DESCRIPTIONS
    ]
    entities.append(
        JustNimbusPumpRuntimeSensor(
            entry_id=entry.entry_id,
            device_name=device_name,
            topic_prefix=prefix,
        )
    )
    entities.append(
        JustNimbusReservoirFillSensor(
            entry_id=entry.entry_id,
            device_name=device_name,
            topic_prefix=prefix,
            capacity_l=capacity_l,
        )
    )
    async_add_entities(entities)


class JustNimbusMqttSensor(RestoreSensor):
    """A JustNimbus sensor updated via the integration's MQTT dispatcher."""

    _attr_has_entity_name = True
    _attr_native_value: float | str | None = None

    def __init__(
        self,
        *,
        entry_id: str,
        device_name: str,
        topic_prefix: str,
        description: JustNimbusSensorDescription,
    ) -> None:
        self.entity_description: JustNimbusSensorDescription = description
        self._entry_id = entry_id
        self._topic = f"{topic_prefix}/{description.topic_suffix}"
        self._attr_unique_id = f"{entry_id}_{description.key}"
        # Monotonic timestamp of the last stored reading, for min_interval.
        self._last_emit: float | None = None
        if description.default_zero:
            self._attr_native_value = 0.0
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=device_name,
            manufacturer="JustNimbus",
            model="Rainwater Pump",
        )

    async def async_added_to_hass(self) -> None:
        """Restore the last value, then register the dispatcher listener."""
        if (
            (last := await self.async_get_last_sensor_data()) is not None
            and last.native_value is not None
            and _is_valid_native_value(last.native_value)
        ):
            self._attr_native_value = last.native_value

        @callback
        def _message_received(topic: str, payload: str) -> None:
            if topic != self._topic:
                return
            if self.entity_description.text:
                self._attr_native_value = payload
            else:
                try:
                    value = float(payload)
                except (ValueError, TypeError):
                    _LOGGER.warning("Invalid payload on %s: %r", self._topic, payload)
                    return
                if not _is_valid_native_value(value):
                    # Expected for hours after a device restart; keep the last
                    # good value rather than crashing on a non-finite state.
                    _LOGGER.debug(
                        "Ignoring non-finite payload on %s: %r", self._topic, payload
                    )
                    return
                interval = self.entity_description.min_interval
                if interval is not None:
                    now = _monotonic()
                    if self._last_emit is not None and now - self._last_emit < interval:
                        # Too soon since the last stored reading: drop it. The
                        # gate is driven by incoming messages, so it self-clears
                        # the moment the device falls silent (liveness intact).
                        return
                    self._last_emit = now
                self._attr_native_value = value
            self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_message(self._entry_id),
                _message_received,
            )
        )


# A flow message after a gap longer than this doesn't count the gap as
# runtime: the broker or device was away, so we don't know what happened.
_RUNTIME_MAX_GAP_S = 300.0
# While running, store the accumulated runtime at most this often (flow
# arrives every ~2 s); the total is always stored when the pump stops.
_RUNTIME_WRITE_INTERVAL_S = 60.0


class JustNimbusPumpRuntimeSensor(RestoreSensor):
    """Pump runtime in minutes, measured from sensor/waterflow/out > 0.

    The device documents stats/pump/totalminutes but current firmware never
    publishes it. Outflow is > 0 exactly while the pump runs, so add up the
    time between flow messages while it is. Counts from when the integration
    started measuring (restored across restarts), not the device's lifetime.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "pump_runtime_measured"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 1
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        *,
        entry_id: str,
        device_name: str,
        topic_prefix: str,
    ) -> None:
        self._entry_id = entry_id
        self._topic = f"{topic_prefix}/sensor/waterflow/out"
        self._attr_unique_id = f"{entry_id}_pump_runtime_measured"
        self._minutes = 0.0
        self._attr_native_value = 0.0
        # Monotonic time and running state of the previous flow message.
        self._last_ts: float | None = None
        self._last_running = False
        self._last_write: float | None = None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=device_name,
            manufacturer="JustNimbus",
            model="Rainwater Pump",
        )

    async def async_added_to_hass(self) -> None:
        """Restore the total, then register the dispatcher listener."""
        if (
            (last := await self.async_get_last_sensor_data()) is not None
            and isinstance(last.native_value, (int, float))
            and _is_valid_native_value(float(last.native_value))
        ):
            self._minutes = float(last.native_value)
            self._attr_native_value = round(self._minutes, 2)

        @callback
        def _message_received(topic: str, payload: str) -> None:
            if topic != self._topic:
                return
            try:
                flow = float(payload)
            except (ValueError, TypeError):
                return
            if not _is_valid_native_value(flow):
                return
            now = _monotonic()
            running = flow > 0
            if (
                self._last_running
                and self._last_ts is not None
                and 0 <= now - self._last_ts <= _RUNTIME_MAX_GAP_S
            ):
                self._minutes += (now - self._last_ts) / 60
            stopped = self._last_running and not running
            self._last_ts = now
            self._last_running = running
            due = (
                self._last_write is None
                or now - self._last_write >= _RUNTIME_WRITE_INTERVAL_S
            )
            if stopped or (running and due):
                self._last_write = now
                value = round(self._minutes, 2)
                if value != self._attr_native_value:
                    self._attr_native_value = value
                    self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_message(self._entry_id),
                _message_received,
            )
        )


class JustNimbusReservoirFillSensor(RestoreSensor):
    """Reservoir fill level (%), derived from reported volume vs capacity."""

    _attr_has_entity_name = True
    _attr_translation_key = "reservoir_fill"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_native_value: float | None = None

    def __init__(
        self,
        *,
        entry_id: str,
        device_name: str,
        topic_prefix: str,
        capacity_l: int | None,
    ) -> None:
        self._entry_id = entry_id
        self._topic = f"{topic_prefix}/sensor/water/volume"
        self._capacity_l = capacity_l
        self._attr_unique_id = f"{entry_id}_reservoir_fill"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=device_name,
            manufacturer="JustNimbus",
            model="Rainwater Pump",
        )

    async def async_added_to_hass(self) -> None:
        """Restore the last value, then register the dispatcher listener."""
        if (
            last := await self.async_get_last_sensor_data()
        ) is not None and _is_valid_native_value(last.native_value):
            self._attr_native_value = last.native_value

        # No capacity configured ("unknown" reservoir): leave the state
        # unknown rather than reporting a meaningless percentage.
        if not self._capacity_l:
            return

        @callback
        def _message_received(topic: str, payload: str) -> None:
            if topic != self._topic:
                return
            try:
                volume_l = float(payload)
            except (ValueError, TypeError):
                _LOGGER.warning("Invalid payload on %s: %r", self._topic, payload)
                return
            if not _is_valid_native_value(volume_l):
                _LOGGER.debug(
                    "Ignoring non-finite payload on %s: %r", self._topic, payload
                )
                return
            pct = volume_l / self._capacity_l * 100
            self._attr_native_value = round(min(100.0, max(0.0, pct)), 1)
            self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_message(self._entry_id),
                _message_received,
            )
        )
