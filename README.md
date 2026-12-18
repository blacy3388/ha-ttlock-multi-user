# TTLock BLE Multi-User

Home Assistant integration for TTLock smart locks over Bluetooth, with
**multi-lock keypad user management** built in: create, revoke and
verify named PIN users (permanent or temporary) on every admin-capable
TTLock on your account, locally over BLE — no gateway needed.

## Fork attribution

This is a fork of
[roquerodrigo/ha-ttlock-ble](https://github.com/roquerodrigo/ha-ttlock-ble)
(MIT licensed, see `LICENSE`), which provides the lock/unlock, battery,
events and credential features. All credit for the base integration and
the [ttlock-ble](https://github.com/roquerodrigo/ttlock-ble) library
goes to the upstream author. This fork adds user management (formerly a
separate `ttlock_user_manager` integration) merged into `ttlock_ble`,
with multi-lock support. Upstream files we don't need to change are kept
byte-identical; see `UPSTREAM.md` for the exact changed-files list and
how upstream releases are merged.

Unofficial: not affiliated with TTLock / Sciener.

## User management

Every lock whose key is an admin key carrying its admin passcode gets:

- a **Managed users** sensor on the lock device (user count, masked
  PINs, verified status, stable numeric slot per user);
- services to manage its keypad PINs:

| Service | Purpose |
|---|---|
| `ttlock_ble.add_user` | Add a named permanent/temporary PIN user |
| `ttlock_ble.delete_user` | Revoke one managed user |
| `ttlock_ble.delete_all_managed_users` | Revoke all managed users on a lock |
| `ttlock_ble.refresh_users` | Read the lock's passcode list and verify users |
| `ttlock_ble.test_admin` | Test BLE + admin authorization |

Target a lock with `lock_mac`, `entity_id` (lock or managed-users
sensor) or `device_id`. With a single managed lock the target may be
omitted; with several locks an untargeted call fails instead of
guessing. `ttlock_user_manager.*` aliases are kept for one release for
compatibility with the old standalone integration.

Notes:

- Only PINs created through this integration are listed/managed;
  PINs created in the TTLock app are not shown.
- Full PINs are stored in Home Assistant local storage (so they can be
  revoked) and are never shown in entity attributes or logs.
- A dashboard card is included at `www/ttlock-user-manager-card.js`
  (copy to `config/www/`, add as a Lovelace module resource, then use
  `type: custom:ttlock-user-manager-card`). With more than one lock it
  shows a lock selector.

## Installation (HACS custom repository)

1. HACS → ⋮ → Custom repositories → add
   `blacy3388/ha-ttlock-multi-user`, type **Integration**.
2. Install **TTLock BLE Multi-User**, restart Home Assistant.
3. Settings → Devices & services → Add integration → **TTLock BLE**,
   sign in to your TTLock account (every lock on the account is added)
   or add a lock manually with its key.

If you previously used the standalone TTLock User Manager integration,
your managed users carry over automatically; afterwards disable (don't
delete, if you want a fallback) the old integration entry.

Requirements: Home Assistant 2026.12.2+, Bluetooth adapter or ESPHome
Bluetooth proxy in range of the locks.

## License

MIT — see `LICENSE`. Upstream copyright retained.
