"""User-management services for ttlock_ble (multi-lock).

Registers ttlock_ble.add_user/delete_user/refresh_users/
delete_all_managed_users/test_admin plus ttlock_user_manager.*
transition aliases (same handlers).

Targeting (multi-lock): lock_mac, entity_id (lock or managed-users
sensor entity) or device_id. With no target the call works only when
exactly one lock has user management; with several it fails clearly
instead of guessing. Managers from all config entries are merged in
a hass.data registry, so multiple accounts/entries work too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.core import ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import format_mac

from .const import (
    ACCESS_PERMANENT,
    ACCESS_TEMPORARY,
    ATTR_ACCESS_TYPE,
    ATTR_END,
    ATTR_LOCK_MAC,
    ATTR_NAME,
    ATTR_PIN,
    ATTR_SLOT,
    ATTR_START,
    ATTR_USER_ID,
    DOMAIN,
    LEGACY_SERVICE_DOMAIN,
    LOGGER,
    SERVICE_ADD_USER,
    SERVICE_DELETE_ALL_MANAGED,
    SERVICE_DELETE_USER,
    SERVICE_REFRESH_USERS,
    SERVICE_TEST_ADMIN,
    USER_SERVICES,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .user_manager import TTLockUserManager

_REGISTRY_KEY = f"{DOMAIN}_user_managers"
ATTR_ENTITY_ID = "entity_id"
ATTR_DEVICE_ID = "device_id"

_TARGET = {
    vol.Optional(ATTR_LOCK_MAC): cv.string,
    vol.Optional(ATTR_ENTITY_ID): vol.Any(cv.string, [cv.string]),
    vol.Optional(ATTR_DEVICE_ID): vol.Any(cv.string, [cv.string]),
}
ADD_USER_SCHEMA = vol.Schema(
    {
        **_TARGET,
        vol.Required(ATTR_NAME): cv.string,
        vol.Required(ATTR_PIN): cv.string,
        vol.Optional(ATTR_ACCESS_TYPE, default=ACCESS_PERMANENT): vol.In(
            [ACCESS_PERMANENT, ACCESS_TEMPORARY]
        ),
        vol.Optional(ATTR_START): cv.string,
        vol.Optional(ATTR_END): cv.string,
        vol.Optional(ATTR_SLOT): vol.All(vol.Coerce(int), vol.Range(min=1)),
    }
)
DELETE_USER_SCHEMA = vol.Schema(
    {**_TARGET, vol.Required(ATTR_USER_ID): cv.string}
)
LOCK_ONLY_SCHEMA = vol.Schema(_TARGET)

_SCHEMAS = {
    SERVICE_ADD_USER: ADD_USER_SCHEMA,
    SERVICE_DELETE_USER: DELETE_USER_SCHEMA,
    SERVICE_REFRESH_USERS: LOCK_ONLY_SCHEMA,
    SERVICE_DELETE_ALL_MANAGED: LOCK_ONLY_SCHEMA,
    SERVICE_TEST_ADMIN: LOCK_ONLY_SCHEMA,
}


def _registry(hass: "HomeAssistant") -> dict[str, "TTLockUserManager"]:
    return hass.data.setdefault(_REGISTRY_KEY, {})


def get_user_managers(
    hass: "HomeAssistant",
) -> dict[str, "TTLockUserManager"]:
    """All locks with user management, keyed by MAC (options flow)."""
    return dict(_registry(hass))


def _mac_from_device(hass: "HomeAssistant", device_id: str) -> str | None:
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return None
    for domain, identifier in device.identifiers:
        if domain == DOMAIN:
            return format_mac(identifier)
    for conn_type, mac in device.connections:
        if conn_type == dr.CONNECTION_NETWORK_MAC:
            return format_mac(mac)
    return None


def _mac_from_entity(hass: "HomeAssistant", entity_id: str) -> str | None:
    state = hass.states.get(entity_id)
    if state is not None:
        mac = state.attributes.get("lock_mac")
        if mac:
            return format_mac(str(mac))
    entry = er.async_get(hass).async_get(entity_id)
    if entry is not None:
        if entry.device_id:
            mac = _mac_from_device(hass, entry.device_id)
            if mac:
                return mac
        # unique_ids are <mac>_lock / <mac>_battery / ttlock_user_manager_<mac>_…
        for part in entry.unique_id.replace("-", "_").split("_"):
            if len(part) == 12 and all(
                c in "0123456789abcdef" for c in part.lower()
            ):
                return format_mac(part)
    return None


def _requested_macs(hass: "HomeAssistant", data: dict[str, Any]) -> set[str]:
    macs: set[str] = set()
    if data.get(ATTR_LOCK_MAC):
        macs.add(format_mac(str(data[ATTR_LOCK_MAC])))
    for key, resolver in (
        (ATTR_ENTITY_ID, _mac_from_entity),
        (ATTR_DEVICE_ID, _mac_from_device),
    ):
        value = data.get(key)
        if not value:
            continue
        for item in [value] if isinstance(value, str) else list(value):
            mac = resolver(hass, str(item))
            if mac is None:
                raise HomeAssistantError(
                    f"Could not resolve a TTLock lock from {key} {item!r}"
                )
            macs.add(mac)
    return macs


def _resolve(hass: "HomeAssistant", call: ServiceCall) -> "TTLockUserManager":
    managers = _registry(hass)
    requested = _requested_macs(hass, call.data)
    if len(requested) > 1:
        raise HomeAssistantError(
            "Conflicting lock targets: "
            + ", ".join(sorted(requested))
            + ". Target exactly one lock."
        )
    if requested:
        mac = next(iter(requested))
        manager = managers.get(mac)
        if manager is None:
            raise HomeAssistantError(
                f"No TTLock user manager for {mac}. "
                f"Managed locks: {', '.join(sorted(managers)) or 'none'}"
            )
        return manager
    if len(managers) == 1:
        return next(iter(managers.values()))
    if not managers:
        raise HomeAssistantError("No TTLock lock has user management")
    raise HomeAssistantError(
        "Multiple TTLock locks have user management; target one with "
        "lock_mac, entity_id or device_id. Managed locks: "
        + ", ".join(sorted(managers))
    )


@callback
def async_register_user_services(
    hass: "HomeAssistant",
    entry_id: str,
    managers: dict[str, "TTLockUserManager"],
) -> None:
    """Merge this entry's managers into the global registry.

    Services themselves register once; handlers resolve against the
    live registry, so locks/entries added later just work.
    """
    registry = _registry(hass)
    for mac, manager in managers.items():
        existing = registry.get(mac)
        if existing is not None and existing is not manager:
            LOGGER.warning(
                "TTLock user manager for %s replaced by entry %s", mac, entry_id
            )
        registry[mac] = manager
    if hass.services.has_service(DOMAIN, SERVICE_ADD_USER):
        return

    # Handlers return response data (SupportsResponse.OPTIONAL) so
    # callers/panel can show honestly whether a PIN was deleted,
    # randomised in place, or is pending cleanup. PIN values are
    # never part of a response.
    async def handle_add_user(call: ServiceCall) -> dict[str, Any]:
        return await _resolve(hass, call).async_add_user(
            name=call.data[ATTR_NAME],
            pin=call.data[ATTR_PIN],
            access_type=call.data[ATTR_ACCESS_TYPE],
            start=call.data.get(ATTR_START),
            end=call.data.get(ATTR_END),
            slot=call.data.get(ATTR_SLOT),
        )

    async def handle_delete_user(call: ServiceCall) -> dict[str, Any]:
        return await _resolve(hass, call).async_delete_user(
            user_id=call.data[ATTR_USER_ID]
        )

    async def handle_refresh(call: ServiceCall) -> dict[str, Any]:
        manager = _resolve(hass, call)
        passcodes = await manager.async_refresh_users()
        cleanup = manager.last_cleanup() or {}
        return {
            "passcodes": passcodes,
            "cleanup": cleanup,
            "message": (
                "Users refreshed from the lock. "
                + (
                    f"Expiry cleanup: {cleanup.get('deleted', 0)} deleted, "
                    f"{cleanup.get('randomized', 0)} randomised, "
                    f"{cleanup.get('pending', 0)} pending."
                    if cleanup.get("deleted")
                    or cleanup.get("randomized")
                    or cleanup.get("pending")
                    else "No expired PINs to clean up."
                )
            ),
        }

    async def handle_delete_all(call: ServiceCall) -> dict[str, Any]:
        return await _resolve(hass, call).async_delete_all_managed()

    async def handle_test_admin(call: ServiceCall) -> dict[str, Any]:
        passcodes = await _resolve(hass, call).async_test_admin()
        return {
            "passcodes": passcodes,
            "message": "Connection verified: Bluetooth and admin OK.",
        }

    handlers = {
        SERVICE_ADD_USER: handle_add_user,
        SERVICE_DELETE_USER: handle_delete_user,
        SERVICE_REFRESH_USERS: handle_refresh,
        SERVICE_DELETE_ALL_MANAGED: handle_delete_all,
        SERVICE_TEST_ADMIN: handle_test_admin,
    }
    for service, handler in handlers.items():
        hass.services.async_register(
            DOMAIN,
            service,
            handler,
            schema=_SCHEMAS[service],
            supports_response=SupportsResponse.OPTIONAL,
        )
        # Transition alias under the old domain (see const.py).
        if not hass.services.has_service(LEGACY_SERVICE_DOMAIN, service):
            hass.services.async_register(
                LEGACY_SERVICE_DOMAIN,
                service,
                handler,
                schema=_SCHEMAS[service],
                supports_response=SupportsResponse.OPTIONAL,
            )


@callback
def async_unregister_user_services(
    hass: "HomeAssistant",
    managers: dict[str, "TTLockUserManager"] | None = None,
) -> None:
    """Drop this entry's managers; remove services when none remain."""
    registry = _registry(hass)
    if managers:
        for mac, manager in managers.items():
            if registry.get(mac) is manager:
                del registry[mac]
    if registry:
        return
    for domain in (DOMAIN, LEGACY_SERVICE_DOMAIN):
        for service in USER_SERVICES:
            if hass.services.has_service(domain, service):
                hass.services.async_remove(domain, service)
