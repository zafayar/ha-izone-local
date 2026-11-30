"""Constants for the iZone Local integration."""

from collections.abc import Iterable
from datetime import timedelta

from .api import clean_name

DOMAIN = "izone_local"
MANUFACTURER = "iZone"

CONF_UID = "uid"
# Option: Home Assistant notifications when the filter is due a clean and when
# firmware changes. On unless turned off under the integration's Configure.
CONF_NOTIFICATIONS = "notifications"
DEFAULT_NOTIFICATIONS = True

SCAN_INTERVAL = timedelta(seconds=15)
# While the bridge's change broadcasts reach Home Assistant, polling is only a
# backstop, so it runs less often: each poll is 1 + N requests to a device
# that copes badly with load. The broadcasts come 5-14 s after a change
# (measured). A poll that finds a changed setting no broadcast announced
# within BROADCAST_LATE goes back to SCAN_INTERVAL.
SCAN_INTERVAL_BROADCASTS = timedelta(seconds=30)
BROADCAST_LATE = 20
# The fields a change made elsewhere (the wall controller, the app) moves.
SYSTEM_SETTINGS = ("SysOn", "SysMode", "SysFan", "Setpoint", "iSaveOn")
ZONE_SETTINGS = ("Mode", "Setpoint", "MinAir", "MaxAir")

# Requested changes are reconciled with the bridge in a loop: sync, compare,
# send the next command, repeat. The bridge reports a change 0-2 s after
# accepting it (measured: zone open 0.5 s, power on 1 s, zone close 1.9 s).
CONFIRM_INTERVAL = 0.4  # how often to re-read while waiting
RESEND_AFTER = 2.5  # re-send a command the bridge hasn't reported by then
MAX_ATTEMPTS = 3  # sends per change before giving up
PENDING_TIMEOUT = 30  # backstop: give up on any change after this long
FAILED_SHOW = 10  # how long a failed change shows "failed"
# A zone whose sensor has dropped out can't take Auto or a temperature until
# the sensor is back; such a change waits this long for it.
SENSOR_WAIT = 12 * 3600
# After running a favourite the controller can take ~35 s to set the zones,
# and ignores separate zone commands meanwhile (measured). Follow-ups for a
# favourite wait this long.
FAVOURITE_SETTLE = 60
# Editing a favourite: the gap after each edit command, and how many rounds
# of sending what the read-back doesn't show yet.
FAVOURITE_EDIT_GAP = 2.0
FAVOURITE_EDIT_ATTEMPTS = 3
# The favourites are re-read after the bridge broadcasts a change, so one
# edited in the iZone app shows here. The bridge broadcasts
# iZoneChanged_System, _Zones and _Schedules together after any change
# (measured: a zone's airflow too), 5-14 s after it; so the read waits for a
# burst to settle, and runs at most every FAVOURITE_REFRESH_MIN (9 requests).
FAVOURITE_REFRESH_DELAY = 20
FAVOURITE_REFRESH_MIN = 300

# Health: the "bridge problem" sensor turns on after this many failures (a
# change that couldn't be applied, or a failed read) within the window.
FAILURE_WINDOW = 300
FAILURE_THRESHOLD = 3

# Now and then the bridge answers with every live field zeroed while the unit
# is running (see zeroed_reply). The last good state is kept for this long;
# after that the controller has probably stopped talking to the bridge, and
# the update fails.
ZEROED_GRACE = 300

# Firmware only changes when someone updates it from the iZone app, so it's
# read at start-up and then rarely; a failed read is retried sooner.
FIRMWARE_INTERVAL = 6 * 3600
FIRMWARE_RETRY = 600

# Sleep timer: the AC turns itself off when it runs out. The wall panel's
# button steps through these (then back to off); the bridge also takes any
# other multiple of 30 up to 720, and answers {ERROR} to anything else.
# Setting one while the AC is off turns the AC on, as the panel does.
# SleepTimerM is the minutes left, counting down; SleepTimer only echoes the
# last value set, often late, and isn't cleared when the timer is (measured).
SLEEP_TIMER_OPTIONS = {
    "off": 0,
    "30m": 30,
    "1h": 60,
    "2h": 120,
    "4h": 240,
    "6h": 360,
    "8h": 480,
    "12h": 720,
}
# The bridge shows a new timer much later than other changes: 1-7.4 s after
# accepting it when read every second, about 10 s while the reconcile loop
# reads it (measured). A re-send restarts that wait, so it waits this long.
SLEEP_TIMER_SETTLE = 15


