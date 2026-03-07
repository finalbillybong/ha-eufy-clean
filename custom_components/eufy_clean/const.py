"""Constants for the Eufy Clean integration."""

DOMAIN = "eufy_clean"

# Eufy API endpoints
EUFY_LOGIN_URL = "https://home-api.eufylife.com/v1/user/v2/email/login"
EUFY_LOGIN_URL_V1 = "https://home-api.eufylife.com/v1/user/email/login"
EUFY_USER_CENTER_URL = "https://api.eufylife.com/v1/user/user_center_info"
EUFY_MQTT_CREDS_URL = (
    "https://aiot-clean-api-pr.eufylife.com/app/devicemanage/get_user_mqtt_info"
)
EUFY_DEVICE_LIST_URL = (
    "https://aiot-clean-api-pr.eufylife.com/app/devicerelation/get_device_list"
)
EUFY_CLOUD_DEVICE_LIST_URL = "https://api.eufylife.com/v1/device/v2"

# Eufy API credentials (from the Eufy Clean app)
EUFY_CLIENT_ID = "eufy-app"
EUFY_CLIENT_SECRET = "8FHf22gaTKu7MZXqz5zytw"
EUFY_CLIENT_ID_V1 = "eufyhome-app"
EUFY_CLIENT_SECRET_V1 = "GQCpr9dSp3uQpsOMgJ4xQ"

# Config entry keys
CONF_OPENUDID = "openudid"
CONF_ACCESS_TOKEN = "access_token"
CONF_USER_CENTER_TOKEN = "user_center_token"
CONF_GTOKEN = "gtoken"
CONF_MQTT_CREDENTIALS = "mqtt_credentials"
CONF_LOCAL_IP = "local_ip"

# MQTT topic patterns
MQTT_TOPIC_CMD_REQ = "cmd/eufy_home/{model}/{device_id}/req"
MQTT_TOPIC_CMD_RES = "cmd/eufy_home/{model}/{device_id}/res"
MQTT_TOPIC_SMART_IN = "smart/mb/in/{device_id}"
MQTT_TOPIC_SMART_OUT = "smart/mb/out/{device_id}"

# DPS maps - "novel" API (newer devices like G40+, X10, etc.)
NOVEL_DPS_MAP = {
    "PLAY_PAUSE": "152",
    "WORK_STATUS": "153",
    "CLEANING_PARAMETERS": "154",
    "DIRECTION": "155",
    "CLEAN_SPEED": "158",
    "FIND_ROBOT": "160",
    "BATTERY_LEVEL": "163",
    "CLEANING_STATISTICS": "167",
    "ACCESSORIES_STATUS": "168",
    "GO_HOME": "173",
    "ERROR_CODE": "177",
}

# DPS maps - "legacy" API (older devices like G40+ T2272)
LEGACY_DPS_MAP = {
    "PLAY_PAUSE": "2",
    "DIRECTION": "3",
    "WORK_MODE": "5",
    "WORK_STATUS": "15",
    "GO_HOME": "101",
    "CLEAN_SPEED": "102",
    "FIND_ROBOT": "103",
    "BATTERY_LEVEL": "104",
    "ERROR_CODE": "106",
    # Legacy devices use individual DPS keys for stats:
    # DPS 109: current cleaning time, DPS 110: current cleaning area
    # DPS 132: last/total cleaning time, DPS 133: cleaning count, DPS 134: last/total area
    # DPS 142: consumable data (base64 JSON)
    "CLEANING_TIME_CURRENT": "109",
    "CLEANING_AREA_CURRENT": "110",
    "CLEANING_TIME_TOTAL": "132",
    "CLEANING_COUNT": "133",
    "CLEANING_AREA_TOTAL": "134",
    "CONSUMABLE_DATA": "142",
}

# Control command methods (from ModeCtrlRequest.Method)
CONTROL_START_AUTO_CLEAN = 0
CONTROL_START_SELECT_ROOMS_CLEAN = 1
CONTROL_START_SELECT_ZONES_CLEAN = 2
CONTROL_START_SPOT_CLEAN = 3
CONTROL_START_GOTO_CLEAN = 4
CONTROL_START_RC_CLEAN = 5
CONTROL_START_GOHOME = 6
CONTROL_START_FAST_MAPPING = 9
CONTROL_START_GOWASH = 10
CONTROL_STOP_TASK = 12
CONTROL_PAUSE_TASK = 13
CONTROL_RESUME_TASK = 14
CONTROL_STOP_GOHOME = 15
CONTROL_START_SCENE_CLEAN = 24

# Fan speed levels (display names)
FAN_SPEED_QUIET = "Quiet"
FAN_SPEED_STANDARD = "Standard"
FAN_SPEED_TURBO = "Turbo"
FAN_SPEED_MAX = "Max"

FAN_SPEEDS = [FAN_SPEED_QUIET, FAN_SPEED_STANDARD, FAN_SPEED_TURBO, FAN_SPEED_MAX]

# Novel fan speed index mapping
NOVEL_FAN_SPEED_TO_INDEX = {
    FAN_SPEED_QUIET: 0,
    FAN_SPEED_STANDARD: 1,
    FAN_SPEED_TURBO: 2,
    FAN_SPEED_MAX: 3,
}

NOVEL_INDEX_TO_FAN_SPEED = {v: k for k, v in NOVEL_FAN_SPEED_TO_INDEX.items()}

