# Register the integration dir as a top-level "abb_chargersync_ble" package, so the pure
# modules import without running __init__.py (which needs Home Assistant).
import importlib.util
import sys
from importlib.machinery import ModuleSpec
from pathlib import Path

_p = importlib.util.module_from_spec(ModuleSpec("abb_chargersync_ble", None, is_package=True))
_p.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components" / "abb_chargersync_ble")]
sys.modules["abb_chargersync_ble"] = _p


# Only matters when Home Assistant is installed: its test plugin has an autouse async fixture that
# pytest-asyncio's default "strict" mode rejects on sync tests. No effect on the Home Assistant-free run.
def pytest_configure(config):
    config.option.asyncio_mode = "auto"
