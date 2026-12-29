"""Advisor runtime for Hermes: a second, read-only model reviewing the
transcript delta after each completed turn and reporting notes through the
``advise`` tool. Port of ksh ``internal/advisor`` (delta render, emission
guard, severity delivery) onto Hermes plugin hooks.

The review runs on a daemon thread: ``post_llm_call`` is bounded by
``plugins.hook_callback_timeout`` (default 30s), so the hook only queues the
delta and returns. Delivery is asynchronous: ``nit`` rides the next turn
through ``pre_llm_call`` context, ``concern``/``blocker`` above the
continue threshold wake an idle session through ``inject_message``.
"""

import logging
import os
import re
import threading
import unicodedata
from contextvars import copy_context
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

SEVERITY_NIT = "nit"
SEVERITY_CONCERN = "concern"
SEVERITY_BLOCKER = "blocker"
SEVERITIES = (SEVERITY_NIT, SEVERITY_CONCERN, SEVERITY_BLOCKER)
SEVERITY_RANK = {SEVERITY_NIT: 0, SEVERITY_CONCERN: 1, SEVERITY_BLOCKER: 2}

ADVISORY_MARKER = "<advisory"

MAX_DELTA_MESSAGE = 8000
MAX_READ_CHARS = 12000
MAX_GREP_MATCHES = 20
MAX_FIND_RESULTS = 50

_EMPTY_PHRASES = {
    "stop", "done", "lgtm", "no issue", "no issues", "nothing to add",
    "looks good", "good", "ok", "fine", "all good", "nothing",
    "no concerns", "approve", "approved", "no problem", "looks fine",
    "nothing wrong", "all fine",
}


def _clamp(value, low, high):
    return max(low, min(high, value))


@dataclass
@dataclass
class Config:
    enabled: bool = True
    model: str = ""
    provider: str = ""
    base_url: str = ""
    prompt: str = ""
    review_interval: int = 5
    continue_severity: str = SEVERITY_BLOCKER
    immune_turns: int = 3
    max_notes_per_update: int = 4
    budget_requests: int = 12

    def normalized(self):
        out = Config(
            enabled=self.enabled,
            model=self.model,
            provider=self.provider,
            base_url=self.base_url.strip(),
            prompt=self.prompt.strip(),
            review_interval=_clamp(self.review_interval, 1, 16),
            continue_severity=self.continue_severity if self.continue_severity in SEVERITIES else SEVERITY_BLOCKER,
            immune_turns=max(0, self.immune_turns),
            max_notes_per_update=_clamp(self.max_notes_per_update, 1, 32),
            budget_requests=_clamp(self.budget_requests, 1, 64),
        )
        return out


