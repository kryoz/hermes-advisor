"""Slash command ``/advisor``: text configurator replacing the dashboard picker.

The dashboard tab is deprecated, so provider/model selection and prompt
inspection have to work from any chat surface (TUI, gateway, Desktop). The
handler is a plain ``raw_args -> str`` function; all host access is injected
so the subcommands are testable without a running Hermes.
"""

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

PLUGIN_ID = "hermes-advisor"

HELP = """\
/advisor - manage the second-agent reviewer.

  /advisor                     current settings (status)
  /advisor providers           list live providers (authenticated/configured)
  /advisor models [provider]   list live models for a provider (default: current)
  /advisor set <provider> <model>  save a provider/model pair (validated against the live catalog)
  /advisor set follow          follow the main runtime (clear provider and model)
  /advisor prompt              show the effective advisor prompt
  /advisor prompt set <text>   save a prompt override (use \\n for line breaks)
  /advisor prompt set-file <path>  save a multi-line prompt from a file
  /advisor prompt reset        clear the prompt override, back to ADVISOR.md
  /advisor enable | disable    toggle the plugin (takes effect on next plugin load)
"""

_ENV_KEYS = ("ADVISOR_ENABLED", "ADVISOR_MODEL", "ADVISOR_PROVIDER", "ADVISOR_BASE_URL", "ADVISOR_PROMPT")


def _default_get_saved():
    try:
        from hermes_cli.config import load_config_readonly
        from hermes_cli.plugins_state import _plugin_settings_entry

        entry = _plugin_settings_entry(load_config_readonly() or {}, PLUGIN_ID) or {}
        settings = entry.get("settings")
        return dict(settings) if isinstance(settings, dict) else {}
    except Exception:
        return {}


def _host_models():
    from hermes_cli.plugin_sdk.facts import HostModels
    from hermes_constants import get_process_hermes_home

    return HostModels(get_process_hermes_home)


def _default_list_providers():
    return list(_host_models().providers())


def _default_list_models(provider):
    saved = _default_get_saved()
    kwargs = {}
    if saved.get("advisor_base_url") and provider == saved.get("advisor_provider"):
        kwargs["current_base_url"] = str(saved["advisor_base_url"])
    return list(_host_models().models(provider, **kwargs))


def _default_save_setting(key, value):
    from hermes_cli.plugins_state import save_plugin_setting

    save_plugin_setting(PLUGIN_ID, (key,), value)


def _default_file_prompt():
    try:
        return (Path(__file__).resolve().parent / "ADVISOR.md").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _str(value):
    return str(value or "").strip()


