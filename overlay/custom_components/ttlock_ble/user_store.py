"""Shared managed-users store for ttlock_ble user management.

One Store file (legacy key, so existing users carry over) shared by
every lock's manager. Data is keyed per lock MAC:
{"users": {mac: [records]}, "last_refresh": {mac: iso}}.
A single shared instance + lock prevents one lock's manager from
overwriting another lock's changes when saving (multi-lock safety).
"""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, STORAGE_KEY, STORAGE_VERSION

_DATA_KEY = f"{DOMAIN}_managed_users_store"


class ManagedUsersStore:
    """Process-wide shared store; managers mutate under `lock`."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY
        )
        self.data: dict[str, Any] = {"users": {}, "last_refresh": {}}
        self.lock = asyncio.Lock()
        self._loaded = False

    async def async_load(self) -> None:
        async with self.lock:
            if self._loaded:
                return
            saved = await self._store.async_load()
            if isinstance(saved, dict):
                self.data.update(saved)
            self.data.setdefault("users", {})
            self.data.setdefault("last_refresh", {})
            self._loaded = True

    async def async_save_locked(self) -> None:
        """Save; caller must hold `lock` (mutation + save are atomic)."""
        await self._store.async_save(self.data)


def async_get_managed_users_store(hass: HomeAssistant) -> ManagedUsersStore:
    store = hass.data.get(_DATA_KEY)
    if store is None:
        store = ManagedUsersStore(hass)
        hass.data[_DATA_KEY] = store
    return store
