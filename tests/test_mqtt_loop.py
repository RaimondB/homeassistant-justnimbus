"""The MQTT receive loop survives payloads it can't decode."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.justnimbus_mqtt import _payload_text
from custom_components.justnimbus_mqtt.const import DEFAULT_TOPIC_PREFIX


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"3.29", "3.29"),
        (bytearray(b"valvein.off"), "valvein.off"),
        (b"\xff\xfe", "��"),
        (None, ""),
        (7, "7"),
        ("text", "text"),
    ],
)
def test_payload_text_never_raises(payload, expected: str) -> None:
    assert _payload_text(payload) == expected


class _Messages:
    """Deliver the given messages once `ready` is set, then block."""

    def __init__(self, messages, ready: asyncio.Event):
        self._messages = list(messages)
        self._ready = ready

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self._ready.wait()  # entities subscribe after the loop starts
        if self._messages:
            return self._messages.pop(0)
        await asyncio.get_running_loop().create_future()
        raise StopAsyncIteration


def _client_with(messages, ready: asyncio.Event):
    class _Client:
        def __init__(self, *args, **kwargs):
            self.messages = _Messages(messages, ready)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def subscribe(self, *args, **kwargs):
            pass

    return _Client


async def test_invalid_utf8_does_not_stop_the_loop(
    hass: HomeAssistant, config_entry
) -> None:
    topic = f"{DEFAULT_TOPIC_PREFIX}/sensor/water/pressure"
    messages = [
        SimpleNamespace(topic=topic, payload=b"\xff\xfe"),  # not UTF-8
        SimpleNamespace(topic=topic, payload=b"3.29"),
    ]
    ready = asyncio.Event()
    with patch(
        "custom_components.justnimbus_mqtt.aiomqtt.Client",
        _client_with(messages, ready),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        ready.set()
        await hass.async_block_till_done()
    # The message after the bad one still arrived.
    assert hass.states.get("sensor.justnimbus_pump_pressure").state == "3.29"
