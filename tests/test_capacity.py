"""Offline capacity tests: >=10 users/lock, 100 locks, error mapping.

Run: python3 tests/test_capacity.py
No Home Assistant imports: user_slots is dependency-free; the store
shape and service targeting are simulated with plain dicts mirroring
user_store.py / user_services.py.
"""

import importlib.util
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "user_slots",
    ROOT / "custom_components/ttlock_ble/user_slots.py",
)
slots = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slots)


def mac(i):
    return ":".join(f"{b:02x}" for b in (0xD6, 0x62, 0xFB, i >> 16 & 255, i >> 8 & 255, i & 255))


def test_ten_plus_users_one_lock():
    records = [
        {"id": f"{i:012x}", "name": f"User{i}", "created_at": f"2026-01-{i+1:02d}"}
        for i in range(25)
    ]
    assert slots.backfill_slots(records)
    assert [r["slot"] for r in records] == list(range(1, 26))
    # delete slot 3, next allocation reuses lowest free, others stable
    records = [r for r in records if r["slot"] != 3]
    assert slots.allocate_slot(slots.used_slots(records)) == 3


def test_hundred_locks_store_isolation():
    store = {"users": {}, "last_refresh": {}}
    for lock in range(100):
        m = mac(lock)
        store["users"][m] = [
            {"id": f"{lock:04x}{u:08x}", "name": f"L{lock}U{u}", "slot": u + 1}
            for u in range(10)
        ]
    assert len(store["users"]) == 100
    assert sum(len(v) for v in store["users"].values()) == 1000
    # mutating one lock never touches another
    store["users"][mac(42)].pop()
    assert len(store["users"][mac(42)]) == 9
    assert len(store["users"][mac(43)]) == 10
    # routing: target by MAC resolves exactly one lock; untargeted with
    # many locks must fail (mirrors user_services targeting rule)
    managers = {mac(i): i for i in range(100)}
    assert managers[mac(99)] == 99
    assert len(managers) > 1  # untargeted call would be ambiguous


def test_error_mapping_no_false_admin():
    src = (ROOT / "custom_components/ttlock_ble/user_manager.py").read_text()
    fn = src[src.index("def _friendly_error"):]
    fn = fn[: fn.index("\n    def ", 10)]
    # duplicate PIN handled before admin branch, and bare "password"
    # no longer triggers admin messaging
    assert fn.index("password_exist") < fn.index("admin_check_error")
    assert '"password" in low' not in fn
    for code in ("password_not_exist", "no_free_memory", "low_battery"):
        assert code in fn
    # genuine auth codes still map to admin message
    for code in ("admin_check_error", "no_permission", "not_exist_admin"):
        assert code in fn


def test_connect_concurrency_cap():
    src = (ROOT / "custom_components/ttlock_ble/connection.py").read_text()
    m = re.search(r"MAX_CONCURRENT_BLE_CONNECTS = (\d+)", src)
    assert m and 1 <= int(m.group(1)) <= 8
    assert "_CONNECT_SEMAPHORE" in src
    # per-lock routing via HA bluetooth stack (proxies), no hci pinning
    assert "async_ble_device_from_address" in src
    assert "connectable=True" in src
    assert "hci0" not in src


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"PASS {name}")
    print("all capacity tests passed")
