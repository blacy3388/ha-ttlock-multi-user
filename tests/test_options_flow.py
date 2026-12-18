"""Offline tests for Configure-menu add-user validation (3.16.0).

Stubs homeassistant/probatio so the pure validation logic can be
imported without a Home Assistant install.
"""

import sys
import types


def _stub(name, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


class _Any:
    def __init__(self, *a, **k):
        pass

    def __call__(self, *a, **k):
        return _Any()


_stub("probatio", Schema=_Any, Required=lambda *a, **k: a[0],
      Optional=lambda *a, **k: a[0])
_stub("homeassistant")
_stub("homeassistant.config_entries", ConfigFlowResult=dict,
      OptionsFlow=object)
_stub("homeassistant.exceptions", HomeAssistantError=Exception)
_stub("homeassistant.helpers")
_stub("homeassistant.helpers.selector", SelectOptionDict=dict,
      SelectSelector=_Any, SelectSelectorConfig=_Any,
      SelectSelectorMode=types.SimpleNamespace(DROPDOWN="dropdown"),
      TextSelector=_Any, TextSelectorConfig=_Any,
      TextSelectorType=types.SimpleNamespace(PASSWORD="password"),
      DateTimeSelector=_Any, BooleanSelector=_Any,
      NumberSelector=_Any, NumberSelectorConfig=_Any,
      NumberSelectorMode=types.SimpleNamespace(BOX="box"))

sys.path.insert(0, "custom_components")
# Import the module file directly under a fake package to satisfy
# its relative imports with minimal const/user_services stubs.
pkg = _stub("ttlock_ble")
pkg.__path__ = ["custom_components/ttlock_ble"]
_stub(
    "ttlock_ble.const",
    ACCESS_PERMANENT="permanent", ACCESS_TEMPORARY="temporary",
    ATTR_ACCESS_TYPE="access_type", ATTR_END="end",
    ATTR_LOCK_MAC="lock_mac", ATTR_NAME="name", ATTR_PIN="pin",
    ATTR_START="start", CONF_PERMANENT_CONNECTION="permanent_connection",
    CONF_SLOT_POOL="slot_pool", CONF_USER_MANAGERS="user_managers",
    SLOT_POOL_MAX=50, SLOT_POOL_MIN=10,
)
_stub("ttlock_ble.user_services", get_user_managers=lambda hass: {})

import importlib.util

spec = importlib.util.spec_from_file_location(
    "ttlock_ble.options_flow",
    "custom_components/ttlock_ble/options_flow.py",
)
options_flow = importlib.util.module_from_spec(spec)
sys.modules["ttlock_ble.options_flow"] = options_flow
spec.loader.exec_module(options_flow)

validate = options_flow.validate_add_user_input


def test_valid_permanent():
    assert validate({"name": "Guest", "pin": "1234",
                     "access_type": "permanent"}) is None


def test_pin_rules():
    assert validate({"name": "G", "pin": "123"}) is not None
    assert validate({"name": "G", "pin": "1234567890"}) is not None
    assert validate({"name": "G", "pin": "12a4"}) is not None
    assert validate({"name": "G", "pin": "123456789"}) is None


def test_name_required():
    assert validate({"name": "  ", "pin": "1234"}) is not None


def test_temporary_requires_window():
    base = {"name": "G", "pin": "1234", "access_type": "temporary"}
    assert validate(base) is not None
    assert validate({**base, "start": "2026-12-18T10:00:00",
                     "end": "2026-12-19T10:00:00"}) is None


def test_apply_slot_pool_options_clamps_and_preserves():
    class _Manager:
        def __init__(self):
            self.slot_pool = 20

        def set_slot_pool(self, value):
            self.slot_pool = value
            return value

    manager = _Manager()
    mac = "aa:bb:cc:dd:ee:ff"
    options = {
        "permanent_connection": True,
        "user_managers": {mac: {"admin_passcode": "keep-me"}},
    }
    field = options_flow.slot_pool_field(mac)
    assert field == "slot_pool_aabbccddeeff"
    new = options_flow.apply_slot_pool_options(
        options, {mac: manager}, {field: 999})
    assert new["user_managers"][mac]["slot_pool"] == 50  # clamped
    assert new["user_managers"][mac]["admin_passcode"] == "keep-me"
    assert new["permanent_connection"] is True
    assert manager.slot_pool == 50  # applied live
    new = options_flow.apply_slot_pool_options(
        new, {mac: manager}, {field: 3})
    assert new["user_managers"][mac]["slot_pool"] == 10  # clamped low


if __name__ == "__main__":
    test_apply_slot_pool_options_clamps_and_preserves()
    test_valid_permanent()
    test_pin_rules()
    test_name_required()
    test_temporary_requires_window()
    print("options flow validation tests passed")
