"""Sidebar panel + wording checks (offline, source-level)."""
import json, pathlib
root = pathlib.Path(__file__).resolve().parent.parent
init = (root/"custom_components/ttlock_ble/__init__.py").read_text()
assert 'PANEL_TITLE = "TTLock Users"' in init
assert 'PANEL_URL_PATH = "ttlock-users"' in init
assert "require_admin=True" in init
assert "async_register_built_in_panel" in init
assert "async_register_static_paths" in init
js = (root/"custom_components/ttlock_ble/ttlock-users-panel.js").read_text()
www = (root/"www/ttlock-user-manager-card.js").read_text()
assert js == www
for needle in ["ttlock-users-panel", "TTLock Users & Locks", "Verify connection",
               "no passcode to enter", "New user's PIN", "Users on this lock", "um-show-pin", "Show PIN", "Hide PIN", "Expired / Overstayed", "Expired · Not active", "Details", "slots_free", "capacity_note",
               "pending cleanup", "dummy/inactive (dummy PIN set), slot reusable", "slots", "um-toggle-expired"]:
    assert needle in js, needle
assert "Test BLE + admin" not in js
assert "Admin Passcode configured" not in js
man = json.loads((root/"custom_components/ttlock_ble/manifest.json").read_text())
assert man["version"] == "3.19.0" and "frontend" in man["dependencies"]
en = json.loads((root/"custom_components/ttlock_ble/translations/en.json").read_text())
menu = en["options"]["step"]["init"]["menu_options"]
assert "create a keypad PIN" in menu["add_user"]
assert "Bluetooth" in menu["verify_connection"]
print("panel/wording tests passed")
