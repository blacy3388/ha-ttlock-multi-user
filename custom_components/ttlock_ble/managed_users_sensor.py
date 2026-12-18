"""Managed-users sensor, merged into ttlock_ble (DRAFT).

Added from sensor.py's async_setup_entry for each lock that has a
user manager. Same unique_id string as ttlock_user_manager used, but
the entity-registry platform changes ttlock_user_manager -> ttlock_ble,
so HA treats it as a new registry entry: entity_id is preserved only
if migration.py updates the old registry entry's platform first
(see MERGE-DRAFT.md). Card auto-discovers via the ttlock_user_manager
attribute, kept for compatibility.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.device_registry import DeviceInfo, format_mac
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DOMAIN, SIGNAL_USERS_UPDATED


class TtlockBleManagedUsersSensor(SensorEntity):
    """Expose user-manager state to HA, the card, and SREX."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:account-key"
    _attr_should_poll = False
    _attr_name = "Managed users"

    def __init__(self, manager) -> None:
        self._manager = manager
        mac_compact = manager.lock_mac.replace(":", "").lower()
        self._attr_unique_id = f"ttlock_user_manager_{mac_compact}_managed_users"

    @property
    def native_value(self) -> int:
        # Active users only: expired/pending/randomized entries are
        # inactive and reported in the attributes below.
        return self._manager.active_count()

    @property
    def available(self) -> bool:
        return True

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        counts = self._manager.status_counts()
        return {
            "ttlock_user_manager": True,  # card/SREX discovery compat
            "lock_mac": self._manager.lock_mac,
            "lock_name": self._manager.lock_alias(),
            "admin_ready": self._manager.admin_ready(),
            "admin_source": self._manager.admin_source(),
            "connection_loaded": self._manager.connection_loaded(),
            "users": self._manager.public_users(),
            "active_count": counts["active"],
            "expired_count": counts["expired"],
            "pending_cleanup_count": counts["pending_cleanup"],
            "randomized_count": counts["randomized"],
            "dummy_count": counts["randomized"],
            "total_managed": counts["total"],
            "slots_used": counts["slots_used"],
            "slots_used_count": len(counts["slots_used"]),
            "last_cleanup": self._manager.last_cleanup(),
            "last_refresh": self._manager.last_refresh(),
            "last_error": self._manager.last_error(),
            "manager_version": self._manager.version,
            "note": "Admin passcode and full user PIN values are never exposed as entity attributes.",
        }

    @property
    def device_info(self) -> DeviceInfo:
        # Same device as the lock entity: identifiers {(DOMAIN, mac)}
        # merge into the existing ttlock_ble device. The old standalone
        # "User Manager" device becomes orphaned and can be deleted.
        return DeviceInfo(identifiers={(DOMAIN, format_mac(self._manager.lock_mac))})

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_USERS_UPDATED, self._handle_update
            )
        )

    def _handle_update(self, mac: str) -> None:
        if mac.lower() == self._manager.lock_mac.lower():
            # Dispatcher callbacks can arrive from a worker thread;
            # async_write_ha_state must run on the event loop.
            self.hass.loop.call_soon_threadsafe(self.async_write_ha_state)
