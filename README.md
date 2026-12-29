# hermes-advisor

Second-agent reviewer for Hermes, port of ksh `internal/advisor`. A second,
read-only model reviews the transcript delta after each completed turn and
reports notes through the `advise` tool.

- `nit` — held and delivered as context on the next turn (`pre_llm_call`).
- `concern` / `blocker` at or above `continue_severity` — wake an idle
  session through `inject_message`; below the threshold they are held like
  `nit`.
- The review runs on a daemon thread: `post_llm_call` is bounded by
  `plugins.hook_callback_timeout` (default 30s), so the hook only queues the
  delta. `review_interval` (default 5) accumulates deltas between reviews.
- Advisor tools are read-only: `read`, `grep`, `find`, `advise`. No `bash`,
  no writes. The review loop is bounded by `budget_requests` model calls.

## Install

```sh
cp -r hermes-advisor ~/.hermes/plugins/hermes-advisor
hermes plugins enable hermes-advisor
```

Restart Hermes. For gateway use set
`plugins.entries.hermes-advisor.allow_gateway_injection: true` in
`config.yaml`.

## Config

`plugins.entries.hermes-advisor.settings` in `config.yaml`, or env vars
`ADVISOR_*` (env wins). The `/advisor` slash command is the main configurator
(TUI, gateway, Desktop): `/advisor providers`, `/advisor models <provider>`,
`/advisor set <provider> <model>`, `/advisor prompt` and
`/advisor prompt set-file <path>` for a multi-line prompt. The Advisor
dashboard tab (`/advisor`) is a deprecated alternative that lists the same live
providers and models from Hermes (`ctx.models`) and saves the choice as
`advisor_provider` / `advisor_model`; restart Hermes after changing it.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Master switch. |
| `advisor_model` | `""` | Model for the review; empty follows the main runtime. |
| `advisor_provider` | `""` | Provider override; empty follows the task policy. |
| `advisor_base_url` | `""` | API base URL override for the advisor provider (e.g. `https://api.z.ai/api/coding/paas/v4` for a Z.AI coding-plan key); empty uses the provider default. Env: `ADVISOR_BASE_URL`. |
| `advisor_prompt` | contents of `ADVISOR.md` | Advisor system-prompt override, editable in the plugin settings GUI; empty uses `ADVISOR.md`. Env: `ADVISOR_PROMPT`. |
| `review_interval` | `5` | Review every Nth completed turn. |
| `continue_severity` | `blocker` | Minimum severity that wakes an idle session. |
| `immune_turns` | `3` | Turns after a delivered concern/blocker during which later concerns are downgraded to `nit`. |
| `max_notes_per_update` | `4` | Max non-blocker notes per review. |
| `budget_requests` | `12` | Max model calls per review. |

The advisor prompt is `ADVISOR.md` in the plugin directory; edit it to change
review priorities, or set `advisor_prompt` in the plugin settings GUI
(Desktop/TUI Plugins page, or `hermes plugins config hermes-advisor`) to
override it without touching the file. Requires Hermes >= 1.0.3.

## Tests

```sh
python3 -m pytest tests/
```
