"""Named keypad user management, merged into ttlock_ble (multi-lock).

Formerly the standalone ttlock_user_manager integration (v0.1.11).
Behaviour preserved: never overwrite key.adminPs when the key carries
its own; a None passcode list is a failure, never an empty success;
PINs/passcodes are never logged or exposed. Adds stable numeric
slots for SREX. Store key unchanged so existing managed users carry
over without touching .storage.
"""

from __future__ import annotations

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
from .user_slots import allocate_slot, backfill_slots, used_slots
from .user_store import async_get_managed_users_store

_LOGGER = logging.getLogger(__name__)


class TTLockUserManager:
    """Manage named keypad PINs on one TTLock BLE lock."""

    def __init__(
        self,
        hass: HomeAssistant,
        connection: Any,
        admin_passcode: str | None = None,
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
        # Shared across all locks (one legacy store file, keyed per MAC);
        # mutations+saves happen under the store lock so locks cannot
        # clobber each other's records.
        self._shared = async_get_managed_users_store(hass)
        self._last_error: str | None = None

    @property
    def _data(self) -> dict[str, Any]:
        return self._shared.data

    async def async_load(self) -> None:
        await self._shared.async_load()
        # Stable numeric slots (SREX user_id); additive, rollback-safe.
        async with self._shared.lock:
            if backfill_slots(self._data["users"].get(self.lock_mac, [])):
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

    def public_users(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for record in self._data["users"].get(self.lock_mac, []):
            pin = str(record.get("pin", ""))
            masked = ("•" * max(0, len(pin) - 2) + pin[-2:]) if pin else ""
            result.append(
                {
                    "id": record["id"],
                    "slot": record.get("slot"),
                    "name": record["name"],
                    "access_type": record["access_type"],
                    "start": record.get("start"),
                    "end": record.get("end"),
                    "pin_masked": masked,
                    "verified": record.get("verified"),
                    "created_at": record.get("created_at"),
                }
            )
        return result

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
        if any(str(item.get("pin")) == pin for item in self._data["users"].get(self.lock_mac, [])):
            raise HomeAssistantError("That PIN is already managed for this lock")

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
            pwd_type = KeyboardPwdType.PERIOD
            start_wire = start_dt.strftime("%y%m%d%H%M")
            end_wire = end_dt.strftime("%y%m%d%H%M")
            start_iso = start_dt.isoformat(timespec="minutes")
            end_iso = end_dt.isoformat(timespec="minutes")

        connection = self._connection()
        await self._call_client(
            connection,
            "add_passcode",
            pin,
            pwd_type=pwd_type,
            start_date=start_wire,
            end_date=end_wire,
        )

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
        }
        async with self._shared.lock:
            record["slot"] = allocate_slot(
                used_slots(self._data["users"].get(self.lock_mac, [])), slot
            )
            self._data["users"].setdefault(self.lock_mac, []).append(record)
            self._last_error = None
            await self._shared.async_save_locked()
        await self._notify()
        return {k: v for k, v in record.items() if k != "pin"}

    async def async_delete_user(self, *, user_id: str) -> None:
        users = self._data["users"].get(self.lock_mac, [])
        record = next((item for item in users if item.get("id") == user_id), None)
        if record is None:
            raise HomeAssistantError(f"Managed user {user_id!r} was not found")

        pwd_type = (
            KeyboardPwdType.PERIOD
            if record.get("access_type") == ACCESS_TEMPORARY
            else KeyboardPwdType.PERMANENT
        )
        await self._call_client(
            self._connection(),
            "delete_passcode",
            str(record["pin"]),
            pwd_type=pwd_type,
        )
        async with self._shared.lock:
            if record in self._data["users"].get(self.lock_mac, []):
                self._data["users"][self.lock_mac].remove(record)
            self._last_error = None
            await self._shared.async_save_locked()
        await self._notify()

    async def async_delete_all_managed(self) -> int:
        users = list(self._data["users"].get(self.lock_mac, []))
        if not users:
            return 0
        deleted = 0
        failed: list[str] = []
        connection = self._connection()
        for record in users:
            pwd_type = (
                KeyboardPwdType.PERIOD
                if record.get("access_type") == ACCESS_TEMPORARY
                else KeyboardPwdType.PERMANENT
            )
            try:
                await self._call_client(
                    connection,
                    "delete_passcode",
                    str(record["pin"]),
                    pwd_type=pwd_type,
                )
            except HomeAssistantError:
                failed.append(str(record.get("name") or record.get("id")))
                continue
            async with self._shared.lock:
                if record in self._data["users"].get(self.lock_mac, []):
                    self._data["users"][self.lock_mac].remove(record)
                await self._shared.async_save_locked()
            deleted += 1
        await self._notify()
        if failed:
            raise HomeAssistantError(
                f"Deleted {deleted} managed user(s), but failed to delete: {', '.join(failed)}"
            )
        return deleted

    async def async_refresh_users(self) -> int:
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
            for record in self._data["users"].get(self.lock_mac, []):
                pin = str(record.get("pin", ""))
                record["verified"] = any(
                    self._contains_pin(item, pin) for item in flattened
                )
            self._data["last_refresh"][self.lock_mac] = dt_util.now().isoformat(
                timespec="seconds"
            )
            self._last_error = None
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