def _env_flag(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("", "0", "false", "no", "off")


def _env_int(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def config_from(ctx_get_config=None):
    """Resolve config: env ADVISOR_* wins over ctx.get_config, then defaults."""
    def get(key, default):
        if ctx_get_config is not None:
            try:
                value = ctx_get_config(key, default)
            except Exception:
                value = default
            if value is not None:
                return value
        return default

    cfg = Config(
        enabled=_env_flag("ADVISOR_ENABLED", bool(get("enabled", True))),
        model=os.environ.get("ADVISOR_MODEL") or str(get("advisor_model", "") or ""),
        provider=os.environ.get("ADVISOR_PROVIDER") or str(get("advisor_provider", "") or ""),
        base_url=os.environ.get("ADVISOR_BASE_URL") or str(get("advisor_base_url", "") or ""),
        prompt=os.environ.get("ADVISOR_PROMPT") or str(get("advisor_prompt", "") or ""),
        review_interval=_env_int("ADVISOR_REVIEW_INTERVAL", int(get("review_interval", 5))),
        continue_severity=os.environ.get("ADVISOR_CONTINUE_SEVERITY") or str(get("continue_severity", SEVERITY_BLOCKER)),
        immune_turns=_env_int("ADVISOR_IMMUNE_TURNS", int(get("immune_turns", 3))),
        max_notes_per_update=_env_int("ADVISOR_MAX_NOTES_PER_UPDATE", int(get("max_notes_per_update", 4))),
        budget_requests=_env_int("ADVISOR_BUDGET_REQUESTS", int(get("budget_requests", 12))),
    )
    return cfg.normalized()


DEFAULT_PROMPT = (
    "Ты — советник сессии Hermes: второй агент, следящий за работой "
    "основного агента. Просматривай дельту транскрипта и сообщай замечания "
    "через инструмент advise. Молчание лучше замечания. severity nit — "
    "низкий риск, concern — существенный риск, blocker — только для явного "
    "противоречия, недоделанной работы, заявленной как готовая, или успеха, "
    "заявленного без проверки."
)


def load_prompt(override="", path=None):
    """Resolve the advisor prompt: a non-empty override (from the GUI
    ``advisor_prompt`` setting or ``ADVISOR_PROMPT``) wins over the
    ``ADVISOR.md`` file, which wins over the built-in fallback."""
    if override and override.strip():
        return override.strip()
    target = Path(path) if path else Path(__file__).resolve().parent / "ADVISOR.md"
    try:
        text = target.read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    return text or DEFAULT_PROMPT


def _normalize_note(note):
    out = []
    prev_space = True
    for ch in note.lower():
        if unicodedata.category(ch).startswith(("P", "S")):
            continue
        if ch.isspace():
            if not prev_space:
                out.append(" ")
                prev_space = True
            continue
        out.append(ch)
        prev_space = False
    return "".join(out).strip()


class Guard:
    """Emission filter of one advisor lifetime: drops repeats at equal or
    lower severity, empty phrases and notes over the per-review budget."""

    def __init__(self, max_notes):
        self.max_notes = max_notes
        self._seen = {}
        self._accepted = 0
        self._lock = threading.Lock()

    def reset_review(self):
        with self._lock:
            self._accepted = 0

    def check(self, note, severity):
        """Return (accepted, ack). Accepted notes return an empty ack."""
        if severity not in SEVERITIES:
            severity = SEVERITY_NIT
        with self._lock:
            normalized = _normalize_note(note)
            if not normalized or normalized in _EMPTY_PHRASES:
                return False, "Dropped: nothing actionable."
            prev = self._seen.get(normalized)
            if prev is not None and SEVERITY_RANK[severity] <= prev:
                return False, "Dropped: already raised."
            if severity != SEVERITY_BLOCKER and self._accepted >= self.max_notes:
                return False, "Dropped: this update's advice budget is spent."
            self._seen[normalized] = SEVERITY_RANK[severity]
            if severity != SEVERITY_BLOCKER:
                self._accepted += 1
            return True, ""


def _msg_field(msg, name, default=None):
    if isinstance(msg, dict):
        return msg.get(name, default)
    return getattr(msg, name, default)


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text", "")))
            elif isinstance(part, str):
                parts.append(part)
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _truncate(text):
    if len(text) <= MAX_DELTA_MESSAGE:
        return text
    return text[:MAX_DELTA_MESSAGE] + "\n[... truncated]"


def _tool_call_name(tc):
    fn = _msg_field(tc, "function")
    if fn is not None:
        return _msg_field(fn, "name", "") or ""
    return _msg_field(tc, "name", "") or ""


def _tool_call_args(tc):
    fn = _msg_field(tc, "function")
    if fn is not None:
        args = _msg_field(fn, "arguments", "")
        return args if isinstance(args, str) else str(args)
    args = _msg_field(tc, "arguments", "")
    return args if isinstance(args, str) else str(args)


def render_delta(messages):
    """Render the transcript delta as text for the advisor, dropping its own
    delivered notes so it never reviews its own output."""
    parts = []
    for msg in messages:
        content = _content_text(_msg_field(msg, "content", ""))
        if ADVISORY_MARKER in content:
            continue
        role = _msg_field(msg, "role", "")
        if role == "user":
            parts.append(f"[user]\n{_truncate(content)}")
        elif role == "assistant":
            if content.strip():
                parts.append(f"[assistant]\n{_truncate(content)}")
            for tc in _msg_field(msg, "tool_calls", None) or []:
                parts.append(f"[assistant tool_call] {_tool_call_name(tc)} {_truncate(_tool_call_args(tc))}")
        elif role == "tool":
            name = _msg_field(msg, "name", "") or ""
            parts.append(f"[tool_result {name}]\n{_truncate(content)}")
        else:
            parts.append(f"[{role}]\n{_truncate(content)}")
    return "\n".join(parts).strip()


def render_note(severity, note):
    return (
        f'<advisory severity="{severity}" guidance="weigh, don\'t blindly obey">\n'
        f"{note}\n</advisory>"
    )


def _extract_tool_calls(response):
    """Pull tool calls out of a call_llm response, tolerating dict and
    object shapes (OpenAI-style choices[0].message.tool_calls)."""
    if response is None:
        return []
    if isinstance(response, dict):
        choices = response.get("choices") or []
        if choices:
            return list(_msg_field(choices[0], "message", {}).get("tool_calls") or []) if isinstance(_msg_field(choices[0], "message", {}), dict) else list(getattr(_msg_field(choices[0], "message", None), "tool_calls", None) or [])
        if response.get("tool_calls"):
            return list(response["tool_calls"])
        return []
    choices = getattr(response, "choices", None) or []
    if choices:
        message = getattr(choices[0], "message", None)
        return list(getattr(message, "tool_calls", None) or [])
    return list(getattr(response, "tool_calls", None) or [])


def _extract_text(response):
    if isinstance(response, dict):
        choices = response.get("choices") or []
        if choices:
            message = _msg_field(choices[0], "message", {})
            return _content_text(_msg_field(message, "content", ""))
        return _content_text(response.get("content", ""))
    choices = getattr(response, "choices", None) or []
    if choices:
        return _content_text(getattr(getattr(choices[0], "message", None), "content", ""))
    return _content_text(getattr(response, "content", ""))


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "advise",
            "description": "Report one note about the main agent's work. Call once per note; most deltas deserve no call at all.",
            "parameters": {
                "type": "object",
                "properties": {
                    "note": {"type": "string", "description": "The note, one concrete risk or proved fact."},
                    "severity": {
                        "type": "string",
                        "enum": list(SEVERITIES),
                        "description": "nit: style/low risk. concern: material risk or wrong direction. blocker: explicit contradiction, unfinished work claimed done, success claimed without a check.",
                    },
                },
                "required": ["note"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read",
            "description": "Read a file, read-only. Use only to check a specific claim in the delta.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "offset": {"type": "integer", "description": "1-based line to start from."},
                    "limit": {"type": "integer", "description": "Max lines to return."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": "Search file contents for a literal pattern, read-only.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "description": "File or directory; default is the working directory."},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find",
            "description": "Find files by name pattern, read-only.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Filename glob, e.g. *.py."},
                    "path": {"type": "string", "description": "Directory to search; default is the working directory."},
                },
                "required": ["pattern"],
            },
        },
    },
]


