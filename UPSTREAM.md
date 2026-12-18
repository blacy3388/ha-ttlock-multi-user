# Upstream tracking

Base: roquerodrigo/ha-ttlock-ble **3.13.2** (MIT). This fork:
**3.19.0** (3.14.0 was the single-lock merge draft, never released;
3.15.0 adds multi-lock; 3.15.1 fixes misleading admin-authorization
error messages and caps simultaneous BLE connect attempts;
3.16.0 renames the integration to TTLock BLE+USERS+MULTILOCK and
adds Configure-menu Add-user / Verify-connection fields;
3.17.0 adds the admin-only "TTLock Users" sidebar panel and clearer
wording in the Configure menu and card; 3.18.0 adds temporary-PIN
expiry cleanup: expired PINs are deleted properly, or overwritten in
place with a crypto-random 9-digit dummy PIN when the lock refuses
the delete (dummy/inactive user in the same slot; dummy PIN discarded,
never stored/logged, slot number reused for the next guest;
same fallback for permanent deletes); pending cleanup retries every
15 minutes, on refresh, and before adding a user; 3.19.0 adds the
managed slot pool (default 20/lock, admin-set 10-50 in options,
lowest-gap fill, plain pool-full error), weekly dummy-rotation
due tracking/reporting (in-place rotation impossible: dummy PIN
discarded and modify needs the old code, no passcode-id modify),
expired-today vs Expired/Overstayed panel folders, and accurate
locked/lock_state on the managed-users sensor refreshed on
advertisements/push events/state reads).

Policy: upstream files we don't need to change stay byte-identical;
our feature lives in new files where possible, so upstream releases
merge cleanly.

## Changed upstream files (exact list)

| File | Why |
|---|---|
| `custom_components/ttlock_ble/__init__.py` | migration call, per-lock user managers, service register/unregister, TTLock Users sidebar panel |
| `custom_components/ttlock_ble/const.py` | user-management constants |
| `custom_components/ttlock_ble/manifest.json` | version, documentation/issue_tracker → this repo |
| `custom_components/ttlock_ble/sensor.py` | managed-users sensor per managed lock |
| `custom_components/ttlock_ble/connection.py` | strict `async_add_passcode`/`async_delete_passcode`/`async_modify_passcode` wrappers |
| `custom_components/ttlock_ble/data/runtime.py` | `user_managers` dict on runtime_data |
| `custom_components/ttlock_ble/ttlock-users-panel.js` | new: sidebar panel + card UI served by the integration |
| `custom_components/ttlock_ble/options_flow.py` | Configure menu: Add new user / Verify connection / Settings |
| `custom_components/ttlock_ble/translations/en.json` | new name + Configure-menu strings (he/pt-BR fall back for new strings) |

## New files (ours)

- `custom_components/ttlock_ble/user_manager.py`
- `custom_components/ttlock_ble/user_services.py`
- `custom_components/ttlock_ble/user_store.py`
- `custom_components/ttlock_ble/user_slots.py`
- `custom_components/ttlock_ble/user_expiry.py`
- `custom_components/ttlock_ble/managed_users_sensor.py`
- `custom_components/ttlock_ble/migration.py`
- `custom_components/ttlock_ble/services.yaml`
- `www/ttlock-user-manager-card.js`
- `hacs.json`, `README.md`, `LICENSE`, `UPSTREAM.md`,
  `apply-overlay.sh`, `overlay/`

Everything else under `custom_components/ttlock_ble/` is upstream,
byte-identical to 3.13.2.

## Merging a new upstream release

1. Clone/fetch upstream at the new tag into a scratch checkout.
2. Run `./apply-overlay.sh <checkout>` — copies the changed+new files
   above over it (`overlay/` mirrors those paths).
3. Review `git diff` in the checkout: if upstream changed any of the
   changed files, re-apply our hunks by hand instead of taking the
   overlay copy wholesale.
4. Bump `manifest.json` version (keep ahead of upstream, e.g.
   upstream 3.14.x → fork 3.15.x+), update this file's base version.
5. Run tests (`tests/test_multilock.py`, slot tests), py_compile,
   node --check the card.
6. Copy the result into this repo, commit, tag a release; HACS custom
   repository users get the update.

Update path: this repo (blacy3388/ha-ttlock-multi-user) installed via
HACS custom repository. Do not also install upstream ha-ttlock-ble —
same domain `ttlock_ble`; they would overwrite each other.
