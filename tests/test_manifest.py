import ast
import json
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "custom_components" / "abb_chargersync_ble"


def keys(node, prefix=""):
    if not isinstance(node, dict):
        return {prefix}
    return set().union(*(keys(v, f"{prefix}.{k}") for k, v in node.items()))


def test_manifest():
    manifest = json.loads((PKG / "manifest.json").read_text())
    assert manifest["domain"] == PKG.name == "abb_chargersync_ble"
    assert manifest["config_flow"] is True and manifest["iot_class"] == "local_polling"
    assert manifest["dependencies"] == ["bluetooth_adapters", "http"] and manifest["version"]
    # hassfest wants domain and name first, then the rest sorted.
    assert list(manifest)[:2] == ["domain", "name"] and list(manifest)[2:] == sorted(list(manifest)[2:])


def test_translations_match_strings():
    strings = json.loads((PKG / "strings.json").read_text())
    assert json.loads((PKG / "translations" / "en.json").read_text()) == strings
    for path in (PKG / "translations").glob("*.json"):
        assert keys(json.loads(path.read_text())) == keys(strings), path.name


def test_every_state_and_sensor_is_translated():
    from abb_chargersync_ble.protocol import STATES
    entity = json.loads((PKG / "strings.json").read_text())["entity"]
    assert set(entity["sensor"]["state"]["state"]) == set(STATES.values())
    described = set(ast.literal_eval(n.value) for n in ast.walk(ast.parse((PKG / "sensor.py").read_text()))
                    if isinstance(n, ast.keyword) and n.arg == "key")
    assert described == set(entity["sensor"])


def test_pure_modules_do_not_import_home_assistant():
    for name in ("protocol.py", "client.py", "cloud.py", "sessions.py"):
        tree = ast.parse((PKG / name).read_text())
        modules = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        modules += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        assert not any(m.startswith(("homeassistant", "bleak")) for m in modules), name
