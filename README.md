# TTLock BLE+USERS+MULTILOCK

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

Easiest: the **TTLock Users** shortcut in the Home Assistant sidebar
(admin only) opens a page for adding/managing users and locks: pick a
lock, **Verify connection** if Bluetooth is weak, add a user (name +
new user's PIN, permanent or temporary), see/delete users on the lock.
No admin passcode to enter anywhere — the PIN you type is the new
user's PIN. If the sidebar item does not appear after updating,
reopen/refresh the app.

Expired temporary PINs are cleaned up automatically (every 15
minutes, on refresh, and before adding a user): deleted properly
where the lock allows it, otherwise overwritten in place with a
random 9-digit dummy PIN nobody knows — a dummy/inactive user stays
in the same slot. The dummy PIN is discarded as soon as it is
written: never stored, logged, or shown; the next guest reuses the
slot number with a new PIN as a new lock entry. The same fallback
applies when deleting a permanent user. Tradeoff: each refused
delete leaves one dummy entry on the lock (unknown PIN, cannot be
reclaimed) using a passcode place (firmware holds ~150), so a lock
that always refuses deletes will eventually fill up. A future
option is storing the dummy PIN encrypted (AES-GCM/Fernet, key in
the HA config entry/secrets, never in the same store) to allow
modifying/deleting the dummy entry itself; discard is preferred.
If the lock is out of Bluetooth range the PIN shows as *pending
cleanup* and is retried automatically. The sensor counts active
users only; expired/pending/dummy entries are in its
attributes and under "Expired & inactive" in the panel.

The same fields are also under **Settings → Devices & services →
TTLock BLE+USERS+MULTILOCK → Configure**:

- **Add new user — create a keypad PIN on a lock**;
- **Verify connection — test Bluetooth + admin for a lock**;
- **Settings — connection options for this entry**.

The same operations are also available as services:

Every lock whose key is an admin key carrying its admin passcode gets:

- a **Managed users** sensor on the lock device (user count, masked
  PINs, verified status, stable numeric slot per user);
- services to manage its keypad PINs:

| Service | Purpose |
|---|---|
| `ttlock_ble.add_user` | Add a named permanent/temporary PIN user |
| `ttlock_ble.delete_user` | Revoke one managed user (overwrites with a random 9-digit dummy PIN if the lock refuses the delete; response data says which) |
| `ttlock_ble.delete_all_managed_users` | Revoke all managed users on a lock |
| `ttlock_ble.refresh_users` | Clean up expired PINs, then read the lock's passcode list and verify users |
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
2. Install **TTLock BLE+USERS+MULTILOCK**, restart Home Assistant.
3. Settings → Devices & services → Add integration → **TTLock BLE+USERS+MULTILOCK**,
   sign in to your TTLock account (every lock on the account is added)
   or add a lock manually with its key.

If you previously used the standalone TTLock User Manager integration,
your managed users carry over automatically; afterwards disable (don't
delete, if you want a fallback) the old integration entry.

Requirements: Home Assistant 2026.12.2+, Bluetooth adapter or ESPHome
Bluetooth proxy in range of the locks.

## Capacity and multi-floor (guesthouse) setups

Designed for at least **10 managed PIN users per lock** (no artificial
cap in this integration; the lock firmware's own passcode limit is the
ceiling) and up to **100 TTLock devices** across locations. Each lock
gets its own user manager, Managed users sensor, records and numeric
slots, keyed by lock MAC in one shared store. Simultaneous BLE connect
attempts are capped process-wide (4) so restarts don't storm your
Bluetooth proxies; commands to each lock are serialised per lock.

Locks do not need to be near the Home Assistant host. Connections go
through the Home Assistant Bluetooth stack, which routes each lock to
the best **connectable** scanner that can reach it — nothing is pinned
to a local adapter. Recommended guesthouse layout:

- One **ESPHome Bluetooth proxy with active (connectable) connections
  enabled** per floor (or per few rooms), placed near the locks on
  that floor, on wired Ethernet or strong Wi-Fi. Passive-only proxies
  can see advertisements but cannot run user-management commands.
- ESPHome proxies support only a few simultaneous active connections
  each (typically 3), so spread locks across proxies; a proxy per
  floor is the right granularity.
- Name each lock by floor/room in the TTLock app / Home Assistant
  device registry and assign HA areas per floor, so the card's lock
  selector and service targeting (`lock_mac` / `entity_id` /
  `device_id`) stay unambiguous at 100 locks.
- **Permanent connection** is an entry-wide option that holds a BLE
  session to every lock and polls state every 2 seconds. At guesthouse
  scale leave it **off** unless you have enough proxies: locks are
  then contacted on demand (commands, user management) and via
  advertisements, which is far gentler on proxies and lock batteries.
  With it on, each lock permanently occupies one proxy connection
  slot.

## License

MIT — see `LICENSE`. Upstream copyright retained.
