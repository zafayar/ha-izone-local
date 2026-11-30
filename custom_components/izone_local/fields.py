"""The settings the integration changes on the bridge, one Field each.

A Field knows everything about one setting that the reconcile loop needs:
the command that sets it, where it goes in the sending order, whether it
needs the zone's sensor, and how to tell that the bridge shows it. The loop
itself only applies the rules that span settings (see coordinator.py).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import const as c

# One field of the desired state: (zone index, field name), with None as the
# index for the system datagram. E.g. (2, "Mode"), (None, "SysOn").
type PendingKey = tuple[int | None, str]

POWER: PendingKey = (None, "SysOn")
# The sleep timer is asked for by the minutes left, which the bridge reports
# (the command itself is SysSleepTimer).
SLEEP_TIMER: PendingKey = (None, "SleepTimerM")

# Sending order: close zones and set the mode before powering on.
FIRST, ZONE_MODE, NORMAL, POWER_ON, POWER_OFF = range(5)


def round_centi(value: int) -> int:
    """A temperature in hundredths, as the controller takes it: in 0.5 steps
    from 15.0 to 30.0 (the same rounding as api.to_centi)."""
    return max(1500, min(3000, math.floor(value / 50 + 0.5) * 50))


def _never(*_: Any) -> bool:
    return False


@dataclass(frozen=True, kw_only=True)
class Field:
    """One setting: a system field (`zone` False) or a field of every zone."""

    name: str  # in the datagram
    zone: bool
    command: str
    # The command's value, from (zone index, wanted value).
    payload: Callable[[int | None, Any], Any]
    # Where the command goes in the sending order (lowest first).
    rank: Callable[[Any], int] = lambda _: NORMAL
    # Whether this value has to be sent before the AC is powered on (True)
    # or off (False).
    before_power: Callable[[Any, bool], bool] = _never
    # The zone's sensor has to be working for the controller to take it.
    needs_sensor: Callable[[Any], bool] = _never
    # The bridge drops it unless the zone is in one of these modes.
    needs_zone_mode: tuple[int, ...] = ()
    # Counts down by itself once set (a minute less still shows it).
    counts_down: bool = False
    # Shows long after the bridge accepts it (see SLEEP_TIMER_SETTLE).
    slow_to_show: bool = False

    @property
    def setting(self) -> bool:
        """Moved only by someone changing it (not by itself), so a change in
        it shows a change made elsewhere."""
        return not self.counts_down

    def send(self, index: int | None, value: Any) -> tuple[str, Any]:
        """The command and value that set it."""
        return self.command, self.payload(index, value)

    def shows(self, actual: Any, wanted: Any) -> bool:
        """Whether the bridge shows the value asked for. A timer starts
        counting down at once, so a minute less counts."""
        if self.counts_down and wanted and isinstance(actual, int):
            return wanted - 1 <= actual <= wanted
        return actual == wanted

    def moved(self, seen: Any, actual: Any) -> bool:
        """Whether it changed between two reads other than by itself (a
        timer ticking down a minute isn't a change)."""
        if self.counts_down and isinstance(seen, int) and isinstance(actual, int):
            return not 0 <= seen - actual <= 1
        return actual != seen


def _zone(name: str) -> Callable[[int | None, Any], dict[str, Any]]:
    return lambda index, value: {"Index": index, name: value}


def _flag(_: int | None, value: Any) -> int:
    return 1 if value else 0


def _plain(_: int | None, value: Any) -> Any:
    return value


def _closing(value: Any) -> bool:
    return value == c.ZONE_MODE_CLOSE


FIELDS = (
    Field(
        name="SysOn",
        zone=False,
        command="SysOn",
        payload=_flag,
        rank=lambda on: POWER_ON if on else POWER_OFF,
    ),
    Field(
        name="SysMode",
        zone=False,
        command="SysMode",
        payload=_plain,
        rank=lambda _: FIRST,
        before_power=lambda _, on: on,
    ),
    Field(name="SysFan", zone=False, command="SysFan", payload=_plain),
    # The datagram field is "Setpoint" but the command is "SysSetpoint".
    Field(
        name="Setpoint",
        zone=False,
        command="SysSetpoint",
        payload=lambda _, value: round_centi(value),
    ),
    Field(name="iSaveOn", zone=False, command="iSaveOn", payload=_flag),
    # Minutes (a multiple of 30, up to 720); 0 cancels the timer. Turns the
    # AC on if it's off.
    Field(
        name="SleepTimerM",
        zone=False,
        command="SysSleepTimer",
        payload=_plain,
        counts_down=True,
        slow_to_show=True,
    ),
    Field(
        name="Mode",
        zone=True,
        command="ZoneMode",
        payload=_zone("Mode"),
        rank=lambda mode: FIRST if _closing(mode) else ZONE_MODE,
        before_power=lambda mode, _: _closing(mode),
        needs_sensor=lambda mode: mode in c.ZONE_MODES_SETPOINT,
    ),
    # Only kept while the zone is in Auto (or Override): on a closed or open
    # zone the bridge switches it to Auto and drops the value, so Auto is
    # asked for with it.
    Field(
        name="Setpoint",
        zone=True,
        command="ZoneSetpoint",
        payload=lambda index, value: {"Index": index, "Setpoint": round_centi(value)},
        needs_sensor=lambda _: True,
        needs_zone_mode=c.ZONE_MODES_SETPOINT,
    ),
    Field(name="MinAir", zone=True, command="ZoneMinAir", payload=_zone("MinAir")),
    Field(name="MaxAir", zone=True, command="ZoneMaxAir", payload=_zone("MaxAir")),
)

_BY_KEY = {(f.zone, f.name): f for f in FIELDS}

# The settings a change made elsewhere (the wall controller, the app) moves.
SYSTEM_SETTINGS = tuple(f.name for f in FIELDS if not f.zone and f.setting)
ZONE_SETTINGS = tuple(f.name for f in FIELDS if f.zone and f.setting)


def of(key: PendingKey) -> Field:
    """The Field a key is a value of."""
    index, name = key
    return _BY_KEY[(index is not None, name)]


def command(key: PendingKey, value: Any) -> tuple[str, Any]:
    """The command and value that set this field, e.g.
    command((2, "Mode"), 1) == ("ZoneMode", {"Index": 2, "Mode": 1})."""
    return of(key).send(key[0], value)
