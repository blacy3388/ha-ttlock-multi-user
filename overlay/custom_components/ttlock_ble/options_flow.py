"""Options flow for ttlock_ble (TTLock BLE+USERS+MULTILOCK).

Configure menu inside the app:
- Add new user: lock selector + name/PIN/access fields, calls the
  same internal add-user logic as the ttlock_ble.add_user service.
  The PIN is never logged and never stored in entry options.
- Verify connection: lock selector + admin/refresh check for the
  chosen lock, plain-language result.
- Settings: the original entry options (permanent_connection).

Add/verify finish without changing entry options, so no reload is
triggered; changing permanent_connection reloads the entry as the
previous OptionsFlowWithReload behaviour did.
"""

from __future__ import annotations

from typing import Any

import probatio
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector

from .const import (
    ACCESS_PERMANENT,
    ACCESS_TEMPORARY,
    ATTR_ACCESS_TYPE,
    ATTR_END,
    ATTR_LOCK_MAC,
    ATTR_NAME,
    ATTR_PIN,
    ATTR_START,
    CONF_PERMANENT_CONNECTION,
)
from .user_services import get_user_managers

CONF_LOCK = ATTR_LOCK_MAC


def _lock_options(managers: dict[str, Any]) -> list[selector.SelectOptionDict]:
    return [
        selector.SelectOptionDict(
            value=mac, label=f"{manager.lock_alias()} ({mac})"
        )
        for mac, manager in sorted(managers.items())
    ]


def _default_lock(managers: dict[str, Any]) -> str:
    return sorted(managers)[0]


def validate_add_user_input(user_input: dict[str, Any]) -> str | None:
    """Return a plain error message, or None when input is usable."""
    name = str(user_input.get(ATTR_NAME) or "").strip()
    pin = str(user_input.get(ATTR_PIN) or "").strip()
    access_type = user_input.get(ATTR_ACCESS_TYPE) or ACCESS_PERMANENT
    if not name:
        return "Enter a name for the new user."
    if not pin.isdigit() or not 4 <= len(pin) <= 9:
        return "PIN must contain 4 to 9 digits."
    if access_type == ACCESS_TEMPORARY and not (
        user_input.get(ATTR_START) and user_input.get(ATTR_END)
    ):
        return "Temporary users require both a start and an end time."
    return None


class TtlockBleOptionsFlow(OptionsFlow):
    """Configure menu: add user, verify connection, settings."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the Configure menu."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["add_user", "verify_connection", "settings"],
        )

    def _managers(self) -> dict[str, Any]:
        return get_user_managers(self.hass)

    async def async_step_add_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fields for adding a new keypad user to a chosen lock."""
        managers = self._managers()
        if not managers:
            return self.async_abort(reason="no_managed_locks")
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"error": ""}
        if user_input is not None:
            problem = validate_add_user_input(user_input)
            manager = managers.get(str(user_input.get(CONF_LOCK) or ""))
            if problem is None and manager is None:
                problem = "Choose a lock."
            if problem is None:
                try:
                    record = await manager.async_add_user(
                        name=str(user_input[ATTR_NAME]),
                        pin=str(user_input[ATTR_PIN]),
                        access_type=user_input.get(ATTR_ACCESS_TYPE)
                        or ACCESS_PERMANENT,
                        start=user_input.get(ATTR_START),
                        end=user_input.get(ATTR_END),
                    )
                except HomeAssistantError as err:
                    problem = str(err)
                else:
                    return self.async_abort(
                        reason="add_user_success",
                        description_placeholders={
                            "name": str(record.get("name") or ""),
                            "lock": manager.lock_alias(),
                            "slot": str(record.get("slot") or ""),
                        },
                    )
            errors["base"] = "add_user_failed"
            placeholders["error"] = problem or ""
        return self.async_show_form(
            step_id="add_user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_LOCK, default=_default_lock(managers)
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=_lock_options(managers),
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    probatio.Required(ATTR_NAME): selector.TextSelector(),
                    probatio.Required(ATTR_PIN): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.PASSWORD
                        )
                    ),
                    probatio.Required(
                        ATTR_ACCESS_TYPE, default=ACCESS_PERMANENT
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=ACCESS_PERMANENT, label="Permanent"
                                ),
                                selector.SelectOptionDict(
                                    value=ACCESS_TEMPORARY, label="Temporary"
                                ),
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    probatio.Optional(ATTR_START): selector.DateTimeSelector(),
                    probatio.Optional(ATTR_END): selector.DateTimeSelector(),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_verify_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verify Bluetooth + admin connection to a chosen lock."""
        managers = self._managers()
        if not managers:
            return self.async_abort(reason="no_managed_locks")
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"error": ""}
        if user_input is not None:
            manager = managers.get(str(user_input.get(CONF_LOCK) or ""))
            if manager is None:
                errors["base"] = "verify_failed"
                placeholders["error"] = "Choose a lock."
            else:
                try:
                    # Refresh is an admin-gated read: it proves Bluetooth
                    # reachability + admin authorisation and updates the
                    # verified flags on managed users.
                    passcodes = await manager.async_refresh_users()
                except HomeAssistantError as err:
                    errors["base"] = "verify_failed"
                    placeholders["error"] = str(err)
                else:
                    return self.async_abort(
                        reason="verify_success",
                        description_placeholders={
                            "lock": manager.lock_alias(),
                            "users": str(len(manager.public_users())),
                            "passcodes": str(passcodes),
                            "admin_source": manager.admin_source(),
                        },
                    )
        return self.async_show_form(
            step_id="verify_connection",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_LOCK, default=_default_lock(managers)
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=_lock_options(managers),
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Original entry options."""
        current = bool(
            self.config_entry.options.get(CONF_PERMANENT_CONNECTION, False)
        )
        if user_input is not None:
            new_value = bool(user_input.get(CONF_PERMANENT_CONNECTION, False))
            # Preserve every other option (incl. migrated user_managers)
            # exactly as stored; only permanent_connection is edited here.
            options = dict(self.config_entry.options)
            options[CONF_PERMANENT_CONNECTION] = new_value
            result = self.async_create_entry(title="", data=options)
            if new_value != current:
                self.hass.async_create_task(
                    self.hass.config_entries.async_reload(
                        self.config_entry.entry_id
                    )
                )
            return result
        return self.async_show_form(
            step_id="settings",
            data_schema=probatio.Schema(
                {
                    probatio.Optional(
                        CONF_PERMANENT_CONNECTION, default=current
                    ): selector.BooleanSelector(),
                }
            ),
        )
