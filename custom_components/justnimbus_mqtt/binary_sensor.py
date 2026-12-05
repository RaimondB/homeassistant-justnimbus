"""Binary sensor platform for JustNimbus MQTT."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    CONF_DEVICE_NAME,
    CONF_RESERVOIR_HEIGHT,
    CONF_TOPIC_PREFIX,
    DOMAIN,
    signal_message,
)

_LOGGER = logging.getLogger(__name__)

_OVERFLOW_TOPIC_SUFFIX = "sensor/overflow"
_HEIGHT_TOPIC_SUFFIX = "sensor/water/height"
_ERROR_TOPIC_SUFFIX = "system/error"


@dataclass(frozen=True, kw_only=True)
class JustNimbusActuatorDescription(BinarySensorEntityDescription):
    """An actuator topic whose payload looks like 'valvein.off'."""

    topic_suffix: str
    # Flow topic to derive on/off from (flow > 0) until the actuator topic
    # itself is seen. Current firmware documents actuator/pump but never
    # publishes it, while sensor/waterflow/out is > 0 exactly while the pump
    # runs. The first real actuator message switches the entity over for good.
    flow_fallback_suffix: str | None = None


# Payload is "<name>.<state>" — on when the trailing token is "on".
ACTUATOR_DESCRIPTIONS: tuple[JustNimbusActuatorDescription, ...] = (
    JustNimbusActuatorDescription(
        key="pump_actuator",
        translation_key="pump_actuator",
        topic_suffix="actuator/pump",
        flow_fallback_suffix="sensor/waterflow/out",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    JustNimbusActuatorDescription(
        key="valve_in_actuator",
        translation_key="valve_in_actuator",
        topic_suffix="actuator/valve/in",
        device_class=BinarySensorDeviceClass.OPENING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    JustNimbusActuatorDescription(
        key="valve_out_actuator",
        translation_key="valve_out_actuator",
        topic_suffix="actuator/valve/out",
        device_class=BinarySensorDeviceClass.OPENING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up JustNimbus MQTT binary sensors."""
    prefix = entry.data[CONF_TOPIC_PREFIX]
    device_name = entry.data[CONF_DEVICE_NAME]
    # No default: an unconfigured / "unknown" reservoir has no height, so
    # the full sensor stays unknown rather than guessing.
    reservoir_height_mm = entry.options.get(CONF_RESERVOIR_HEIGHT)
    entities: list[BinarySensorEntity] = [
        JustNimbusOverflowSensor(
            entry_id=entry.entry_id,
            device_name=device_name,
            topic_prefix=prefix,
        ),
        JustNimbusReservoirFullSensor(
            entry_id=entry.entry_id,
            device_name=device_name,
            topic_prefix=prefix,
            reservoir_height_mm=reservoir_height_mm,
        ),
        JustNimbusSystemErrorSensor(
            entry_id=entry.entry_id,
            device_name=device_name,
            topic_prefix=prefix,
        ),
    ]
    entities.extend(
        JustNimbusActuatorSensor(
            entry_id=entry.entry_id,
            device_name=device_name,
            topic_prefix=prefix,
            description=desc,
        )
        for desc in ACTUATOR_DESCRIPTIONS
    )
    async_add_entities(entities)


class JustNimbusOverflowSensor(BinarySensorEntity, RestoreEntity):
    """Overflow binary sensor — on when the reservoir is overflowing."""

    _attr_has_entity_name = True
    _attr_translation_key = "overflow"
    _attr_device_class = BinarySensorDeviceClass.MOISTURE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_is_on: bool | None = None

    def __init__(
        self,
        *,
        entry_id: str,
        device_name: str,
        topic_prefix: str,
    ) -> None:
        self._entry_id = entry_id
        self._topic = f"{topic_prefix}/{_OVERFLOW_TOPIC_SUFFIX}"
        self._attr_unique_id = f"{entry_id}_overflow"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=device_name,
            manufacturer="JustNimbus",
            model="Rainwater Pump",
        )

    async def async_added_to_hass(self) -> None:
        """Restore last state, then register the dispatcher listener."""
        if (last := await self.async_get_last_state()) is not None and (
            last.state in (STATE_ON, STATE_OFF)
        ):
            self._attr_is_on = last.state == STATE_ON

        @callback
        def _message_received(topic: str, payload: str) -> None:
            if topic != self._topic:
                return
            try:
                self._attr_is_on = float(payload) > 0
            except (ValueError, TypeError):
                _LOGGER.warning("Invalid overflow payload: %r", payload)
                return
            self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_message(self._entry_id),
                _message_received,
            )
        )


