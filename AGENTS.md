# AGENTS.md — iZone Local (API v2)

Notes for AI coding agents and contributors working on this repository.

## Project

A Home Assistant custom integration (`custom_components/izone_local`) that
controls iZone ducted air conditioning over the LAN with the iZone local
API v2. It's installed through the Home Assistant Marketplace or HACS.

- `api.py`: the HTTP/UDP client for the bridge (discovery, queries,
  commands, change broadcasts).
- `coordinator.py`: polling, plus the reconcile loop. Entities record the
  state they want, the loop sends commands in a safe order, re-sends what
  the bridge drops, and reports each change's progress (`status`).
- The platform modules (`climate`, `sensor`, `binary_sensor`, `select`,
  `number`, `switch`, `scene`) are thin views over the coordinator.

## Rules

- Never print or commit the bridge's `Pass` or `LockCode`, the hub's serial
  number or the bridge ID.
- Facts about the bridge's behaviour come from measurements (`tests/live/`)
  or the published API. Don't guess them; say what's unknown.
- Before calling a change done: `python -m unittest discover -s tests`, then
  `ruff check` and `ruff format --check` on `custom_components tests`. Also
  run the coverage run from `.github/workflows/ci.yml`, which must stay at
  100% of lines and branches.
- Commits use Conventional Commits, one logical change each, with no
  co-author lines.
- Pushes, releases and other outward actions need the owner's go-ahead.
- To release, set `version` in `manifest.json` and tag the release with
  the same version.

---

## Code review, 30 November 2026

A full read of the integration (16 modules, about 3,300 lines) for bugs,
simplifications and enhancements. The plan at the end is done: items 1–14
are in, each in its own commit; 15 was left as noted.

Measured on the live bridge for items 12 and 13: after any change (a
favourite edit, a zone's airflow), the bridge broadcasts
`iZoneChanged_System`, `_Zones` and `_Schedules` together, 5–14 s later.
So `_Schedules` doesn't single out favourites, and the favourites are
re-read at most every 5 minutes.

### Fixes (small, behaviour visible to users)

1. **The sleep timer's minutes disagree while the AC is off.** With the AC
   off, the **Sleep timer left** sensor shows 0, because turning the AC
   off ends the timer. The select's `minutes_left` attribute
   (`select.py`) and the AC climate entity's `sleep_timer` attribute
   (`climate.py:177`) still show the bridge's stale `SleepTimerM`.
2. **Log and error messages can carry the firmware's name padding.**
   `IZoneCoordinator._describe` (`coordinator.py:598`) uses the raw zone
   `Name`. Everywhere else uses `zone_name()`, which strips the NUL and
   0xFF padding.
3. **A stale docstring in `number.py`.** It says there's no sleep-timer
   setting because setting 0 doesn't cancel the timer. The select, the API
   notes and the tests all treat 0 as cancel, and the sleep timer is a
   select now, so the paragraph is wrong and out of place.

### Robustness

4. **A favourite zone in Auto with no stored `Setpoint`** gives a pending
   setpoint of `None` (`coordinator.py:357`). Sending it raises a
   `TypeError` in `to_centi`, and `_send` only catches `IZoneError`, so the
   reconcile loop dies and restarts with every poll until the 30 s
   deadline fails the change. The bridge always sends 14 zones with
   setpoints, so this is unlikely, but the fix is cheap: skip the setpoint
   when it's missing.
5. **The "failed" timer outlives an unload.** `_fail` schedules
   `_clear_failed` with `call_later` (`coordinator.py:612`), which isn't
   cancelled when the entry unloads. It's harmless (it only updates
   listeners), but the handle can be cancelled through
   `entry.async_on_unload`.

### Simplifications (no behaviour change)