def _row_field(row, name, default=None):
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _env_flag(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("", "0", "false", "no", "off")


def _effective(saved):
    """Effective provider/model/base_url/enabled with ADVISOR_* env winning over saved settings."""
    return {
        "enabled": _env_flag("ADVISOR_ENABLED", bool(saved.get("enabled", True))),
        "provider": _str(os.environ.get("ADVISOR_PROVIDER") or saved.get("advisor_provider")),
        "model": _str(os.environ.get("ADVISOR_MODEL") or saved.get("advisor_model")),
        "base_url": _str(os.environ.get("ADVISOR_BASE_URL") or saved.get("advisor_base_url")),
    }


def _prompt_source_and_text(saved, file_prompt):
    if _str(os.environ.get("ADVISOR_PROMPT")):
        return "ADVISOR_PROMPT env", _str(os.environ["ADVISOR_PROMPT"])
    if _str(saved.get("advisor_prompt")):
        return "saved advisor_prompt override", _str(saved["advisor_prompt"])
    if file_prompt:
        return "ADVISOR.md", file_prompt
    try:
        from .advisor import DEFAULT_PROMPT
    except ImportError:  # loaded as a top-level module (tests)
        from advisor import DEFAULT_PROMPT
    return "built-in fallback", DEFAULT_PROMPT


def _show_status(saved):
    eff = _effective(saved)
    lines = [
        "hermes-advisor status:",
        f"  enabled: {'yes' if eff['enabled'] else 'no'}",
        f"  provider: {eff['provider'] or '(follows main runtime)'}",
        f"  model: {eff['model'] or '(follows main runtime)'}",
    ]
    if eff["base_url"]:
        lines.append(f"  base_url: {eff['base_url']}")
    env_set = [key for key in _ENV_KEYS if os.environ.get(key)]
    if env_set:
        lines.append(f"  env overrides: {', '.join(env_set)} (env wins over saved settings)")
    lines.append("Use /advisor providers to list live providers, /advisor set <provider> <model> to change.")
    return "\n".join(lines)


def _show_providers(list_providers, saved):
    try:
        rows = list_providers()
    except Exception as exc:
        return f"Could not list providers: {exc}"
    if not rows:
        return "No providers available (none authenticated/configured)."
    current = _str(saved.get("advisor_provider")).lower()
    lines = ["Live providers:"]
    for row in rows:
        provider_id = _str(_row_field(row, "id"))
        label = _str(_row_field(row, "label")) or provider_id
        count = _row_field(row, "model_count", 0)
        marker = " (current)" if provider_id.lower() == current else ""
        lines.append(f"  {provider_id} - {label}, {count} model(s){marker}")
    lines.append("Use /advisor models <provider> to list its models.")
    return "\n".join(lines)


def _show_models(provider, list_models, saved):
    try:
        models = list_models(provider)
    except Exception as exc:
        return f"Could not list models for {provider}: {exc}"
    if not models:
        return f"No models listed for {provider}."
    current = _str(saved.get("advisor_model")) if _str(saved.get("advisor_provider")).lower() == provider.lower() else ""
    lines = [f"Models for {provider}:"]
    for model in models:
        marker = " (current)" if model == current else ""
        lines.append(f"  {model}{marker}")
    lines.append(f"Use /advisor set {provider} <model> to select one.")
    return "\n".join(lines)


def _set_pair(provider, model, list_providers, list_models, save_setting):
    try:
        rows = list_providers()
    except Exception:
        rows = []
    if rows:
        ids = {_str(_row_field(row, "id")).lower(): _str(_row_field(row, "id")) for row in rows}
        canonical = ids.get(provider.lower())
        if not canonical:
            available = ", ".join(sorted(ids.values()))
            return f"Unknown provider {provider!r}. Available: {available}"
        provider = canonical
    try:
        live = list_models(provider)
    except Exception:
        live = []
    if live and model not in live:
        shown = ", ".join(live[:30])
        extra = f" (+{len(live) - 30} more)" if len(live) > 30 else ""
        return f"Model {model!r} is not in the live catalog of {provider}. Available: {shown}{extra}"
    try:
        save_setting("advisor_provider", provider)
        save_setting("advisor_model", model)
    except PermissionError as exc:
        return f"Cannot save settings: {exc}"
    return (f"Saved advisor_provider={provider}, advisor_model={model}. "
            "Takes effect on next plugin load (restart Hermes).")


def _set_follow(save_setting):
    try:
        save_setting("advisor_provider", "")
        save_setting("advisor_model", "")
    except PermissionError as exc:
        return f"Cannot save settings: {exc}"
    return "Cleared advisor_provider and advisor_model; the advisor now follows the main runtime. Takes effect on next plugin load (restart Hermes)."


def _prompt_command(rest, saved, save_setting, file_prompt):
    parts = rest.split(None, 1)
    sub = parts[0] if parts else ""
    if sub in ("", "show"):
        source, text = _prompt_source_and_text(saved, file_prompt)
        return f"Advisor prompt (source: {source}):\n\n{text}"
    if sub == "reset":
        if _str(os.environ.get("ADVISOR_PROMPT")):
            return "ADVISOR_PROMPT env is set and wins over the saved override; unset it to use ADVISOR.md."
        try:
            save_setting("advisor_prompt", "")
        except PermissionError as exc:
            return f"Cannot save settings: {exc}"
        return "Cleared advisor_prompt override; back to ADVISOR.md. Takes effect on next plugin load."
    if sub == "set":
        text = (parts[1] if len(parts) > 1 else "").strip()
        if not text:
            return "Usage: /advisor prompt set <text>"
        text = text.replace("\\n", "\n").replace("\\t", "\t")
        return _save_prompt(text, save_setting, file_prompt)
    if sub == "set-file":
        path = (parts[1] if len(parts) > 1 else "").strip()
        if not path:
            return "Usage: /advisor prompt set-file <path>"
        try:
            text = Path(path).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            return f"Cannot read {path}: {exc}"
        if not text:
            return f"{path} is empty."
        return _save_prompt(text, save_setting, file_prompt)
    return f"Unknown prompt subcommand: {sub}\n\n{HELP}"


def _save_prompt(text, save_setting, file_prompt):
    if text == file_prompt:
        text = ""  # identical to the file: clear the override
    try:
        save_setting("advisor_prompt", text)
    except PermissionError as exc:
        return f"Cannot save settings: {exc}"
    if text:
        return "Saved advisor_prompt override. Takes effect on next plugin load."
    return "Cleared advisor_prompt override (same as ADVISOR.md). Takes effect on next plugin load."


def handle(raw_args, *, get_saved=None, list_providers=None, list_models=None,
           save_setting=None, file_prompt=None):
    """Handle one /advisor invocation; returns the text to show the user."""
    get_saved = get_saved or _default_get_saved
    list_providers = list_providers or _default_list_providers
    list_models = list_models or _default_list_models
    save_setting = save_setting or _default_save_setting
    if file_prompt is None:
        file_prompt = _default_file_prompt()

    args = (raw_args or "").strip()
    parts = args.split(None, 1)
    sub = parts[0].lower() if parts else ""
    rest = parts[1] if len(parts) > 1 else ""

    if sub in ("", "status"):
        return _show_status(get_saved())
    if sub in ("help", "-h", "--help"):
        return HELP
    if sub == "providers":
        return _show_providers(list_providers, get_saved())
    if sub == "models":
        provider = rest.split()[0] if rest.split() else _str(get_saved().get("advisor_provider"))
        if not provider:
            return "No provider given and none saved. Use /advisor providers to list them, then /advisor models <provider>."
        return _show_models(provider, list_models, get_saved())
    if sub == "set":
        tokens = rest.split()
        if len(tokens) == 1 and tokens[0].lower() in ("follow", "default", "reset"):
            return _set_follow(save_setting)
        if len(tokens) != 2:
            return "Usage: /advisor set <provider> <model>  or  /advisor set follow"
        return _set_pair(tokens[0], tokens[1], list_providers, list_models, save_setting)
    if sub == "prompt":
        return _prompt_command(rest, get_saved(), save_setting, file_prompt)
    if sub in ("enable", "disable"):
        try:
            save_setting("enabled", sub == "enable")
        except PermissionError as exc:
            return f"Cannot save settings: {exc}"
        return f"hermes-advisor {'enabled' if sub == 'enable' else 'disabled'}. Takes effect on next plugin load (restart Hermes)."
    return f"Unknown subcommand: {sub}\n\n{HELP}"
