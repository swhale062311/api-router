---
name: external-api-code-test
description: >-
  Use when the user asks to write, fix, refactor, or test workspace code using an
  external MCP model routed through api-router_router (router_chat / router_reasoner).
  Implements the collaborative loop: gather local code context, ask the external API
  model to author code changes and tests, apply edits locally, run real tests/checks,
  and feed any failures back to the external model until passing.
---

# External API Code & Test Workflow

All external API models are served through the unified plugin MCP server **`api-router_router`** (`router_chat`, `router_reasoner`, `router_agent`, `router_status`, `router_list_models`).

## Model & Provider Selection

1. Check `router_status` first to read the active `default_provider`, `active_model`, `allow_multi_provider`, `single_model_only`, and allowed tier/extra models.
2. Route via `call_mcp_tool` on server **`api-router_router`**:
   - Use `router_chat` for general coding/refactoring turns.
   - Use `router_reasoner` for harder debugging, architecture, or math analysis.
   - Only pass `provider` or `model` overrides when permitted by the live lock flags in `router_status`.

> **Tip (Fully Autonomous Mode):** For end-to-end tasks where the external API should perform file exploration, edits, shell tests, and real Chrome browser control via Playwright itself, prefer calling `router_agent`.

Always read `<appDataDir>\mcp\api-router_router\<ToolName>.json` before calling `call_mcp_tool` if not yet read in the current conversation.

## Execution Loop

1. **Gather Local Context First**
   - Search and read the relevant files, functions, and existing test patterns in the workspace.
   - Keep excerpts focused on the target area so the external model sees exact symbol names, schemas, and constraints without unnecessary bloat.

2. **Ask the External API to Author Code & Tests**
   - Send a structured `prompt` (and `system_prompt` if helpful) to `router_chat` or `router_reasoner` containing:
     - Exact file path(s) and relevant existing code.
     - User requirements and edge cases.
     - Required output format: exact replacement blocks (`Target` / `Replacement` or complete functions) plus a concrete test script or test cases runnable locally.

3. **Apply Edits Locally**
   - Review the external model's response for correctness and compatibility with existing code.
   - Apply the changes to workspace files using `edit_file` / `write_file`, preserving unrelated comments and conventions.

4. **Run Verification & Tests Locally**
   - Run syntax/structural checks appropriate to the file type (e.g., `node --check` for JS, `python -m py_compile` for Python).
   - Run functional/automated tests and inspect full output.

5. **Iterate on Failures**
   - If any check or test fails, send the exact error output, failing assertions, and relevant lines back to the external MCP model so it produces a fixed patch.
   - Re-apply and re-run verification until checks pass (or report exact blockers if stuck).

6. **Final Report**
   - Summarize changes with clickable `file://` links.
   - Report exact checks/tests run after the final edit and their observed pass/fail counts.
   - Note the external provider/model used and cumulative token usage (`prompt_tokens`, `completion_tokens`) returned by the tool calls.