6. **"A setpoint needs the zone in Auto" is in three places:**
   `IZoneSystemClimate._temperature_changes` (`climate.py:236`),
   `IZoneZoneClimate.async_set_temperature` (`climate.py:369`) and
   `IZoneCoordinator._blocked` (`coordinator.py:646`). `_blocked` also adds
   a pending change from inside what reads like a check. The plan is one
   coordinator helper, `setpoint_changes(index, value)`, that both climate
   entities call. `_blocked` then only blocks.
7. **The `status`/`pending` attributes are repeated** in four entities
   (both climates, the select and the switch). They can move to
   `IZoneEntity` as one helper that the entities merge into their
   attributes.
8. **The same tests on bridge data are written more than once:**
   - "filter due" (`coordinator.py:194`, `binary_sensor.py:38`);
   - "zone has a sensor" (`sensor.py:154`, `binary_sensor.py:80`);
   - `clean_name(...) or f"Zone {n}"`, which is `zone_name()`
     (`scene.py:115`, `scene.py:199`, `scene.py:244`);
   - `"iZoneV2" in b.capabilities`, which is `DiscoveredBridge.supports_v2`
     (`config_flow.py:68`).

   Each becomes one helper in `const.py`, or uses the existing one.
9. **The AC's `DeviceInfo` is built twice**, in `entity.py:34` and
   `__init__.py:59`. The plan is one helper, so the device's name, brand
   and model can't drift apart.
10. **The config flow probes a bridge twice.** `async_step_reconfigure` and
    `_async_create` both connect, read the system and turn errors into
    `cannot_connect` (`config_flow.py:135` and `:158`). One
    `_async_probe(host)` can serve both.
11. **The favourite mode and fan names use bare numbers**
    (`services.py:14-16`) rather than the `MODE_*`, `FAN_*` and
    `ZONE_MODE_*` constants in `const.py`.

### Enhancements (worth discussing first)

12. **Favourites go stale until a reload.** The scenes read the favourites
    once at setup (`scene.py:60`), so a favourite renamed or edited in the
    iZone app shows its old name and attributes. The bridge broadcasts
    `iZoneChanged_Schedules` when favourites change, but `notify_changed`
    ignores what the message says. The plan: on that broadcast, re-read
    the favourites and update the scenes' attributes. A new or renamed
    slot would still need a reload to add or rename an entity.
13. **Poll less when broadcasts arrive.** Every 15 s the poll makes 1 + N
    HTTP requests (the system, then each zone), to a device that copes
    badly with load. When change broadcasts are reaching Home Assistant,
    the poll is only a backstop and could run less often, for example
    every 60 s. It would go back to 15 s if no broadcast has been heard
    for a while.
14. **Check the input before reading from the bridge.** `update_favourite`
    reads the favourite (`scene.py:186`) before it checks the zone name,
    zone type and fan speed. Checking first gives a quicker error and
    saves a bridge request.
15. **`status()` runs three times per state write** (the icon, the
    `status` attribute and `pending`). Each run scans the pending changes.
    The cost is small with this many entities, so this is noted but not
    planned.

### Plan

Each step is a separate commit, and the tests, ruff and 100% coverage are
run after each one. Nothing is pushed without the owner's go-ahead.

1. **Fixes 1–3:** one `fix:` commit each, each with a scenario check
   (e.g. `minutes_left` is 0 with the AC off).
2. **Robustness 4–5:** one `fix:` commit, with a scenario check for a
   favourite zone with no setpoint.
3. **Simplifications 6–11:** `refactor:` commits, one per item. The
   existing scenarios must pass unchanged, which shows the behaviour
   didn't change.
4. **Enhancements 12–14:** only after the owner agrees. Item 12 first,
   since it's visible to users, and only once the broadcast is measured on
   the live bridge (when does `iZoneChanged_Schedules` arrive after an
   edit in the app?). Item 13 changes how often the bridge is read, so it
   needs a live check that changes made at the wall controller still show
   promptly.
5. Update the README where behaviour changes (items 1, 12 and 13), then
   release once the owner says so.
