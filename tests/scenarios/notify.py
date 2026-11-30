"""Offline test: change broadcasts trigger a refresh (only from the bridge)."""

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "tests"))
sys.path.insert(0, str(_ROOT / "custom_components"))

import asyncio
import socket
import sys

import ha_stubs  # noqa: F401
from ha_stubs import ConfigEntry
from izone_local import api
from izone_local import const as c
from izone_local import coordinator as coordinator_module
from izone_local.coordinator import IZoneCoordinator, IZoneData

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  ({detail})"))
    if not cond:
        fails.append(name)


def send(data, port, src="127.0.0.1"):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((src, 0))
    s.sendto(data, ("127.0.0.1", port))
    s.close()


async def main():
    port = 47005  # a free port, so nothing else on this PC interferes
    got = []
    t = await api.async_listen_for_changes("127.0.0.1", got.append, port=port)
    check("listener opened", t is not None)
    send(b"iZoneChanged_Zones", port)
    send(b"something else", port)
    await asyncio.sleep(0.2)
    check(
        "bridge broadcast passed on; other messages ignored",
        got == ["iZoneChanged_Zones"],
        got,
    )

    # A second bridge's listener can share the port. (Which socket gets a
    # unicast datagram on a shared port differs by OS, so it isn't sent one;
    # real broadcasts reach every socket.)
    t2 = await api.async_listen_for_changes("10.9.9.9", got.append, port=port)
    check("second listener can share the port", t2 is not None)
    t.close()
    t2.close()

    other = []
    t3 = await api.async_listen_for_changes("10.9.9.9", other.append, port=port + 1)
    send(b"iZoneChanged_System", port + 1)
    await asyncio.sleep(0.2)
    check("a broadcast from another address is ignored", other == [], other)
    t3.close()

    # The coordinator refreshes on a broadcast, unless its loop is running.
    entry = ConfigEntry({"host": "x", "uid": "1"})
    co = IZoneCoordinator(None, entry, None, "1")
    calls = []

    async def refresh():
        calls.append(1)

    co.async_request_refresh = refresh
    co.notify_changed()
    await asyncio.sleep(0.05)
    check("broadcast -> refresh", calls == [1], calls)
    co._loop_task = asyncio.create_task(asyncio.sleep(1))
    co.notify_changed()
    await asyncio.sleep(0.05)
    check("no extra refresh while the reconcile loop runs", calls == [1], calls)
    co._loop_task.cancel()

    # Polling: less often while broadcasts arrive, back to normal if a change
    # shows that no broadcast announced.
    c.BROADCAST_LATE = 0.2
    fresh = IZoneCoordinator(None, entry, None, "1")
    check("polls every 15 s to start with", fresh.update_interval == c.SCAN_INTERVAL)
    check(
        "a broadcast: every 30 s",
        co.update_interval == c.SCAN_INTERVAL_BROADCASTS,
        co.update_interval,
    )

    def state(mode, temp=2000):
        return IZoneData(system={"SysOn": 1}, zones={0: {"Mode": mode, "Temp": temp}})

    co.data = state(2)
    co._check_broadcasts(state(3))  # just announced
    co.data = state(3)
    await asyncio.sleep(0.25)
    co._check_broadcasts(state(3, temp=2100))
    check(
        "only a temperature moved: nothing missed",
        co._unannounced_at is None,
    )
    co._wants[(0, "Mode")] = coordinator_module._Want(2, 0)
    co._check_broadcasts(state(2))
    co._wants.clear()
    check("our own change in progress: nothing missed", co._unannounced_at is None)
    co._check_broadcasts(state(2))
    co.data = state(2)
    check(
        "a change with no broadcast yet: noted, still every 30 s",
        co._unannounced_at is not None
        and co.update_interval == c.SCAN_INTERVAL_BROADCASTS,
    )
    co._check_broadcasts(state(2))
    check(
        "the next poll soon after: still waiting for the broadcast",
        co._unannounced_at is not None
        and co.update_interval == c.SCAN_INTERVAL_BROADCASTS,
    )
    co.notify_changed("iZoneChanged_Zones")  # arrives late
    co._check_broadcasts(state(2))
    check("the broadcast came late: nothing missed", co._unannounced_at is None)
    await asyncio.sleep(0.25)
    co._check_broadcasts(state(1))
    co.data = state(1)
    await asyncio.sleep(0.25)
    co._check_broadcasts(state(1))
    check(
        "no broadcast for a change: back to every 15 s",
        co.update_interval == c.SCAN_INTERVAL and co._unannounced_at is None,
        co.update_interval,
    )
    co._check_broadcasts(state(3))
    check("polling normally: nothing to check", co._unannounced_at is None)
    await asyncio.sleep(0.05)  # let the refreshes the broadcasts asked for run
    print("\nALL PASSED" if not fails else f"\nFAILED: {fails}")
    sys.exit(1 if fails else 0)


asyncio.run(main())
