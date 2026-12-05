"""Tests for the JustNimbus MQTT sensor platform."""

from __future__ import annotations

from homeassistant.components.sensor import SensorExtraStoredData
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)

from custom_components.justnimbus_mqtt.const import (
    CONF_DEVICE_NAME,
    CONF_RESERVOIR_PRESET,
    CONF_TOPIC_PREFIX,
    DEFAULT_DEVICE_NAME,
    DEFAULT_PORT,
    DEFAULT_TOPIC_PREFIX,
    DOMAIN,
    PRESET_UNKNOWN,
    signal_message,
)


def _entity_id(
    hass: HomeAssistant, entry_id: str, key: str, domain: str = "sensor"
) -> str:
    """Look up entity_id by unique_id via the entity registry."""
    registry = er.async_get(hass)
    unique_id = f"{entry_id}_{key}"
    entity_id = registry.async_get_entity_id(domain, "justnimbus_mqtt", unique_id)
    assert entity_id is not None, f"Entity '{key}' not found in registry"
    return entity_id


def _fire(hass: HomeAssistant, entry_id: str, topic: str, payload: str) -> None:
    """Helper: fire the dispatcher as the MQTT loop would."""
    async_dispatcher_send(hass, signal_message(entry_id), topic, payload)


async def test_sensor_count(hass: HomeAssistant, loaded_entry) -> None:
    """18 MQTT sensors (2 disabled by default) plus 2 derived sensors."""
    assert len(hass.states.async_all("sensor")) == 18


async def test_waterflow_defaults_to_zero(hass: HomeAssistant, loaded_entry) -> None:
    """Flow sensors read 0 (pump idle) before any message, not 'unknown'."""
    for key in ("waterflow_in", "waterflow_out"):
        state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, key))
        assert state.state == "0.0"


async def test_unpublished_device_totals_disabled_by_default(
    hass: HomeAssistant, loaded_entry
) -> None:
    """Totals current firmware never publishes are registered but disabled."""
    registry = er.async_get(hass)
    for key in ("pump_starts_total", "pump_runtime_total"):
        entity_id = _entity_id(hass, loaded_entry.entry_id, key)
        entry = registry.async_get(entity_id)
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None


def _runtime_clock(monkeypatch) -> dict[str, float]:
    clock = {"t": 1000.0}
    monkeypatch.setattr(
        "custom_components.justnimbus_mqtt.sensor._monotonic", lambda: clock["t"]
    )
    return clock


async def test_pump_runtime_measured_from_outflow(
    hass: HomeAssistant, loaded_entry, monkeypatch
) -> None:
    """Time with outflow > 0 adds up; idle time doesn't; stored on stop."""
    clock = _runtime_clock(monkeypatch)
    entry_id = loaded_entry.entry_id
    topic = f"{DEFAULT_TOPIC_PREFIX}/sensor/waterflow/out"
    entity_id = _entity_id(hass, entry_id, "pump_runtime_measured")
    assert hass.states.get(entity_id).state == "0.0"

    for _ in range(46):  # 90 s of running, a message every 2 s
        _fire(hass, entry_id, topic, "7.4")
        clock["t"] += 2
    _fire(hass, entry_id, topic, "0")  # stops at t+92
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "1.53"  # 92 s

    clock["t"] += 600  # idle: no runtime
    _fire(hass, entry_id, topic, "0")
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "1.53"


async def test_pump_runtime_ignores_long_gaps(
    hass: HomeAssistant, loaded_entry, monkeypatch
) -> None:
    """A gap over 5 min while 'running' (broker away) isn't counted."""
    clock = _runtime_clock(monkeypatch)
    entry_id = loaded_entry.entry_id
    topic = f"{DEFAULT_TOPIC_PREFIX}/sensor/waterflow/out"
    _fire(hass, entry_id, topic, "7.4")
    clock["t"] += 3600
    _fire(hass, entry_id, topic, "0")
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id(hass, entry_id, "pump_runtime_measured"))
    assert state.state == "0.0"


