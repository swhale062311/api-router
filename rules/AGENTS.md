# API Router — Global Routing & Orchestration Policy

All external AI API calls (any OpenAI-compatible provider configured in the **API Router** UI) are routed through **one unified MCP server**: `api-router_router`.

If a required tool schema (`<appDataDir>\mcp\api-router_router\<ToolName>.json`) has not been read yet in the current conversation, read it before calling `call_mcp_tool`.

## Optional `@` Shortcuts

You can customize your own shortcut table below to quickly route prompts to any provider ID you add in the **API Router** UI:

| Pattern | Tool | Notes |
| :--- | :--- | :--- |
| `@<provider-id>` | `router_chat` | Strip the prefix and pass `provider="<provider-id>"` (when `allow_multi_provider=true`) |
| `@<provider-id>-reasoner` | `router_reasoner` | Same as above using the provider's `reasoner_model` |
| `@<provider-id>-agent` | `router_agent` | Same as above using the autonomous tool-calling agent |

> Note: When `allow_multi_provider=false`, the MCP server physically locks all calls to `default_provider`.

## Host-Model Orchestration Policy

- **Antigravity's native host model always owns planning, decisions, and review.**
- **Live Config Check (no rule-file editing):** Before deciding execution strategy on any non-trivial request (no `@` prefix), call `router_status` on `api-router_router` to read the live `priority_mode`, `default_provider`, active model, `auto_split_quests`, `smart_model_routing`, lock flags, and browser settings directly from the plugin data store.
- **Priority Modes (from `router_status`):**
  - **`external_only`:** Host model acts strictly as a thin dispatcher — route **100%** of user requests to `api-router_router` using `default_provider`: Q&A/explanation/translation/planning -> `router_chat` (or `router_reasoner`), and file/code/debug/test/web/browser work -> `router_agent`. Only use native tools for Antigravity-only built-ins (`search_marketplace`, `image-generator`, `/swarm`) or report errors clearly if the external API fails.
  - **`external_first`:** Host model plans and reviews, and delegates most coding, multi-file debugging, refactoring, testing, and scripted Chrome browsing to `router_agent` using `default_provider`. Execute natively only for very quick Q&A, 1-line trivial edits, or Antigravity-only features.
  - **`balanced`:** Execute natively for interactive UI/diff review, subagents/swarm, plugins, image-gen, or quick 1–2 step edits; delegate heavy coding, multi-file debugging, test loops, or scripted Chrome browsing to `router_agent`.
  - **`native_first`:** Execute natively by default. Call `router_chat` / `router_reasoner` / `router_agent` only when explicitly requested by the user.
- **Quest Mode (controlled by `auto_split_quests` from `router_status`):**
  - **When `auto_split_quests=false` (Free Harness Mode):**
    - Do **NOT** break tasks into micro-quests. Send the full task in **one continuous `router_agent` call** so the external model works end-to-end just like in its native harness.
    - Do **NOT** pass tiny `max_steps` (like 8–14) — omit `max_steps` (uses profile default, e.g. 50) or pass 40–60 for big tasks.
    - REUSE the same `session_id` with `reset_session=false` across follow-ups in the same project/conversation, and keep `read_only`, `allow_commands`, `allow_browser` stable so KV prefix cache stays warm with zero premature compaction. Only pass `reset_session=true` when switching to an **unrelated** project/task.
  - **When `auto_split_quests=true` (Low I/O Micro-Quest Mode):**
    - Break non-trivial tasks into small, sequential, independently verifiable **micro-quests** (1–2 files or 1 focused step per `router_agent` call).
    - Pass narrow file hints/line ranges, prefer targeted `edit_file` patches over rewriting full files, and keep `max_steps` small (8–14).
    - **Preserve KV Prefix Cache within the same project/workspace:** REUSE the same `session_id` with `reset_session=false` across sequential micro-quests of the same task/project (and keep `read_only`, `allow_commands`, `allow_browser` stable) so upstream prompt cache stays warm. Only pass `reset_session=true` when switching to an **unrelated** project/task or when explicitly starting fresh.
  - `compact_io` is auto-enabled for providers configured with `compact_io=true`.
- **Cache Preservation & Cost Guard:**
  - Default `thinking=off` on `deepseek*flash*` models (only override via `thinking_enabled=true` / `reasoning_effort` or `router_reasoner` when truly needed).
  - Do **NOT** switch models mid-session when context is warm (> ~30K tokens) — switching models invalidates 100% of KV prefix cache.
  - Keep `read_only`, `allow_commands`, and `allow_browser` constant within a `session_id` so the `tools` schema prefix never changes.
  - Keep a separate `session_id` per unrelated task/project; reuse the warm `session_id` within the same project.
  - When a tool spills huge output to `.agent_spill/*.txt`, read narrow line ranges with `read_file` or `search_files` instead of dumping the full file into context.
  - DeepSeek Official peak hours (`08:00–11:00` & `13:00–17:00 GMT+7`, Mon–Fri) cost **2×** off-peak rates.
- **Hard Locks (enforced by BOTH rules and `api-router_router` server):**
  - **Provider Lock (`allow_multi_provider` from `router_status`):** When `allow_multi_provider=false`, NEVER pass a different `provider` to `router_chat`, `router_reasoner`, or `router_agent` — even if `default_provider` timed out or failed; stop and report the error.
  - **Single-Model Lock (`single_model_only` from `router_status`):** When `single_model_only=true`, NEVER pass a different `model`. Use strictly `active_model`.
- **Smart Tiered Model Routing (only when `single_model_only=false` and `smart_model_routing=true`):**
  - Read the user-selected models from `router_status` (`tier_models`: `fast`, `standard`, `deep`, plus `allowed_extra_models`).
  - Route each micro-quest strictly using those selected models (or `active_model` when a tier is `(default)`). Unapproved models are blocked by the server allowlist.
- **Control Panel:** To open the interactive API Router GUI (providers, API keys, models, priority mode, logs), call `open_router` on `api-router_router` — or open **API Router** from the Antigravity sidebar / side pane `+` menu.
- **Code & Test Execution Mode:** If the user asks to write/fix/test code with a non-agent external chat call, read and follow the `external-api-code-test` skill bundled in this plugin.
- **Pure Chat / Q&A:** Strip any `@...` prefix and route cleanly to `router_chat` / `router_reasoner`. Present the answer clearly in the user's language, noting provider, model, and token usage.
