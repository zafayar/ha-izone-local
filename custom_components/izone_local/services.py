"""The integration's actions: izone_local.update_favourite."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import service

from . import const as c

SERVICE_UPDATE_FAVOURITE = "update_favourite"

MODE_NAMES = {
    c.MODE_COOL: "cool",
    c.MODE_HEAT: "heat",
    c.MODE_VENT: "vent",
    c.MODE_DRY: "dry",
    c.MODE_AUTO: "auto",
}
FAN_NAMES = {
    c.FAN_LOW: "low",
    c.FAN_MED: "medium",
    c.FAN_HIGH: "high",
    c.FAN_AUTO: "auto",
    c.FAN_TOP: "top",
}
ZONE_MODE_NAMES = {
    c.ZONE_MODE_OPEN: "open",
    c.ZONE_MODE_CLOSE: "close",
    c.ZONE_MODE_AUTO: "auto",
}

# "unchanged" (0) is how a favourite leaves the AC's mode or fan alone, as
# favourites made in the app usually do.
UNCHANGED = "unchanged"
ZONE_MODE_CHOICES = {name: mode for mode, name in ZONE_MODE_NAMES.items()}
FAN_CHOICES = {UNCHANGED: 0} | {name: fan for fan, name in FAN_NAMES.items()}
MODE_CHOICES = {UNCHANGED: 0} | {name: mode for mode, name in MODE_NAMES.items()}

UPDATE_FAVOURITE_SCHEMA = {
    vol.Optional("zone"): vol.Coerce(str),
    vol.Optional("zone_mode"): vol.In(list(ZONE_MODE_CHOICES)),
    vol.Optional("temperature"): vol.All(
        vol.Coerce(float), vol.Range(min=c.MIN_TEMP, max=c.MAX_TEMP)
    ),
    vol.Optional("fan"): vol.In(list(FAN_CHOICES)),
    vol.Optional("mode"): vol.In(list(MODE_CHOICES)),
}

# Registering an entity action when the integration loads (rather than with
# each config entry) needs Home Assistant 2025.10. Before that, the scene
# platform registers it as it sets up.
REGISTER_ON_LOAD = hasattr(service, "async_register_platform_entity_service")


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions, once, when the integration loads."""
    if REGISTER_ON_LOAD:
        service.async_register_platform_entity_service(
            hass,
            c.DOMAIN,
            SERVICE_UPDATE_FAVOURITE,
            entity_domain=Platform.SCENE,
            schema=UPDATE_FAVOURITE_SCHEMA,
            func="async_update_favourite",
        )
