# Eufy Clean Vacuum - Home Assistant Integration

A Home Assistant custom integration for Eufy robot vacuums that use the **Eufy Clean** app. Supports **local control** via Tuya LAN protocol for fast, reliable command delivery -- no cloud dependency for day-to-day operation.

## How It Works

This integration supports three communication backends, used in priority order:

| Backend | Speed | Reliability | Used For |
|---------|-------|-------------|----------|
| **Tuya Local** (LAN) | ~10ms | Excellent | Commands + fast state polling |
| **Eufy MQTT** (Cloud) | ~500ms | Good | Devices with MQTT support |
| **Tuya Cloud** (API) | ~1s | Fair | Supplemental data (consumables, stats) |

When you provide your vacuum's local IP address, commands are sent directly to the device on your LAN via the Tuya local protocol. The cloud is only used at startup for authentication and periodically (~every 5 minutes) to fetch supplemental data like consumable wear that isn't available via the local protocol.

## Supported Devices

Any Eufy vacuum that uses the **Eufy Clean** app should work. Tested with:

- **RoboVac G40+** (T2272) -- fully tested, local + cloud

The integration includes definitions for 40+ Eufy models including:

- RoboVac G20 / G30 / G32 / G35 / G40 / G40+ / G40 Hybrid+
- RoboVac X8 / X8 Pro / X9 Pro / X10 Pro Omni
- RoboVac L60 / L60 Hybrid / LR20 / LR30 / LR35
- RoboVac C10 / C20 / E25 / E28
- RoboVac 11C / 11S / 15C MAX / 25C / 30C / 35C
- And more (see `const.py` for the full model list)

## Features

### Vacuum Entity
- **Start / Stop / Pause** cleaning
- **Return to base** (dock)
- **Fan speed control**: Quiet, Standard, Turbo, Max
- **Locate**: Trigger the robot's find-me beep
- **Cleaning modes**: Auto, Spot, Room, Edge (via `vacuum.send_command`)
- **Cleaning parameters**: Sweep/mop mode, mop intensity, clean extent (novel API devices)
- **State reporting**: Cleaning, Docked, Charging, Returning, Idle, Paused, Error

### Sensor Entities
- **Battery**: Real-time battery percentage
- **Cleaning Time**: Total/current session cleaning duration
- **Cleaning Area**: Total/current session cleaning area
- **Cleaning Count**: Number of cleaning sessions
- **Error**: Current error code with human-readable description
- **Connection Type**: Shows whether the vacuum is connected via `tuya_local`, `tuya_cloud`, or `mqtt`
- **Consumable Life** (6 sensors):
  - Side Brush Life (%)
  - Rolling Brush Life (%)
  - Filter Mesh Life (%)
  - Mop Life (%)
  - Dustbag Life (%)
  - Scrape Life (%)

## Installation

### HACS (Recommended)

1. Open HACS in Home Assistant
2. Go to **Integrations** > **3-dot menu** (top right) > **Custom Repositories**
3. Add this repository URL and select **Integration** as the category
4. Search for and install **Eufy Clean Vacuum**
5. Restart Home Assistant

### Manual Installation

1. Download or clone this repository
2. Copy the `custom_components/eufy_clean` folder into your Home Assistant `config/custom_components/` directory
3. Restart Home Assistant

## Configuration

### Step 1: Add the Integration

1. Go to **Settings** > **Devices & Services** > **Add Integration**
2. Search for **Eufy Clean Vacuum**
3. Enter your **Eufy Clean app** email and password
4. If cloud-only devices are found, you'll be prompted for the vacuum's **local IP address** (optional but recommended)

### Step 2: Set Local IP (Recommended)

For the fastest and most reliable control, provide your vacuum's local IP address:

- **During setup**: Enter it in the "Network Configuration" step
- **After setup**: Go to **Settings** > **Devices & Services** > **Eufy Clean** > **Configure**

**How to find the vacuum's IP:**
- Check your router's admin page under connected devices / DHCP leases
- Look for a device with the manufacturer name "Tuya" or a generic IoT device name
- It will be a private IP like `192.168.x.x` or `10.x.x.x`

> **Tip**: Assign a static IP / DHCP reservation to your vacuum in your router settings so the IP doesn't change.

## Architecture

