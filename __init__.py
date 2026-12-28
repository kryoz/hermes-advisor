"""Hermes plugin entry point: register the advisor hooks.

The review itself lives in advisor.py. This module only wires the Hermes
PluginContext: config resolution, prompt loading and the three hooks.
"""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_PROMPT_FILE = Path(__file__).resolve().parent / "ADVISOR.md"


def _load_prompt():
    try:
        text = _PROMPT_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    if text:
        return text
    # Fallback keeps the plugin working if the prompt file is missing.
    return (
        "Ты — советник сессии Hermes: второй агент, следящий за работой "
        "основного агента. Просматривай дельту транскрипта и сообщай замечания "
        "через инструмент advise. Молчание лучше замечания. severity nit — "
        "низкий риск, concern — существенный риск, blocker — только для явного "
        "противоречия, недоделанной работы, заявленной как готовая, или успеха, "
        "заявленного без проверки."
    )


def register(ctx):
    """Plugin entry point: register the advisor hooks."""
    from .advisor import AdvisorPlugin, config_from

    config = config_from(lambda key, default: ctx.get_config(key, default))
    if not config.enabled:
        logger.info("hermes-advisor disabled by config")
        return

    def llm_call(**kwargs):
        from agent.auxiliary_client import call_llm

        return call_llm(**kwargs)

    def inject_message(content, role="user", session_key=None, origin=None):
        return ctx.inject_message(content, role=role, session_key=session_key, origin=origin)

    plugin = AdvisorPlugin(
        config,
        llm_call=llm_call,
        inject_message=inject_message,
        prompt_text=_load_prompt(),
    )

    register_hook = getattr(ctx, "register_hook", None)
    if not callable(register_hook):
        logger.warning("hermes-advisor: ctx.register_hook unavailable; plugin inert")
        return

    def on_post(**payload):
        plugin.on_post_llm_call(
            str(payload.get("session_id") or ""),
            payload.get("conversation_history") or [],
        )
        return None

    def on_pre(**payload):
        return plugin.on_pre_llm_call(str(payload.get("session_id") or ""))

    def on_start(**payload):
        plugin.on_session_start(str(payload.get("session_id") or ""))
        return None

    def on_end(**payload):
        plugin.on_session_end(str(payload.get("session_id") or ""))
        return None

    try:
        register_hook("post_llm_call", on_post)
        register_hook("pre_llm_call", on_pre)
        register_hook("on_session_start", on_start)
        register_hook("on_session_end", on_end)
    except Exception as exc:
        logger.warning("hermes-advisor hook registration failed: %s", exc)
