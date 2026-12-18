"""Named keypad user management, merged into ttlock_ble (multi-lock).

Formerly the standalone ttlock_user_manager integration (v0.1.11).
Behaviour preserved: never overwrite key.adminPs when the key carries
its own; a None passcode list is a failure, never an empty success;
PINs/passcodes are never logged or exposed. Adds stable numeric
slots for SREX. Store key unchanged so existing managed users carry
over without touching .storage.

Slot pool (3.19.0): each lock has a managed slot pool (default 20,
admin-set 10-50 in Configure -> Settings, stored per lock in entry
options). New users fill the lowest available gap inside the pool
(empty number or dummy-held number); a full pool is a plain error
("slot pool full, increase pool") raised before anything is written
to the lock. Existing users above the pool are untouched. Dummy PIN
rotation is scheduled weekly and tracked per record (last_rotated /
rotation_due) but cannot be executed in place: the dummy PIN is
discarded and the SDK modify call needs the old code (no passcode-id
modify exists), so due dummies are reported, never replaced with new
entries that would fill the lock. See user_expiry.py.

Expiry cleanup (3.18.0): an expired temporary PIN stays on the lock
until removed, so cleanup deletes it properly; if the lock refuses
the delete, the same entry is overwritten with a crypto-random
9-digit dummy PIN (TTLock maximum length, never the old PIN or a
trivial value). Applies to temporary and permanent PINs alike.
Manual delete uses the same delete-then-dummy fallback. If neither
works the record stays pending_cleanup and is retried periodically,
on refresh, and before adding a user.

Dummy PIN security: the dummy PIN is discarded as soon as it is
written to the lock — never stored plain (record pin field cleared,
only slot/status remain), never logged even at debug (logs say
"dummy PIN set" masked, with the slot), never shown/returned. The
next guest reuses the slot NUMBER and gets a new PIN as a new lock
entry; the dummy entry remains on the lock with its unknown random
PIN. Capacity tradeoff: every refused delete leaves one dummy entry
consuming a passcode place on the lock (firmware holds ~150) that
can never be reclaimed, so a lock that always refuses deletes will
eventually fill up. Future option if that bites: store the dummy
PIN encrypted (AES-GCM/Fernet) with the key in the HA config entry
or secrets — never in the same store file — which would allow
modify/delete reuse of the dummy entry itself. Not implemented;
discard is preferred.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, is_dataclass
from datetime import datetime
import logging
from typing import Any
from uuid import uuid4

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from ttlock_ble import KeyboardPwdType, TTLockError

from .const import (
    ACCESS_PERMANENT,
    ACCESS_TEMPORARY,
    SIGNAL_USERS_UPDATED,
    USER_MANAGER_VERSION,
)
from .key_privileges import can_administer
from .user_expiry import (
    CLEANUP_PENDING,
    CLEANUP_RANDOMIZED,
    STATUS_ACTIVE,
    dummy_rotation_status,
    dummy_rotation_summary,
    generate_random_pin,
    is_expired,
    is_not_exist_error,
    is_randomized,
    needs_cleanup,
    record_status,
    status_counts as _status_counts,
)
from .user_slots import (
    allocate_slot,
    backfill_slots,
    clamp_slot_pool,
    plan_next_slot,
    pool_status,
    used_slots,
)
from .user_store import async_get_managed_users_store

_LOGGER = logging.getLogger(__name__)


class TTLockUserManager:
    """Manage named keypad PINs on one TTLock BLE lock."""

    def __init__(
        self,
        hass: HomeAssistant,
        connection: Any,
        admin_passcode: str | None = None,
        slot_pool: Any = None,
    ) -> None:
        """Bind to one lock's ttlock_ble connection directly.

        No cross-integration discovery: the merged integration owns the
        connection, so the old runtime_data archaeology is gone.
        `admin_passcode` is the optional manually configured fallback
        migrated from ttlock_user_manager; normally unused because the
        VirtualKey carries its own adminPs (see _inject_admin_passcode).
        """
        self.hass = hass
        self._connection_obj = connection
        self.lock_mac = format_mac(connection.key.lockMac)
        self._admin_passcode = str(admin_passcode or "").strip()
        # Managed slot pool for this lock (options, clamped 10-50).
        self._slot_pool = clamp_slot_pool(slot_pool)
        self._rotation_due_reported = -1
        # Lock-state accuracy for sensor/inventory (sliding toggle):
        # provider reads the coordinator snapshot (advertisements incl.
        # auto-relock while disconnected, polls); push notes record
        # bolt-stopped events/state reads while connected. Whichever
        # was observed later wins; unknown stays unknown, never guessed.
        self.lock_state_provider = None
        self._noted_locked: bool | None = None
        self._noted_locked_at: float = float("-inf")
        # Shared across all locks (one legacy store file, keyed per MAC);
        # mutations+saves happen under the store lock so locks cannot
        # clobber each other's records.
        self._shared = async_get_managed_users_store(hass)
        self._last_error: str | None = None
        # Serialises cleanup passes (periodic vs refresh vs add) so a
        # record is never deleted/randomised twice concurrently.
        self._cleanup_lock = asyncio.Lock()
        self._last_cleanup: dict[str, Any] | None = None

    @property
    def _data(self) -> dict[str, Any]:
        return self._shared.data

    async def async_load(self) -> None:
        await self._shared.async_load()
        # Stable numeric slots (SREX user_id); additive, rollback-safe.
        async with self._shared.lock:
            changed = backfill_slots(self._data["users"].get(self.lock_mac, []))
            # Dummy PINs are never stored plain: scrub any dummy
            # record that still carries one (slot/status only remain).
            for record in self._records():
                if is_randomized(record) and record.get("pin"):
                    record["pin"] = ""
                    changed = True
                # Dummy rotation baseline for pre-3.19.0 dummies.
                if is_randomized(record) and not record.get("last_rotated"):
                    record["last_rotated"] = (
                        record.get("randomized_at")
                        or record.get("created_at")
                    )
                    changed = True
            if changed:
                await self._shared.async_save_locked()

    def connection_loaded(self) -> bool:
        return True

    def _connection(self):
        return self._connection_obj

    def lock_alias(self) -> str:
        key = self._connection_obj.key
        return str(getattr(key, "lockAlias", None) or getattr(key, "lockName", None) or self.lock_mac)

    def admin_ready(self) -> bool:
        """Key-carried adminPs is the normal path; manual passcode is fallback."""
        return can_administer(self._connection_obj.key) or (
            self._admin_passcode.isdigit() and 4 <= len(self._admin_passcode) <= 9
        )

    def admin_source(self) -> str:
        if can_administer(self._connection_obj.key):
            return "key"
        return "manual" if self._admin_passcode else "missing"

    def _records(self) -> list[dict[str, Any]]:
        return self._data["users"].get(self.lock_mac, [])

    @staticmethod
    def _now() -> datetime:
        return dt_util.now()

    def public_users(self) -> list[dict[str, Any]]:
        now = self._now()
        result: list[dict[str, Any]] = []
        for record in self._records():
            status = record_status(record, now)
            rotation = dummy_rotation_status(record, now)
            pin = str(record.get("pin", ""))
            # Expired/pending/randomized PINs are never shown, not even
            # masked: a randomized PIN must stay unknown to everyone.
            masked = ""
            if status == STATUS_ACTIVE and pin:
                masked = "•" * max(0, len(pin) - 2) + pin[-2:]
            result.append(
                {
                    "id": record["id"],
                    "slot": record.get("slot"),
                    "name": record["name"],
                    "access_type": record["access_type"],
                    "start": record.get("start"),
                    "end": record.get("end"),
                    # Folder logic (panel/SREX): same-day expired stays
                    # in the main list, older moves to the collapsed
                    # Expired/Overstayed section. end is always present
                    # (None for permanent); expired_date mirrors it.
                    "expired_date": record.get("end"),
                    "pin_masked": masked,
                    "status": status,
                    "expired": is_expired(record, now),
                    "pending_cleanup": status == "pending_cleanup",
                    "randomized": is_randomized(record),
                    "dummy": is_randomized(record),
                    "cleanup_state": record.get("cleanup_state"),
                    "cleanup_attempts": record.get("cleanup_attempts", 0),
                    "last_cleanup_attempt": record.get("last_cleanup_attempt"),
                    "verified": record.get("verified"),
                    "created_at": record.get("created_at"),
                    "last_rotated": (
                        rotation["last_rotated"] if rotation else None
                    ),
                    "next_rotation_due": (
                        rotation["next_rotation_due"] if rotation else None
                    ),
                    "rotation_due": bool(
                        rotation and rotation["rotation_due"]
                    ),
                }
            )
        return result

    def status_counts(self) -> dict[str, Any]:
        """Active/expired/pending/randomized counts + slots in use."""
        counts = _status_counts(self._records(), self._now())
        counts.update(self.slot_pool_info())
        counts["dummy_rotation"] = self.dummy_rotation()
        return counts

    @property
    def slot_pool(self) -> int:
        return self._slot_pool

    def set_slot_pool(self, value: Any) -> int:
        """Apply an admin pool change live (options flow persists it)."""
        self._slot_pool = clamp_slot_pool(value)
        return self._slot_pool

    def slot_pool_info(self) -> dict[str, Any]:
        """Pool accounting: pool size, occupied/free slots, full flag."""
        info = pool_status(self._records(), self._slot_pool)
        # status_counts' legacy slots_used lists every record slot;
        # keep that key there and expose occupied slots separately.
        info["occupied_slots"] = info.pop("slots_used")
        return info

    @property
    def raw_lock_mac(self) -> str:
        return str(self._connection_obj.key.lockMac)

    def note_lock_state(self, locked: bool) -> None:
        """Record a push/state-read bolt position (auto-relock incl.)."""
        self._noted_locked = bool(locked)
        self._noted_locked_at = time.monotonic()

    def lock_state(self) -> dict[str, Any]:
        """Freshest known bolt position for sensor/inventory UIs."""
        locked: bool | None = None
        observed_at: float | None = None
        if self.lock_state_provider is not None:
            try:
                snap = self.lock_state_provider() or {}
            except Exception:  # noqa: BLE001 - state must never break users
                snap = {}
            if snap.get("locked") is not None:
                locked = bool(snap["locked"])
                observed_at = snap.get("observed_at")
        if self._noted_locked is not None and (
            observed_at is None or self._noted_locked_at >= observed_at
        ):
            locked = self._noted_locked
            observed_at = self._noted_locked_at
        return {
            "locked": locked,
            "lock_state": (
                "unknown" if locked is None
                else "locked" if locked else "unlocked"
            ),
            "lock_state_age_seconds": (
                None
                if observed_at is None
                else max(0, round(time.monotonic() - observed_at))
            ),
        }

    def dummy_rotation(self) -> dict[str, Any]:
        """Weekly dummy-rotation schedule/status (see user_expiry)."""
        return dummy_rotation_summary(self._records(), self._now())

    def active_count(self) -> int:
        return self.status_counts()[STATUS_ACTIVE]

    def last_cleanup(self) -> dict[str, Any] | None:
        return self._last_cleanup

    def last_refresh(self) -> str | None:
        return self._data["last_refresh"].get(self.lock_mac)

    def last_error(self) -> str | None:
        return self._last_error

    async def async_test_admin(self) -> int:
        """Open BLE, inject admin passcode, and perform an admin-gated read."""
        connection = self._connection()
        entries = await self._call_client(connection, "get_passcodes")
        if entries is None:
            # ttlock_ble's async_get_passcodes wrapper swallows failures and
            # returns None; that is a failed admin test, not an empty list.
            self._last_error = (
                "Admin test failed: the lock did not return its passcode list. "
                "This is usually Bluetooth range/proxy reachability — check the "
                "lock is in range of a connectable Bluetooth proxy/adapter and "
                "retry before changing any passcode."
            )
            await self._notify()
            raise HomeAssistantError(self._last_error)
        self._last_error = None
        await self._notify()
        return len(entries)

    @staticmethod
    def _pwd_type(access_type: str | None) -> KeyboardPwdType:
        return (
            KeyboardPwdType.PERIOD
            if access_type == ACCESS_TEMPORARY
            else KeyboardPwdType.PERMANENT
        )

    async def _async_remove_record(self, record: dict[str, Any]) -> None:
        async with self._shared.lock:
            if record in self._records():
                self._data["users"][self.lock_mac].remove(record)
            await self._shared.async_save_locked()

    async def _async_delete_or_randomize(
        self, record: dict[str, Any]
    ) -> dict[str, Any]:
        """Delete a record's PIN properly, else dummy it in place.

        Returns {"outcome": "deleted"|"randomized"|"pending",
        "message": str}. The dummy PIN is discarded as soon as it is
        written to the lock: never stored (the record's pin field is
        cleared), never logged (not even at debug), never returned
        or shown. Only slot/status remain, so the dummy entry can
        never be modified/deleted later — see module docstring for
        the capacity tradeoff and the future encryption option.
        """
        name = str(record.get("name") or record.get("id"))
        if is_randomized(record):
            # Dummy PIN was discarded: the entry cannot be deleted.
            # Forgetting the record frees the slot number; the dummy
            # entry stays on the lock with its unknown random PIN.
            slot = record.get("slot")
            await self._async_remove_record(record)
            return {
                "outcome": "randomized",
                "message": (
                    f"{name}: dummy/inactive user forgotten; slot {slot} "
                    "is free to reuse. The dummy entry itself stays on "
                    "the lock with its unknown random PIN (discarded, "
                    "never stored), so it cannot be removed and still "
                    "uses one passcode place on the lock."
                ),
            }
        try:
            await self._call_client(
                self._connection(),
                "delete_passcode",
                str(record["pin"]),
                pwd_type=self._pwd_type(record.get("access_type")),
            )
        except HomeAssistantError as delete_exc:
            if is_not_exist_error(str(delete_exc)):
                # Already gone from the lock: that is the goal state.
                await self._async_remove_record(record)
                return {
                    "outcome": "deleted",
                    "message": f"{name}: PIN was already gone from the lock.",
                }
            existing = {str(r.get("pin")) for r in self._records()}
            random_pin = generate_random_pin(existing)
            try:
                await self._call_client(
                    self._connection(),
                    "modify_passcode",
                    str(record["pin"]),
                    new_code=random_pin,
                    validity=None,
                )
            except HomeAssistantError as modify_exc:
                if is_not_exist_error(str(modify_exc)):
                    await self._async_remove_record(record)
                    return {
                        "outcome": "deleted",
                        "message": f"{name}: PIN was already gone from the lock.",
                    }
                async with self._shared.lock:
                    record["cleanup_state"] = CLEANUP_PENDING
                    record["status"] = "pending_cleanup"
                    record["cleanup_attempts"] = (
                        int(record.get("cleanup_attempts") or 0) + 1
                    )
                    record["last_cleanup_attempt"] = dt_util.now().isoformat(
                        timespec="seconds"
                    )
                    record["cleanup_error"] = str(modify_exc)
                    await self._shared.async_save_locked()
                return {
                    "outcome": "pending",
                    "message": (
                        f"{name}: could not delete or randomise the PIN yet "
                        f"({modify_exc}); pending cleanup, will retry "
                        "automatically when the lock is reachable."
                    ),
                }
            # Dummy PIN written to the lock: discard it now. It is
            # never stored plain (pin field cleared), logged, shown,
            # or returned; only slot/status remain on the record.
            del random_pin
            async with self._shared.lock:
                record["pin"] = ""
                record["randomized"] = True
                record["cleanup_state"] = CLEANUP_RANDOMIZED
                record["status"] = CLEANUP_RANDOMIZED
                record["randomized_at"] = dt_util.now().isoformat(
                    timespec="seconds"
                )
                # Dummy PIN just set = rotation baseline (weekly due).
                record["last_rotated"] = record["randomized_at"]
                record["cleanup_attempts"] = (
                    int(record.get("cleanup_attempts") or 0) + 1
                )
                record["last_cleanup_attempt"] = record["randomized_at"]
                record["cleanup_error"] = None
                record["verified"] = None
                await self._shared.async_save_locked()
            # Masked only: slot + "dummy PIN set", never the PIN.
            _LOGGER.info(
                "TTLock cleanup: delete refused for %s on %s; dummy "
                "PIN set (•••••••••) in slot %s, dummy/inactive, "
                "slot number kept for reuse",
                name,
                self.lock_mac,
                record.get("slot"),
            )
            return {
                "outcome": "randomized",
                "message": (
                    f"{name}: lock refused the delete, so the PIN was "
                    "overwritten with a random 9-digit dummy PIN that "
                    "nobody knows (discarded, never stored). The old "
                    "PIN no longer works; a dummy/inactive user stays "
                    "in the same slot and its slot number will be "
                    "reused for the next user."
                ),
            }
        await self._async_remove_record(record)
        return {"outcome": "deleted", "message": f"{name}: PIN deleted from the lock."}

    async def async_cleanup_expired(
        self, now: datetime | None = None
    ) -> dict[str, Any]:
        """Remove/randomise every expired or delete-requested PIN.

        Called periodically (15 min), on refresh, and before adding a
        user. Per-record BLE failures never raise: the record stays
        pending_cleanup and the next pass retries it.
        """
        now = now or self._now()
        async with self._cleanup_lock:
            candidates = [r for r in self._records() if needs_cleanup(r, now)]
            summary: dict[str, Any] = {
                "checked": len(self._records()),
                "expired": sum(1 for r in candidates if is_expired(r, now)),
                "deleted": 0,
                "randomized": 0,
                "pending": 0,
                "pending_names": [],
                "messages": [],
            }
            for record in candidates:
                if record not in self._records():
                    continue
                result = await self._async_delete_or_randomize(record)
                summary[result["outcome"]] += 1
                summary["messages"].append(result["message"])
                if result["outcome"] == "pending":
                    summary["pending_names"].append(
                        str(record.get("name") or record.get("id"))
                    )
            # Weekly dummy rotation: due dummies cannot be rotated in
            # place (dummy PIN discarded, modify needs the old code,
            # no passcode-id modify), so they are reported here and
            # via the sensor/panel on every cleanup pass instead of
            # adding new dummy entries that would fill the lock.
            rotation = dummy_rotation_summary(self._records(), now)
            summary["dummy_rotation"] = rotation
            summary["dummy_rotation_due"] = rotation["rotation_due_count"]
            if rotation["rotation_due_count"]:
                summary["messages"].append(
                    f"{rotation['rotation_due_count']} dummy/inactive "
                    "PIN(s) are due weekly rotation, but dummy PINs "
                    "cannot be rotated in place (discarded, never "
                    "stored; the lock modify call needs the old code). "
                    "They stay unknown random 9-digit PINs; reusing "
                    "their slot for a new user replaces the record."
                )
            self._last_cleanup = summary
            rotation_changed = (
                rotation["rotation_due_count"]
                != self._rotation_due_reported
            )
            self._rotation_due_reported = rotation["rotation_due_count"]
            if rotation_changed and rotation["rotation_due_count"]:
                _LOGGER.info(
                    "TTLock dummy rotation due on %s: %d dummy PIN(s) "
                    "past weekly rotation; in-place rotation not "
                    "possible (dummy PIN discarded, no passcode-id "
                    "modify), reporting only",
                    self.lock_mac,
                    rotation["rotation_due_count"],
                )
            if candidates:
                if summary["pending"]:
                    self._last_error = (
                        f"{summary['pending']} PIN(s) pending cleanup "
                        f"({', '.join(summary['pending_names'])}): could not "
                        "be deleted or randomised yet, usually Bluetooth "
                        "range. Retrying automatically every 15 minutes, "
                        "on refresh, and before adding a user."
                    )
                else:
                    self._last_error = None
                _LOGGER.info(
                    "TTLock expiry cleanup on %s: %d deleted, %d "
                    "randomised, %d pending",
                    self.lock_mac,
                    summary["deleted"],
                    summary["randomized"],
                    summary["pending"],
                )
                await self._notify()
            elif rotation_changed:
                # Rotation due state flipped: refresh sensor/panel.
                await self._notify()
            return summary

    async def _async_provision_pin(
        self,
        *,
        pin: str,
        access_type: str,
        pwd_type: KeyboardPwdType,
        start_wire: str,
        end_wire: str,
        planned_slot: int,
        dummy_record: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Put `pin` on the lock as a new entry in the planned slot.

        The slot was planned by the pool logic (lowest available gap
        inside the pool). A dummy PIN is discarded after it is
        written (never stored), so the dummy entry itself can never
        be modified or deleted: it stays on the lock with its unknown
        random PIN, and only its slot NUMBER is reused here. The
        dummy record is removed by the caller only after the add
        succeeds, so a failed add keeps the slot tracking intact.
        Returns {"reused_slot", "dummy_record", "note"}.
        """
        candidate = dummy_record
        await self._call_client(
            self._connection(),
            "add_passcode",
            pin,
            pwd_type=pwd_type,
            start_date=start_wire,
            end_date=end_wire,
        )
        if candidate is None:
            return {"reused_slot": None, "dummy_record": None, "note": None}
        return {
            "reused_slot": candidate.get("slot"),
            "dummy_record": candidate,
            "note": (
                f"Reused slot {candidate.get('slot')} number; the dummy "
                "entry stays on the lock with its unknown random PIN "
                "(discarded, never stored), so it cannot be removed "
                "and still uses one passcode place on the lock."
            ),
        }

    async def async_add_user(
        self,
        *,
        name: str,
        pin: str,
        access_type: str,
        start: str | None = None,
        end: str | None = None,
        slot: int | None = None,
    ) -> dict[str, Any]:
        name = name.strip()
        pin = str(pin).strip()
        if not name:
            raise HomeAssistantError("User name cannot be empty")
        if not pin.isdigit() or not 4 <= len(pin) <= 9:
            raise HomeAssistantError("PIN must contain 4 to 9 digits")
        if access_type not in {ACCESS_PERMANENT, ACCESS_TEMPORARY}:
            raise HomeAssistantError("Access type must be permanent or temporary")

        pwd_type = KeyboardPwdType.PERMANENT
        start_wire = "0001311400"
        end_wire = "9912311400"
        start_iso = None
        end_iso = None

        if access_type == ACCESS_TEMPORARY:
            if not start or not end:
                raise HomeAssistantError("Temporary users require both start and end")
            start_dt = self._parse_lock_local_datetime(start, "start")
            end_dt = self._parse_lock_local_datetime(end, "end")
            if end_dt <= start_dt:
                raise HomeAssistantError("End time must be after start time")
            if end_dt <= dt_util.now().replace(tzinfo=None):
                raise HomeAssistantError(
                    "End time is already in the past; the PIN would be "
                    "expired immediately"
                )
            pwd_type = KeyboardPwdType.PERIOD
            start_wire = start_dt.strftime("%y%m%d%H%M")
            end_wire = end_dt.strftime("%y%m%d%H%M")
            start_iso = start_dt.isoformat(timespec="minutes")
            end_iso = end_dt.isoformat(timespec="minutes")

        # Clean up expired PINs first: frees/randomises slots (the
        # randomised entry is then reused below) and lets a guest PIN
        # equal to an expired one be reissued once it is gone.
        cleanup = await self.async_cleanup_expired()
        if any(
            str(item.get("pin")) == pin and not is_randomized(item)
            for item in self._records()
        ):
            raise HomeAssistantError("That PIN is already managed for this lock")
        # Slot pool: fill the lowest available gap inside the pool
        # (empty number or dummy-held number). A full pool errors
        # plainly BEFORE anything is written to the lock; existing
        # users above the pool are untouched. An explicit slot from
        # the caller (SREX) bypasses the pool cap.
        if slot is not None:
            planned_slot = allocate_slot(used_slots(self._records()), slot)
            dummy_record = next(
                (
                    r
                    for r in self._records()
                    if is_randomized(r) and r.get("slot") == planned_slot
                ),
                None,
            )
        else:
            plan = plan_next_slot(self._records(), self._slot_pool)
            if plan is None:
                info = self.slot_pool_info()
                raise HomeAssistantError(
                    f"Slot pool full: all {info['slot_pool']} managed "
                    f"slots on this lock are in use "
                    f"({info['slots_used_count']} occupied, 0 free). "
                    "Increase the slot pool in Configure -> Settings "
                    "(10-50) or delete a user first. Nothing was "
                    "written to the lock."
                )
            planned_slot, dummy_record = plan
        provision = await self._async_provision_pin(
            pin=pin,
            access_type=access_type,
            pwd_type=pwd_type,
            start_wire=start_wire,
            end_wire=end_wire,
            planned_slot=planned_slot,
            dummy_record=dummy_record,
        )

        if provision["dummy_record"] is not None:
            await self._async_remove_record(provision["dummy_record"])
        record = {
            "id": uuid4().hex[:12],
            "slot": None,  # allocated under the store lock below
            "name": name,
            "pin": pin,
            "access_type": access_type,
            "start": start_iso,
            "end": end_iso,
            "verified": True,
            "created_at": dt_util.now().isoformat(timespec="seconds"),
            "status": STATUS_ACTIVE,
            "cleanup_state": None,
            "randomized": False,
            "delete_requested": False,
        }
        async with self._shared.lock:
            record["slot"] = allocate_slot(
                used_slots(self._records()), planned_slot
            )
            self._data["users"].setdefault(self.lock_mac, []).append(record)
            self._last_error = None
            await self._shared.async_save_locked()
        await self._notify()
        result = {k: v for k, v in record.items() if k != "pin"}
        result["reused_slot"] = provision["reused_slot"]
        result.update(self.slot_pool_info())
        result["dummy_rotation"] = self.dummy_rotation()
        result["warning"] = provision["note"]
        result["cleanup"] = cleanup
        result["message"] = (
            f"User added in slot {record['slot']}"
            + (
                " (reused randomised slot)."
                if provision["reused_slot"] is not None
                and provision["reused_slot"] == record["slot"]
                else "."
            )
            + (f" {provision['note']}" if provision["note"] else "")
        )
        return result

    async def async_delete_user(self, *, user_id: str) -> dict[str, Any]:
        """Delete one user; randomise in place if the lock refuses.

        Never raises for a refused delete: the return dict (and the
        service response) says honestly whether the PIN was deleted,
        randomised (old PIN dead, slot reusable), or is pending
        cleanup and will be retried automatically.
        """
        record = next(
            (item for item in self._records() if item.get("id") == user_id),
            None,
        )
        if record is None:
            raise HomeAssistantError(f"Managed user {user_id!r} was not found")
        # Mark intent first: if both delete and randomise fail, the
        # periodic cleanup keeps retrying even for a permanent PIN.
        if not is_randomized(record):
            async with self._shared.lock:
                record["delete_requested"] = True
                await self._shared.async_save_locked()
        result = await self._async_delete_or_randomize(record)
        outcome = result["outcome"]
        self._last_error = result["message"] if outcome == "pending" else None
        await self._notify()
        return {
            "user_id": user_id,
            "name": record.get("name"),
            "slot": record.get("slot"),
            "deleted": outcome == "deleted",
            "randomized": outcome == "randomized",
            "pending_cleanup": outcome == "pending",
            "status": outcome if outcome != "pending" else "pending_cleanup",
            "message": result["message"],
        }

    async def async_delete_all_managed(self) -> dict[str, Any]:
        users = list(self._records())
        summary: dict[str, Any] = {
            "deleted": 0,
            "randomized": 0,
            "pending": 0,
            "pending_names": [],
            "messages": [],
        }
        if not users:
            summary["message"] = "No managed users on this lock."
            return summary
        for record in users:
            if record not in self._records():
                continue
            if not is_randomized(record):
                async with self._shared.lock:
                    record["delete_requested"] = True
                    await self._shared.async_save_locked()
            result = await self._async_delete_or_randomize(record)
            summary[result["outcome"]] += 1
            summary["messages"].append(result["message"])
            if result["outcome"] == "pending":
                summary["pending_names"].append(
                    str(record.get("name") or record.get("id"))
                )
        summary["message"] = (
            f"Deleted {summary['deleted']}, dummy/inactive "
            f"{summary['randomized']} (old PINs overwritten with random "
            f"9-digit dummy PINs, discarded; dummy entries stay on the "
            f"lock, slot numbers reusable), pending "
            f"cleanup {summary['pending']}."
        )
        self._last_error = (
            summary["message"]
            + f" Pending: {', '.join(summary['pending_names'])}; "
            "retrying automatically."
            if summary["pending"]
            else None
        )
        await self._notify()
        if summary["pending"]:
            raise HomeAssistantError(self._last_error)
        return summary

    async def async_refresh_users(self) -> int:
        # Expiry cleanup first (delete/randomise expired PINs while we
        # are talking to the lock), then verify what remains.
        cleanup = await self.async_cleanup_expired()
        entries = await self._call_client(self._connection(), "get_passcodes")
        if entries is None:
            self._last_error = (
                "Refresh failed: the lock did not return its passcode list. "
                "This is usually Bluetooth range/proxy reachability — check the "
                "lock is in range of a connectable Bluetooth proxy/adapter and "
                "retry. Do not change the Admin Passcode for this error."
            )
            await self._notify()
            raise HomeAssistantError(self._last_error)
        flattened = [self._plain_object(item) for item in entries]
        async with self._shared.lock:
            for record in self._records():
                if is_randomized(record):
                    record["verified"] = None  # dummy PIN discarded
                    continue
                pin = str(record.get("pin", ""))
                record["verified"] = any(
                    self._contains_pin(item, pin) for item in flattened
                )
            self._data["last_refresh"][self.lock_mac] = dt_util.now().isoformat(
                timespec="seconds"
            )
            self._last_error = (
                f"{cleanup['pending']} PIN(s) pending cleanup "
                f"({', '.join(cleanup['pending_names'])}); retrying "
                "automatically."
                if cleanup["pending"]
                else None
            )
            await self._shared.async_save_locked()
        await self._notify()
        return len(entries)

    def _inject_admin_passcode(self, target: Any) -> None:
        """Inject the configured password into a VirtualKey without logging/exposing it."""
        if not self.admin_ready():
            raise HomeAssistantError(
                "No admin credentials: the TTLock key carries no adminPs "
                "and no manual Admin Passcode is configured"
            )
        key = getattr(target, "key", None) or getattr(target, "_key", None)
        if key is None:
            raise HomeAssistantError("TTLock BLE object has no virtual key")
        # Diagnostics only: never log passcode values, only whether the key
        # already carried one and whether it matches the configured digits.
        original = str(getattr(key, "adminPs", "") or "")
        try:
            is_admin = bool(key.is_admin())
        except Exception:  # noqa: BLE001
            is_admin = False
        _LOGGER.warning(
            "TTLock user management admin check: key_is_admin=%s user_type=%s "
            "key_admin_ps_present=%s key_admin_ps_len=%d "
            "configured_len=%d matches_key=%s",
            is_admin,
            getattr(key, "userType", None),
            bool(original),
            len(original),
            len(self._admin_passcode),
            original == self._admin_passcode,
        )
        if original:
            # The TTLock BLE key already carries its admin password from the
            # TTLock account. Overwriting it with the manually configured
            # keypad Admin Passcode breaks CHECK_ADMIN: they are not the
            # same value. Only inject when the key carries none.
            return
        if not self._admin_passcode:
            raise HomeAssistantError(
                "TTLock key carries no adminPs and no manual Admin "
                "Passcode is configured for this lock"
            )
        try:
            key.adminPs = self._admin_passcode
        except Exception as exc:  # noqa: BLE001
            raise HomeAssistantError("Could not apply the admin passcode to TTLock BLE") from exc

    async def _call_client(self, connection: Any, method: str, *args: Any, **kwargs: Any):
        """Serialize with TTLock BLE and run an SDK admin command."""
        self._inject_admin_passcode(connection)

        # If upstream adds public admin wrappers, prefer them.
        public_name = f"async_{method}"
        public = getattr(connection, public_name, None)
        if callable(public):
            try:
                return await public(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                self._last_error = self._friendly_error(exc)
                await self._notify()
                raise HomeAssistantError(self._last_error) from exc

        serial_lock = getattr(connection, "_lock", None)
        ensure = getattr(connection, "_async_ensure_connected_locked", None)
        if serial_lock is None or not callable(ensure):
            raise HomeAssistantError(
                "TTLock BLE connection does not expose the admin command path."
            )

        async with serial_lock:
            try:
                client = await ensure()
                if client is None:
                    raise HomeAssistantError(
                        "Lock is not reachable over active Bluetooth. "
                        "Home Assistant may see advertisements but still be unable to connect."
                    )
                self._inject_admin_passcode(client)
                func = getattr(client, method, None)
                if not callable(func) and method == "modify_passcode":
                    # SDK 0.3.7 has no client.modify_passcode(); the
                    # modify lives on the passcodes manager.
                    func = getattr(
                        getattr(client, "passcodes", None), "modify", None
                    )
                if not callable(func):
                    raise HomeAssistantError(
                        f"Installed ttlock-ble SDK does not provide {method}()"
                    )
                return await func(*args, **kwargs)
            except HomeAssistantError:
                raise
            except (TTLockError, TimeoutError) as exc:
                self._last_error = self._friendly_error(exc)
                await self._notify()
                raise HomeAssistantError(self._last_error) from exc
            except Exception as exc:  # noqa: BLE001
                _LOGGER.exception("TTLock user management command %s failed", method)
                self._last_error = self._friendly_error(exc)
                await self._notify()
                raise HomeAssistantError(self._last_error) from exc

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        text = str(exc)
        low = text.lower()
        if "timed out" in low or "timeout" in low:
            return (
                "Bluetooth connection timed out. The lock is being advertised, but an active "
                "BLE connection could not complete. Move the Bluetooth adapter/proxy closer, "
                "close the TTLock phone app, and try again."
            )
        # Map the lock's own error codes first: only genuine admin-auth
        # failures may mention the Admin Passcode. A duplicate PIN
        # (LOCK_PASSWORD_EXIST) previously matched "password" and wrongly
        # told the user to reconfigure a working setup.
        if "password_exist" in low or "already exists" in low:
            return (
                "That PIN already exists on the lock, so it was not added again. "
                "Pick a different PIN for this user. The admin passcode is fine — "
                f"do not change it. ({text})"
            )
        if "password_not_exist" in low or "not exist" in low:
            return (
                "That PIN is not on the lock anymore, so there was nothing to change. "
                f"Refresh the user list to resync. ({text})"
            )
        if "password_length_invalid" in low:
            return f"That PIN length is not accepted by the lock. Use 4–9 digits. ({text})"
        if "no_free_memory" in low:
            return f"The lock has no free memory for another PIN. Delete an old user first. ({text})"
        if "duplicate_data" in low or "record_already_exist" in low:
            return f"That entry already exists on the lock, so nothing was changed. ({text})"
        if "low_battery" in low or "no_power" in low:
            return f"The lock battery is too low for this command. Charge/replace it and retry. ({text})"
        if "is_in_setting_mode" in low or "is_in_no_setting_mode" in low:
            return f"The lock is in the wrong mode for this command right now. Wait a moment and retry. ({text})"
        if "frozen" in low:
            return f"The lock is temporarily frozen after failed attempts. Wait and retry. ({text})"
        if "user_time_expired" in low or "user_time_ineffective" in low:
            return f"The lock rejected the PIN validity dates. Check the start/end times and retry. ({text})"
        if "invalid_param" in low or "invalid_command" in low or "operate_failed" in low:
            return f"The lock refused that command as invalid. Nothing was changed. ({text})"
        if (
            "admin_check_error" in low
            or "no_permission" in low
            or "not_exist_admin" in low
            or "user_not_login" in low
            or "key_flag_invalid" in low
            or "key_invalid" in low
            or "admin" in low
            or "authorize" in low
        ):
            return (
                "The lock rejected admin authorization. Check the Admin Passcode in the TTLock "
                f"app, then reconfigure the lock user management with the same digits. ({text})"
            )
        return f"TTLock command failed: {text or exc.__class__.__name__}"

    def _parse_lock_local_datetime(self, value: str, label: str) -> datetime:
        parsed = dt_util.parse_datetime(value)
        if parsed is None:
            raise HomeAssistantError(f"{label} must be a valid date/time")
        if parsed.tzinfo is None:
            return parsed
        return dt_util.as_local(parsed).replace(tzinfo=None)

    @staticmethod
    def _plain_object(value: Any) -> Any:
        if is_dataclass(value):
            return asdict(value)
        if isinstance(value, dict):
            return {str(k): TTLockUserManager._plain_object(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [TTLockUserManager._plain_object(v) for v in value]
        if hasattr(value, "__dict__"):
            return {
                str(k): TTLockUserManager._plain_object(v)
                for k, v in vars(value).items()
                if not str(k).startswith("_")
            }
        return value

    @staticmethod
    def _contains_pin(value: Any, pin: str) -> bool:
        if isinstance(value, dict):
            return any(TTLockUserManager._contains_pin(v, pin) for v in value.values())
        if isinstance(value, (list, tuple)):
            return any(TTLockUserManager._contains_pin(v, pin) for v in value)
        if isinstance(value, str):
            return value == pin
        if isinstance(value, int):
            try:
                return value == int(pin)
            except ValueError:
                return False
        return False


    async def _notify(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_USERS_UPDATED, self.lock_mac)

    @property
    def version(self) -> str:
        return USER_MANAGER_VERSION
