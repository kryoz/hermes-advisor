"""Hermes plugin entry point: register the advisor hooks.

The review itself lives in advisor.py. This module only wires the Hermes
PluginContext: config resolution, prompt loading and the three hooks.
"""

import logging

logger = logging.getLogger(__name__)


def register(ctx):
    """Plugin entry point: register the advisor hooks."""
    from .advisor import AdvisorPlugin, config_from, load_prompt

    # /advisor works even when the review is disabled, so it is registered first.
    register_command = getattr(ctx, "register_command", None)
    if callable(register_command):
        def _advisor_command(raw_args):
            from . import slash

            try:
                return slash.handle(raw_args)
            except Exception as exc:
                logger.info("hermes-advisor /advisor error: %s", exc)
                return f"advisor: {exc}"

        try:
            register_command(
                "advisor",
                _advisor_command,
                description="Manage the advisor: status, providers, models, prompt.",
                args_hint="[providers|models|set|prompt|enable|disable]",
                busy_policy="dispatch",
            )
        except Exception as exc:
            logger.warning("hermes-advisor command registration failed: %s", exc)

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
        prompt_text=load_prompt(config.prompt),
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
