"""Advisor dashboard backend: live provider/model picker, mounted at /api/plugins/hermes-advisor/.

Lists only providers Hermes can actually use now (authenticated / configured,
via HostModels, the same source as the model picker) and the live model
catalog of the selected provider. Saving writes advisor_provider and
advisor_model through save_plugin_setting, the same writer ctx.set_config
uses, so the next plugin load picks the selection up. Empty provider and
model means "follow the main runtime".
"""

from __future__ import annotations
import logging
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request

logger = logging.getLogger(__name__)

PLUGIN_ID = "hermes-advisor"

router = APIRouter()


def _host_models():
    from hermes_cli.plugin_sdk.facts import HostModels
    from hermes_constants import get_process_hermes_home

    return HostModels(get_process_hermes_home)


def _current_settings() -> dict:
    try:
        from hermes_cli.config import load_config_readonly
        from hermes_cli.plugins_state import _plugin_settings_entry

        config = load_config_readonly() or {}
    except Exception:
        return {"provider": "", "model": "", "base_url": ""}
    entry = _plugin_settings_entry(config, PLUGIN_ID) or {}
    raw_settings = entry.get("settings")
    settings = raw_settings if isinstance(raw_settings, dict) else {}
    return {
        "provider": str(settings.get("advisor_provider") or ""),
        "model": str(settings.get("advisor_model") or ""),
        "base_url": str(settings.get("advisor_base_url") or ""),
    }


def _live_models(provider: str, current: dict) -> list:
    """Live model IDs for provider; the saved base_url is probed only for the saved provider."""
    kwargs = {}
    if current.get("base_url") and provider == current.get("provider"):
        kwargs["current_base_url"] = current["base_url"]
    return list(_host_models().models(provider, **kwargs))


@router.get("/settings")
async def get_settings():
    return _current_settings()


@router.get("/providers")
async def list_providers():
    try:
        rows = _host_models().providers()
    except Exception as exc:
        logger.info("hermes-advisor: live provider list failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not list providers")
    return [
        {
            "id": row.id,
            "label": row.label,
            "custom": bool(row.custom),
            "model_count": int(row.model_count or 0),
        }
        for row in rows
    ]


@router.get("/providers/{provider}/models")
async def list_models(provider: str):
    try:
        models = _live_models(provider, _current_settings())
    except Exception as exc:
        logger.info("hermes-advisor: live model list for %s failed: %s", provider, exc)
        raise HTTPException(status_code=502, detail=f"Could not list models for {provider}")
    return {"provider": provider, "models": models}


@router.post("/settings")
async def save_settings(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="JSON body required")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON object required")
    provider = str(body.get("provider") or "").strip()
    model = str(body.get("model") or "").strip()
    if provider and not model:
        raise HTTPException(status_code=400, detail="Model is required when a provider is selected")
    if provider:
        try:
            live = _live_models(provider, _current_settings())
        except Exception as exc:
            logger.info("hermes-advisor: model check for %s failed: %s", provider, exc)
            live = []
        if live and model not in live:
            raise HTTPException(status_code=400, detail=f"Model {model!r} is not in the live catalog of {provider}")
    from hermes_cli.plugins_state import save_plugin_setting

    try:
        save_plugin_setting(PLUGIN_ID, ("advisor_provider",), provider)
        save_plugin_setting(PLUGIN_ID, ("advisor_model",), model)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    return {"ok": True, "provider": provider, "model": model}


def _file_prompt() -> str:
    """Default advisor prompt from ADVISOR.md next to the plugin root."""
    try:
        return (Path(__file__).resolve().parent.parent / "ADVISOR.md").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _saved_prompt() -> str:
    try:
        from hermes_cli.config import load_config_readonly
        from hermes_cli.plugins_state import _plugin_settings_entry

        entry = _plugin_settings_entry(load_config_readonly() or {}, PLUGIN_ID) or {}
        settings = entry.get("settings")
        return str(settings.get("advisor_prompt") or "") if isinstance(settings, dict) else ""
    except Exception:
        return ""


@router.get("/prompt")
async def get_prompt():
    override = _saved_prompt()
    return {"override": override, "default": _file_prompt(), "effective": override or _file_prompt()}


@router.post("/prompt")
async def save_prompt(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="JSON body required")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON object required")
    prompt = str(body.get("prompt") or "")
    if prompt.strip() == _file_prompt():
        prompt = ""  # identical to the file: clear the override
    from hermes_cli.plugins_state import save_plugin_setting

    try:
        save_plugin_setting(PLUGIN_ID, ("advisor_prompt",), prompt)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    return {"ok": True, "prompt": prompt}
