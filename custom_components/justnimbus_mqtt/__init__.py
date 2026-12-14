"""JustNimbus MQTT integration."""

from __future__ import annotations

import asyncio
import logging

import aiomqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    CONF_TOPIC_PREFIX,
    DATA_MQTT_TASK,
    DOMAIN,
    PLATFORMS,
    signal_message,
)

_LOGGER = logging.getLogger(__name__)

_RECONNECT_DELAY = 5


def _payload_text(payload: object) -> str:
    """MQTT payload as text, without ever raising.

    Bytes that are not valid UTF-8 are decoded with replacement characters:
    the message then fails numeric parsing in the sensor and is ignored,
    instead of a UnicodeDecodeError ending the receive loop (after which
    nothing would update until a reload).
    """
    if isinstance(payload, bytes | bytearray):
        return bytes(payload).decode("utf-8", errors="replace")
    if payload is None:
        return ""
    return str(payload)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up JustNimbus MQTT from a config entry."""
    host: str = entry.data[CONF_HOST]
    port: int = entry.data[CONF_PORT]
    prefix: str = entry.data[CONF_TOPIC_PREFIX]

    async def _mqtt_loop() -> None:
        while True:
            try:
                async with aiomqtt.Client(hostname=host, port=port) as client:
                    _LOGGER.debug(
                        "Connected to JustNimbus MQTT broker at %s:%s", host, port
                    )
                    await client.subscribe(f"{prefix}/#")
                    async for msg in client.messages:
                        async_dispatcher_send(
                            hass,
                            signal_message(entry.entry_id),
                            str(msg.topic),
                            _payload_text(msg.payload),
                        )
            except aiomqtt.MqttError as err:
                _LOGGER.warning(
                    "JustNimbus MQTT connection to %s:%s lost (%s); retrying in %ss",
                    host,
                    port,
                    err,
                    _RECONNECT_DELAY,
                )
                await asyncio.sleep(_RECONNECT_DELAY)
            except asyncio.CancelledError:
                raise

    task = hass.async_create_background_task(
        _mqtt_loop(), f"{DOMAIN}_mqtt_{entry.entry_id}"
    )
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {DATA_MQTT_TASK: task}

    # Reload so the reservoir-derived entities pick up changed dimensions.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when reservoir options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    task: asyncio.Task = hass.data[DOMAIN][entry.entry_id][DATA_MQTT_TASK]
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    hass.data[DOMAIN].pop(entry.entry_id)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
