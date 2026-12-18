"""Offline expiry-cleanup tests (3.19.0): mocked lock, no real PINs.

Run: python3 tests/test_expiry_cleanup.py   (also pytest-compatible)
Stubs homeassistant + the ttlock_ble SDK so user_manager imports
without a Home Assistant install. The fake connection records calls
and can refuse delete/modify/add per scenario.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum
import importlib
import json
import logging
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "custom_components" / "ttlock_ble"


def _stub(name, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


class HomeAssistantError(Exception):
    pass


def _format_mac(mac):
    mac = str(mac).replace(":", "").replace("-", "").lower()
    return ":".join(mac[i : i + 2] for i in range(0, 12, 2))


def _parse_datetime(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


class _Store:
    def __init__(self, hass, version, key):
        self.saved = None

    async def async_load(self):
        return None

    async def async_save(self, data):
        self.saved = json.loads(json.dumps(data))


_stub("homeassistant")
_stub("homeassistant.core", HomeAssistant=object)
_stub("homeassistant.exceptions", HomeAssistantError=HomeAssistantError)
_stub("homeassistant.helpers")
_stub("homeassistant.helpers.device_registry", format_mac=_format_mac)
_stub(
    "homeassistant.helpers.dispatcher",
    async_dispatcher_send=lambda *a, **k: None,
)
_stub("homeassistant.helpers.storage", Store=_Store)
_stub("homeassistant.util")
_stub(
    "homeassistant.util.dt",
    now=lambda: datetime.now().astimezone(),
    parse_datetime=_parse_datetime,
    as_local=lambda dt: dt.astimezone(),
)


class KeyboardPwdType(IntEnum):
    PERMANENT = 1
    PERIOD = 3


@dataclass
class Period:
    start: datetime
    end: datetime


class TTLockError(Exception):
    pass


_stub(
    "ttlock_ble",
    KeyboardPwdType=KeyboardPwdType,
    Period=Period,
    TTLockError=TTLockError,
)

pkg = _stub("ttlock_pkg")
pkg.__path__ = [str(PKG_DIR)]
um = importlib.import_module("ttlock_pkg.user_manager")
expiry = importlib.import_module("ttlock_pkg.user_expiry")

MAC = "aa:bb:cc:dd:ee:ff"


class FakeConnection:
    """Records passcode calls; *_error callables may raise per PIN."""

    def __init__(self):
        self.key = types.SimpleNamespace(
            lockMac=MAC,
            lockAlias="Test lock",
            adminPs="9999",
            userType=1,
            is_admin=lambda: True,
        )
        self.calls = []
        self.lock_pins = {}  # pin -> pwd_type, simulated lock contents
        self.delete_error = None
        self.modify_error = None
        self.add_error = None

    def _maybe_raise(self, error, pin):
        exc = error(pin) if callable(error) else error
        if exc is not None:
            raise exc

    async def async_add_passcode(self, pin, **kwargs):
        self.calls.append(("add", pin, kwargs))
        self._maybe_raise(self.add_error, pin)
        if pin in self.lock_pins:
            raise TTLockError("LOCK_PASSWORD_EXIST")
        self.lock_pins[pin] = kwargs.get("pwd_type")

    async def async_delete_passcode(self, pin, **kwargs):
        self.calls.append(("delete", pin, kwargs))
        self._maybe_raise(self.delete_error, pin)
        self.lock_pins.pop(pin, None)

    async def async_modify_passcode(self, pin, *, new_code=None, validity=None):
        self.calls.append(
            ("modify", pin, {"new_code": new_code, "validity": validity})
        )
        self._maybe_raise(self.modify_error, pin)
        if pin not in self.lock_pins:
            raise TTLockError("LOCK_PASSWORD_NOT_EXIST")
        if new_code is not None:
            self.lock_pins[new_code] = self.lock_pins.pop(pin)

    async def async_get_passcodes(self):
        self.calls.append(("get", None, {}))
        return [{"pin": pin} for pin in self.lock_pins]


def make_manager():
    hass = types.SimpleNamespace(data={})
    connection = FakeConnection()
    manager = um.TTLockUserManager(hass, connection)
    asyncio.run(manager.async_load())
    return manager, connection


def seed(manager, connection, record):
    manager._data["users"].setdefault(MAC, []).append(record)
    connection.lock_pins[record["pin"]] = um.TTLockUserManager._pwd_type(
        record["access_type"]
    )
    return record


def temp_record(pin="123456", slot=1, hours=-1, name="Guest"):
    end = datetime.now() + timedelta(hours=hours)
    start = end - timedelta(days=1)
    return {
        "id": f"id{slot}",
        "slot": slot,
        "name": name,
        "pin": pin,
        "access_type": "temporary",
        "start": start.isoformat(timespec="minutes"),
        "end": end.isoformat(timespec="minutes"),
        "verified": True,
        "created_at": start.isoformat(timespec="seconds"),
    }


def perm_record(pin="654321", slot=2, name="Resident"):
    return {
        "id": f"id{slot}",
        "slot": slot,
        "name": name,
        "pin": pin,
        "access_type": "permanent",
        "start": None,
        "end": None,
        "verified": True,
        "created_at": "2026-01-01T00:00:00",
    }


def future_temp_kwargs():
    start = datetime.now() + timedelta(hours=1)
    end = start + timedelta(days=2)
    return {
        "access_type": "temporary",
        "start": start.isoformat(timespec="minutes"),
        "end": end.isoformat(timespec="minutes"),
    }


# --- pure helpers ----------------------------------------------------


def test_pure_status_helpers():
    now = datetime.now()
    assert expiry.record_status(temp_record(hours=-1), now) == "expired"
    assert expiry.record_status(temp_record(hours=5), now) == "active"
    assert expiry.record_status(perm_record(), now) == "active"
    pending = {**perm_record(), "cleanup_state": "pending"}
    assert expiry.record_status(pending, now) == "pending_cleanup"
    assert expiry.needs_cleanup(pending, now)
    randomized = {**temp_record(), "randomized": True}
    assert expiry.record_status(randomized, now) == "randomized"
    assert not expiry.needs_cleanup(randomized, now)
    counts = expiry.status_counts(
        [temp_record(), perm_record(), randomized], now
    )
    assert counts["expired"] == 1 and counts["active"] == 1
    assert counts["randomized"] == 1 and counts["slots_used"] == [1, 2]
    pin = expiry.generate_random_pin({"123456789"})
    assert len(pin) == 9 and pin.isdigit() and pin != "123456789"
    assert pin != "000000000" and len(set(pin)) > 1
    # same-type randomized entry preferred for reuse
    r_perm = {**perm_record(slot=1), "randomized": True}
    r_temp = {**temp_record(slot=9), "randomized": True}
    assert expiry.choose_reusable([r_perm, r_temp], "temporary") is r_temp
    assert expiry.choose_reusable([r_perm], "temporary") is r_perm
    assert expiry.choose_reusable([perm_record()], "permanent") is None


# --- cleanup outcomes -------------------------------------------------


def test_cleanup_deletes_expired():
    manager, conn = make_manager()
    seed(manager, conn, temp_record())
    seed(manager, conn, perm_record())
    summary = asyncio.run(manager.async_cleanup_expired())
    assert summary["deleted"] == 1 and summary["pending"] == 0
    assert [u["name"] for u in manager.public_users()] == ["Resident"]
    assert "123456" not in conn.lock_pins
    assert manager.active_count() == 1


def test_cleanup_randomizes_when_delete_refused():
    manager, conn = make_manager()
    record = seed(manager, conn, temp_record())
    conn.delete_error = TTLockError("OPERATE_FAILED")
    log_lines = []
    handler = logging.Handler()
    handler.emit = lambda rec: log_lines.append(rec.getMessage())
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        summary = asyncio.run(manager.async_cleanup_expired())
    finally:
        root.removeHandler(handler)
    assert summary["randomized"] == 1 and summary["deleted"] == 0
    assert record["randomized"] is True
    # dummy PIN discarded: pin field cleared, only slot/status remain
    assert record["pin"] == "" and record["slot"] == 1
    modify = [c for c in conn.calls if c[0] == "modify"]
    dummy_pin = modify[0][2]["new_code"]  # what was written to the lock
    assert len(dummy_pin) == 9 and dummy_pin != "123456"
    assert "123456" not in conn.lock_pins and dummy_pin in conn.lock_pins
    public = manager.public_users()[0]
    assert public["status"] == "randomized" and public["pin_masked"] == ""
    assert public["dummy"] is True
    assert public["expired"] is True and public["slot"] == 1
    # dummy PIN absent from store, public data, summary, and logs
    assert dummy_pin not in json.dumps(manager._data)
    assert dummy_pin not in json.dumps(public)
    assert dummy_pin not in json.dumps(summary)
    assert all(dummy_pin not in line for line in log_lines)
    assert any("dummy PIN set" in line for line in log_lines)
    assert manager.active_count() == 0
    assert manager.status_counts()["randomized"] == 1


def test_cleanup_pending_then_retry_when_reachable():
    manager, conn = make_manager()
    record = seed(manager, conn, temp_record())
    conn.delete_error = TTLockError("timed out")
    conn.modify_error = TTLockError("timed out")
    summary = asyncio.run(manager.async_cleanup_expired())
    assert summary["pending"] == 1
    assert record["pin"] == "123456"  # unchanged, still to remove
    assert record["cleanup_attempts"] == 1
    public = manager.public_users()[0]
    assert public["status"] == "pending_cleanup"
    assert public["pin_masked"] == "" and public["pending_cleanup"]
    assert "pending cleanup" in manager.last_error()
    # BLE back: next periodic pass deletes it properly
    conn.delete_error = conn.modify_error = None
    summary = asyncio.run(manager.async_cleanup_expired())
    assert summary["deleted"] == 1 and manager.public_users() == []
    assert manager.last_error() is None


def test_cleanup_not_exist_counts_as_deleted():
    manager, conn = make_manager()
    seed(manager, conn, temp_record())
    conn.delete_error = TTLockError("LOCK_PASSWORD_NOT_EXIST")
    summary = asyncio.run(manager.async_cleanup_expired())
    assert summary["deleted"] == 1 and manager.public_users() == []


def test_manual_delete_randomize_and_pending():
    manager, conn = make_manager()
    record = seed(manager, conn, perm_record())
    conn.delete_error = TTLockError("OPERATE_FAILED")
    result = asyncio.run(manager.async_delete_user(user_id=record["id"]))
    assert result["randomized"] and not result["deleted"]
    assert "9-digit dummy" in result["message"]
    assert record["pin"] == ""  # dummy PIN discarded, never stored
    assert manager.public_users()[0]["pin_masked"] == ""

    manager, conn = make_manager()
    record = seed(manager, conn, perm_record())
    conn.delete_error = TTLockError("timed out")
    conn.modify_error = TTLockError("timed out")
    result = asyncio.run(manager.async_delete_user(user_id=record["id"]))
    assert result["pending_cleanup"] and record["delete_requested"]
    # permanent PIN stays pending until a later cleanup succeeds
    conn.delete_error = conn.modify_error = None
    summary = asyncio.run(manager.async_cleanup_expired())
    assert summary["deleted"] == 1 and manager.public_users() == []


# --- slot reuse on add -------------------------------------------------


def _randomized_seed(manager, conn, record):
    seed(manager, conn, record)
    conn.delete_error = TTLockError("OPERATE_FAILED")
    asyncio.run(manager.async_cleanup_expired()) if record[
        "access_type"
    ] == "temporary" else asyncio.run(
        manager.async_delete_user(user_id=record["id"])
    )
    conn.delete_error = None
    modify = [c for c in conn.calls if c[0] == "modify"]
    record["_dummy_pin_for_test"] = modify[0][2]["new_code"]
    conn.calls.clear()
    assert record["randomized"] is True and record["pin"] == ""
    return record


def test_add_reuses_dummy_slot_number_as_new_entry():
    manager, conn = make_manager()
    old = _randomized_seed(manager, conn, temp_record(slot=3))
    dummy_pin = old.pop("_dummy_pin_for_test")
    result = asyncio.run(
        manager.async_add_user(
            name="Next guest", pin="246810", **future_temp_kwargs()
        )
    )
    # no modify/delete of the dummy (PIN discarded): plain new entry.
    # 3.19.0 slot pool: lowest available gap (1) fills before the
    # dummy-held slot (3), so the dummy record stays for later reuse.
    assert [c[0] for c in conn.calls] == ["add"]
    assert result["slot"] == 1 and result["reused_slot"] is None
    users = manager.public_users()
    assert len(users) == 2
    guest = [u for u in users if u["name"] == "Next guest"][0]
    assert guest["status"] == "active" and guest["slot"] == 1
    assert manager.status_counts()["randomized"] == 1
    # dummy entry remains on the lock, unknown; guest PIN added
    assert dummy_pin in conn.lock_pins and "246810" in conn.lock_pins
    assert dummy_pin not in json.dumps(manager._data)
    assert dummy_pin not in json.dumps(result)


def test_add_reuses_dummy_slot_number_type_mismatch():
    manager, conn = make_manager()
    old = _randomized_seed(manager, conn, perm_record(slot=4))
    dummy_pin = old.pop("_dummy_pin_for_test")
    result = asyncio.run(
        manager.async_add_user(
            name="Guest", pin="135790", **future_temp_kwargs()
        )
    )
    assert [c[0] for c in conn.calls] == ["add"]
    # lowest gap (1) before dummy slot (4), per slot-pool rules
    assert result["slot"] == 1 and result["reused_slot"] is None
    assert manager.active_count() == 1
    assert dummy_pin in conn.lock_pins  # dummy entry unreclaimable


def test_add_failure_keeps_dummy_record():
    manager, conn = make_manager()
    old = _randomized_seed(manager, conn, temp_record(slot=3))
    old.pop("_dummy_pin_for_test")
    conn.add_error = TTLockError("timed out")
    try:
        asyncio.run(
            manager.async_add_user(
                name="Guest", pin="246810", **future_temp_kwargs()
            )
        )
        raise AssertionError("add should have raised")
    except HomeAssistantError:
        pass
    assert old in manager._records()  # slot tracking intact
    assert manager.status_counts()["randomized"] == 1


def test_forget_dummy_frees_slot_number():
    manager, conn = make_manager()
    old = _randomized_seed(manager, conn, perm_record(slot=2))
    dummy_pin = old.pop("_dummy_pin_for_test")
    result = asyncio.run(manager.async_delete_user(user_id=old["id"]))
    assert result["randomized"] and not result["deleted"]
    assert "forgotten" in result["message"]
    assert manager.public_users() == []
    assert dummy_pin in conn.lock_pins  # entry stays, unknown
    assert not [c for c in conn.calls if c[0] in ("delete", "modify")]


def test_add_cleans_expired_first_and_reuses_slot():
    manager, conn = make_manager()
    seed(manager, conn, temp_record(slot=1))
    conn.delete_error = TTLockError("OPERATE_FAILED")  # forces randomise
    result = asyncio.run(
        manager.async_add_user(
            name="Guest", pin="246810", **future_temp_kwargs()
        )
    )
    kinds = [c[0] for c in conn.calls]
    # delete attempt (cleanup) -> modify to dummy -> add guest entry
    assert kinds == ["delete", "modify", "add"], kinds
    assert result["slot"] == 1 and result["cleanup"]["randomized"] == 1
    assert manager.active_count() == 1


def test_refresh_cleans_expired():
    manager, conn = make_manager()
    seed(manager, conn, temp_record())
    seed(manager, conn, perm_record())
    count = asyncio.run(manager.async_refresh_users())
    assert count == 1  # only the permanent PIN remains on the lock
    assert [u["name"] for u in manager.public_users()] == ["Resident"]
    assert manager.last_cleanup()["deleted"] == 1


# --- wiring / version ---------------------------------------------------


def test_wiring_and_version():
    init = (PKG_DIR / "__init__.py").read_text()
    assert "async_track_time_interval" in init
    assert "EXPIRY_CLEANUP_INTERVAL_MINUTES" in init
    assert "entry.async_on_unload" in init
    assert "ttlock-users-panel.js?v=3.19.0" in init
    conn_src = (PKG_DIR / "connection.py").read_text()
    assert "async def async_modify_passcode" in conn_src
    assert "client.passcodes.modify" in conn_src
    const = (PKG_DIR / "const.py").read_text()
    assert 'USER_MANAGER_VERSION = "3.19.0"' in const
    assert "EXPIRY_CLEANUP_INTERVAL_MINUTES = 15" in const
    manifest = json.loads((PKG_DIR / "manifest.json").read_text())
    assert manifest["version"] == "3.19.0"
    sensor = (PKG_DIR / "managed_users_sensor.py").read_text()
    for needle in (
        "active_count",
        "expired_count",
        "pending_cleanup_count",
        "slots_used",
        "slot_pool",
        "slots_used_count",
        "slots_free",
        "capacity_note",
        "dummy_rotation",
        '"locked"',
    ):
        assert needle in sensor, needle
    services = (PKG_DIR / "user_services.py").read_text()
    assert "SupportsResponse.OPTIONAL" in services


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"PASS {name}")
    print("all expiry cleanup tests passed")
