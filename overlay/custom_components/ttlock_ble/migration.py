"""One-time migration from ttlock_user_manager into ttlock_ble (DRAFT).

Run from ttlock_ble async_setup_entry before platforms forward.
Idempotent and non-destructive:
1. If a ttlock_user_manager entry exists and this entry has no
   user_managers option for that MAC yet, copy {lock_mac,
   admin_passcode} into ttlock_ble entry options. The old entry is
   NOT removed here; Laz deletes it (and the folder) after verifying,
   which is also the rollback path.
2. Managed-users store: untouched (same Store key).
3. Entity registry: move the managed-users sensor's platform
   ttlock_user_manager -> ttlock_ble so entity_id is preserved.
   VERIFY on test env: registry async_update_entity platform kwarg
   availability varies by HA version; if unsupported, the sensor
   re-registers as a new entity (card auto-discovers by attribute;
   automations referencing the old entity_id need updating).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import format_mac

from .const import (
    CONF_ADMIN_PASSCODE,
    CONF_USER_MANAGERS,
    LEGACY_SERVICE_DOMAIN,
    LOGGER,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


async def async_migrate_user_manager(
    hass: "HomeAssistant", entry: "ConfigEntry"
) -> dict[str, dict[str, str]]:
    """Return {mac: {admin_passcode}} for locks with user management."""
    managers: dict[str, dict[str, str]] = dict(
        entry.options.get(CONF_USER_MANAGERS) or {}
    )
    changed = False
    for old in hass.config_entries.async_entries(LEGACY_SERVICE_DOMAIN):
        mac = old.data.get("lock_mac")
        if not mac:
            continue
        mac = format_mac(str(mac))
        if mac not in managers:
            managers[mac] = {
                CONF_ADMIN_PASSCODE: str(old.data.get(CONF_ADMIN_PASSCODE) or "")
            }
            changed = True
            LOGGER.info(
                "Migrated TTLock user management for %s into ttlock_ble "
                "(old ttlock_user_manager entry left in place; delete it "
                "and its folder after verifying)",
                mac,
            )
    if changed:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_USER_MANAGERS: managers}
        )
    _migrate_sensor_platform(hass, managers)
    return managers


def _migrate_sensor_platform(
    hass: "HomeAssistant", managers: dict[str, dict[str, str]]
) -> None:
    registry = er.async_get(hass)
    for mac in managers:
        unique_id = f"ttlock_user_manager_{mac.replace(':', '').lower()}_managed_users"
        entity_id = registry.async_get_entity_id(
            "sensor", LEGACY_SERVICE_DOMAIN, unique_id
        )
        if entity_id is None:
            continue
        try:
            registry.async_update_entity(entity_id, platform="ttlock_ble")
            LOGGER.info("Moved %s to ttlock_ble platform", entity_id)
        except Exception:  # noqa: BLE001 - verify behaviour on test env
            LOGGER.warning(
                "Could not move %s platform; sensor will re-register "
                "under ttlock_ble (card auto-discovers by attribute)",
                entity_id,
            )