async def test_pump_runtime_restores_and_continues(
    hass: HomeAssistant, config_entry, monkeypatch
) -> None:
    """The measured total survives a restart and keeps counting from there."""
    clock = _runtime_clock(monkeypatch)
    entity_id = "sensor.justnimbus_pump_runtime_measured"
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(entity_id, "120.5"),
                SensorExtraStoredData(
                    native_value=120.5, native_unit_of_measurement="min"
                ).as_dict(),
            ),
        ),
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "120.5"

    topic = f"{DEFAULT_TOPIC_PREFIX}/sensor/waterflow/out"
    _fire(hass, config_entry.entry_id, topic, "7.4")
    clock["t"] += 60
    _fire(hass, config_entry.entry_id, topic, "0")
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "121.5"


async def test_system_status_text(hass: HomeAssistant, loaded_entry) -> None:
    """String system topic is stored verbatim, not parsed as a number."""
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/system/status",
        "System Just Right!",
    )
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "system_status"))
    assert state.state == "System Just Right!"


async def test_sensor_restores_last_value(hass: HomeAssistant, config_entry) -> None:
    """A sensor shows its last value after restart, before any new message."""
    entity_id = "sensor.justnimbus_pump_pressure"
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(entity_id, "2.7"),
                SensorExtraStoredData(
                    native_value=2.7, native_unit_of_measurement="bar"
                ).as_dict(),
            ),
        ),
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # No MQTT message fired — value comes purely from restore.
    assert hass.states.get(entity_id).state == "2.7"


