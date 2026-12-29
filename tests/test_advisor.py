"""Unit tests for the hermes-advisor runtime. No Hermes host needed:
llm_call and inject_message are injected fakes."""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from advisor import (  # noqa: E402
    Config,
    Guard,
    AdvisorPlugin,
    render_delta,
    render_note,
)


def _tool_call(name, args, call_id="1"):
    import json

    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=json.dumps(args)),
    )


def _response_with_calls(calls, content=""):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=calls),
            )
        ]
    )


def _response_text(text=""):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))]
    )


def make_plugin(llm_call, inject_message, **config_overrides):
    cfg = Config(**config_overrides).normalized()
    return AdvisorPlugin(
        cfg,
        llm_call=llm_call,
        inject_message=inject_message,
        prompt_text="You are the advisor.",
    )


def test_render_delta_drops_advisory_notes():
    history = [
        {"role": "user", "content": "fix the bug"},
        {"role": "assistant", "content": "done", "tool_calls": [
            _tool_call("bash", {"command": "make test"}),
        ]},
        {"role": "assistant", "content": '<advisory severity="nit">looks ok</advisory>'},
        {"role": "tool", "name": "bash", "content": "ok"},
    ]
    rendered = render_delta(history)
    assert "[user]" in rendered and "fix the bug" in rendered
    assert "bash" in rendered and "make test" in rendered
    assert "looks ok" not in rendered
    assert "[tool_result bash]" in rendered


def test_guard_drops_empty_and_repeats():
    guard = Guard(max_notes=2)
    assert guard.check("Looks good!", "nit") == (False, "Dropped: nothing actionable.")
    assert guard.check("missing test", "nit") == (True, "")
    assert guard.check("Missing test.", "nit") == (False, "Dropped: already raised.")
    assert guard.check("Missing test", "concern") == (True, "")
    assert guard.check("other issue", "nit") == (False, "Dropped: this update's advice budget is spent.")
    assert guard.check("blocker issue", "blocker") == (True, "")


def test_config_normalized_clamps():
    cfg = Config(review_interval=99, max_notes_per_update=0, budget_requests=0,
                 continue_severity="bogus").normalized()
    assert cfg.review_interval == 16
    assert cfg.max_notes_per_update == 1
    assert cfg.budget_requests == 1
    assert cfg.continue_severity == "blocker"


def test_nit_held_for_next_turn():
    plugin = make_plugin(lambda **kw: _response_text(), lambda *a, **kw: True,
                         review_interval=1)
    plugin.on_session_start("s1")
    plugin.on_post_llm_call("s1", [{"role": "user", "content": "hello"}])
    # Simulate a nit delivery directly.
    assert plugin._submit_note("s1", "style nit", "nit") == "Noted."
    result = plugin.on_pre_llm_call("s1")
    assert result is not None
    assert "style nit" in result["context"]
    assert '<advisory severity="nit"' in result["context"]
    assert plugin.on_pre_llm_call("s1") is None


def test_blocker_wakes_idle_session():
    injected = []

    def inject(content, role="user", session_key=None, origin=None):
        injected.append((content, role, session_key))
        return True

    plugin = make_plugin(lambda **kw: _response_text(), inject,
                         review_interval=1, immune_turns=0)
    plugin.on_session_start("s1")
    assert plugin._submit_note("s1", "claimed done without check", "blocker") == "Noted."
    assert len(injected) == 1
    assert "claimed done without check" in injected[0][0]
    assert injected[0][2] == "s1"
    assert plugin.on_pre_llm_call("s1") is None


def test_concern_below_continue_threshold_held():
    injected = []
    plugin = make_plugin(lambda **kw: _response_text(),
                         lambda *a, **kw: injected.append(a) or True,
                         review_interval=1, immune_turns=0)
    plugin.on_session_start("s1")
    plugin._submit_note("s1", "material risk", "concern")
    assert injected == []
    assert plugin.on_pre_llm_call("s1") is not None


def test_review_interval_accumulates_delta():
    calls = []

    def fake_llm(**kwargs):
        calls.append(kwargs)
        return _response_text()

    plugin = make_plugin(fake_llm, lambda *a, **kw: True, review_interval=2)
    plugin.on_session_start("s1")
    plugin.on_post_llm_call("s1", [{"role": "user", "content": "turn one"}])
    assert calls == []
    plugin.on_post_llm_call(
        "s1",
        [
            {"role": "user", "content": "turn one"},
            {"role": "user", "content": "turn two"},
        ],
    )
    # Review runs on a daemon thread; wait for it.
    for _ in range(50):
        if calls:
            break
        threading.Event().wait(0.1)
    assert len(calls) == 1
    assert "turn one" in calls[0]["messages"][-1]["content"]
    assert "turn two" in calls[0]["messages"][-1]["content"]


