"""TTLock BLE integration for Home Assistant."""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast

from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.helpers.device_registry import (
    async_entries_for_config_entry,
    format_mac,
)
from homeassistant.helpers.device_registry import (
    async_get as async_get_device_registry,
)
from homeassistant.helpers.event import async_track_time_interval

from ttlock_ble import VirtualKey

from .advertisement import TtlockBleAdvertisementTracker
from .clock_sync_store import async_get_clock_sync_store
from .command_journal import TtlockBleCommandJournal
from .connection import TtlockBleConnection
from .const import (
    CONF_ADMIN_PASSCODE,
    CONF_PERMANENT_CONNECTION,
    CONF_SLOT_POOL,
    DOMAIN,
    EXPIRY_CLEANUP_INTERVAL_MINUTES,
    LOGGER,
)
from .key_privileges import can_administer
from .migration import async_migrate_user_manager
from .user_manager import TTLockUserManager
from .user_services import (
    async_register_user_services,
    async_unregister_user_services,
)
from .coordinator import TtlockBleDataUpdateCoordinator
from .credential_store import async_get_credential_store
from .data import TtlockBleData, TtlockBleLogCursor
from .device_description_store import async_get_device_description_store
from .passcode_ledger import TtlockBlePasscodeLedger
from .record_store import async_get_record_store

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.device_registry import DeviceEntry

    from .data import (
        TtlockBleConfigData,
        TtlockBleConfigEntry,
        TtlockBleStoredKey,
    )

# Sidebar shortcut: "TTLock Users" page for adding/managing keypad
# users and locks, so it is not buried under Settings -> Configure.
PANEL_URL_PATH = "ttlock-users"
PANEL_TITLE = "TTLock Users"
PANEL_ICON = "mdi:account-key"
_FRONTEND_URL = "/ttlock_ble_frontend"
_PANEL_REGISTERED = f"{DOMAIN}_panel_registered"


async def _async_register_panel(hass: HomeAssistant) -> None:
    """Register the sidebar panel + its JS once; never break setup."""
    if hass.data.get(_PANEL_REGISTERED):
        return
    hass.data[_PANEL_REGISTERED] = True
    try:
        from homeassistant.components import frontend
        from homeassistant.components.http import StaticPathConfig

        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    f"{_FRONTEND_URL}/ttlock-users-panel.js",
                    str(Path(__file__).parent / "ttlock-users-panel.js"),
                    cache_headers=False,
                )
            ]
        )
        frontend.async_register_built_in_panel(
            hass,
            "custom",
            sidebar_title=PANEL_TITLE,
            sidebar_icon=PANEL_ICON,
            frontend_url_path=PANEL_URL_PATH,
            config={
                "_panel_custom": {
                    "name": "ttlock-users-panel",
                    "module_url": f"{_FRONTEND_URL}/ttlock-users-panel.js?v=3.19.0",
                    "embed_iframe": False,
                    "trust_external": False,
                }
            },
            require_admin=True,
        )
        LOGGER.info("Registered sidebar panel %r at /%s", PANEL_TITLE, PANEL_URL_PATH)
    except Exception:  # noqa: BLE001 - panel is a shortcut, locks matter more
        LOGGER.exception("Could not register TTLock Users sidebar panel")


async def async_setup(hass: HomeAssistant, config: dict) -> bool:  # noqa: ARG001
    """Register the sidebar panel when the integration loads."""
    await _async_register_panel(hass)
    return True


PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.LOCK,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
]


def _configured_macs(config: TtlockBleConfigData) -> set[str]:
    """Return the formatted MAC of every lock the entry currently holds."""
    return {format_mac(key["lockMac"]) for key in config["keys"]}


def _device_macs(device: DeviceEntry) -> set[str]:
    """Return the formatted MACs this integration stamped on a device."""
    return {identifier for domain, identifier in device.identifiers if domain == DOMAIN}


@callback
def _async_prune_stale_devices(
    hass: HomeAssistant,
    entry: TtlockBleConfigEntry,
    config: TtlockBleConfigData,
) -> None:
    """
    Drop registry devices whose lock left the entry's key set.

    Reauth and reconfigure replace `keys` wholesale with whatever the
    cloud returns, so a lock removed from the account would otherwise
    linger as a dead device until the user deletes it by hand.
    """
    device_registry = async_get_device_registry(hass)
    configured = _configured_macs(config)
    for device in async_entries_for_config_entry(device_registry, entry.entry_id):
        if not _device_macs(device) & configured:
            LOGGER.info(
                "Removing device %s: its lock is no longer in the entry's keys",
                device.name or device.id,
            )
            device_registry.async_remove_device(device.id)


