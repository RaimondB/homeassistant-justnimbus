# homeassistant-justnimbus

[![Validate](https://github.com/RaimondB/homeassistant-justnimbus/actions/workflows/validate.yml/badge.svg)](https://github.com/RaimondB/homeassistant-justnimbus/actions/workflows/validate.yml)
[![CI](https://github.com/RaimondB/homeassistant-justnimbus/actions/workflows/ci.yml/badge.svg)](https://github.com/RaimondB/homeassistant-justnimbus/actions/workflows/ci.yml)

Home Assistant custom integration for **JustNimbus** rainwater pumps, using local MQTT for real-time updates — no cloud polling, no internet dependency.

## Features

- **Local push** (`iot_class: local_push`) — connects **directly** to your
  MQTT broker via `aiomqtt`; no cloud, no polling, and **no dependency on
  Home Assistant's MQTT integration**
- Covers all 23 MQTT topics the device documents (its dashboard's API-MQTT
  page): water pressure / temperature / volume / height, flow in & out,
  hourly / 24 h / total water used and tap water added (the device tops the
  tank up from the tap when the level is too low), pump statistics, and
  system status / mode
- Binary sensors: overflow, reservoir full, system error (problem), and
  pump / valve-in / valve-out actuators
- Derived **reservoir fill %** and **reservoir full** from the configured
  reservoir ("zak") dimensions — pick a standard bag, Custom, or Unknown
- Derived **pump running** and **pump runtime (measured)** from the water
  outflow, because the firmware doesn't publish them (see below)
- `water used (total)` and `tap water added (total)` use the `water` device
  class, so they feed the **Energy → Water** dashboard; state is restored
  across restarts

### Topics the device documents but doesn't publish

Current JustNimbus firmware lists these topics on its API-MQTT page but
never sends them (checked against a live device, including during pump
runs):

| Topic | In Home Assistant |
|---|---|
| `actuator/pump` | **Pump** (binary sensor) is derived from `sensor/waterflow/out` > 0 instead, until the topic itself arrives |
| `stats/pump/totalminutes` | **Pump runtime (total)** is disabled by default; use **Pump runtime (measured)**: minutes with outflow > 0, counted since the integration started measuring (not the device's lifetime total) |
| `stats/pump/starts/total` | **Pump starts (total)** is disabled by default; the last-hour and 24 h counts work |

If a firmware update starts publishing them, enable the disabled entities
again (Settings → Entities); the pump binary sensor switches to the real
topic by itself. Installs from before this change keep these entities
enabled (showing `unknown`) until you disable them.

`stats/water/added/total` appears to be published only when the value
changes, like `stats/water/used/total`, i.e. when the device actually tops up
from the tap. **Tap water added (total)** can then stay `unknown` for a long
time on a well-filled tank.
- Configurable broker host/port, topic prefix (default: `justnimbus`),
  device name, and reservoir — all from the UI

## Prerequisites

- Home Assistant **2025.12.0 or newer** (see
  [Supported Home Assistant versions](#supported-home-assistant-versions))
- A JustNimbus device publishing to an MQTT broker reachable from Home
  Assistant (the device's embedded broker, or any broker it publishes to)
- The broker's host and port — entered during setup

> Home Assistant's own MQTT integration is **not** required; this
> integration owns its own broker connection.

## Supported Home Assistant versions

Requires **Home Assistant 2025.12.0 or newer**.

Home Assistant only supports its latest release, so this integration
supports the Home Assistant releases from about the **last 12 months**. The
minimum is raised in a deliberate batch about twice a year, and every raise
is released as a new **major version** (HACS won't install a release on a
Home Assistant older than its minimum). CI tests the minimum and the latest
release on every pull request. Details:
[CONTRIBUTING.md](CONTRIBUTING.md#3-platform-support-policy).

## Installation

Requires Home Assistant 2025.12.0 or newer (see
[Supported Home Assistant versions](#supported-home-assistant-versions)).

[![Open this repository in Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=RaimondB&repository=homeassistant-justnimbus&category=integration)

> **Not in the default catalog yet.** The listing is waiting for review
> ([hacs/default#15720](https://github.com/hacs/default/pull/15720)). Until it
> is accepted, search won't find **JustNimbus MQTT**: use
> [Custom repository](#custom-repository) below.

### Marketplace (Home Assistant 2026.11 and newer, recommended)

1. Open **Settings → Marketplace** and search for **JustNimbus MQTT**, or select the
   button above to open this repository in the Marketplace.
2. Download **JustNimbus MQTT** and restart Home Assistant.

New versions show up under **Settings → Updates**. Already installed
JustNimbus MQTT with HACS? There's nothing to do: Home Assistant moves it into the
Marketplace the first time it starts on 2026.11.

### HACS (Home Assistant 2026.10 and older)

1. Open HACS and search for **JustNimbus MQTT**, or select the button above to open
   this repository in HACS.
2. Download **JustNimbus MQTT** and restart Home Assistant.

### Custom repository

If JustNimbus MQTT does not appear in search:

1. Add `https://github.com/RaimondB/homeassistant-justnimbus` as a custom repository of type **Integration**:
   - **Marketplace**: add it as a custom repository from the Marketplace
     menu. The Marketplace asks you to connect GitHub once for this; browsing
     and installing from the catalog don't need it.
   - **HACS**: open the menu (⋮), choose **Custom repositories**, and add the
     URL with category **Integration**.
2. Download **JustNimbus MQTT** and restart Home Assistant.

### Manual

Download `justnimbus_mqtt.zip` from the
[latest release](https://github.com/RaimondB/homeassistant-justnimbus/releases/latest), extract it into
`<config>/custom_components/justnimbus_mqtt/`, and restart Home Assistant. Manual
installs don't get update notifications.

### Set up

1. Go to **Settings → Devices & services → Add integration → JustNimbus MQTT**.
2. Enter the broker **host** and **port**, the **topic prefix** (default:
   `justnimbus`), and a **device name**.
3. Choose the reservoir: a standard bag, **Custom** dimensions, or
   **Unknown** (skip: the fill / full entities stay unavailable until set
   later via the device's **Configure** button).

## Example dashboard

[`examples/dashboard.yaml`](examples/dashboard.yaml) recreates the device's
own POMP / BUFFER / BIJVULLEN dashboard from the integration's entities.
Paste it into a new dashboard's raw configuration; adjust the entity-id
prefix if your device name isn't the default `JustNimbus`.

## Development

```bash
scripts/ci          # lint + format check + tests
scripts/ci fix      # auto-fix lint/format issues
scripts/ci test     # tests only
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development process (change
flow, versioning, supported Home Assistant versions) and
[docs/CI.md](docs/CI.md) for the full CI workflow and the pre-push
checklist (verify the PR isn't merged, run local CI, then push).

### Probing a real device (no Home Assistant)

`scripts/probe` connects to the JustNimbus MQTT broker exactly like the
integration does, dumps every message under `<prefix>/#`, and reports which
topics the integration *expects* were actually seen — so the topic→entity
mapping can be validated independently of the HA runtime.

```bash
JUSTNIMBUS_HOST=192.168.1.50 scripts/probe          # capture 30s + report
scripts/probe --duration 120                         # listen longer
scripts/probe --debug                                # verbose
```

Connection settings come from `JUSTNIMBUS_HOST` / `JUSTNIMBUS_PORT` (default
1883) / `JUSTNIMBUS_TOPIC_PREFIX` (default `justnimbus`), or a gitignored
`scripts/.justnimbus.env` with `KEY=VALUE` lines. It uses an isolated
`.venv-probe` (only `aiomqtt`), so it never collides with the test venv.

## License

MIT

This is an unofficial integration, not affiliated with or endorsed by
JustNimbus. The icon in `custom_components/justnimbus_mqtt/brand/` is
JustNimbus's JSTN® mark with a "LOCAL MQTT" label added, to set this local
integration apart from Home Assistant's cloud-based `justnimbus` integration.
The mark is a trademark of JustNimbus, used only to identify the device, and is
not covered by the MIT license.
