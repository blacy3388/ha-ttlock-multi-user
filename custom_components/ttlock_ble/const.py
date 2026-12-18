"""Constants for ttlock_ble (merged draft: + user management)."""

from __future__ import annotations

from logging import Logger, getLogger

LOGGER: Logger = getLogger(__package__)

DOMAIN = "ttlock_ble"
MANUFACTURER = "TTLock"
ATTRIBUTION = "Data provided by the TTLock cloud and on-lock BLE"

CONF_PERMANENT_CONNECTION = "permanent_connection"
CONF_CLOUD_APP = "cloud_app"
DEFAULT_CLOUD_APP = "dlock_xp"

CLOUD_ERR_NEW_DEVICE_LOGIN = -1014
HTTP_STATUS_UNAUTHORIZED = frozenset({401, 403})

# --- User management (merged from ttlock_user_manager v0.1.11) ---
# Per-lock manual Admin Passcode fallback, migrated from the old
# ttlock_user_manager entry: entry.options[CONF_USER_MANAGERS] =
# {formatted_mac: {"admin_passcode": "..."}}. Normally unused: the
# VirtualKey carries its own adminPs. Locks present here (or with
# can_administer(key)) get a managed-users sensor + services.
CONF_USER_MANAGERS = "user_managers"
CONF_ADMIN_PASSCODE = "admin_passcode"
# Managed slot pool per lock (3.19.0): entry.options[CONF_USER_MANAGERS]
# [formatted_mac][CONF_SLOT_POOL], admin-set in Configure -> Settings,
# clamped to [SLOT_POOL_MIN, SLOT_POOL_MAX]. A top-level
# entry.options[CONF_SLOT_POOL] is honoured as a fallback default.
CONF_SLOT_POOL = "slot_pool"
SLOT_POOL_DEFAULT = 20
SLOT_POOL_MIN = 10
SLOT_POOL_MAX = 50
# Honest capacity wording: the pool is a managed-slot budget, not the
# lock's hardware passcode capacity, which varies by model.
CAPACITY_NOTE = (
    "Model dependent, commonly 150-250 passcodes; "
    "exact model capacity not confirmed"
)
# Dummy (randomised) entries are due a PIN rotation weekly. Rotation
# in place is not currently possible (see user_expiry.py): the dummy
# PIN is discarded and the SDK modify call needs the old code, with no
# passcode-id based modify. Due state is tracked/reported instead of
# adding a fresh dummy entry every week (that would fill the lock).
DUMMY_ROTATION_INTERVAL_DAYS = 7

ACCESS_PERMANENT = "permanent"
ACCESS_TEMPORARY = "temporary"

SERVICE_ADD_USER = "add_user"
SERVICE_DELETE_USER = "delete_user"
SERVICE_REFRESH_USERS = "refresh_users"
SERVICE_DELETE_ALL_MANAGED = "delete_all_managed_users"
SERVICE_TEST_ADMIN = "test_admin"
USER_SERVICES = (
    SERVICE_ADD_USER,
    SERVICE_DELETE_USER,
    SERVICE_REFRESH_USERS,
    SERVICE_DELETE_ALL_MANAGED,
    SERVICE_TEST_ADMIN,
)
# Transition aliases: old service domain, registered by ttlock_ble for
# one release so the existing card/automations/SREX draft keep working.
# HA's service registry does not require the domain to match the
# registering integration; services.yaml descriptions only load for
# DOMAIN, so aliases work but show no UI description. Remove after
# card + SREX + automations move to ttlock_ble.*.
LEGACY_SERVICE_DOMAIN = "ttlock_user_manager"

ATTR_LOCK_MAC = "lock_mac"
ATTR_NAME = "name"
ATTR_PIN = "pin"
ATTR_ACCESS_TYPE = "access_type"
ATTR_START = "start"
ATTR_END = "end"
ATTR_USER_ID = "user_id"
ATTR_SLOT = "slot"

SIGNAL_USERS_UPDATED = f"{DOMAIN}_users_updated"
# Unchanged on purpose: existing managed users (incl. PINs) in
# .storage carry over untouched. Rename only in a later release with
# a Store migration, if ever.
STORAGE_KEY = "ttlock_user_manager.users"
STORAGE_VERSION = 1
USER_MANAGER_VERSION = "3.19.0"
# Expired temporary PINs are deleted (or randomised in place when the
# lock refuses the delete) on this interval per lock, plus on refresh
# and before adding a user. Pending cleanup retries on the same pass.
EXPIRY_CLEANUP_INTERVAL_MINUTES = 15