def sleep_timer_left(system: dict) -> int:
    """Minutes left on the sleep timer: 0 with none, and 0 with the AC off
    (turning it off ends the timer, whatever the bridge still reports)."""
    return (system.get("SleepTimerM") or 0) if system.get("SysOn") else 0


def sleep_timer_option(minutes: int | None) -> str:
    """The panel step showing the minutes left: the next one up (5 h 59 min
    left shows as 6 h), or off."""
    if not minutes:
        return "off"
    return next((o for o, m in SLEEP_TIMER_OPTIONS.items() if m >= minutes), "12h")


# Progress shown in each entity's "status" attribute, with its icon.
STATUS_READY = "ready"
STATUS_QUEUED = "queued"
STATUS_SENDING = "sending"  # shown as "sending (1 of 2)"
STATUS_CONFIRMING = "confirming"
STATUS_FAILED = "failed"
STATUS_WAITING_SENSOR = "waiting for sensor"
# Keyed by the status's first word ("sending (1 of 2)" -> "sending").
STATUS_ICONS = {
    "queued": "mdi:timer-sand",
    "sending": "mdi:sync",
    "confirming": "mdi:sync",
    "failed": "mdi:alert-circle-outline",
    "waiting": "mdi:thermometer-off",
}

# SysMode_e
MODE_COOL = 1
MODE_HEAT = 2
MODE_VENT = 3
MODE_DRY = 4
MODE_AUTO = 5
MODE_EXHAUST = 6
MODE_PUMP_ONLY = 7

# SysFan_e
FAN_LOW = 1
FAN_MED = 2
FAN_HIGH = 3
FAN_AUTO = 4
FAN_TOP = 5
FAN_QUIET = 6  # shown if the unit reports it; not offered
FAN_TURBO = 7

# FanAutoType_e -> the speeds the unit's fan has (read the same way as
# python-izone). Without FanAutoEn there's no auto speed.
_FAN_SPEEDS = {
    0: (FAN_LOW, FAN_HIGH, FAN_AUTO),  # 2-speed
    1: (FAN_LOW, FAN_MED, FAN_HIGH, FAN_AUTO),  # 3-speed
    2: (FAN_LOW, FAN_MED, FAN_HIGH, FAN_AUTO),  # variable speed
    3: (FAN_LOW, FAN_MED, FAN_HIGH, FAN_AUTO, FAN_TOP),  # 4-speed
}


def fan_speeds(system: dict) -> list[int]:
    """The SysFan values the unit offers, from FanAutoEn and FanAutoType."""
    if "FanAutoEn" in system and not system["FanAutoEn"]:
        return [FAN_LOW, FAN_MED, FAN_HIGH]
    default = (FAN_LOW, FAN_MED, FAN_HIGH, FAN_AUTO, FAN_TOP)  # unknown: all
    return list(_FAN_SPEEDS.get(system.get("FanAutoType"), default))


# ZoneMode_e
ZONE_MODE_OPEN = 1
ZONE_MODE_CLOSE = 2
ZONE_MODE_AUTO = 3
ZONE_MODE_OVERRIDE = 4
ZONE_MODE_CONSTANT = 5

# ZoneType_e
ZONE_TYPE_OPEN_CLOSE = 1
ZONE_TYPE_CONSTANT = 2
ZONE_TYPE_AUTO = 3

# Zone modes a user has switched on. Constant zones are left out: the system
# opens them itself whenever the unit runs, so they don't keep the unit on.
ZONE_MODES_ON = (ZONE_MODE_OPEN, ZONE_MODE_AUTO, ZONE_MODE_OVERRIDE)
# Zone modes that keep a setpoint (the bridge drops one sent in any other).
ZONE_MODES_SETPOINT = (ZONE_MODE_AUTO, ZONE_MODE_OVERRIDE)


# SensType for a zone with no temperature sensor (e.g. a bypass/constant zone).
# Such zones report SensorFault: 1 and Temp: 0, so skip their sensor entities.
SENS_TYPE_NONE = 255
SENS_TYPE_WIRELESS = 3  # RoomSensorCRFS: battery powered, has signal strength


