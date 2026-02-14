# Eufy Clean Vacuum - Home Assistant Integration

A Home Assistant custom integration for Eufy robot vacuums that use the **Eufy Clean** app. Built and tested with the **Eufy RoboVac G40+** (T2272). Supports **local control** via Tuya LAN protocol for fast, reliable command delivery.

## Compatibility

### Tested

| Model | Code | Status |
|-------|------|--------|
| **RoboVac G40+** | T2272 | Fully working -- local + cloud control, all sensors |

### Likely Compatible (Untested)

These models use the same legacy Tuya DPS protocol as the G40+ and should work with minimal or no changes:

| Model | Code | Notes |
|-------|------|-------|
| RoboVac G20 / G20 Hybrid | T2257 / T2258 | Same legacy Tuya protocol |
| RoboVac G30 / G30 Verge / G30 Hybrid | T2250-T2253 | Same legacy Tuya protocol |
| RoboVac G32 | T2259 | Same legacy Tuya protocol |
| RoboVac G35 / G35+ | T2254 / T2270 | Same legacy Tuya protocol |
| RoboVac G40 / G40 Hybrid / G40 Hybrid+ | T2255 / T2256 / T2273 | Same legacy Tuya protocol |
| RoboVac G50 | T2210 | Same legacy Tuya protocol |
| RoboVac 11C / 11S / 15C MAX / 25C / 30C / 35C | T2103-T2132 | Older Tuya models, DPS keys may differ |

### Experimental (Novel API -- Untested)

These newer models use protobuf-encoded commands over Eufy's MQTT protocol. The integration includes code for this protocol based on reverse-engineering, but it is **completely untested**. These may connect but commands might not work correctly:

| Model | Code | Notes |
|-------|------|-------|
| RoboVac X8 / X8 Pro | T2261 / T2262 / T2266 | Novel protobuf API |
| RoboVac X9 Pro | T2320 | Novel protobuf API |
| RoboVac X10 Pro Omni | T2351 | Novel protobuf API |
| RoboVac L60 / L60 Hybrid | T2267 / T2268 | Novel protobuf API |
| RoboVac C20 | T2280 | Novel protobuf API |
| RoboVac E25 / E28 | T2353 / T2352 | Novel protobuf API |

> If you test this integration with a different model, please open an issue to report whether it works so we can update this table.

## How It Works

The integration uses three communication backends in priority order:

| Backend | Speed | Used For |
|---------|-------|----------|
| **Tuya Local** (LAN) | ~10ms | Commands + fast state polling |
| **Eufy MQTT** (Cloud) | ~500ms | Devices with MQTT support |
| **Tuya Cloud** (API) | ~1s | Authentication, device discovery, supplemental data |

When you provide your vacuum's local IP address, commands are sent directly over your LAN -- no cloud round-trip. The cloud is used at startup for authentication and periodically (~every 5 minutes) to fetch supplemental data like consumable wear that isn't available via the local protocol.

## Features

### Vacuum Entity
- **Start / Stop / Pause** cleaning
- **Return to base** (dock)
- **Fan speed control**: Quiet, Standard, Turbo, Max
- **Locate**: Trigger the robot's find-me beep
- **Cleaning modes**: Auto, Spot, Room, Edge (via `vacuum.send_command`)
- **State reporting**: Cleaning, Docked, Charging, Returning, Idle, Paused, Error

### Sensor Entities
| Sensor | Description |
|--------|-------------|
| Battery | Real-time battery percentage |
| Cleaning Time | Session / total cleaning duration |
| Cleaning Area | Session / total cleaning area |
| Cleaning Count | Number of cleaning sessions |
| Error | Current error with description |
| Connection Type | `tuya_local`, `tuya_cloud`, or `mqtt` |
| Side Brush Life | Remaining life (%) |
| Rolling Brush Life | Remaining life (%) |
| Filter Mesh Life | Remaining life (%) |
| Mop Life | Remaining life (%) |
| Dustbag Life | Remaining life (%) |
| Scrape Life | Remaining life (%) |

## Installation

### HACS (Recommended)

1. Open HACS in Home Assistant
2. Go to **Integrations** > three-dot menu (top right) > **Custom Repositories**
3. Add `https://github.com/finalbillybong/ha-eufy-clean` and select **Integration**
4. Search for and install **Eufy Clean Vacuum**
5. Restart Home Assistant

### Manual Installation

1. Download or clone this repository
2. Copy the `custom_components/eufy_clean` folder into your Home Assistant `config/custom_components/` directory
3. Restart Home Assistant

## Configuration

### Initial Setup

1. Go to **Settings** > **Devices & Services** > **Add Integration**
2. Search for **Eufy Clean Vacuum**
3. Enter your **Eufy Clean app** email and password
4. If your vacuum is a cloud-only device (like the G40+), you'll be prompted for the vacuum's **local IP address** (optional but recommended for best performance)

### Changing the Local IP Later

Go to **Settings** > **Devices & Services** > **Eufy Clean** > **Configure** to update the local IP at any time. The integration will reload automatically.

### Finding Your Vacuum's IP Address

- Check your router's admin page under connected devices / DHCP leases
- Look for a device with the manufacturer "Tuya" or a generic IoT device name
- It will be a private IP like `192.168.x.x` or `10.x.x.x`

> **Tip**: Assign a static IP / DHCP reservation to your vacuum in your router so the IP doesn't change.

## Custom Commands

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
    clean_type: SWEEP_AND_MOP
    mop_mode: HIGH
    clean_extent: NORMAL
```

## Rate Limiting

The integration is designed to be rate-limit friendly:

| Mode | Cloud API calls/hour |
|------|---------------------|
| Local + cloud supplement (normal) | ~24 |
| Cloud-only fallback | ~120 |

The Tuya group ID is cached after first fetch to reduce API calls. If local control drops, the poll interval automatically increases from 15s to 60s.

## Debugging

```yaml
logger:
  default: warning
  logs:
    custom_components.eufy_clean: debug
```

## Known Limitations

- **Local Tuya returns partial data**: The LAN protocol doesn't expose all data points (notably consumables). The integration compensates by periodically polling the cloud.
- **Novel API is untested**: Newer devices using protobuf/MQTT may not work correctly.
- **Single vacuum IP**: The config flow currently supports one local IP. Multi-vacuum setups may need manual configuration.

## Credits

Built on the reverse-engineering work by:

- [martijnpoppen/eufy-clean](https://github.com/martijnpoppen/eufy-clean) -- Node.js SDK for Eufy Clean
- [damacus/robovac](https://github.com/damacus/robovac) -- Original HA Eufy integration
- [CodeFoodPixels/robovac](https://github.com/CodeFoodPixels/robovac) -- Earlier HA Eufy integration
- [tinytuya](https://github.com/jasonacox/tinytuya) -- Python library for local Tuya device control

## License

MIT License
