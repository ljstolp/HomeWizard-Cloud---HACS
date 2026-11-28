<img src="custom_components/homewizard_cloud/brand/icon.png" alt="" width="96" align="right">

# HomeWizard Cloud for Home Assistant

**Unofficial Home Assistant integration for HomeWizard P1 meters and Temperature
Humidity Meters through the HomeWizard cloud.**

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Validate](https://github.com/Emacee/HomeWizard-Cloud---HACS/actions/workflows/validate.yml/badge.svg)](https://github.com/Emacee/HomeWizard-Cloud---HACS/actions/workflows/validate.yml)
[![Tests](https://github.com/Emacee/HomeWizard-Cloud---HACS/actions/workflows/tests.yml/badge.svg)](https://github.com/Emacee/HomeWizard-Cloud---HACS/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Custom integration that reads a **HomeWizard Wi-Fi P1 meter through the HomeWizard
cloud**. It is meant for a P1 meter that is *not* on the same network as Home
Assistant, such as a second home, a relative's house, a boat or an office, where the
local API can't be reached.

The Temperature Humidity Meter (HWE-TMP) uses the cloud only. Temperature, humidity
and battery level arrive about once per hour. Use these readings for display only.
Do not use them for control.

If the P1 meter *is* on the same network, use the official
[HomeWizard Energy integration](https://www.home-assistant.io/integrations/homewizard/)
instead. It is local, officially supported and faster.

> [!WARNING]
> **Unofficial API.** HomeWizard does not publish a cloud API. This integration uses
> the same WebSockets as the HomeWizard Energy app and identifies itself as the Android
> app. The protocol was worked out by
> [Sven Serlier](https://github.com/smarthomesven/homey-homewizard-energy-cloud) and
> later implemented in [jtebbens/com.homewizard](https://github.com/jtebbens/com.homewizard)
> and [MauroDruwel/homewizard-cloud](https://github.com/MauroDruwel/homewizard-cloud).
> HomeWizard can change or block it at any time, and it is not covered by their
> support. Don't build control loops on it that must keep working when the cloud is
> unavailable.

## Compatibility

### HomeWizard products

| Product | Model | Status | Notes |
|---|---|---|---|
| **Wi-Fi P1 Meter** | HWE-P1 | ✅ Supported | Full state (power, voltage, current, energy per tariff, peak demand) plus the optional realtime power stream. Works with any firmware, because the local API (v1 or v2) is not used and does not need to be enabled. |
| **Temperature Humidity Meter** | HWE-TMP | ✅ Supported | Cloud only. Temperature, humidity and battery level arrive about once per hour. No local API or realtime stream. |
| Gas, water and heat meters read *through* the P1 meter | M-Bus meters connected to the smart meter | ✅ Supported | Appear as extra sensors on the P1 device (`external[]` in the cloud state). |
| Energy Socket | HWE-SKT | ❌ Not supported | The cloud stream knows this device type, but the integration only lists P1 meters and Temperature Humidity Meters. Switching a socket would need write commands, which this integration does not implement. |
| Watermeter | HWE-WTR | ❌ Not supported | On battery power it reports to the cloud only a few times a day. See [pyrech/homewizard_cloud_watermeter](https://github.com/pyrech/homewizard_cloud_watermeter). |
| kWh Meter (1-phase / 3-phase) | HWE-KWH1, HWE-KWH3, SDM230-wifi, SDM630-wifi | ❌ Not supported | Not implemented. |
| Plug-In Battery | HWE-BAT | ❌ Not supported | Not implemented. |
| Energy Display | HWE-DSP | ➖ Not applicable | Shows data from other devices and measures nothing itself. |
| Legacy HomeWizard (Wi-Fi Link, HomeWizard Lite) | — | ❌ Not supported | Different platform and cloud. |

Support for other devices may come later. Diagnostics from the real cloud for such a
device (see [Diagnostics](#diagnostics)) are the most useful starting point.

> [!NOTE]
> Version 0.1.x has been tested against a simulated cloud only. Real-world reports,
> especially for three-phase meters, DSMR 4 vs 5 and Belgian meters, are welcome.

### Cloud or local?

| Situation | Use |
|---|---|
| The P1 meter is on the same network as Home Assistant | The official [HomeWizard Energy](https://www.home-assistant.io/integrations/homewizard/) integration (local, supported, fastest) |
| The P1 meter is on another network (second home, relative, boat, office) | **This integration** |
| Temperature Humidity Meter (HWE-TMP) | **This integration** (cloud only) |
| You want both, e.g. local at home plus cloud elsewhere | Both. They use different domains and don't conflict. |

### Home Assistant

- Home Assistant **2025.2** or newer.
- The bundled icon shows from **2026.3** (local brand images). Older versions show a
  placeholder icon, and everything else works the same.

## Installation

### HACS (recommended)

1. In HACS, open **⋮ → Custom repositories**.
2. Add `https://github.com/Emacee/HomeWizard-Cloud---HACS` with category **Integration**.
3. Search for **HomeWizard Cloud**, download it, and restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → HomeWizard Cloud**.

### Manual

Copy `custom_components/homewizard_cloud` to `/config/custom_components/` so that
`/config/custom_components/homewizard_cloud/manifest.json` exists, then restart Home
Assistant.

No extra Python packages are needed, because everything runs through Home
Assistant's own aiohttp session.

## Setup

1. Log in with the e-mail address and password of your HomeWizard Energy account.
2. The integration adds all supported devices in one account entry. There is no
   device picker. Each account needs one login and one stored password.

If the cloud stops accepting the login, Home Assistant asks you to log in again
once for that entry. All its devices stay unavailable until the login works.

Reload the entry after you add a device to the HomeWizard account. The new device
then appears in Home Assistant. You can remove a device from Home Assistant after
the account no longer lists it.

### Upgrading from 0.2

Existing entries keep exactly their device, entity unique ids, names and options.
The upgrade changes the stored entry format without a cloud request. It does not
combine old entries. A new account entry skips devices held by any other entry,
even if its e-mail address differs. Those old entries keep their own login and
streams.

To combine the old entries into one account entry, delete the old entries, then
log in again. Deleting an entry also removes its entity customisations. A new
login aborts as already configured while other entries hold every device.

If you downgrade to 0.2, version-2 entries show a migration error because 0.2 has
no migration handler. Nothing is deleted. Version 0.3 loads those entries again.

### Options (**Configure**)

These options apply to every P1 meter in the entry. An entry with only HWE-TMP
meters has no **Configure** button. After you add the first P1 meter or remove
the last one, restart Home Assistant to update the **Configure** button.

| Option | Default | Meaning |
|---|---|---|
| Realtime power stream | on | One extra WebSocket per P1 meter with second-by-second power. |
| Realtime power per phase | on | Also requests L1–L3 from the realtime stream. |
| Minimum time between updates | 5 s | Home Assistant writes new values at most this often (1–60 s). Lower values put more load on the recorder. |

## Entities

Each sensor appears as soon as its field shows up in the cloud state, so what you get
depends on the device and smart meter (single or three phase, gas, DSMR version).

| Entity | Source field | Notes |
|---|---|---|
| Temperature | `active_temperature_ext_c` | HWE-TMP, °C, measurement |
| Humidity | `active_humidity_pct` | HWE-TMP, %, measurement |
| Battery | `battery` | HWE-TMP, Diagnostic; Low / Medium / High; unknown for other values |
| Power, Power phase 1–3 | `active_power_w`, `active_power_l1..3_w` | Positive = import, negative = export |
| Voltage (phase 1–3), Current (phase 1–3) | `active_voltage_*`, `active_current_*` | |
| Energy import / export | `total_power_import_kwh`, otherwise the sum of T1–T4 | Works with the Energy dashboard |
| Energy import/export tariff 1–4 | `total_power_*_t1..t4_kwh` | T3/T4 disabled by default |
| Tariff | `active_tariff` | |
| Average demand, Peak demand current month (+ timestamp) | `active_power_average_w`, `montly_power_peak_*` | Belgian capacity tariff |
| Gas / Water / Heat | `external[]` (M-Bus) | Falls back to `total_gas_m3` when no external gas meter is reported |
| Frequency, voltage sags/swells, power failures, Wi-Fi strength | various | Diagnostic, disabled by default |
| DSMR version, Smart meter model | `smr_version`, `meter_model` | Diagnostic |
| Power (realtime), Power phase 1–3 (realtime) | realtime stream | Only with the realtime option |
| Cloud connection | connection state | Binary sensor on both device types |
| P1 meter online | `online` | Binary sensor, P1 only |

When the cloud reports a P1 meter as offline (`online: false`), its state sensors
become *unavailable*. HWE-TMP sensors stay available while the state stream is
connected. The battery meter sleeps between hourly batches, so it has no meter
online sensor. If it misses two batches plus a five-minute margin, its state sensors
become *unavailable*. This uses `offline_since` and `batch_send_interval_m` from the
cloud. A new batch restores availability. Its Wi-Fi strength sensor is disabled by
default, as for P1.

## How it works

1. **Login:** HTTP Basic auth with the account credentials on
   `api.homewizardeasyonline.com` returns an access token. The integration renews it
   5 minutes before it expires.
2. **Device list:** `homes.api.homewizard.com/locations` lists the homes and supported
   devices of the account.
3. **State stream** (`wss://energy-app-ws.homewizard.com/ws/`): the integration sends
   `hello` with the token, then `subscribe_device` for each device on one socket.
   The cloud sends each device's full state, using the same field names as local
   API v1, followed by `json_patch` deltas. Each message carries its device id.
4. **Realtime stream** (`wss://tsdb-reader.homewizard.com/devices/date/now`, optional):
   one connection per P1 meter, with power every second and per phase when
   `three_phases` is set.

Both streams reconnect automatically with an increasing delay (10 s up to 5 min).
Each device has its own quiet time: 120 s for a P1 meter and 2 hours for a HWE-TMP.
A quiet device gets a new subscription on the same socket. Other devices keep
streaming. If that device sends no full state or patch within another 30 s, the
socket reconnects. A subscription response alone does not keep it alive. The
socket also reconnects when it receives nothing for the shortest device quiet
time plus 30 s. Thus a P1 account reconnects after 150 s of complete silence.
Sensors stay available for 3 minutes during a reconnect, so short hiccups don't leave
gaps.

## Diagnostics

**Device → ⋮ → Download diagnostics** gives the last cloud message for each device.
Account UUID, username, name, e-mail, password, token, device ids, serials,
IP addresses and Wi-Fi SSID are redacted.
Because the API is undocumented, this is the way to see which fields your meter sends
through the cloud.
Please attach it to issues.

Debug logging:

```yaml
logger:
  logs:
    custom_components.homewizard_cloud: debug
```

## Development

The protocol logic in `protocol.py` has no Home Assistant imports:

```bash
pip install pytest
pytest tests/test_homewizard_cloud.py
```

The config flow, sensors, re-auth, options and diagnostics are tested with the Home
Assistant test harness. So is the client, against a local fake cloud (an aiohttp
server):

```bash
pip install -r requirements_test.txt
pytest tests
```

The Home Assistant tests skip themselves when the harness is not installed.

## Artwork and trademarks

The icon (`assets/icon.svg`, rendered into `custom_components/homewizard_cloud/brand/`)
is original artwork made for this project. It is not a HomeWizard logo.
"HomeWizard" is a trademark of HomeWizard B.V. and is used here only to describe which
products this integration works with. This project is not affiliated with or endorsed
by HomeWizard.

## License

[MIT](LICENSE). The license covers the code and the icon, but not HomeWizard's
trademarks.
