"""Unified Antigravity API Router MCP Server (v3.0.0) with Native MCP App UI."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

_THIS_DIR = Path(__file__).resolve().parent
_PLUGIN_ROOT = _THIS_DIR.parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import agent_runtime  # noqa: E402
import store  # noqa: E402

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
APP_URI = "ui://api-router/app.html"
APP_MIME = "text/html;profile=mcp-app"
APP_HTML_DEFAULT = _PLUGIN_ROOT / "ui" / "dist" / "app.html"

APP_ONLY_META = {"ui": {"visibility": ["app"]}}
ROUTER_UI_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "API Router", "hideFloatingComposer": True},
            {"type": "global", "title": "API Router"},
        ]
    },
}


def _parse_cli_data_dir(argv: list[str]) -> str | None:
    for i, arg in enumerate(argv):
        if arg.startswith("--data-dir="):
            return arg.split("=", 1)[1].strip()
        if arg == "--data-dir" and i + 1 < len(argv):
            return argv[i + 1].strip()
    return None


def _bootstrap_runtime(argv: list[str]) -> None:
    data_dir = store.init_data_dir(_parse_cli_data_dir(argv))
    agent_runtime.configure_data_dir(data_dir)


def _read_app_html() -> str:
    override = os.environ.get("API_ROUTER_APP_HTML", "").strip()
    path = Path(override) if override else APP_HTML_DEFAULT
    if not path.exists():
        raise FileNotFoundError(
            f"MCP App HTML bundle not found at {path}. Run `npm run build` in ui/."
        )
    return path.read_text(encoding="utf-8")


def _build_tools() -> list[dict[str, Any]]:
    return [
        # --- 6 Model-facing tools ---
        {
            "name": "router_status",
            "title": "Router Status",
            "description": (
                "Read the live API Router configuration (priority mode, default provider, active model, "
                "agent defaults, quest-splitting flags, and masked provider summaries). Zero network call."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "router_chat",
            "title": "Router Chat",
            "description": (
                "Send a prompt to an external OpenAI-compatible provider configured in API Router "
                "(defaults to the active default provider and model selected in the API Router UI)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "The user prompt to send.",
                    },
                    "provider": {
                        "type": "string",
                        "description": "Optional provider ID configured in API Router.",
                    },
                    "model": {
                        "type": "string",
                        "description": "Optional model ID override.",
                    },
                    "system_prompt": {
                        "type": "string",
                        "description": "Optional system instruction.",
                    },
                    "temperature": {
                        "type": "number",
                        "description": "Sampling temperature (0.0 to 2.0).",
                    },
                    "max_tokens": {
                        "type": "integer",
                        "description": "Maximum tokens to generate.",
                    },
                    "thinking_enabled": {
                        "type": "boolean",
                        "description": "Optional thinking mode override for DeepSeek official API (defaults to false for flash chat to save cost).",
                    },
                    "reasoning_effort": {
                        "type": "string",
                        "enum": ["none", "low", "high", "max"],
                        "description": "Optional reasoning effort level for DeepSeek official API.",
                    },
                },
                "required": ["prompt"],
            },
        },
        {
            "name": "router_reasoner",
            "title": "Router Reasoner",
            "description": (
                "Send a complex reasoning, debugging, math, or architecture prompt to an external provider "
                "(defaults to the active provider's reasoner_model)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "The problem or question to analyze.",
                    },
                    "provider": {
                        "type": "string",
                        "description": "Optional provider ID.",
                    },
                    "model": {
                        "type": "string",
                        "description": "Optional model ID override.",
                    },
                    "system_prompt": {
                        "type": "string",
                        "description": "Optional system instruction.",
                    },
                    "max_tokens": {
                        "type": "integer",
                        "description": "Maximum tokens to generate.",
                    },
                    "include_reasoning": {
                        "type": "boolean",
                        "description": "Include reasoning_content in output if returned (default: true).",
                        "default": True,
                    },
                    "thinking_enabled": {
                        "type": "boolean",
                        "description": "Optional thinking mode override for DeepSeek official API (defaults to true for router_reasoner).",
                    },
                    "reasoning_effort": {
                        "type": "string",
                        "enum": ["none", "low", "high", "max"],
                        "description": "Optional reasoning effort level for DeepSeek official API.",
                    },
                },
                "required": ["prompt"],
            },
        },
        {
            "name": "router_agent",
            "title": "Router Agent",
            "description": (
                "Run an autonomous multi-step agent via an external provider configured in API Router "
                "with workspace-sandboxed file/glob/search/safe-edit/image tools, PowerShell command execution, "
                "IPv4-resilient web fetch, real Google Chrome automation via Playwright (with Vision screenshots), "
                "persistent session_id memory, and per-model low-I/O compaction."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "Complete task description for the autonomous agent.",
                    },
                    "provider": {
                        "type": "string",
                        "description": "Optional provider ID (defaults to active default_provider).",
                    },
                    "model": {
                        "type": "string",
                        "description": "Optional model ID override (defaults to provider's default_model).",
                    },
                    "workspace_dir": {
                        "type": "string",
                        "description": (
                            "Absolute path of the project directory the agent can read/edit/run commands in "
                            "(defaults to ~/.gemini/antigravity/scratch or API_ROUTER_DEFAULT_WORKSPACE)."
                        ),
                    },
                    "max_steps": {
                        "type": "integer",
                        "description": "Maximum tool-calling turns (clamped 1..100; omit to use the provider profile default).",
                    },
                    "allow_commands": {
                        "type": "boolean",
                        "description": "Allow running PowerShell commands in workspace_dir (default: true).",
                        "default": True,
                    },
                    "allow_browser": {
                        "type": "boolean",
                        "description": "Allow controlling real Google Chrome via Playwright.",
                    },
                    "browser_headless": {
                        "type": "boolean",
                        "description": "Run Chrome headless if true; visible window if false.",
                    },
                    "read_only": {
                        "type": "boolean",
                        "description": "Disable file edits/writes and shell commands (default: false).",
                        "default": False,
                    },
                    "session_id": {
                        "type": "string",
                        "description": "Optional persistent session ID for multi-turn memory.",
                    },
                    "reset_session": {
                        "type": "boolean",
                        "description": "Clear prior history for session_id before starting (default: false).",
                        "default": False,
                    },
                    "compact_io": {
                        "type": "boolean",
                        "description": "Enable compact per-model I/O caps and rolling compaction.",
                    },
                    "max_output_tokens": {
                        "type": "integer",
                        "description": "Optional output token cap per API turn.",
                    },
                    "thinking_enabled": {
                        "type": "boolean",
                        "description": "Optional thinking mode override for DeepSeek official API (defaults to false for flash agent to save cost).",
                    },
                    "reasoning_effort": {
                        "type": "string",
                        "enum": ["none", "low", "high", "max"],
                        "description": "Optional reasoning effort level for DeepSeek official API.",
                    },
                    "system_prompt": {
                        "type": "string",
                        "description": "Optional extra system instructions for the agent.",
                    },
                },
                "required": ["task"],
            },
        },
        {
            "name": "router_list_models",
            "title": "List Provider Models",
            "description": "Fetch live model IDs from a configured provider's /models endpoint, verify its API key, and update cache.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": {
                        "type": "string",
                        "description": "Optional provider ID (defaults to active default_provider).",
                    },
                },
            },
        },
        {
            "name": "open_router",
            "title": "API Router",
            "description": "Open the interactive API Router control panel to manage priority mode, providers, API keys, models, and agent logs.",
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
            "_meta": ROUTER_UI_META,
        },
        # --- 6 App-only tools (hidden from model) ---
        {
            "name": "app_get_state",
            "title": "Get Router State",
            "description": "Return safe router config state (no raw API keys) and recent agent log.",
            "inputSchema": {"type": "object", "properties": {}},
            "_meta": APP_ONLY_META,
        },
        {
            "name": "app_save_config",
            "title": "Save Router Config",
            "description": "Update priority mode, default provider, agent toggles, and default models.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "priority_mode": {"type": "string"},
                    "default_provider": {"type": "string"},
                    "use_session_memory": {"type": "boolean"},
                    "allow_browser": {"type": "boolean"},
                    "browser_headless": {"type": "boolean"},
                    "auto_split_quests": {"type": "boolean"},
                    "smart_model_routing": {"type": "boolean"},
                    "allow_multi_provider": {"type": "boolean"},
                    "single_model_only": {"type": "boolean"},
                    "provider_models": {"type": "object"},
                    "provider_reasoner_models": {"type": "object"},
                    "provider_tier_models": {"type": "object"},
                    "provider_allowed_extra_models": {"type": "object"},
                },
            },
            "_meta": APP_ONLY_META,
        },
        {
            "name": "app_upsert_provider",
            "title": "Add or Update Provider",
            "description": "Create or update an OpenAI-compatible provider entry. Blank api_key preserves the existing key.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "label": {"type": "string"},
                    "base_url": {"type": "string"},
                    "api_key": {"type": "string"},
                    "default_model": {"type": "string"},
                    "reasoner_model": {"type": "string"},
                    "auth_style": {"type": "string"},
                    "force_ipv4": {"type": "boolean"},
                    "compact_io": {"type": "boolean"},
                    "show_all_models": {"type": "boolean"},
                },
                "required": ["id"],
            },
            "_meta": APP_ONLY_META,
        },
        {
            "name": "app_delete_provider",
            "title": "Delete Provider",
            "description": "Remove a configured provider (cannot delete the last remaining provider).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                },
                "required": ["id"],
            },
            "_meta": APP_ONLY_META,
        },
        {
            "name": "app_refresh_models",
            "title": "Refresh Provider Models",
            "description": "Fetch live /models from a provider and persist them into cache.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": {"type": "string"},
                },
            },
            "_meta": APP_ONLY_META,
        },
        {
            "name": "app_get_log",
            "title": "Get Agent Log",
            "description": "Read the tail of agent_last_run.log.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tail_lines": {"type": "integer"},
                },
            },
            "_meta": APP_ONLY_META,
        },
    ]


def _format_status_text(state: dict[str, Any]) -> str:
    dp = state["default_provider"]
    p = state["providers"].get(dp) or {}
    tiers = p.get("tier_models") or {}
    extras = p.get("allowed_extra_models") or []
    lines = [
        f"priority_mode: {state['priority_mode']}",
        f"default_provider: {dp} ({p.get('label', dp)})",
        f"active_model: {p.get('default_model', '')}",
        f"reasoner_model: {p.get('reasoner_model', '')}",
        (
            "tier_models: "
            f"fast={tiers.get('fast') or '(default)'}, "
            f"standard={tiers.get('standard') or '(default)'}, "
            f"deep={tiers.get('deep') or '(default)'}"
        ),
        f"allowed_extra_models: {', '.join(extras) if extras else '(none)'}",
        (
            "agent_defaults: "
            f"use_session_memory={state['use_session_memory']}, "
            f"allow_browser={state['allow_browser']}, "
            f"browser_headless={state['browser_headless']}, "
            f"auto_split_quests={state['auto_split_quests']}, "
            f"smart_model_routing={state['smart_model_routing']}, "
            f"allow_multi_provider={state['allow_multi_provider']}, "
            f"single_model_only={state['single_model_only']}"
        ),
        "providers:",
    ]
    for pid, info in state["providers"].items():
        marker = "*" if pid == dp else " "
        key_state = f"key={info['api_key_masked']}" if info["has_api_key"] else "key=MISSING"
        lines.append(
            f" {marker} {pid} ({info['label']}): model={info['default_model']}, "
            f"reasoner={info['reasoner_model']}, compact_io={info['compact_io']}, {key_state}"
        )
    return "\n".join(lines)


def _run_chat(args: dict[str, Any], use_reasoner: bool) -> str:
    prompt = args.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("'prompt' must be a non-empty string.")

    cfg = store.load_config()
    pid, pcfg, model, lock_notes = store.resolve_effective_route(
        cfg,
        requested_provider=args.get("provider"),
        requested_model=args.get("model"),
        use_reasoner=use_reasoner,
    )

    messages: list[dict[str, str]] = []
    system_prompt = args.get("system_prompt")
    if isinstance(system_prompt, str) and system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
    }
    base_url_low = str(pcfg.get("base_url") or "").lower()
    is_deepseek_off = "api.deepseek.com" in base_url_low
    is_ds_flash = "deepseek" in model.lower() and "flash" in model.lower()
    supports_thinking_toggle = is_deepseek_off or is_ds_flash
    raw_thinking = args.get("thinking_enabled")
    thinking_enabled: bool | None = raw_thinking if isinstance(raw_thinking, bool) else None
    raw_effort = args.get("reasoning_effort")
    reasoning_effort = str(raw_effort).strip().lower() if isinstance(raw_effort, str) and raw_effort.strip() else None
    if supports_thinking_toggle and thinking_enabled is None and reasoning_effort is None:
        if use_reasoner:
            thinking_enabled = True
        elif "flash" in model.lower():
            thinking_enabled = False
    if (
        not use_reasoner
        and "temperature" in args
        and args["temperature"] is not None
        and model != "deepseek-reasoner"
    ):
        payload["temperature"] = args["temperature"]
    thinking_label, _ = agent_runtime.apply_thinking_controls(
        payload,
        is_deepseek_off=is_deepseek_off,
        supports_thinking_toggle=supports_thinking_toggle,
        thinking_enabled=thinking_enabled,
        reasoning_effort=reasoning_effort,
    )
    cache_key = agent_runtime.make_cache_affinity_key(
        model=model,
        system_prompt=system_prompt if isinstance(system_prompt, str) else "",
    )
    if isinstance(system_prompt, str) and system_prompt.strip():
        payload["prompt_cache_key"] = cache_key
    affinity_headers = {"x-session-id": cache_key, "x-prompt-cache-key": cache_key}
    peak_hour_now = is_deepseek_off and agent_runtime.is_deepseek_peak_hour()
    initial_max_tokens = int(args["max_tokens"]) if "max_tokens" in args and args["max_tokens"] is not None else 0

    def _chat_http(
        path: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: int = 180,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return store.http_json_for_provider(
            pid,
            pcfg,
            path,
            method=method,
            payload=payload,
            timeout=timeout,
            extra_headers=extra_headers,
        )

    result, effective_max_tokens, split_events = agent_runtime.call_completion_with_timeout_split(
        _chat_http,
        payload,
        initial_max_tokens=initial_max_tokens,
        on_log=agent_runtime._append_log,
        allow_continue=True,
        extra_headers=affinity_headers,
    )
    choices = result.get("choices") or []
    if not choices:
        raise RuntimeError(f"Unexpected API response: {json.dumps(result)}")

    message = choices[0].get("message") or {}
    content = message.get("content") or ""
    reasoning = message.get("reasoning_content") or ""
    usage = result.get("usage") or {}
    show_reasoning = bool(args.get("include_reasoning", True)) if use_reasoner else True

    parts: list[str] = []
    if show_reasoning and reasoning:
        parts.append(f"<reasoning>\n{reasoning}\n</reasoning>")
    if content:
        parts.append(content)
    split_part = f", auto_split=[{', '.join(split_events)}]" if split_events else ""
    lock_part = f", locks={'; '.join(lock_notes)}" if lock_notes else ""
    think_part = f", thinking={thinking_label}" if supports_thinking_toggle else ""
    peak_part = ", cost_note=PEAK_2X" if peak_hour_now else ""
    if usage:
        um = agent_runtime.extract_usage_metrics(usage)
        cache_part = ""
        if um["prompt_tokens"] > 0:
            hit_pct = round(100.0 * um["cache_hit_tokens"] / um["prompt_tokens"], 1)
            cw_part = f", cache_write={um['cache_write_tokens']}" if um["cache_write_tokens"] > 0 else ""
            cache_part = f", cache_hit={um['cache_hit_tokens']}, cache_miss={um['cache_miss_tokens']} ({hit_pct}%){cw_part}"
        reason_part = f", reasoning_tokens={um['reasoning_tokens']}" if um["reasoning_tokens"] > 0 else ""
        cost_part = f", cost=${um['cost_micros'] / 1_000_000:.6f}" if um["cost_micros"] > 0 else ""
        parts.append(
            f"\n[provider={pid}, model={result.get('model', model)}{think_part}{peak_part}{cost_part}, "
            f"max_output_tokens={effective_max_tokens}, "
            f"prompt_tokens={um['prompt_tokens']}{cache_part}, "
            f"completion_tokens={um['completion_tokens']}{reason_part}{split_part}{lock_part}]"
        )
    elif split_events or lock_notes:
        parts.append(f"\n[max_output_tokens={effective_max_tokens}{think_part}{peak_part}{split_part}{lock_part}]")
    return "\n\n".join(parts) if parts else json.dumps(result)


def _ok_structured(text: str, structured: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": False,
    }


def _handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "router_status":
            state = store.get_public_state()
            return _ok_structured(_format_status_text(state), state)

        if name == "router_chat":
            text = _run_chat(args, use_reasoner=False)
            return {"content": [{"type": "text", "text": text}], "isError": False}

        if name == "router_reasoner":
            text = _run_chat(args, use_reasoner=True)
            return {"content": [{"type": "text", "text": text}], "isError": False}

        if name == "router_list_models":
            pid, models, total = store.fetch_provider_models(args.get("provider"))
            header = f"Models for {pid} ({len(models)} shown, {total} total):"
            text = header + "\n" + "\n".join(f"- {m}" for m in models)
            return {"content": [{"type": "text", "text": text}], "isError": False}

        if name == "router_agent":
            cfg = store.load_config()
            pid, pcfg, effective_model, lock_notes = store.resolve_effective_route(
                cfg,
                requested_provider=args.get("provider"),
                requested_model=args.get("model"),
                use_reasoner=False,
            )
            agent_args = dict(args)
            agent_args.pop("provider", None)
            agent_args["model"] = effective_model
            agent_args["_is_deepseek_official"] = "api.deepseek.com" in str(pcfg.get("base_url") or "").lower()

            if "allow_browser" not in agent_args:
                agent_args["allow_browser"] = bool(cfg.get("allow_browser", True))
            if "browser_headless" not in agent_args:
                agent_args["browser_headless"] = bool(cfg.get("browser_headless", True))
            if "compact_io" not in agent_args:
                agent_args["compact_io"] = bool(
                    pcfg.get("compact_io", False) and cfg.get("auto_split_quests", True)
                )

            def _provider_http(
                path: str,
                method: str = "GET",
                payload: dict[str, Any] | None = None,
                timeout: int = 180,
                extra_headers: dict[str, str] | None = None,
            ) -> dict[str, Any]:
                return store.http_json_for_provider(
                    pid,
                    pcfg,
                    path,
                    method=method,
                    payload=payload,
                    timeout=timeout,
                    extra_headers=extra_headers,
                )

            server_tag = f"api-router:{pid}"
            text = agent_runtime.run_agent(
                agent_args,
                default_model=effective_model,
                http_json_fn=_provider_http,
                server_name=server_tag,
            )
            if lock_notes:
                text = f"{text}\n[locks={'; '.join(lock_notes)}]"
            return {"content": [{"type": "text", "text": text}], "isError": False}

        if name == "open_router":
            state = store.get_public_state()
            recent_log = store.read_recent_log(120)
            payload = {"state": state, "recent_log": recent_log}
            return _ok_structured(_format_status_text(state), payload)

        # --- App-only tools ---
        if name == "app_get_state":
            state = store.get_public_state()
            recent_log = store.read_recent_log(120)
            return _ok_structured("Loaded API Router state.", {"state": state, "recent_log": recent_log})

        if name == "app_save_config":
            state = store.update_preferences(args)
            return _ok_structured(
                f"Saved config: {state['priority_mode']} / {state['default_provider']}",
                {"state": state},
            )

        if name == "app_upsert_provider":
            state = store.upsert_provider(args)
            pid = str(args.get("id") or "").strip().lower()
            return _ok_structured(f"Saved provider '{pid}'.", {"state": state})

        if name == "app_delete_provider":
            pid = str(args.get("id") or "").strip().lower()
            state = store.delete_provider(pid)
            return _ok_structured(f"Deleted provider '{pid}'.", {"state": state})

        if name == "app_refresh_models":
            pid, models, total = store.fetch_provider_models(args.get("provider"))
            state = store.get_public_state()
            return _ok_structured(
                f"Loaded {len(models)} models from {pid} (total={total}).",
                {"provider": pid, "models": models, "total": total, "state": state},
            )

        if name == "app_get_log":
            tail_lines = args.get("tail_lines", 120)
            recent_log = store.read_recent_log(tail_lines)
            return _ok_structured("Loaded agent log.", {"recent_log": recent_log})

        return {
            "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
            "isError": True,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "content": [{"type": "text", "text": str(exc)}],
            "isError": True,
        }


def _send(payload: dict[str, Any]) -> None:
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def _handle_request(msg: dict[str, Any]) -> None:
    msg_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = (
            requested
            if requested in SUPPORTED_PROTOCOL_VERSIONS
            else SUPPORTED_PROTOCOL_VERSIONS[-1]
        )
        _send(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "api-router", "version": "3.0.0"},
                    "instructions": (
                        "Unified multi-provider API Router (v3.0.0). Call router_status to inspect live routing "
                        "preferences (priority_mode, default_provider, active model, auto_split_quests, smart_model_routing). "
                        "Use router_agent for autonomous end-to-end tasks, router_chat / router_reasoner for Q&A or reasoning, "
                        "router_list_models to refresh provider models, and open_router to open the interactive control panel."
                    ),
                },
            }
        )
        return

    if msg_id is None:
        return

    if method == "ping":
        _send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
    elif method == "tools/list":
        _send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _build_tools()}})
    elif method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        _send(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": _handle_tool_call(tool_name, tool_args),
            }
        )
    elif method == "resources/list":
        _send(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "resources": [
                        {
                            "uri": APP_URI,
                            "name": "API Router",
                            "description": "Interactive API Router control panel (providers, models, priority mode, logs).",
                            "mimeType": APP_MIME,
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                },
            }
        )
    elif method == "resources/read":
        uri = str(params.get("uri") or "")
        if uri != APP_URI:
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32002, "message": f"Resource not found: {uri}"},
                }
            )
            return
        try:
            html = _read_app_html()
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "contents": [
                            {
                                "uri": APP_URI,
                                "mimeType": APP_MIME,
                                "text": html,
                                "_meta": {"ui": {"prefersBorder": False}},
                            }
                        ]
                    },
                }
            )
        except Exception as exc:  # noqa: BLE001
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32603, "message": str(exc)},
                }
            )
    else:
        _send(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        )


def main() -> None:
    _bootstrap_runtime(sys.argv[1:])
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            break
        text = line.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        try:
            msg = json.loads(text)
        except json.JSONDecodeError as exc:
            sys.stderr.write(f"Invalid JSON-RPC input: {exc}\n")
            sys.stderr.flush()
            continue
        if isinstance(msg, dict):
            _handle_request(msg)


if __name__ == "__main__":
    main()