class JustNimbusSystemErrorSensor(BinarySensorEntity, RestoreEntity):
    """Problem sensor — on when the device reports a non-zero error code."""

    _attr_has_entity_name = True
    _attr_translation_key = "system_error"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_is_on: bool | None = None

    def __init__(
        self,
        *,
        entry_id: str,
        device_name: str,
        topic_prefix: str,
    ) -> None:
        self._entry_id = entry_id
        self._topic = f"{topic_prefix}/{_ERROR_TOPIC_SUFFIX}"
        self._attr_unique_id = f"{entry_id}_system_error"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=device_name,
            manufacturer="JustNimbus",
            model="Rainwater Pump",
        )

    async def async_added_to_hass(self) -> None:
        """Restore last state, then register the dispatcher listener."""
        if (last := await self.async_get_last_state()) is not None and (
            last.state in (STATE_ON, STATE_OFF)
        ):
            self._attr_is_on = last.state == STATE_ON

        @callback
        def _message_received(topic: str, payload: str) -> None:
            if topic != self._topic:
                return
            try:
                self._attr_is_on = float(payload) != 0
            except (ValueError, TypeError):
                # Non-numeric error string is itself a problem.
                self._attr_is_on = payload.strip() not in ("", "0")
            self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_message(self._entry_id),
                _message_received,
            )
        )


class JustNimbusActuatorSensor(BinarySensorEntity, RestoreEntity):
    """Actuator state from a '<name>.on' / '<name>.off' payload."""

    _attr_has_entity_name = True
    _attr_is_on: bool | None = None

    def __init__(
        self,
        *,
        entry_id: str,
        device_name: str,
        topic_prefix: str,
        description: JustNimbusActuatorDescription,
    ) -> None:
        self.entity_description = description
        self._entry_id = entry_id
        self._topic = f"{topic_prefix}/{description.topic_suffix}"
        self._flow_topic = (
            f"{topic_prefix}/{description.flow_fallback_suffix}"
            if description.flow_fallback_suffix
            else None
        )
        # Set once the actuator topic itself arrives; then flow is ignored.
        self._actuator_seen = False
        self._attr_unique_id = f"{entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=device_name,
            manufacturer="JustNimbus",
            model="Rainwater Pump",
        )

    async def async_added_to_hass(self) -> None:
        """Restore last state, then register the dispatcher listener."""
        if (last := await self.async_get_last_state()) is not None and (
            last.state in (STATE_ON, STATE_OFF)
        ):
            self._attr_is_on = last.state == STATE_ON
        if self._flow_topic is not None and self._attr_is_on is None:
            # The device publishes flow only while water flows, so after a
            # restart with the pump idle no flow message ever arrives: start
            # at off (like the flow sensor starts at 0). A running pump sends
            # flow every ~2 s and corrects this at once.
            self._attr_is_on = False

        @callback
        def _message_received(topic: str, payload: str) -> None:
            if topic == self._flow_topic and not self._actuator_seen:
                self._flow_received(payload)
                return
            if topic != self._topic:
                return
            self._actuator_seen = True
            tail = payload.strip().rsplit(".", 1)[-1].lower()
            if tail == "on":
                self._attr_is_on = True
            elif tail == "off":
                self._attr_is_on = False
            else:
                _LOGGER.warning(
                    "Unexpected actuator payload on %s: %r", self._topic, payload
                )
                return
            self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_message(self._entry_id),
                _message_received,
            )
        )

    @callback
    def _flow_received(self, payload: str) -> None:
        """Derive on/off from the flow fallback topic (flow > 0 = running)."""
        try:
            flow = float(payload)
        except (ValueError, TypeError):
            return
        if not math.isfinite(flow):
            return
        is_on = flow > 0
        # Flow arrives every ~2 s while running: only write real changes.
        if is_on != self._attr_is_on:
            self._attr_is_on = is_on
            self.async_write_ha_state()


class JustNimbusReservoirFullSensor(BinarySensorEntity, RestoreEntity):
    """On when the water height reaches the configured reservoir height."""

    _attr_has_entity_name = True
    _attr_translation_key = "reservoir_full"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_is_on: bool | None = None

    def __init__(
        self,
        *,
        entry_id: str,
        device_name: str,
        topic_prefix: str,
        reservoir_height_mm: int | None,
    ) -> None:
        self._entry_id = entry_id
        self._topic = f"{topic_prefix}/{_HEIGHT_TOPIC_SUFFIX}"
        self._reservoir_height_mm = reservoir_height_mm
        self._attr_unique_id = f"{entry_id}_reservoir_full"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=device_name,
            manufacturer="JustNimbus",
            model="Rainwater Pump",
        )

    async def async_added_to_hass(self) -> None:
        """Restore last state, then register the dispatcher listener."""
        if (last := await self.async_get_last_state()) is not None and (
            last.state in (STATE_ON, STATE_OFF)
        ):
            self._attr_is_on = last.state == STATE_ON

        # No reservoir height configured ("unknown"): stay unknown.
        if not self._reservoir_height_mm:
            return

        @callback
        def _message_received(topic: str, payload: str) -> None:
            if topic != self._topic:
                return
            try:
                height_mm = float(payload)
            except (ValueError, TypeError):
                _LOGGER.warning("Invalid height payload: %r", payload)
                return
            self._attr_is_on = height_mm >= self._reservoir_height_mm
            self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_message(self._entry_id),
                _message_received,
            )
        )