async def async_remove_config_entry_device(
    hass: HomeAssistant,  # noqa: ARG001
    entry: TtlockBleConfigEntry,
    device_entry: DeviceEntry,
) -> bool:
    """Allow deleting a device once its lock is gone from the entry's keys."""
    config = cast("TtlockBleConfigData", entry.data)
    return not _device_macs(device_entry) & _configured_macs(config)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TtlockBleConfigEntry,
) -> bool:
    """Set up TTLock BLE from a config entry."""
    config = cast("TtlockBleConfigData", entry.data)
    await _async_register_panel(hass)
    _async_prune_stale_devices(hass, entry, config)
    # Merged user management: adopt ttlock_user_manager config if present.
    user_manager_config = await async_migrate_user_manager(hass, entry)
    stored_keys: list[TtlockBleStoredKey] = list(config["keys"])
    virtual_keys = [VirtualKey.from_dict(dict(k)) for k in stored_keys]

    permanent_connection = bool(entry.options.get(CONF_PERMANENT_CONNECTION, False))
    record_store = await async_get_record_store(hass)
    connections: dict[str, TtlockBleConnection] = {
        key.lockMac: TtlockBleConnection(
            hass,
            key,
            log_cursor=TtlockBleLogCursor(
                records=record_store.seen(key.lockMac),
                seeded=record_store.is_seeded(key.lockMac),
                on_move=partial(record_store.async_remember, key.lockMac),
            ),
        )
        for key in virtual_keys
    }
    # Only the permanent connection holds a session open. Otherwise the
    # lock is left alone until a command needs it, or until it advertises
    # that it has records worth reading.
    if permanent_connection:
        for connection in connections.values():
            await connection.async_start()

    description_store = await async_get_device_description_store(hass)
    clock_sync_store = await async_get_clock_sync_store(hass)
    credential_store = await async_get_credential_store(hass)
    coordinator = TtlockBleDataUpdateCoordinator(
        hass=hass,
        connections=connections,
        descriptions=description_store,
        clock_syncs=clock_sync_store,
        credentials=credential_store,
    )

    bluetooth_unsubs = TtlockBleAdvertisementTracker(hass, coordinator).async_register(
        virtual_keys,
    )
    passcode_ledger = TtlockBlePasscodeLedger(hass, credential_store, coordinator)
    for unsubscribe in passcode_ledger.async_track_learning(virtual_keys):
        entry.async_on_unload(unsubscribe)

    async def _stop_connections() -> None:
        for connection in connections.values():
            await connection.async_stop()

    @callback
    def _stop_advertisement_tracking() -> None:
        for unsub in bluetooth_unsubs:
            unsub()

    # Registered before the platforms are forwarded, so a platform that fails
    # to import still gets its connections stopped. Otherwise the entry sits in
    # SETUP_ERROR with one reconnect loop per lock holding the locks' single
    # BLE slots, and each retry stacks another set on top. Callbacks run
    # last-registered-first, so tracking stops before the connections do.
    entry.async_on_unload(_stop_connections)
    entry.async_on_unload(_stop_advertisement_tracking)

    # No refresh at setup: it would open a BLE session for a reading the
    # lock hands out for free the next time it advertises awake. Until
    # then the entities report unknown, which is what is actually known.
    # One user manager per lock that can administer PINs (admin key
    # carrying adminPs) or that was migrated from ttlock_user_manager.
    user_managers: dict[str, TTLockUserManager] = {}
    for mac, connection in connections.items():
        formatted = format_mac(mac)
        migrated = user_manager_config.get(formatted)
        if migrated is None and not can_administer(connection.key):
            continue
        manager = TTLockUserManager(
            hass,
            connection,
            admin_passcode=(migrated or {}).get(CONF_ADMIN_PASSCODE),
            # Per-lock pool wins; top-level option is the fallback.
            slot_pool=(migrated or {}).get(
                CONF_SLOT_POOL, entry.options.get(CONF_SLOT_POOL)
            ),
        )
        await manager.async_load()
        # Sensor/inventory lock state: coordinator snapshot for this
        # lock (advertisement auto-relock + polls), keyed by raw MAC.
        def _lock_snapshot(
            _coordinator=coordinator, _mac=mac
        ) -> dict:
            return (_coordinator.data or {}).get(_mac) or {}

        manager.lock_state_provider = _lock_snapshot
        user_managers[formatted] = manager
    if user_managers:
        async_register_user_services(hass, entry.entry_id, user_managers)

    # Expiry cleanup per lock: delete expired temporary PINs (or
    # randomise them in place when the lock refuses the delete) every
    # 15 minutes; pending cleanup retries on the same pass. No BLE
    # traffic when nothing is expired/pending. Unload-safe: the
    # interval unsubscriber and the tasks are tied to this entry.
    for manager in user_managers.values():

        @callback
        def _async_periodic_cleanup(
            _now: datetime, _manager: TTLockUserManager = manager
        ) -> None:
            entry.async_create_task(
                hass,
                _manager.async_cleanup_expired(),
                name=f"{DOMAIN}.expiry_cleanup.{_manager.lock_mac}",
            )

        entry.async_on_unload(
            async_track_time_interval(
                hass,
                _async_periodic_cleanup,
                timedelta(minutes=EXPIRY_CLEANUP_INTERVAL_MINUTES),
            )
        )

    entry.runtime_data = TtlockBleData(
        keys=stored_keys,
        virtual_keys=virtual_keys,
        connections=connections,
        coordinator=coordinator,
        bluetooth_unsubs=bluetooth_unsubs,
        command_journal=TtlockBleCommandJournal(),
        user_managers=user_managers,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    for unsubscribe in passcode_ledger.async_track_forgetting(virtual_keys):
        entry.async_on_unload(unsubscribe)
    # One cleanup pass at startup for PINs that expired while HA was
    # down; a no-op (no BLE) when nothing is expired/pending.
    for manager in user_managers.values():
        entry.async_create_task(
            hass,
            manager.async_cleanup_expired(),
            name=f"{DOMAIN}.expiry_cleanup_startup.{manager.lock_mac}",
        )
    return True


async def async_unload_entry(
    hass: HomeAssistant,
    entry: TtlockBleConfigEntry,
) -> bool:
    """
    Unload the entities.

    Stopping the connections and the advertisement subscriptions is
    registered on the entry at setup time instead, so it also runs when
    setup itself fails part-way through.
    """
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        async_unregister_user_services(
            hass, getattr(entry, "runtime_data", None) and entry.runtime_data.user_managers
        )
    return unload_ok