```
Home Assistant
    |
    +-- config_flow.py          Config UI (login + optional local IP)
    +-- __init__.py             Entry point, backend selection
    +-- coordinator.py          Central state manager + command router
    |       |
    |       +-- Tuya Local ---- LAN (tinytuya) ----> Vacuum (192.168.x.x)
    |       +-- Tuya Cloud ---- HTTPS (Tuya API) --> Tuya Cloud Servers
    |       +-- Eufy MQTT ----- MQTTS (TLS) -------> Eufy MQTT Broker
    |
    +-- vacuum.py               StateVacuumEntity
    +-- sensor.py               Battery, stats, consumables, error sensors
    +-- const.py                DPS maps, device models, error codes
    |
    +-- api/
        +-- tuya_local.py       tinytuya-based LAN client
        +-- tuya_cloud.py       Tuya Cloud API (loginEx, device list, commands)
        +-- eufy_api.py         Eufy Clean API (auth, device discovery)
        +-- mqtt_client.py      Eufy MQTT client (TLS + protobuf)
        +-- proto_utils.py      Lightweight protobuf encoder/decoder
```

### DPS (Data Points) Protocol

Eufy vacuums use Tuya's DPS protocol. Each device attribute is a numbered "data point":

| DPS | Legacy Key | Description |
|-----|-----------|-------------|
| 2 | PLAY_PAUSE | Start/stop cleaning (boolean) |
| 3 | DIRECTION | Movement direction |
| 5 | WORK_MODE | Cleaning mode (auto, Spot, SmallRoom, Edge) |
| 15 | WORK_STATUS | Current status (Charging, Running, standby, etc.) |
| 101 | GO_HOME | Return to dock (boolean) |
| 102 | CLEAN_SPEED | Fan speed (Quiet, Standard, Turbo, Max) |
| 103 | FIND_ROBOT | Locate beep (boolean) |
| 104 | BATTERY_LEVEL | Battery percentage (0-100) |
| 106 | ERROR_CODE | Error code (0 = no error) |
| 132 | CLEANING_TIME | Total cleaning time |
| 133 | CLEANING_COUNT | Number of cleaning sessions |
| 134 | CLEANING_AREA | Total cleaning area |
| 142 | CONSUMABLE_DATA | Consumable wear (base64-encoded JSON) |

Newer "novel API" devices (X10, L60, etc.) use different DPS numbers (152-177) with protobuf-encoded values.

## Custom Commands

Send custom commands via the `vacuum.send_command` service:

```yaml
# Spot clean
service: vacuum.send_command
target:
  entity_id: vacuum.your_vacuum
data:
  command: spot_clean

# Room clean
service: vacuum.send_command
target:
  entity_id: vacuum.your_vacuum
data:
  command: room_clean

# Set cleaning parameters (novel API devices only)
service: vacuum.send_command
target:
  entity_id: vacuum.your_vacuum
data:
  command: set_clean_param
  params:
    clean_type: SWEEP_AND_MOP  # SWEEP_ONLY, MOP_ONLY, SWEEP_AND_MOP
    mop_mode: HIGH              # LOW, MIDDLE, HIGH
    clean_extent: NORMAL        # NORMAL, NARROW, QUICK
```

## Debugging

Add the following to your `configuration.yaml` to enable debug logging:

```yaml
logger:
  default: warning
  logs:
    custom_components.eufy_clean: debug
```

This will show detailed logs for API calls, DPS values, command delivery, and connection state. Useful for troubleshooting or reporting issues.

## Known Limitations

- **Local Tuya returns partial DPS**: The local protocol doesn't expose all data points (notably consumables in DPS 142). The integration compensates by periodically polling the cloud for supplemental data.
- **Eufy MQTT devices**: Some newer devices appear in the Eufy MQTT device list but return `null` for the user's account. These fall back to Tuya Cloud + Local.
- **Novel API protobuf**: Newer devices use protobuf encoding for commands and status. The integration includes a lightweight decoder but not all message types may be fully supported yet.

## Credits

This integration builds on the reverse-engineering work by:

- [martijnpoppen/eufy-clean](https://github.com/martijnpoppen/eufy-clean) -- Node.js SDK for Eufy Clean (Tuya Cloud loginEx flow)
- [damacus/robovac](https://github.com/damacus/robovac) -- Original HA Eufy integration
- [CodeFoodPixels/robovac](https://github.com/CodeFoodPixels/robovac) -- Earlier HA Eufy integration
- [tinytuya](https://github.com/jasonacox/tinytuya) -- Python library for local Tuya device control

## License

MIT License
