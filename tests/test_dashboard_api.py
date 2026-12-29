"""Tests for the dashboard backend (dashboard/plugin_api.py).

Hermes host modules and FastAPI are stubbed: the file is loaded by path and
its endpoints are called directly, so the live-provider logic is checked
without a running Hermes.
"""

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent


class _HTTPException(Exception):
    def __init__(self, status_code, detail=""):
        self.status_code = status_code
        self.detail = detail


class _FakeRouter:
    def __init__(self):
        self.routes = {}

    def _decorator(self, method, path):
        def wrap(fn):
            self.routes[(method, path)] = fn
            return fn

        return wrap

    def get(self, path):
        return self._decorator("GET", path)

    def post(self, path):
        return self._decorator("POST", path)


def _load_plugin_api(monkeypatch, *, providers, models_by_provider, saved=None):
    """Import plugin_api with stubbed fastapi/hermes modules. Returns (module, saved_writes)."""
    saved_writes = []

    fastapi = types.ModuleType("fastapi")
    fastapi.APIRouter = _FakeRouter
    fastapi.HTTPException = _HTTPException
    fastapi.Request = object
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)

    config_mod = types.ModuleType("hermes_cli.config")
    config_mod.load_config_readonly = lambda: saved or {}
    plugins_state = types.ModuleType("hermes_cli.plugins_state")

    def _entry(config, plugin_id):
        try:
            return config["plugins"]["entries"][plugin_id]
        except KeyError:
            return None

    plugins_state._plugin_settings_entry = _entry
    plugins_state.save_plugin_setting = lambda pid, segments, value: saved_writes.append((pid, segments, value))

    class FakeHostModels:
        def __init__(self, home):
            pass

        def providers(self):
            return providers

        def models(self, provider, **kwargs):
            return models_by_provider.get(provider, ())

    facts = types.ModuleType("hermes_cli.plugin_sdk.facts")
    facts.HostModels = FakeHostModels
    constants = types.ModuleType("hermes_constants")
    constants.get_process_hermes_home = lambda: Path("/tmp/hermes-home")

    for name, mod in [
        ("hermes_cli", types.ModuleType("hermes_cli")),
        ("hermes_cli.config", config_mod),
        ("hermes_cli.plugins_state", plugins_state),
        ("hermes_cli.plugin_sdk", types.ModuleType("hermes_cli.plugin_sdk")),
        ("hermes_cli.plugin_sdk.facts", facts),
        ("hermes_constants", constants),
    ]:
        monkeypatch.setitem(sys.modules, name, mod)
    sys.modules["hermes_cli"].config = config_mod
    sys.modules["hermes_cli"].plugins_state = plugins_state

    spec = importlib.util.spec_from_file_location(
        "advisor_plugin_api", ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, saved_writes


def _run(coro):
    return asyncio.run(coro)


def test_prompt_returns_override_and_default(monkeypatch):
    saved = {"plugins": {"entries": {"hermes-advisor": {"settings": {
        "advisor_prompt": "custom prompt"}}}}}
    module, _ = _load_plugin_api(monkeypatch, providers=[], models_by_provider={}, saved=saved)
    result = _run(module.get_prompt())
    assert result["override"] == "custom prompt"
    assert result["default"]  # ADVISOR.md content
    assert result["effective"] == "custom prompt"


def test_prompt_save_clears_override_when_equal_to_default(monkeypatch):
    module, writes = _load_plugin_api(monkeypatch, providers=[], models_by_provider={})
    default = module._file_prompt()

    class Req:
        async def json(self):
            return {"prompt": default}

    assert _run(module.save_prompt(Req())) == {"ok": True, "prompt": ""}
    assert writes == [("hermes-advisor", ("advisor_prompt",), "")]


def test_prompt_save_stores_custom_value(monkeypatch):
    module, writes = _load_plugin_api(monkeypatch, providers=[], models_by_provider={})

    class Req:
        async def json(self):
            return {"prompt": "  be brief  "}

    assert _run(module.save_prompt(Req())) == {"ok": True, "prompt": "  be brief  "}
    assert writes == [("hermes-advisor", ("advisor_prompt",), "  be brief  ")]


def test_list_providers_returns_live_rows(monkeypatch):
    rows = [
        SimpleNamespace(id="zai", label="Z.AI", custom=False, model_count=3),
        SimpleNamespace(id="custom", label="Custom endpoint", custom=True, model_count=1),
    ]
    module, _ = _load_plugin_api(monkeypatch, providers=rows, models_by_provider={})
    result = _run(module.list_providers())
    assert result == [
        {"id": "zai", "label": "Z.AI", "custom": False, "model_count": 3},
        {"id": "custom", "label": "Custom endpoint", "custom": True, "model_count": 1},
    ]


def test_list_models_returns_live_catalog(monkeypatch):
    module, _ = _load_plugin_api(
        monkeypatch, providers=[], models_by_provider={"zai": ("glm-4.6", "glm-4.5")})
    assert _run(module.list_models("zai")) == {"provider": "zai", "models": ["glm-4.6", "glm-4.5"]}
    assert _run(module.list_models("unknown")) == {"provider": "unknown", "models": []}


def test_save_validates_model_against_live_catalog(monkeypatch):
    module, writes = _load_plugin_api(
        monkeypatch, providers=[], models_by_provider={"zai": ("glm-4.6",)})

    class Req:
        async def json(self):
            return {"provider": "zai", "model": "nope"}

    try:
        _run(module.save_settings(Req()))
        raise AssertionError("expected HTTPException")
    except _HTTPException as exc:
        assert exc.status_code == 400
    assert writes == []


def test_save_writes_provider_and_model(monkeypatch):
    module, writes = _load_plugin_api(
        monkeypatch, providers=[], models_by_provider={"zai": ("glm-4.6",)})

    class Req:
        async def json(self):
            return {"provider": "zai", "model": "glm-4.6"}

    assert _run(module.save_settings(Req())) == {"ok": True, "provider": "zai", "model": "glm-4.6"}
    assert writes == [
        ("hermes-advisor", ("advisor_provider",), "zai"),
        ("hermes-advisor", ("advisor_model",), "glm-4.6"),
    ]


def test_save_follow_main_runtime_clears_both(monkeypatch):
    module, writes = _load_plugin_api(monkeypatch, providers=[], models_by_provider={})

    class Req:
        async def json(self):
            return {"provider": "", "model": ""}

    assert _run(module.save_settings(Req())) == {"ok": True, "provider": "", "model": ""}
    assert writes == [
        ("hermes-advisor", ("advisor_provider",), ""),
        ("hermes-advisor", ("advisor_model",), ""),
    ]


def test_save_provider_without_model_rejected(monkeypatch):
    module, writes = _load_plugin_api(monkeypatch, providers=[], models_by_provider={"zai": ("glm-4.6",)})

    class Req:
        async def json(self):
            return {"provider": "zai", "model": ""}

    try:
        _run(module.save_settings(Req()))
        raise AssertionError("expected HTTPException")
    except _HTTPException as exc:
        assert exc.status_code == 400
    assert writes == []


def test_current_settings_reads_plugin_entry(monkeypatch):
    saved = {"plugins": {"entries": {"hermes-advisor": {"settings": {
        "advisor_provider": "zai", "advisor_model": "glm-4.6"}}}}}
    module, _ = _load_plugin_api(monkeypatch, providers=[], models_by_provider={}, saved=saved)
    assert _run(module.get_settings()) == {"provider": "zai", "model": "glm-4.6", "base_url": ""}


def test_manifest_declares_dashboard_tab():
    import json

    manifest = json.loads((ROOT / "dashboard" / "manifest.json").read_text())
    assert manifest["name"] == "hermes-advisor"
    assert manifest["tab"]["path"] == "/advisor"
    assert manifest["api"] == "plugin_api.py"
    assert manifest["entry"] == "dist/index.js"
    assert (ROOT / "dashboard" / "dist" / "index.js").is_file()
