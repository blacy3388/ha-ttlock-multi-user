"""Offline slot-pool + dummy-rotation + lock-state tests (3.19.0).

Mocked lock, no real PINs. Run: python3 tests/test_slot_pool.py
"""

import asyncio
from datetime import datetime, timedelta
from enum import IntEnum
import importlib
import json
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
_stub("homeassistant.helpers.dispatcher", async_dispatcher_send=lambda *a, **k: None)
_stub("homeassistant.helpers.storage", Store=_Store)
_stub("homeassistant.util")
_stub(
    "homeassistant.util.dt",
    now=lambda: datetime.now().astimezone(),
    parse_datetime=lambda v: datetime.fromisoformat(str(v).replace("Z", "+00:00")),
    as_local=lambda dt: dt.astimezone(),
)


class KeyboardPwdType(IntEnum):
    PERMANENT = 1
    PERIOD = 3


class TTLockError(Exception):
    pass


_stub("ttlock_ble", KeyboardPwdType=KeyboardPwdType, TTLockError=TTLockError)
pkg = _stub("ttlock_pkg")
pkg.__path__ = [str(PKG_DIR)]
um = importlib.import_module("ttlock_pkg.user_manager")
slots = importlib.import_module("ttlock_pkg.user_slots")
expiry = importlib.import_module("ttlock_pkg.user_expiry")

MAC = "aa:bb:cc:dd:ee:ff"


class FakeConnection:
    def __init__(self):
        self.key = types.SimpleNamespace(
            lockMac=MAC, lockAlias="Test lock", adminPs="9999",
            userType=1, is_admin=lambda: True,
        )
        self.calls = []
        self.lock_pins = {}

    async def async_add_passcode(self, pin, **kwargs):
        self.calls.append(("add", pin))
        if pin in self.lock_pins:
            raise TTLockError("LOCK_PASSWORD_EXIST")
        self.lock_pins[pin] = kwargs.get("pwd_type")

    async def async_delete_passcode(self, pin, **kwargs):
        self.calls.append(("delete", pin))
        self.lock_pins.pop(pin, None)

    async def async_modify_passcode(self, pin, *, new_code=None, validity=None):
        self.calls.append(("modify", pin))
        self.lock_pins[new_code] = self.lock_pins.pop(pin)

    async def async_get_passcodes(self):
        return [{"pin": pin} for pin in self.lock_pins]


def make_manager(slot_pool=None):
    hass = types.SimpleNamespace(data={})
    connection = FakeConnection()
    manager = um.TTLockUserManager(hass, connection, slot_pool=slot_pool)
    asyncio.run(manager.async_load())
    return manager, connection


def seed(manager, connection, slot, pin=None, **extra):
    record = {
        "id": f"id{slot}", "slot": slot, "name": f"User{slot}",
        "pin": pin or f"7000{slot:02d}", "access_type": "permanent",
        "start": None, "end": None, "verified": True,
        "created_at": "2026-01-01T00:00:00", **extra,
    }
    manager._data["users"].setdefault(MAC, []).append(record)
    if record["pin"]:
        connection.lock_pins[record["pin"]] = KeyboardPwdType.PERMANENT
    return record


def add(manager, name="Guest", pin="246810"):
    return asyncio.run(manager.async_add_user(
        name=name, pin=pin, access_type="permanent"))


# --- pure pool logic ---------------------------------------------------

def test_clamp_and_pool_status():
    assert slots.clamp_slot_pool(None) == 20
    assert slots.clamp_slot_pool(5) == 10
    assert slots.clamp_slot_pool(99) == 50
    assert slots.clamp_slot_pool("30") == 30
    records = [{"slot": 1}, {"slot": 3, "randomized": True}, {"slot": 25}]
    info = slots.pool_status(records, 20)
    assert info["slot_pool"] == 20 and info["slots_used_count"] == 2
    assert info["slots_free"] == 19 and info["dummy_count"] == 1
    assert not info["pool_full"]
    # lowest available gap (2) wins over dummy slot (3)
    assert slots.plan_next_slot(records, 20) == (2, None)
    # dummy is lowest available -> reuse its number
    records = [{"slot": 1}, {"slot": 2, "randomized": True}]
    slot, dummy = slots.plan_next_slot(records, 20)
    assert slot == 2 and dummy is records[1]
    full = [{"slot": i} for i in range(1, 21)]
    assert slots.plan_next_slot(full, 20) is None
    assert slots.pool_status(full, 20)["slots_free"] == 0


# --- manager add / pool full -------------------------------------------

def test_add_fills_lowest_gap():
    manager, conn = make_manager()
    seed(manager, conn, 1)
    seed(manager, conn, 3)
    result = add(manager)
    assert result["slot"] == 2
    assert result["slot_pool"] == 20 and result["slots_free"] == 17
    assert result["slots_used_count"] == 3


