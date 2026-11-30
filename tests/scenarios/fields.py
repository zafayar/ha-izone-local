"""Offline test: each Field's command, sending order, sensor need and checks."""

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "tests"))
sys.path.insert(0, str(_ROOT / "custom_components"))

import ha_stubs  # noqa: F401
from izone_local import fields as f
from izone_local.api import to_centi

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  ({detail})"))
    if not cond:
        fails.append(name)


# key, value -> the command sent
COMMANDS = [
    ((None, "SysOn"), 1, ("SysOn", 1)),
    ((None, "SysOn"), True, ("SysOn", 1)),
    ((None, "SysOn"), 0, ("SysOn", 0)),
    ((None, "SysMode"), 2, ("SysMode", 2)),
    ((None, "SysFan"), 4, ("SysFan", 4)),
    ((None, "Setpoint"), 2350, ("SysSetpoint", 2350)),
    ((None, "Setpoint"), 2340, ("SysSetpoint", 2350)),  # 0.5 steps
    ((None, "iSaveOn"), 0, ("iSaveOn", 0)),
    ((None, "SleepTimerM"), 120, ("SysSleepTimer", 120)),
    ((2, "Mode"), 1, ("ZoneMode", {"Index": 2, "Mode": 1})),
    ((1, "Setpoint"), 2100, ("ZoneSetpoint", {"Index": 1, "Setpoint": 2100})),
    ((1, "Setpoint"), 3200, ("ZoneSetpoint", {"Index": 1, "Setpoint": 3000})),
    ((0, "MinAir"), 10, ("ZoneMinAir", {"Index": 0, "MinAir": 10})),
    ((0, "MaxAir"), 90, ("ZoneMaxAir", {"Index": 0, "MaxAir": 90})),
]
for key, value, sent in COMMANDS:
    check(
        f"command {key}={value}", f.command(key, value) == sent, f.command(key, value)
    )

check(
    "round_centi rounds as to_centi does",
    all(
        f.round_centi(round(t * 100)) == to_centi(t)
        for t in (14.0, 15.0, 21.2, 21.25, 22.75, 23.4, 30.0, 31.0)
    ),
)

# Sending order: zone closes and the mode first, power last (off after on).
ORDER = [
    ((0, "Mode"), 2, f.FIRST),
    ((None, "SysMode"), 1, f.FIRST),
    ((0, "Mode"), 1, f.ZONE_MODE),
    ((0, "Setpoint"), 2100, f.NORMAL),
    ((None, "SysFan"), 1, f.NORMAL),
    ((None, "SysOn"), 1, f.POWER_ON),
    ((None, "SysOn"), 0, f.POWER_OFF),
]
for key, value, rank in ORDER:
    check(f"order of {key}={value}", f.of(key).rank(value) == rank)

# What has to be sent before the AC powers on (True) or off (False).
BEFORE_POWER = [
    ((0, "Mode"), 2, True, True),
    ((0, "Mode"), 2, False, True),
    ((0, "Mode"), 1, True, False),
    ((None, "SysMode"), 1, True, True),
    ((None, "SysMode"), 1, False, False),
    ((None, "SysFan"), 1, True, False),
]
for key, value, on, before in BEFORE_POWER:
    check(
        f"{key}={value} before power {'on' if on else 'off'}: {before}",
        f.of(key).before_power(value, on) == before,
    )

SENSOR = [
    ((0, "Setpoint"), 2100, True),
    ((0, "Mode"), 3, True),  # auto
    ((0, "Mode"), 4, True),  # override
    ((0, "Mode"), 1, False),
    ((None, "SysMode"), 1, False),
]
for key, value, needs in SENSOR:
    check(
        f"{key}={value} needs the sensor: {needs}",
        f.of(key).needs_sensor(value) == needs,
    )

check(
    "only a zone's setpoint needs the zone in auto (or override)",
    [x.name for x in f.FIELDS if x.needs_zone_mode] == ["Setpoint"]
    and f.of((0, "Setpoint")).needs_zone_mode == (3, 4),
)

timer, fan = f.of(f.SLEEP_TIMER), f.of((None, "SysFan"))
check("the timer shows a minute less", timer.shows(119, 120) and timer.shows(120, 120))
check("but not two, or more", not timer.shows(118, 120) and not timer.shows(121, 120))
check("cancelling it shows only at 0", timer.shows(0, 0) and not timer.shows(1, 0))
check("other fields show the exact value", fan.shows(2, 2) and not fan.shows(1, 2))
check("the timer ticking down hasn't moved", not timer.moved(120, 119))
check("the timer set elsewhere has", timer.moved(120, 60) and timer.moved(60, 61))
check("other fields move on any change", fan.moved(1, 2) and not fan.moved(2, 2))
check(
    "only the timer is slow to show",
    [x.name for x in f.FIELDS if x.slow_to_show] == ["SleepTimerM"],
)

check(
    "settings (moved only by someone changing them)",
    f.SYSTEM_SETTINGS == ("SysOn", "SysMode", "SysFan", "Setpoint", "iSaveOn")
    and f.ZONE_SETTINGS == ("Mode", "Setpoint", "MinAir", "MaxAir"),
    (f.SYSTEM_SETTINGS, f.ZONE_SETTINGS),
)

print("\nALL PASSED" if not fails else f"\nFAILED: {fails}")
sys.exit(1 if fails else 0)
