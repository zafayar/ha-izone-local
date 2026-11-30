"""Polling coordinator for one iZone bridge, and the loop that applies changes."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import const as c
from .api import (
    FAVOURITE_COUNT,
    IZoneClient,
    IZoneCommandError,
    IZoneError,
    clean_name,
    describe_firmware_changes,
    from_centi,
)

_LOGGER = logging.getLogger(__name__)

type IZoneConfigEntry = ConfigEntry[IZoneCoordinator]

# One field of the desired state: (zone index, field name), with None as the
# index for the system datagram. E.g. (2, "Mode"), (None, "SysOn").
type PendingKey = tuple[int | None, str]

# The sleep timer is asked for by the minutes left, which the bridge reports
# (the command itself is SysSleepTimer).
SLEEP_TIMER_KEY: PendingKey = (None, "SleepTimerM")

_UNSEEN = object()  # a want's last_seen before the first sync after the request


class _ZeroedReply(IZoneError):
    """The bridge answered with placeholder data (see const.zeroed_reply)."""


@dataclass
class IZoneData:
    system: dict[str, Any]
    zones: dict[int, dict[str, Any]] = field(default_factory=dict)


def _settings(data: IZoneData) -> tuple:
    """The settings a change elsewhere moves (not temperatures, which
    change by themselves)."""
    return (
        tuple(data.system.get(f) for f in c.SYSTEM_SETTINGS),
        tuple(
            tuple(zone.get(f) for f in c.ZONE_SETTINGS)
            for _, zone in sorted(data.zones.items())
        ),
    )


@dataclass
class _Want:
    """A value the user asked for that the bridge doesn't show yet."""

    value: Any
    deadline: float
    sent_at: float | None = None
    attempts: int = 0
    # Turning the AC off because the last zone was closed: only goes ahead if,
    # on fresh data, no zone is on.
    unless_zones_on: bool = False
    # The bridge's value at the previous sync. If it moves somewhere other
    # than what we asked for, someone else (the app, the wall controller)
    # changed it, and their newer change wins.
    last_seen: Any = _UNSEEN
    # The zone's sensor has dropped out; nothing is sent until it's back.
    waiting_for_sensor: bool = False
    # How long to give a send before re-sending (None: RESEND_AFTER).
    resend_after: float | None = None

    def due_again(self, now: float) -> bool:
        """Sent, but long enough ago that it should have shown by now."""
        wait = c.RESEND_AFTER if self.resend_after is None else self.resend_after
        return self.sent_at is not None and now - self.sent_at > wait


@dataclass
class _Request:
    """One user action, waiting until all of its fields are settled."""

    keys: frozenset[PendingKey]
    done: asyncio.Future[None]
    errors: list[str] = field(default_factory=list)


