"""Tests for the /advisor slash command (slash.py). Host access is injected,
so no Hermes modules are needed."""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import slash  # noqa: E402


class FakeStore:
    def __init__(self, saved=None):
        self.saved = dict(saved or {})
        self.writes = []

    def get_saved(self):
        return dict(self.saved)

    def save_setting(self, key, value):
        self.writes.append((key, value))
        self.saved[key] = value


PROVIDERS = [
    SimpleNamespace(id="zai", label="Z.AI", custom=False, model_count=2),
    SimpleNamespace(id="openrouter", label="OpenRouter", custom=False, model_count=5),
]
MODELS = {"zai": ["glm-4.6", "glm-4.5"], "openrouter": ["openai/gpt-5"]}


def _handle(store, raw_args, **kwargs):
    kwargs.setdefault("get_saved", store.get_saved)
    kwargs.setdefault("list_providers", lambda: PROVIDERS)
    kwargs.setdefault("list_models", lambda provider: MODELS.get(provider, []))
    kwargs.setdefault("save_setting", store.save_setting)
    kwargs.setdefault("file_prompt", "file prompt")
    return slash.handle(raw_args, **kwargs)


def test_status_shows_saved_provider_and_model():
    store = FakeStore({"advisor_provider": "zai", "advisor_model": "glm-4.6"})
    out = _handle(store, "")
    assert "provider: zai" in out
    assert "model: glm-4.6" in out


def test_status_follows_main_runtime_when_unset():
    out = _handle(FakeStore(), "status")
    assert "follows main runtime" in out


def test_providers_lists_live_rows_and_marks_current():
    store = FakeStore({"advisor_provider": "zai"})
    out = _handle(store, "providers")
    assert "zai" in out and "openrouter" in out
    assert "zai - Z.AI, 2 model(s) (current)" in out


def test_models_defaults_to_saved_provider():
    store = FakeStore({"advisor_provider": "zai", "advisor_model": "glm-4.6"})
    out = _handle(store, "models")
    assert "glm-4.6 (current)" in out
    assert "glm-4.5" in out


def test_models_without_provider_errors():
    out = _handle(FakeStore(), "models")
    assert "/advisor providers" in out


def test_set_validates_against_live_catalog():
    store = FakeStore()
    out = _handle(store, "set zai glm-4.6")
    assert "Saved advisor_provider=zai" in out
    assert store.writes == [("advisor_provider", "zai"), ("advisor_model", "glm-4.6")]


def test_set_rejects_unknown_provider_and_model():
    store = FakeStore()
    assert "Unknown provider" in _handle(store, "set nope glm-4.6")
    assert "not in the live catalog" in _handle(store, "set zai nope")
    assert store.writes == []


def test_set_follow_clears_pair():
    store = FakeStore({"advisor_provider": "zai", "advisor_model": "glm-4.6"})
    out = _handle(store, "set follow")
    assert "follows the main runtime" in out
    assert store.writes == [("advisor_provider", ""), ("advisor_model", "")]


def test_prompt_shows_file_default_when_no_override():
    out = _handle(FakeStore(), "prompt")
    assert "source: ADVISOR.md" in out
    assert "file prompt" in out


def test_prompt_set_saves_override_and_reset_clears():
    store = FakeStore()
    out = _handle(store, "prompt set be brief")
    assert "Saved advisor_prompt" in out
    assert store.writes == [("advisor_prompt", "be brief")]
    out = _handle(store, "prompt reset")
    assert "back to ADVISOR.md" in out
    assert store.writes[-1] == ("advisor_prompt", "")


def test_prompt_set_equal_to_file_clears_override():
    store = FakeStore()
    _handle(store, "prompt set file prompt")
    assert store.writes == [("advisor_prompt", "")]


def test_prompt_set_unescapes_line_breaks():
    store = FakeStore()
    _handle(store, r"prompt set line one\nline two")
    assert store.writes == [("advisor_prompt", "line one\nline two")]


def test_prompt_set_file_saves_multi_line_content(tmp_path):
    target = tmp_path / "prompt.md"
    target.write_text("line one\nline two\n")
    store = FakeStore()
    out = _handle(store, f"prompt set-file {target}")
    assert "Saved advisor_prompt" in out
    assert store.writes == [("advisor_prompt", "line one\nline two")]


def test_prompt_set_file_missing_errors():
    store = FakeStore()
    assert "Cannot read" in _handle(store, "prompt set-file /nonexistent/prompt.md")
    assert store.writes == []

def test_enable_disable():
    store = FakeStore()
    assert "enabled" in _handle(store, "enable")
    assert store.writes == [("enabled", True)]
    assert "disabled" in _handle(store, "disable")
    assert store.writes[-1] == ("enabled", False)


def test_unknown_subcommand_shows_help():
    out = _handle(FakeStore(), "bogus")
    assert "Unknown subcommand" in out
    assert "/advisor providers" in out


def test_help_lists_subcommands():
    out = _handle(FakeStore(), "help")
    assert "/advisor set <provider> <model>" in out
    assert "/advisor prompt" in out
