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

from ttlock_ble import LockState

from .connection import event_signal, state_signal
from .const import CAPACITY_NOTE, DOMAIN, SIGNAL_USERS_UPDATED


class TtlockBleManagedUsersSensor(SensorEntity):
    """Expose user-manager state to HA, the card, and SREX."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:account-key"
    _attr_should_poll = False
    _attr_name = "Managed users"

    def __init__(self, manager, coordinator=None) -> None:
        self._manager = manager
        self._coordinator = coordinator
        self._last_locked: bool | None = None
        self._lock_state_seen = False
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
        lock_state = self._manager.lock_state()
        return {
            # Accurate bolt position for inventory/sliding-toggle UIs:
            # coordinator advertisements (auto-relock while
            # disconnected) + push/state reads while connected,
            # freshest observation wins, unknown never guessed.
            "locked": lock_state["locked"],
            "lock_state": lock_state["lock_state"],
            "lock_state_age_seconds": lock_state["lock_state_age_seconds"],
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
            # Slot pool (3.19.0): occupied = real PIN records (active/
            # expired/pending); free = reusable slots inside the pool
            # (empty or dummy-held numbers). Legacy users above the
            # pool count as used but never make slots_free negative.
            "slot_pool": counts["slot_pool"],
            "slots_used": counts["occupied_slots"],
            "slots_used_count": counts["slots_used_count"],
            "slots_free": counts["slots_free"],
            "pool_full": counts["pool_full"],
            "capacity_note": CAPACITY_NOTE,
            # Weekly dummy rotation schedule/status; rotatable is
            # False with the limitation spelled out (dummy PIN
            # discarded, modify needs the old code, no id-based
            # modify) so UIs can show it honestly.
            "dummy_rotation": counts["dummy_rotation"],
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
        # Lock-state accuracy: refresh attributes the moment the bolt
        # position changes (auto-relock included), not only when users
        # change. Coordinator covers advertisements/polls; dispatcher
        # signals cover push events + state reads while connected.
        if self._coordinator is not None:
            self.async_on_remove(
                self._coordinator.async_add_listener(
                    self._handle_lock_state_maybe_changed
                )
            )
        raw_mac = self._manager.raw_lock_mac
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, event_signal(raw_mac), self._handle_lock_event
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, state_signal(raw_mac), self._handle_state_read
            )
        )

    def _handle_lock_event(self, event) -> None:
        raw = getattr(event, "lock_state", None)
        if raw is not None:
            self._manager.note_lock_state(raw == LockState.LOCKED)
            self._handle_lock_state_maybe_changed()

    def _handle_state_read(self, raw_state, _observed_at=None) -> None:
        self._manager.note_lock_state(raw_state == LockState.LOCKED)
        self._handle_lock_state_maybe_changed()

    def _handle_lock_state_maybe_changed(self) -> None:
        locked = self._manager.lock_state()["locked"]
        if self._lock_state_seen and locked == self._last_locked:
            return
        self._lock_state_seen = True
        self._last_locked = locked
        self.hass.loop.call_soon_threadsafe(self.async_write_ha_state)

    def _handle_update(self, mac: str) -> None:
        if mac.lower() == self._manager.lock_mac.lower():
            # Dispatcher callbacks can arrive from a worker thread;
            # async_write_ha_state must run on the event loop.
            self.hass.loop.call_soon_threadsafe(self.async_write_ha_state)