def zone_name(zone: dict, index: int) -> str:
    return clean_name(zone.get("Name")) or f"Zone {index + 1}"


def has_sensor(zone: dict) -> bool:
    """Whether the zone has a temperature sensor (bypass and constant zones
    often don't)."""
    return zone.get("SensType") != SENS_TYPE_NONE


def filter_due(system: dict) -> bool:
    """The controller's filter-clean reminder is on."""
    return str(system.get("Warnings", "")).lower() == "filter"


def sensor_faulted(zone: dict) -> bool:
    """A zone whose sensor has dropped out (not one that has no sensor).

    The controller reports such a zone as closed, and resumes the mode and
    setpoint it remembers once the sensor is back.
    """
    return bool(zone.get("SensorFault")) and has_sensor(zone)


def zone_is_on(zone: dict) -> bool:
    """Whether a zone keeps the AC running (a faulted zone is closed for now)."""
    return (
        not zone.get("Bypass")
        and zone.get("Mode") in ZONE_MODES_ON
        and not sensor_faulted(zone)
    )


def zeroed_reply(system: dict, zones: Iterable[dict] = ()) -> bool:
    """Whether the bridge answered with placeholder data instead of the real state.

    Seen in Oct 2026 (reported for andrewgould/izone-v2): HTTP 200 with SysOn,
    SysMode, SysFan, Setpoint and Temp all 0 while the unit was running. 0 is
    the "not available" member of SysMode_e, SysFan_e and ZoneMode_e, never a
    real setting.
    """
    return (system.get("SysMode") == 0 and system.get("SysFan") == 0) or any(
        zone.get("Mode") == 0 for zone in zones
    )


# CtrlZone value meaning "the unit's own setpoint is in control"
CTRL_ZONE_UNIT = 15

# OemMake_e (iZone_JSON_datastrings.h): the brand the system is sold under.
OEM_MAKES = {
    0: "iZone",
    1: "MyZone",
    2: "Westaflex",
    3: "Kelvinator",
    4: "Consolidated",
    5: "T-Zone",
    6: "RayZone",
    7: "Coolbreeze",
    8: "Rinnai",
}

# UnitBrand_e: the AC unit the system detected (AcUnitBrand). 12 is "Unknown".
UNIT_BRANDS = {
    1: "Panasonic/Toshiba",
    2: "Daikin",
    3: "Mitsubishi Electric",
    4: "LG (301)",
    5: "LG (310)",
    6: "Fujitsu",
    7: "Samsung",
    8: "Temperzone",
    9: "Mitsubishi Heavy Industries",
    10: "Gas heat with add-on cooling",
    11: "Generic",
    13: "Hitachi",
    14: "AA Gen III",
    15: "Fujitsu (Intesis)",
    16: "LG (485)",
    17: "York",
    18: "Haier",
    19: "LG Coolink",
    20: "Braemar",
    21: "Samsung",
    22: "Rinnai Networker",
    23: "Coolbreeze evaporative",
    24: "iZone split system",
    25: "Daikin split system",
    26: "Rinnai 20kW",
    27: "Rinnai split system",
    28: "Gree",
    29: "Haier",
    30: "Brivis",
    31: "Hisense",
    32: "Gree",
    33: "TCL",
    34: "Dominator",
}


def brand_name(system: dict) -> str:
    """The system's brand (e.g. "Rinnai"), falling back to "iZone"."""
    return OEM_MAKES.get(system.get("OemMake"), MANUFACTURER)


def system_name(system: dict) -> str:
    """The name shown on the wall controller (Tag1), or the brand."""
    return clean_name(system.get("Tag1")) or brand_name(system)


def firmware_label(module: str) -> tuple[str, str]:
    """(name, unique-ID key) for a firmware module: the hub's model code
    (e.g. COCB-2F5) differs between installations, so it's just "hub"."""
    if module.startswith("COC"):
        return "hub", "hub"
    if module == "CR":
        return "wall controller", "controller"
    return module, module.lower()


def unit_model(system: dict) -> str:
    """The AC unit's model (e.g. "Rinnai 20kW"), or a generic name."""
    return UNIT_BRANDS.get(system.get("AcUnitBrand")) or (
        f"{brand_name(system)} air conditioning"
    )


MIN_TEMP = 15.0
MAX_TEMP = 30.0
TEMP_STEP = 0.5