# Legacy fan speed: Tuya DPS 102 uses string values.
# Map our display names to the DPS string values the device expects.
LEGACY_FAN_SPEED_TO_DPS = {
    FAN_SPEED_QUIET: "Quiet",
    FAN_SPEED_STANDARD: "Standard",
    FAN_SPEED_TURBO: "Turbo",
    FAN_SPEED_MAX: "Max",
}

# Reverse: DPS string -> display name (case-insensitive lookup done in code)
LEGACY_DPS_TO_FAN_SPEED = {v.lower(): k for k, v in LEGACY_FAN_SPEED_TO_DPS.items()}

# Legacy work modes (DPS 5)
LEGACY_WORK_MODE_AUTO = "auto"
LEGACY_WORK_MODE_NO_SWEEP = "Nosweep"
LEGACY_WORK_MODE_SMALL_ROOM = "SmallRoom"
LEGACY_WORK_MODE_SPOT = "Spot"
LEGACY_WORK_MODE_EDGE = "Edge"

# Work status states (from WorkStatus.State protobuf enum)
WORK_STATE_STANDBY = 0
WORK_STATE_SLEEP = 1
WORK_STATE_FAULT = 2
WORK_STATE_CHARGING = 3
WORK_STATE_FAST_MAPPING = 4
WORK_STATE_CLEANING = 5
WORK_STATE_REMOTE_CTRL = 6
WORK_STATE_GO_HOME = 7
WORK_STATE_CRUISING = 8

# Device model codes
EUFY_CLEAN_DEVICES = {
    "T1250": "RoboVac 35C",
    "T2070": "Robovac 3-in-1 E20",
    "T2080": "Robovac S1",
    "T2103": "RoboVac 11C",
    "T2117": "RoboVac 35C",
    "T2118": "RoboVac 30C",
    "T2119": "RoboVac 11S",
    "T2120": "RoboVac 15C MAX",
    "T2123": "RoboVac 25C",
    "T2128": "RoboVac 15C MAX",
    "T2130": "RoboVac 30C MAX",
    "T2132": "RoboVac 25C",
    "T2150": "RoboVac G10 Hybrid",
    "T2181": "RoboVac LR30 Hybrid+",
    "T2182": "RoboVac LR35 Hybrid+",
    "T2190": "RoboVac L70 Hybrid",
    "T2192": "RoboVac LR20",
    "T2193": "RoboVac LR30 Hybrid",
    "T2194": "RoboVac LR35 Hybrid",
    "T2210": "Robovac G50",
    "T2250": "Robovac G30",
    "T2251": "RoboVac G30",
    "T2252": "RoboVac G30 Verge",
    "T2253": "RoboVac G30 Hybrid",
    "T2254": "RoboVac G35",
    "T2255": "Robovac G40",
    "T2256": "RoboVac G40 Hybrid",
    "T2257": "RoboVac G20",
    "T2258": "RoboVac G20 Hybrid",
    "T2259": "RoboVac G32",
    "T2261": "RoboVac X8 Hybrid",
    "T2262": "RoboVac X8",
    "T2266": "Robovac X8 Pro",
    "T2267": "RoboVac L60",
    "T2268": "Robovac L60 Hybrid",
    "T2270": "RoboVac G35+",
    "T2272": "Robovac G30+ SES",
    "T2273": "RoboVac G40 Hybrid+",
    "T2276": "Robovac X8 Pro SES",
    "T2277": "Robovac L60 SES",
    "T2278": "Robovac L60 Hybrid SES",
    "T2280": "Robovac C20",
    "T2292": "RoboVac C10",
    "T2320": "Robovac X9 Pro",
    "T2351": "Robovac X10 Pro Omni",
    "T2352": "Robovac E28",
    "T2353": "Robovac E25",
}

# Error code descriptions
ERROR_CODES = {
    0: "No error",
    1: "Crash buffer stuck",
    2: "Wheel stuck",
    3: "Side brush stuck",
    4: "Rolling brush stuck",
    5: "Host trapped, clear obstacle",
    6: "Machine trapped, move robot",
    7: "Wheel overhanging",
    8: "Power low, shutdown",
    13: "Host tilted",
    14: "No dust box",
    17: "Forbidden area detected",
    18: "Laser cover stuck",
    19: "Laser sensor stuck",
    20: "Laser blocked",
    21: "Dock failed",
    26: "Scheduled start failed",
    31: "Suction port obstruction",
    32: "Wipe holder motor stuck",
    33: "Wiping bracket motor stuck",
    39: "Positioning fail, clean ended",
    40: "Mop cloth dislodged",
    41: "Air dryer heater abnormal",
    50: "Machine on carpet",
    51: "Camera blocked",
    52: "Unable to leave station",
    55: "Exploring station failed",
    70: "Clean dust collector",
    71: "Wall sensor fail",
    72: "Robovac low water",
    73: "Dirty tank full",
    74: "Clean water low",
    75: "Water tank absent",
    76: "Camera abnormal",
    77: "3D ToF abnormal",
    78: "Ultrasonic abnormal",
    79: "Clean tray not installed",
    80: "Robovac communication fail",
    81: "Sewage tank leak",
    82: "Clean tray needs cleaning",
    83: "Poor charging contact",
}

PLATFORMS = ["vacuum", "sensor"]