def test_pool_full_plain_error_no_lock_write():
    manager, conn = make_manager(slot_pool=10)
    for slot in range(1, 11):
        seed(manager, conn, slot)
    conn.calls.clear()
    try:
        add(manager)
        raise AssertionError("add should have raised pool full")
    except HomeAssistantError as err:
        assert "Slot pool full" in str(err)
        assert "Increase the slot pool" in str(err)
    assert conn.calls == []  # nothing written to the lock
    # increasing the pool (admin setting) lets the same add through
    assert manager.set_slot_pool(999) == 50
    assert add(manager)["slot"] == 11


def test_existing_above_pool_untouched_and_gaps_fill():
    manager, conn = make_manager(slot_pool=10)
    for slot in range(11, 21):  # 10 legacy users, all above pool
        seed(manager, conn, slot)
    result = add(manager)
    assert result["slot"] == 1  # gap inside pool fills first
    assert len(manager.public_users()) == 11
    assert manager.slot_pool_info()["slots_used_count"] == 11
    assert manager.slot_pool_info()["slots_free"] == 9


def test_dummy_slot_reuse_counts_free():
    manager, conn = make_manager(slot_pool=10)
    for slot in range(1, 11):
        seed(manager, conn, slot)
    dummy = manager._records()[4]
    dummy.update(pin="", randomized=True, cleanup_state="randomized",
                 last_rotated=datetime.now().isoformat(timespec="seconds"))
    result = add(manager)
    assert result["slot"] == 5 and result["reused_slot"] == 5
    assert dummy not in manager._records()


# --- dummy rotation scheduling ------------------------------------------

def test_dummy_rotation_due_tracked_not_replaced():
    manager, conn = make_manager()
    old = (datetime.now() - timedelta(days=8)).isoformat(timespec="seconds")
    seed(manager, conn, 1, pin="", randomized=True,
         cleanup_state="randomized", access_type="temporary",
         end=(datetime.now() - timedelta(days=8)).isoformat(timespec="minutes"),
         randomized_at=old, last_rotated=old)
    public = manager.public_users()[0]
    assert public["dummy"] and public["rotation_due"] is True
    assert public["last_rotated"] == old
    assert public["end"] and public["expired_date"] == public["end"]
    assert public["status"] == "randomized"
    conn.calls.clear()
    summary = asyncio.run(manager.async_cleanup_expired())
    assert summary["dummy_rotation_due"] == 1
    assert summary["dummy_rotation"]["rotatable"] is False
    # no new dummy entry, no modify attempt: lock memory not filled
    assert conn.calls == []
    rotation = manager.dummy_rotation()
    assert rotation["rotation_interval_days"] == 7
    assert "cannot be rotated in place" in rotation["limitation"]


def test_dummy_rotation_not_due_within_week():
    now = datetime.now()
    record = {"randomized": True, "slot": 1,
              "last_rotated": (now - timedelta(days=6)).isoformat()}
    status = expiry.dummy_rotation_status(record, now)
    assert status["rotation_due"] is False
    assert expiry.dummy_rotation_status({"slot": 1}, now) is None


# --- lock state accuracy -------------------------------------------------

def test_lock_state_provider_and_push_precedence():
    manager, _conn = make_manager()
    assert manager.lock_state()["lock_state"] == "unknown"
    assert manager.lock_state()["locked"] is None
    import time
    manager.lock_state_provider = lambda: {
        "locked": True, "observed_at": time.monotonic() - 60}
    assert manager.lock_state()["lock_state"] == "locked"
    # auto-relock/unlock push noted later wins over stale snapshot
    manager.note_lock_state(False)
    state = manager.lock_state()
    assert state["locked"] is False and state["lock_state"] == "unlocked"
    assert state["lock_state_age_seconds"] is not None
    # newer advertisement snapshot (auto-relock) wins again
    manager.lock_state_provider = lambda: {
        "locked": True, "observed_at": time.monotonic() + 1}
    assert manager.lock_state()["locked"] is True


# --- wiring / wording ------------------------------------------------------

def test_sensor_and_panel_wiring():
    sensor = (PKG_DIR / "managed_users_sensor.py").read_text()
    for needle in ("slot_pool", "slots_used_count", "slots_free",
                   "dummy_count", "expired_count", "capacity_note",
                   "dummy_rotation", '"locked"', '"lock_state"',
                   "event_signal", "state_signal", "async_add_listener"):
        assert needle in sensor, needle
    const = (PKG_DIR / "const.py").read_text()
    assert ('"Model dependent, commonly 150-250 passcodes; "'
            in const and "exact model capacity not confirmed" in const)
    assert 'USER_MANAGER_VERSION = "3.19.0"' in const
    js = (PKG_DIR / "ttlock-users-panel.js").read_text()
    for needle in ("Expired / Overstayed", "Expired · Not active",
                   "Pending cleanup · Not active", "um-toggle-expired",
                   "Details", "slots_free", "capacity_note",
                   "alert-row"):
        assert needle in js, needle
    options = (PKG_DIR / "options_flow.py").read_text()
    assert "apply_slot_pool_options" in options
    assert "NumberSelector" in options
    init = (PKG_DIR / "__init__.py").read_text()
    assert "lock_state_provider" in init
    assert "ttlock-users-panel.js?v=3.19.0" in init


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"PASS {name}")
    print("all slot pool tests passed")