@dataclass
class _SessionState:
    cursor: int = 0
    pending: list = field(default_factory=list)
    eligible: int = 0
    turn_count: int = 0
    immune_until: int = 0
    pending_nits: list = field(default_factory=list)
    guard: Guard = field(default_factory=lambda: Guard(4))
    reviewing: bool = False
    dropped: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


class AdvisorPlugin:
    def __init__(self, config, llm_call, inject_message, prompt_text, root=None):
        self.config = config
        self._llm_call = llm_call
        self._inject_message = inject_message
        self._prompt_text = prompt_text
        self._root = Path(root) if root else Path.cwd()
        self._states = {}
        self._states_lock = threading.Lock()

    def _state(self, session_id):
        with self._states_lock:
            state = self._states.get(session_id)
            if state is None:
                state = _SessionState()
                state.guard = Guard(self.config.max_notes_per_update)
                self._states[session_id] = state
            return state

    def on_session_start(self, session_id):
        if not session_id:
            return
        with self._states_lock:
            self._states[session_id] = _SessionState()
            self._states[session_id].guard = Guard(self.config.max_notes_per_update)

    def on_session_end(self, session_id):
        if session_id:
            with self._states_lock:
                self._states.pop(session_id, None)

    def on_pre_llm_call(self, session_id):
        """Deliver held nit/card notes as context for the next turn."""
        if not self.config.enabled or not session_id:
            return None
        state = self._state(session_id)
        with state.lock:
            notes = state.pending_nits
            state.pending_nits = []
        if not notes:
            return None
        return {"context": "\n\n".join(notes)}

    def on_post_llm_call(self, session_id, conversation_history):
        """Queue the turn delta; the review itself runs on a daemon thread."""
        if not self.config.enabled or not session_id or not conversation_history:
            return
        state = self._state(session_id)
        with state.lock:
            if len(conversation_history) < state.cursor:
                # History shrank (compaction or session swap): restart delta.
                state.cursor = 0
                state.pending = []
                state.pending_nits = []
            if state.cursor < len(conversation_history):
                state.pending.extend(conversation_history[state.cursor:])
                state.cursor = len(conversation_history)
            state.turn_count += 1
            state.eligible += 1
            if state.eligible % self.config.review_interval != 0:
                return
            if state.reviewing or not state.pending:
                return
            delta = state.pending
            state.pending = []
            state.reviewing = True
        logger.info("hermes-advisor: review started for session %s (eligible %d)", session_id, state.eligible)
        # Secret scope is a contextvar set per-turn in the caller thread; a plain
        # threading.Thread starts with an empty context, so get_secret() in call_llm
        # raises UnscopedSecretError under multiplexing. Carry the caller's context.
        ctx = copy_context()
        thread = threading.Thread(
            target=lambda: ctx.run(self._review, session_id, delta), daemon=True,
            name=f"hermes-advisor-{session_id}",
        )
        thread.start()

    def _review(self, session_id, delta):
        try:
            rendered = render_delta(delta)
            if not rendered.strip():
                return
            self._run_review(session_id, rendered)
        except Exception as exc:  # review must never break the main agent
            logger.info("hermes-advisor review error: %s", exc)
        finally:
            state = self._state(session_id)
            with state.lock:
                state.reviewing = False

    def _run_review(self, session_id, rendered):
        state = self._state(session_id)
        state.guard.reset_review()
        messages = [
            {"role": "system", "content": self._prompt_text},
            {
                "role": "user",
                "content": (
                    "Review this transcript delta since your last review. Use read-only tools only "
                    "to check a specific claim. Report each note with advise, or stay silent if "
                    "nothing is worth a note.\n\n" + rendered
                ),
            },
        ]
        for _ in range(self.config.budget_requests):
            try:
                response = self._llm_call(
                    task="advisor",
                    provider=self.config.provider or None,
                    model=self.config.model or None,
                    base_url=self.config.base_url or None,
                    messages=messages,
                    tools=TOOL_SCHEMAS,
                    timeout=120,
                )
            except Exception as exc:
                logger.info("hermes-advisor call_llm error: %s", exc)
                return
            calls = _extract_tool_calls(response)
            text = _extract_text(response)
            if not calls:
                break
            messages.append({
                "role": "assistant",
                "content": text,
                "tool_calls": calls,
            })
            for tc in calls:
                name = _tool_call_name(tc)
                call_id = _msg_field(tc, "id", "") or ""
                args = self._parse_args(_tool_call_args(tc))
                if name == "advise":
                    result = self._submit_note(session_id, args.get("note", ""), args.get("severity", SEVERITY_NIT))
                else:
                    result = self._dispatch_tool(name, args)
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": result,
                })

    @staticmethod
    def _parse_args(raw):
        if isinstance(raw, dict):
            return raw
        try:
            import json
            parsed = json.loads(raw or "{}")
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}

    def _submit_note(self, session_id, note, severity):
        if severity not in SEVERITIES:
            severity = SEVERITY_NIT
        accepted, ack = self._state(session_id).guard.check(note, severity)
        if not accepted:
            return ack
        self._deliver(session_id, note, severity)
        return "Noted."

    def _deliver(self, session_id, note, severity):
        state = self._state(session_id)
        if severity == SEVERITY_CONCERN and self.config.immune_turns > 0:
            with state.lock:
                immune = state.turn_count < state.immune_until
            if immune:
                severity = SEVERITY_NIT
        rendered = render_note(severity, note)
        if severity == SEVERITY_NIT:
            with state.lock:
                state.pending_nits.append(rendered)
            return
        if SEVERITY_RANK[severity] < SEVERITY_RANK[self.config.continue_severity]:
            with state.lock:
                state.pending_nits.append(rendered)
            return
        delivered = False
        try:
            delivered = bool(self._inject_message(rendered, role="user", session_key=session_id))
        except Exception as exc:
            logger.debug("hermes-advisor inject_message error: %s", exc)
        if not delivered:
            with state.lock:
                state.pending_nits.append(rendered)
        else:
            with state.lock:
                state.immune_until = state.turn_count + self.config.immune_turns

    # Read-only tools -----------------------------------------------------

    def _resolve(self, path):
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = self._root / p
        return p

    def _dispatch_tool(self, name, args):
        if name == "read":
            return self._tool_read(args.get("path", ""), args.get("offset"), args.get("limit"))
        if name == "grep":
            return self._tool_grep(args.get("pattern", ""), args.get("path", ""))
        if name == "find":
            return self._tool_find(args.get("pattern", ""), args.get("path", ""))
        return f"Unknown tool: {name}"

    def _tool_read(self, path, offset=None, limit=None):
        if not path:
            return "Error: path required."
        target = self._resolve(path)
        try:
            if not target.is_file():
                return f"Error: not a file: {path}"
            data = target.read_bytes()
        except OSError as exc:
            return f"Error: {exc}"
        if b"\x00" in data[:4096]:
            return "Error: binary file."
        lines = data.decode("utf-8", errors="replace").splitlines()
        start = max(1, int(offset or 1)) - 1
        end = len(lines) if limit is None else start + max(1, int(limit))
        chunk = lines[start:end]
        text = "\n".join(chunk)
        if len(text) > MAX_READ_CHARS:
            text = text[:MAX_READ_CHARS] + "\n[... truncated]"
        return text

    def _tool_grep(self, pattern, path):
        if not pattern:
            return "Error: pattern required."
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            return f"Error: bad pattern: {exc}"
        base = self._resolve(path) if path else self._root
        matches = []
        if base.is_file():
            files = [base]
        elif base.is_dir():
            files = []
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "node_modules")]
                for name in filenames:
                    files.append(Path(dirpath) / name)
        else:
            return f"Error: no such path: {path}"
        for file in files:
            if len(matches) >= MAX_GREP_MATCHES:
                break
            try:
                if file.stat().st_size > 1_000_000:
                    continue
                text = file.read_text(errors="ignore")
            except OSError:
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    matches.append(f"{file}:{lineno}:{line.strip()[:200]}")
                    if len(matches) >= MAX_GREP_MATCHES:
                        break
        return "\n".join(matches) if matches else "No matches."

    def _tool_find(self, pattern, path):
        if not pattern:
            return "Error: pattern required."
        base = self._resolve(path) if path else self._root
        if not base.is_dir():
            return f"Error: no such directory: {path}"
        found = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "node_modules")]
            for name in filenames:
                if _glob_match(name, pattern):
                    found.append(str(Path(dirpath) / name))
                    if len(found) >= MAX_FIND_RESULTS:
                        return "\n".join(found)
        return "\n".join(found) if found else "No files found."


def _glob_match(name, pattern):
    return Path(name).match(pattern)