def test_review_loop_advise_and_read(tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("the answer is 42\n")
    responses = [
        _response_with_calls([
            _tool_call("read", {"path": str(target)}, call_id="c1"),
            _tool_call("advise", {"note": "check the secret", "severity": "nit"}, call_id="c2"),
        ]),
        _response_text(),
    ]

    def fake_llm(**kwargs):
        return responses.pop(0)

    plugin = AdvisorPlugin(
        Config(review_interval=1).normalized(),
        llm_call=fake_llm,
        inject_message=lambda *a, **kw: True,
        prompt_text="You are the advisor.",
        root=tmp_path,
    )
    plugin.on_session_start("s1")
    plugin._run_review("s1", "[user]\nfix it")
    result = plugin.on_pre_llm_call("s1")
    assert result is not None and "check the secret" in result["context"]


def test_render_note_roundtrip_shape():
    rendered = render_note("blocker", "stop here")
    assert rendered.startswith('<advisory severity="blocker"')
    assert "stop here" in rendered
    assert rendered.endswith("</advisory>")


def test_config_from_reads_base_url_and_env_wins(monkeypatch):
    from advisor import config_from

    monkeypatch.setenv("ADVISOR_BASE_URL", "https://api.z.ai/api/coding/paas/v4")
    cfg = config_from(lambda key, default: {
        "advisor_base_url": "https://example.invalid/v1",
        "advisor_provider": "zai",
    }.get(key, default))
    assert cfg.base_url == "https://api.z.ai/api/coding/paas/v4"
    assert cfg.provider == "zai"
    monkeypatch.delenv("ADVISOR_BASE_URL")
    cfg = config_from(lambda key, default: {"advisor_base_url": "https://example.invalid/v1"}.get(key, default))
    assert cfg.base_url == "https://example.invalid/v1"


def test_review_passes_base_url_to_llm_call():
    seen = {}

    def fake_llm(**kwargs):
        seen.update(kwargs)
        return _response_text()

    plugin = make_plugin(fake_llm, lambda *a, **kw: True,
                         review_interval=1, provider="zai",
                         base_url="https://api.z.ai/api/coding/paas/v4")
    plugin.on_session_start("s1")
    plugin._run_review("s1", "[user]\nfix it")
    assert seen["provider"] == "zai"
    assert seen["base_url"] == "https://api.z.ai/api/coding/paas/v4"


def test_review_passes_none_base_url_when_unset():
    seen = {}

    def fake_llm(**kwargs):
        seen.update(kwargs)
        return _response_text()

    plugin = make_plugin(fake_llm, lambda *a, **kw: True, review_interval=1)
    plugin.on_session_start("s1")
    plugin._run_review("s1", "[user]\nfix it")
    assert seen["base_url"] is None


def test_base_url_stripped(monkeypatch):
    from advisor import config_from

    monkeypatch.setenv("ADVISOR_BASE_URL", "  https://api.z.ai/api/coding/paas/v4  ")
    cfg = config_from(lambda key, default: default)
    assert cfg.base_url == "https://api.z.ai/api/coding/paas/v4"
    monkeypatch.delenv("ADVISOR_BASE_URL")
    cfg = config_from(lambda key, default: {"advisor_base_url": "  https://example.invalid/v1  "}.get(key, default))
    assert cfg.base_url == "https://example.invalid/v1"
    assert Config(base_url="   ").normalized().base_url == ""


def test_config_from_reads_advisor_prompt_and_env_wins(monkeypatch):
    from advisor import config_from

    monkeypatch.setenv("ADVISOR_PROMPT", "env prompt")
    cfg = config_from(lambda key, default: {"advisor_prompt": "gui prompt"}.get(key, default))
    assert cfg.prompt == "env prompt"
    monkeypatch.delenv("ADVISOR_PROMPT")
    cfg = config_from(lambda key, default: {"advisor_prompt": "  gui prompt  "}.get(key, default))
    assert cfg.prompt == "gui prompt"
    assert config_from(lambda key, default: default).prompt == ""


def test_load_prompt_prefers_override(tmp_path):
    from advisor import DEFAULT_PROMPT, load_prompt

    target = tmp_path / "ADVISOR.md"
    target.write_text("file prompt\n")
    assert load_prompt("override prompt", path=target) == "override prompt"
    assert load_prompt("  ", path=target) == "file prompt"
    assert load_prompt("", path=target) == "file prompt"
    assert load_prompt("", path=tmp_path / "missing.md") == DEFAULT_PROMPT