class IZoneCoordinator(DataUpdateCoordinator[IZoneData]):
    """Polls the bridge, and reconciles it with the state the user asked for.

    An action records its desired values here. Entities show them at once,
    with a status ("sending (1 of 2)", "confirming"...), while one background
    loop repeats: sync the affected datagrams, drop what the bridge now shows,
    and send the next missing command in a safe order. A command the bridge
    accepts but doesn't apply is re-sent; after MAX_ATTEMPTS, or
    PENDING_TIMEOUT, the change fails and the bridge's value is shown again.
    """

    config_entry: IZoneConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IZoneConfigEntry,
        client: IZoneClient,
        uid: str,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{c.DOMAIN} {uid}",
            update_interval=c.SCAN_INTERVAL,
        )
        self.client = client
        self.uid = uid
        self._wants: dict[PendingKey, _Want] = {}
        self._requests: list[_Request] = []
        self._failed: dict[PendingKey, float] = {}  # key -> show "failed" until
        self._clear_handle: asyncio.TimerHandle | None = None
        self._loop_task: asyncio.Task | None = None
        self._failures: deque[float] = deque(maxlen=64)  # monotonic times
        self._zeroed_since: float | None = None  # first of a run of zeroed replies
        # {module: version}, read every FIRMWARE_INTERVAL; empty until read.
        self.firmware: dict[str, str] = {}
        self._firmware_due = 0.0
        self.ac_device_id: str | None = None  # set once the device exists
        self._filter_notified = False  # raised for the current filter warning
        # The favourites saved on the controller, by slot (0-8): read at
        # setup, then again after the bridge broadcasts a change.
        self.favourites: dict[int, dict[str, Any]] = {}
        self._favourites_read: float | None = None  # when, monotonic
        self._favourites_handle: asyncio.TimerHandle | None = None
        # Change broadcasts: when the last arrived, and since when a poll has
        # found a change none announced (see _check_broadcasts).
        self._broadcast_at: float | None = None
        self._unannounced_at: float | None = None

    @property
    def hub_firmware(self) -> str | None:
        """The hub's firmware version, if known."""
        for module, version in self.firmware.items():
            if c.firmware_label(module)[1] == "hub":
                return version
        return None

    async def _async_update_data(self) -> IZoneData:
        try:
            _, system = await self.client.get_system()
            zones: dict[int, dict[str, Any]] = {}
            for index in range(int(system.get("NoOfZones", 0))):
                zones[index] = await self.client.get_zone(index)
            self._check_reply(system, zones.values())
        except _ZeroedReply as err:
            return self._keep_last_data(err)
        except IZoneError as err:
            self._failures.append(time.monotonic())
            raise UpdateFailed(
                translation_domain=c.DOMAIN,
                translation_key="read_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        data = IZoneData(system=system, zones=zones)
        self._check_broadcasts(data)
        if self.data is not None and set(zones) != set(self.data.zones):
            # Entities and devices are made per zone at setup.
            _LOGGER.info("The bridge reports different zones now; reloading")
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        self._settle(data)
        self._start_loop()  # e.g. a zone's sensor came back
        await self._refresh_firmware()
        self._update_filter_notification(system)
        return data

    def _check_broadcasts(self, data: IZoneData) -> None:
        """Back to the normal poll if broadcasts stop arriving: a setting
        changed elsewhere, and no broadcast came within BROADCAST_LATE (it
        can arrive after the poll that finds the change)."""
        if self.update_interval != c.SCAN_INTERVAL_BROADCASTS:
            return
        now = time.monotonic()
        broadcast = self._broadcast_at or 0.0
        if self._unannounced_at is not None:
            if broadcast >= self._unannounced_at:
                self._unannounced_at = None  # it came late
            elif now - self._unannounced_at >= c.BROADCAST_LATE:
                _LOGGER.info(
                    "A change showed with no broadcast from the bridge; "
                    "polling every %s s again",
                    c.SCAN_INTERVAL.total_seconds(),
                )
                self.update_interval = c.SCAN_INTERVAL
                self._unannounced_at = None
                return
        if (
            self.data is not None
            and not self._wants  # our own changes are read by the loop
            and now - broadcast > c.BROADCAST_LATE
            and _settings(data) != _settings(self.data)
        ):
            self._unannounced_at = self._unannounced_at or now

    # Notifications -------------------------------------------------------

    @property
    def notifications_enabled(self) -> bool:
        return self.config_entry.options.get(
            c.CONF_NOTIFICATIONS, c.DEFAULT_NOTIFICATIONS
        )

    def _notification_id(self, kind: str) -> str:
        return f"{c.DOMAIN}_{self.uid}_{kind}"

    def _notify(self, kind: str, title: str, message: str) -> None:
        if self.notifications_enabled:
            persistent_notification.async_create(
                self.hass,
                message,
                title=title,
                notification_id=self._notification_id(kind),
            )

    def dismiss_notifications(self) -> None:
        """Remove this bridge's notifications (the option was turned off)."""
        for kind in ("filter", "firmware"):
            persistent_notification.async_dismiss(
                self.hass, self._notification_id(kind)
            )

    def _update_filter_notification(self, system: dict[str, Any]) -> None:
        """Notify once per filter warning (a dismissed notification isn't
        raised again every poll), and clear it when the warning goes."""
        due = c.filter_due(system)
        if due and not self._filter_notified:
            months = system.get("FilterWarn")
            every = f" (its reminder is set to every {months} months)" if months else ""
            self._notify(
                "filter",
                "iZone: filter due for a clean",
                f"The iZone controller says the return-air filter is due a clean{every}. "
                "It's a reminder timer, not a measurement. After cleaning, reset it "
                "on the wall controller or in the iZone app; this notification then "
                "clears itself.",
            )
        elif not due and self._filter_notified:
            persistent_notification.async_dismiss(
                self.hass, self._notification_id("filter")
            )
        self._filter_notified = due

    async def _refresh_firmware(self) -> None:
        """Re-read the firmware list when it's due. Never fails the poll."""
        now = time.monotonic()
        if now < self._firmware_due:
            return
        try:
            firmware = await self.client.get_firmware()
        except IZoneError as err:
            _LOGGER.debug("Firmware read failed, trying again later: %s", err)
            self._firmware_due = now + c.FIRMWARE_RETRY
            return
        self._firmware_due = now + c.FIRMWARE_INTERVAL
        if firmware == self.firmware:
            return
        if self.firmware:
            _LOGGER.info("iZone firmware changed: %s -> %s", self.firmware, firmware)
            if set(firmware) != set(self.firmware):
                # A module was added or removed: its sensor is made at setup.
                self.hass.config_entries.async_schedule_reload(
                    self.config_entry.entry_id
                )
            changes = describe_firmware_changes(self.firmware, firmware)
            self._notify(
                "firmware",
                "iZone firmware updated",
                "\n".join(f"- {line}" for line in changes),
            )
        self.firmware = firmware
        if self.ac_device_id and self.hub_firmware:
            dr.async_get(self.hass).async_update_device(
                self.ac_device_id, sw_version=self.hub_firmware
            )

    def _check_reply(self, system: dict[str, Any], zones: Iterable[dict]) -> None:
        """Raise _ZeroedReply for placeholder data, so it's never compared
        with the desired state (a zeroed zone would look like a change made
        elsewhere, and the AC like it was turned off)."""
        if c.zeroed_reply(system, zones):
            raise _ZeroedReply("Bridge answered with zeroed data")
        self._zeroed_since = None

    def _keep_last_data(self, err: _ZeroedReply) -> IZoneData:
        """Ride out zeroed replies with the last good state, for ZEROED_GRACE."""
        now = time.monotonic()
        if self._zeroed_since is None:
            self._zeroed_since = now
            _LOGGER.debug("%s; keeping the last state", err)
        if self.data is None or now - self._zeroed_since > c.ZEROED_GRACE:
            self._failures.append(now)
            raise UpdateFailed(
                translation_domain=c.DOMAIN,
                translation_key="zeroed_data",
                translation_placeholders={
                    "seconds": str(round(now - self._zeroed_since))
                },
            ) from err
        return self.data

    # Desired state -------------------------------------------------------

    async def async_request(
        self,
        changes: dict[PendingKey, Any],
        *,
        ac_off_unless_zones_on: bool = False,
        prelude: Callable[[], Coroutine[Any, Any, None]] | None = None,
        wait: bool = True,
    ) -> None:
        """Show `changes` now, then wait until the bridge shows them too.

        With `ac_off_unless_zones_on`, a request to turn the AC off is dropped
        (without error) if a zone turns out to be on when the bridge is read.
        `prelude` is one command that should produce all the changes (e.g.
        running a favourite); they then count as sent once, and only what's
        still missing after FAVOURITE_SETTLE is sent one by one.
        With `wait` False this returns once the prelude is accepted, and the
        rest carries on in the background (problems are logged).
        Raises IZoneCommandError if any change could not be applied.
        """
        if not changes:
            return
        changes = self._with_auto(changes)
        deadline = time.monotonic() + c.PENDING_TIMEOUT
        for key, value in changes.items():
            self._wants[key] = _Want(
                value, deadline, unless_zones_on=ac_off_unless_zones_on
            )
            self._failed.pop(key, None)
        request = _Request(
            frozenset(changes), asyncio.get_running_loop().create_future()
        )
        self._requests.append(request)
        self.async_update_listeners()
        if prelude is not None:
            await self._send_prelude(prelude, changes)
        self._start_loop()
        if wait:
            await request.done
        else:
            # Errors were logged by _fail; mark the result as seen.
            request.done.add_done_callback(lambda f: f.cancelled() or f.exception())

    async def _send_prelude(
        self,
        prelude: Callable[[], Coroutine[Any, Any, None]],
        changes: dict[PendingKey, Any],
    ) -> None:
        wants = [self._wants[k] for k in changes if k in self._wants]
        now = time.monotonic()
        for want in wants:
            want.sent_at, want.attempts = now, 1
            want.resend_after = c.FAVOURITE_SETTLE
            settle = now + c.FAVOURITE_SETTLE + c.PENDING_TIMEOUT
            want.deadline = max(want.deadline, settle)
        self.async_update_listeners()
        try:
            await prelude()
        except IZoneError as err:
            _LOGGER.info("%s; applying the changes one by one instead", err)
            for want in wants:
                want.sent_at, want.attempts, want.resend_after = None, 0, None

    def favourite_changes(
        self, favourite: dict[str, Any]
    ) -> tuple[dict[PendingKey, Any], bool]:
        """The state a favourite produces, and whether the controller can
        apply it as a whole: it refuses a favourite that needs a zone whose
        sensor is out, so that one has to be applied zone by zone."""
        changes: dict[PendingKey, Any] = {}
        if favourite.get("Mode") in range(c.MODE_COOL, c.MODE_AUTO + 1):
            changes[(None, "SysMode")] = favourite["Mode"]
        if favourite.get("Fan") in range(c.FAN_LOW, c.FAN_TOP + 1):
            changes[(None, "SysFan")] = favourite["Fan"]
        targets = favourite.get("Zones") or []
        whole, any_on = True, False
        for index, zone in self.data.zones.items():
            if index >= len(targets) or zone.get("Bypass"):
                continue
            if zone.get("ZoneType") == c.ZONE_TYPE_CONSTANT:
                continue  # the controller runs constant zones itself
            mode = targets[index].get("Mode")
            if mode not in (c.ZONE_MODE_OPEN, c.ZONE_MODE_CLOSE, c.ZONE_MODE_AUTO):
                continue  # left alone by this favourite
            changes[(index, "Mode")] = mode
            any_on = any_on or mode != c.ZONE_MODE_CLOSE
            if mode == c.ZONE_MODE_AUTO:
                # A favourite always stores a setpoint; if one is missing,
                # the zone keeps its own.
                if (setpoint := targets[index].get("Setpoint")) is not None:
                    changes[(index, "Setpoint")] = setpoint
                whole = whole and not c.sensor_faulted(zone)
        if any_on:
            changes[(None, "SysOn")] = 1  # the controller turns the AC on
        return changes, whole

    def _with_auto(self, changes: dict[PendingKey, Any]) -> dict[PendingKey, Any]:
        """Add Auto for each zone given a setpoint while in another mode: the
        bridge only keeps a setpoint on a zone in Auto (or Override)."""
        added = {
            (index, "Mode"): c.ZONE_MODE_AUTO
            for index, name in changes
            if index is not None
            and name == "Setpoint"
            and (index, "Mode") not in changes
            and self.zone_view(index).get("Mode") not in c.ZONE_MODES_SETPOINT
        }
        return changes | added

    def system_view(self) -> dict[str, Any]:
        """The system datagram with the desired values applied."""
        return self._view(None, self.data.system)

    def zone_view(self, index: int) -> dict[str, Any]:
        """One zone's datagram with the desired values applied."""
        return self._view(index, self.data.zones.get(index, {}))

    def _view(self, index: int | None, raw: dict[str, Any]) -> dict[str, Any]:
        overlay = {f: w.value for (i, f), w in self._wants.items() if i == index}
        return {**raw, **overlay} if overlay else raw

    def status(self, match: Callable[[PendingKey], bool]) -> str:
        """Progress of the changes touching the fields `match` selects: those
        of open requests, plus any still being applied (e.g. after a sensor
        came back)."""
        keys = {
            key
            for r in self._requests
            if not r.done.done()
            for key in r.keys
            if match(key)
        } | {k for k, w in self._wants.items() if match(k) and not w.waiting_for_sensor}
        if not keys:
            now = time.monotonic()
            if any(match(k) and w.waiting_for_sensor for k, w in self._wants.items()):
                return c.STATUS_WAITING_SENSOR
            failed = any(match(k) and now < t for k, t in self._failed.items())
            return c.STATUS_FAILED if failed else c.STATUS_READY
        open_keys = [k for k in keys if k in self._wants]
        sent = sum(1 for k in keys if k not in self._wants or self._wants[k].sent_at)
        if all(self._wants[k].sent_at for k in open_keys):
            return c.STATUS_CONFIRMING
        if not sent:
            return c.STATUS_QUEUED
        return f"{c.STATUS_SENDING} ({sent} of {len(keys)})"

    # Health and diagnostics ---------------------------------------------

    @property
    def recent_failures(self) -> int:
        """Failed changes and reads within FAILURE_WINDOW."""
        since = time.monotonic() - c.FAILURE_WINDOW
        while self._failures and self._failures[0] < since:
            self._failures.popleft()
        return len(self._failures)

    @property
    def bridge_problem(self) -> bool:
        """Failing often enough that something needs attention (e.g. a
        power cycle of the bridge from an automation)."""
        return self.recent_failures >= c.FAILURE_THRESHOLD

    def pending_for_diagnostics(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        return [
            {
                "where": self._describe(key),
                "field": key[1],
                "value": want.value,
                "attempts": want.attempts,
                "sent_seconds_ago": (
                    round(now - want.sent_at, 1) if want.sent_at else None
                ),
                "waiting_for_sensor": want.waiting_for_sensor,
            }
            for key, want in self._wants.items()
        ]

    def notify_changed(self, message: str = "") -> None:
        """The bridge broadcast that something changed: read it soon.

        Ignored while the reconcile loop runs, since it's reading anyway. The
        refresh is debounced, so a burst of broadcasts costs one read.
        """
        self._broadcast_at = time.monotonic()
        if self.update_interval != c.SCAN_INTERVAL_BROADCASTS:
            _LOGGER.debug("Change broadcasts arrive; polling less often")
            self.update_interval = c.SCAN_INTERVAL_BROADCASTS
        if message.endswith("_Schedules"):
            self._schedule_favourites()
        if self._loop_task is not None and not self._loop_task.done():
            return
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), f"{c.DOMAIN} notified {self.uid}"
        )

    # Favourites ----------------------------------------------------------

    async def async_read_favourites(self) -> None:
        """Read every favourite. A slot that can't be read keeps what was
        read before; one named or cleared since reloads the entry, since
        there's a scene per named favourite."""
        named = self._named_favourites() if self._favourites_read else None
        for index in range(FAVOURITE_COUNT):
            try:
                self.favourites[index] = await self.client.get_favourite(index)
            except IZoneError as err:
                _LOGGER.debug("Can't read favourite %d: %s", index + 1, err)
        self._favourites_read = time.monotonic()
        if named is not None and self._named_favourites() != named:
            _LOGGER.info("A favourite was named or cleared; reloading")
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        self.async_update_listeners()

    def _named_favourites(self) -> set[int]:
        return {i for i, f in self.favourites.items() if clean_name(f.get("Name"))}

    def _schedule_favourites(self) -> None:
        """Re-read the favourites once a burst of broadcasts has settled, and
        not within FAVOURITE_REFRESH_MIN of the last read."""
        if self._favourites_handle is not None:
            return  # already due
        now = time.monotonic()
        last = self._favourites_read or now - c.FAVOURITE_REFRESH_MIN
        delay = max(c.FAVOURITE_REFRESH_DELAY, last + c.FAVOURITE_REFRESH_MIN - now)
        self._favourites_handle = asyncio.get_running_loop().call_later(
            delay, self._start_favourites_read
        )

    def _start_favourites_read(self) -> None:
        self._favourites_handle = None
        if self._loop_task is not None and not self._loop_task.done():
            # Changes are being applied; don't hold up their commands.
            self._schedule_favourites()
            return
        self.config_entry.async_create_background_task(
            self.hass, self.async_read_favourites(), f"{c.DOMAIN} favourites {self.uid}"
        )

    # The reconcile loop --------------------------------------------------

    def _has_work(self) -> bool:
        """Changes to send or confirm. One waiting for a sensor isn't work:
        the regular poll watches for the sensor and restarts the loop."""
        return any(not w.waiting_for_sensor for w in self._wants.values())

    def _start_loop(self) -> None:
        if self._has_work() and (self._loop_task is None or self._loop_task.done()):
            self._loop_task = self.config_entry.async_create_background_task(
                self.hass, self._reconcile(), f"{c.DOMAIN} reconcile {self.uid}"
            )

    async def _reconcile(self) -> None:
        try:
            while self._has_work():
                try:
                    await self._sync()
                except IZoneError as err:
                    _LOGGER.debug("Sync failed, will retry: %s", err)
                    if not isinstance(err, _ZeroedReply):
                        self._failures.append(time.monotonic())
                    self._settle(None)  # still let deadlines expire
                if not self._has_work():
                    break
                step = self._next_step()
                wait = self.client.command_ready_in()
                if step is not None and wait <= 0:
                    await self._send(*step)
                    continue
                await asyncio.sleep(
                    min(wait, c.CONFIRM_INTERVAL) if step else c.CONFIRM_INTERVAL
                )
        finally:
            self._settle(None)
            self.async_update_listeners()

    async def _sync(self) -> None:
        """Read the system and the zones that have pending changes."""
        zones = {i for i, _ in self._wants if i is not None}
        off = self._wants.get((None, "SysOn"))
        if off and off.unless_zones_on and not off.sent_at:
            # Whether the AC goes off depends on every zone: read them all.
            zones = set(self.data.zones)
        _, system = await self.client.get_system()
        data = IZoneData(system=system, zones=dict(self.data.zones))
        for index in sorted(zones):
            data.zones[index] = await self.client.get_zone(index)
        self._check_reply(system, (data.zones[i] for i in zones))
        self._settle(data)
        self.async_set_updated_data(data)

    def _settle(self, data: IZoneData | None) -> None:
        """Drop the wants the bridge now shows; fail the hopeless ones."""
        data = data or self.data
        now = time.monotonic()
        for key, want in list(self._wants.items()):
            actual = self._raw(data, key)
            if self._shows(key, actual, want.value):
                del self._wants[key]
                continue
            if self._sensor_wait(data, key, want, now):
                continue
            seen, want.last_seen = want.last_seen, actual
            if seen is not _UNSEEN and self._moved(key, seen, actual):
                del self._wants[key]
                _LOGGER.info(
                    "%s was changed elsewhere to %r while %r was being applied; "
                    "keeping the newer change",
                    self._describe(key),
                    actual,
                    want.value,
                )
                continue
            if now > want.deadline:
                self._fail(key, "no response from the bridge")
            elif want.attempts >= c.MAX_ATTEMPTS and want.due_again(now):
                self._fail(key, "the bridge accepted it but didn't apply it")
        # The AC only goes off if no zone is on, judged on fresh data (and
        # changes still on their way): a zone opened from the wall controller
        # in the meantime keeps it on.
        off = self._wants.get((None, "SysOn"))
        if (
            off
            and off.value == 0
            and off.unless_zones_on
            and not off.sent_at
            and any(c.zone_is_on(self._view(i, z)) for i, z in data.zones.items())
        ):
            del self._wants[(None, "SysOn")]
        active = {k for k, w in self._wants.items() if not w.waiting_for_sensor}
        for request in self._requests:
            if not request.done.done() and not request.keys & active:
                if request.errors:
                    request.done.set_exception(
                        IZoneCommandError("; ".join(request.errors))
                    )
                else:
                    request.done.set_result(None)
        self._requests = [r for r in self._requests if not r.done.done()]

    @staticmethod
    def _shows(key: PendingKey, actual: Any, wanted: Any) -> bool:
        """Whether the bridge shows the value asked for. The sleep timer
        starts counting down at once, so a minute less counts."""
        if key == SLEEP_TIMER_KEY and wanted and isinstance(actual, int):
            return wanted - 1 <= actual <= wanted
        return actual == wanted

    @staticmethod
    def _moved(key: PendingKey, seen: Any, actual: Any) -> bool:
        """Whether a field changed between syncs other than by itself: a
        running sleep timer ticking down a minute isn't a change."""
        if key == SLEEP_TIMER_KEY and isinstance(seen, int) and isinstance(actual, int):
            return not 0 <= seen - actual <= 1
        return actual != seen

    def _sensor_wait(
        self, data: IZoneData, key: PendingKey, want: _Want, now: float
    ) -> bool:
        """Hold a change that needs a zone's sensor while the sensor is out.

        Returns True while it's held: nothing is sent, and it isn't judged,
        because the controller reports the zone as closed until it recovers.
        """
        index, name = key
        zone = data.zones.get(index) if index is not None else None
        needs_sensor = name == "Setpoint" or (
            name == "Mode" and want.value in c.ZONE_MODES_SETPOINT
        )
        if zone is not None and needs_sensor and c.sensor_faulted(zone):
            if not want.waiting_for_sensor:
                _LOGGER.warning(
                    "%s: the zone's sensor isn't responding; %s=%r will be applied "
                    "when it's back",
                    self._describe(key),
                    name,
                    want.value,
                )
                want.waiting_for_sensor = True
                want.deadline = max(want.deadline, now + c.SENSOR_WAIT)
            want.last_seen, want.sent_at, want.attempts = _UNSEEN, None, 0
            return True
        if want.waiting_for_sensor:
            _LOGGER.info("%s: the zone's sensor is back", self._describe(key))
            want.waiting_for_sensor = False
            want.deadline = now + c.PENDING_TIMEOUT
        return False

    def _clear_failed(self) -> None:
        now = time.monotonic()
        self._failed = {k: t for k, t in self._failed.items() if t > now}
        self.async_update_listeners()
        self._schedule_clear()

    def _schedule_clear(self) -> None:
        """One timer, for the next "failed" status to clear. A timer, not the
        loop: a lingering loop would look busy to the next request."""
        self._cancel_clear()
        if self._failed:
            delay = max(0.0, min(self._failed.values()) - time.monotonic())
            self._clear_handle = asyncio.get_running_loop().call_later(
                delay, self._clear_failed
            )

    async def async_shutdown(self) -> None:
        """The entry is unloading: stop the timers too."""
        self._cancel_clear()
        if self._favourites_handle is not None:
            self._favourites_handle.cancel()
            self._favourites_handle = None
        await super().async_shutdown()

    def _cancel_clear(self) -> None:
        if self._clear_handle is not None:
            self._clear_handle.cancel()
            self._clear_handle = None

    def _describe(self, key: PendingKey) -> str:
        index, _ = key
        if index is None:
            return "AC"
        return c.zone_name(self.data.zones.get(index, {}), index)

    def _fail(self, key: PendingKey, reason: str) -> None:
        want = self._wants.pop(key)
        message = f"{self._describe(key)} {key[1]}={want.value}: {reason}"
        _LOGGER.warning("Change not applied: %s", message)
        self._failures.append(time.monotonic())
        self._failed[key] = time.monotonic() + c.FAILED_SHOW
        self._schedule_clear()
        for request in self._requests:
            if key in request.keys:
                request.errors.append(message)

    def _next_step(self) -> tuple[PendingKey, _Want] | None:
        """The next command to send, in a safe order, or None to wait."""
        now = time.monotonic()
        ready = []
        for key, want in list(self._wants.items()):
            if want.waiting_for_sensor:
                continue
            due = want.sent_at is None or (
                want.due_again(now) and want.attempts < c.MAX_ATTEMPTS
            )
            if due and not self._blocked(key, want):
                ready.append((self._order(key, want.value), key, want))
        if not ready:
            return None
        ready.sort(key=lambda r: r[0])  # stable: same order keeps request order
        _, key, want = ready[0]
        return key, want

    @staticmethod
    def _order(key: PendingKey, value: Any) -> int:
        _, name = key
        if (name == "Mode" and value == c.ZONE_MODE_CLOSE) or name == "SysMode":
            return 0  # close zones and set the mode before powering on
        if name == "Mode":
            return 1
        if name == "SysOn":
            return 3 if value else 4
        return 2

    def _blocked(self, key: PendingKey, want: _Want) -> bool:
        index, name = key
        if name == "Setpoint" and index is not None:
            # The bridge drops a setpoint unless the zone is already in Auto
            # (async_request asks for Auto with it).
            return self.data.zones.get(index, {}).get("Mode") not in (
                c.ZONE_MODES_SETPOINT
            )
        if name == "SysOn":
            # Power changes go after zone closes (and, for on, the mode).
            return any(
                w.sent_at is None
                and (
                    (n == "Mode" and w.value == c.ZONE_MODE_CLOSE)
                    or (n == "SysMode" and want.value)
                )
                for (_, n), w in self._wants.items()
            )
        return False

    async def _send(self, key: PendingKey, want: _Want) -> None:
        want.sent_at = time.monotonic()
        want.attempts += 1
        # Sent on its own now: normal timing, except for the slow timer.
        want.resend_after = c.SLEEP_TIMER_SETTLE if key == SLEEP_TIMER_KEY else None
        self.async_update_listeners()
        try:
            await self._command(key, want.value)()
        except IZoneError as err:
            if key in self._wants:
                self._fail(key, str(err))
                self._settle(None)

    def _command(self, key: PendingKey, value: Any) -> Callable[[], Awaitable[None]]:
        client = self.client
        index, name = key
        if index is not None:
            return {
                "Mode": lambda: client.set_zone_mode(index, value),
                "Setpoint": lambda: client.set_zone_setpoint(index, from_centi(value)),
                "MinAir": lambda: client.set_zone_min_air(index, value),
                "MaxAir": lambda: client.set_zone_max_air(index, value),
            }[name]
        return {
            "SysOn": lambda: client.set_power(bool(value)),
            "SysMode": lambda: client.set_mode(value),
            "SysFan": lambda: client.set_fan(value),
            "Setpoint": lambda: client.set_setpoint(from_centi(value)),
            "iSaveOn": lambda: client.set_isave(bool(value)),
            "SleepTimerM": lambda: client.set_sleep_timer(value),
        }[name]

    @staticmethod
    def _raw(data: IZoneData, key: PendingKey) -> Any:
        index, name = key
        return (data.system if index is None else data.zones.get(index, {})).get(name)