async def test_reservoir_fill_unknown_when_not_configured(
    hass: HomeAssistant,
) -> None:
    """With reservoir = Unknown, the fill sensor stays unknown."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_DEVICE_NAME,
        data={
            CONF_HOST: "192.168.1.50",
            CONF_PORT: DEFAULT_PORT,
            CONF_TOPIC_PREFIX: DEFAULT_TOPIC_PREFIX,
            CONF_DEVICE_NAME: DEFAULT_DEVICE_NAME,
        },
        options={CONF_RESERVOIR_PRESET: PRESET_UNKNOWN},
        unique_id="192.168.1.50:1883:justnimbus",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    _fire(
        hass,
        entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/sensor/water/volume",
        "2250",
    )
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id(hass, entry.entry_id, "reservoir_fill"))
    assert state.state == "unknown"


async def test_reservoir_fill_percentage(hass: HomeAssistant, loaded_entry) -> None:
    """Fill % = reported volume / default capacity (4500 L) * 100, clamped."""
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/sensor/water/volume",
        "2250",
    )
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "reservoir_fill"))
    assert state.state == "50.0"

    # Over capacity clamps to 100.
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/sensor/water/volume",
        "9999",
    )
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "reservoir_fill"))
    assert state.state == "100.0"


async def test_pump_pressure_updates(hass: HomeAssistant, loaded_entry) -> None:
    """Sensor state updates when a dispatcher message arrives."""
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/sensor/water/pressure",
        "1.8",
    )
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "pump_pressure"))
    assert state.state == "1.8"


async def test_reservoir_temp_updates(hass: HomeAssistant, loaded_entry) -> None:
    """Reservoir temperature sensor updates correctly."""
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/sensor/water/temp",
        "14.5",
    )
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "reservoir_temp"))
    assert state.state == "14.5"


async def test_waterflow_in_updates(hass: HomeAssistant, loaded_entry) -> None:
    """Water flow in sensor updates correctly."""
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/sensor/waterflow/in",
        "3.2",
    )
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "waterflow_in"))
    assert state.state == "3.2"


async def test_water_used_total_updates(hass: HomeAssistant, loaded_entry) -> None:
    """Total water used statistic updates correctly."""
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/stats/water/used/total",
        "12345.0",
    )
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "water_used_total"))
    assert state.state == "12345.0"


async def test_invalid_payload_ignored(hass: HomeAssistant, loaded_entry) -> None:
    """Non-numeric payload leaves state as unknown rather than crashing."""
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/sensor/water/pressure",
        "bad",
    )
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "pump_pressure"))
    assert state.state == "unknown"


async def test_non_finite_payload_ignored(hass: HomeAssistant, loaded_entry) -> None:
    """A "nan" stat payload (sent for hours after a device restart) is ignored.

    float("nan") parses fine, but a non-finite value on a TOTAL_INCREASING
    sensor makes HA core raise on every state write. The sensor must stay
    unknown rather than store it.
    """
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/stats/water/used/hour",
        "nan",
    )
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "water_used_hour"))
    assert state.state == "unknown"


async def test_non_finite_payload_keeps_last_value(
    hass: HomeAssistant, loaded_entry
) -> None:
    """A later "nan" payload does not clobber a previously good value."""
    topic = f"{DEFAULT_TOPIC_PREFIX}/stats/water/used/hour"
    _fire(hass, loaded_entry.entry_id, topic, "42.0")
    await hass.async_block_till_done()
    _fire(hass, loaded_entry.entry_id, topic, "nan")
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "water_used_hour"))
    assert state.state == "42.0"


async def test_reservoir_fill_non_finite_ignored(
    hass: HomeAssistant, loaded_entry
) -> None:
    """A non-finite volume payload leaves the derived fill % untouched."""
    topic = f"{DEFAULT_TOPIC_PREFIX}/sensor/water/volume"
    _fire(hass, loaded_entry.entry_id, topic, "2250")
    await hass.async_block_till_done()
    _fire(hass, loaded_entry.entry_id, topic, "nan")
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "reservoir_fill"))
    assert state.state == "50.0"


async def test_measurement_throttled_within_interval(
    hass: HomeAssistant, loaded_entry
) -> None:
    """A second reading inside min_interval is dropped to limit stored data."""
    topic = f"{DEFAULT_TOPIC_PREFIX}/sensor/water/temp"
    _fire(hass, loaded_entry.entry_id, topic, "14.0")
    await hass.async_block_till_done()
    # Fired immediately after, so well within the 60s throttle window.
    _fire(hass, loaded_entry.entry_id, topic, "14.9")
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "reservoir_temp"))
    assert state.state == "14.0"


async def test_measurement_emits_after_interval(
    hass: HomeAssistant, loaded_entry, monkeypatch
) -> None:
    """Once min_interval has elapsed the next reading is stored again.

    This is also what keeps the reservoir-temperature liveness signal alive:
    while messages keep arriving, one per interval is always stored.
    """
    clock = {"t": 1000.0}
    monkeypatch.setattr(
        "custom_components.justnimbus_mqtt.sensor._monotonic", lambda: clock["t"]
    )
    topic = f"{DEFAULT_TOPIC_PREFIX}/sensor/water/temp"
    _fire(hass, loaded_entry.entry_id, topic, "14.0")
    await hass.async_block_till_done()
    clock["t"] += 61  # past the 60s reservoir-temp interval
    _fire(hass, loaded_entry.entry_id, topic, "14.9")
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "reservoir_temp"))
    assert state.state == "14.9"


async def test_unthrottled_sensor_updates_every_message(
    hass: HomeAssistant, loaded_entry
) -> None:
    """Sensors without a min_interval (e.g. statistics) store every change."""
    topic = f"{DEFAULT_TOPIC_PREFIX}/stats/water/used/total"
    _fire(hass, loaded_entry.entry_id, topic, "40448.79")
    await hass.async_block_till_done()
    _fire(hass, loaded_entry.entry_id, topic, "40449.16")
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, loaded_entry.entry_id, "water_used_total"))
    assert state.state == "40449.16"


async def test_wrong_topic_ignored(hass: HomeAssistant, loaded_entry) -> None:
    """Message on an unrelated topic does not change the sensor state."""
    _fire(
        hass,
        loaded_entry.entry_id,
        f"{DEFAULT_TOPIC_PREFIX}/sensor/water/pressure",
        "1.5",
    )
    await hass.async_block_till_done()

    # Fire a message for a different topic — temperature should stay unknown
    temp_state = hass.states.get(
        _entity_id(hass, loaded_entry.entry_id, "reservoir_temp")
    )
    assert temp_state.state == "unknown"
