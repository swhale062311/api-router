"""Autonomous OpenAI tool-calling agent runtime for MCP servers (v2.1.0).

Provides:
- Workspace-sandboxed file/search/glob/edit/image tools
- PowerShell command execution
- IPv4-resilient web fetching
- Lazy-initialized real Google Chrome browser automation via Playwright
- Multimodal Vision inspection (with automatic non-vision fallback)
- Persistent multi-turn session memory (`session_id` / `reset_session`)
"""

from __future__ import annotations

import base64
import datetime as _dt
import fnmatch
import hashlib
import html as _html
import http.client
import inspect
import json
import mimetypes
import os
import re
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

DEFAULT_WORKSPACE = (
    Path(os.environ["API_ROUTER_DEFAULT_WORKSPACE"].strip())
    if os.environ.get("API_ROUTER_DEFAULT_WORKSPACE", "").strip()
    else Path.home() / ".gemini" / "antigravity" / "scratch"
)
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(
    os.environ.get("API_ROUTER_DATA_DIR", "").strip()
    or str(Path.home() / ".gemini" / "config" / "plugin-data" / "api-router")
)
CHROME_PROFILE_DIR = DATA_DIR / "chrome-profile"
SESSIONS_DIR = DATA_DIR / "sessions"
AGENT_LOG_PATH = DATA_DIR / "agent_last_run.log"


def configure_data_dir(data_dir: Path | str) -> None:
    """Point mutable runtime artifacts (sessions, chrome-profile, log) at PLUGIN_DATA."""
    global DATA_DIR, CHROME_PROFILE_DIR, SESSIONS_DIR, AGENT_LOG_PATH
    resolved = Path(data_dir).expanduser().resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    DATA_DIR = resolved
    CHROME_PROFILE_DIR = resolved / "chrome-profile"
    SESSIONS_DIR = resolved / "sessions"
    AGENT_LOG_PATH = resolved / "agent_last_run.log"

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "chrome-profile",
    ".mypy_cache",
    ".pytest_cache",
    "dist",
    "build",
}

MAX_READ_LINES = 2_000
MAX_READ_CHARS = 200_000
MAX_CMD_OUTPUT_CHARS = 100_000
MAX_LIST_ENTRIES = 1_000
MAX_BROWSER_ELEMENTS = 200
MAX_IMAGE_BYTES = 2_000_000
MAX_SESSION_MESSAGES = 400
MAX_INPUT_CHARS_1M = 3_000_000
MAX_OUTPUT_TOKENS_CEILING = 131_072
COMPACTION_THRESHOLD_RATIO = 0.85
COMPACTION_RETAIN_RATIO = 0.25
SPILL_CMD_INLINE_CHARS = 10_000
SPILL_WEB_INLINE_CHARS = 12_000
SPILL_BROWSER_INLINE_CHARS = 12_000
SPILL_READ_INLINE_CHARS = 80_000
SPILL_DIR_NAME = ".agent_spill"
OUTPUT_TIMEOUT_LADDER = (65_536, 32_768, 16_384, 8_192, 4_096, 2_048)
TIMEOUT_RETRY_SECONDS = (160, 120, 100, 90)
MAX_STEP_WALL_SECONDS = 480
MAX_AUTO_CONTINUATIONS = 4

IMAGE_EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

VALID_REASONING_EFFORTS = ("none", "low", "high", "max")


def is_deepseek_peak_hour(now_utc: _dt.datetime | None = None) -> bool:
    """Return True during DeepSeek official peak pricing hours (2x): 01-04 & 06-10 UTC, Mon-Fri."""
    dt = now_utc if now_utc is not None else _dt.datetime.now(_dt.timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.timezone.utc)
    else:
        dt = dt.astimezone(_dt.timezone.utc)
    if dt.weekday() >= 5:
        return False
    h = dt.hour
    return (1 <= h < 4) or (6 <= h < 10)


def extract_usage_metrics(usage: dict[str, Any] | None) -> dict[str, int]:
    """Extract prompt/completion/cache/reasoning/cost metrics from OpenAI/DeepSeek/gateway usage dicts."""
    u = usage if isinstance(usage, dict) else {}
    prompt = int(u.get("prompt_tokens") or 0)
    completion = int(u.get("completion_tokens") or 0)
    p_details = u.get("prompt_tokens_details") if isinstance(u.get("prompt_tokens_details"), dict) else {}
    c_details = u.get("completion_tokens_details") if isinstance(u.get("completion_tokens_details"), dict) else {}
    if u.get("prompt_cache_hit_tokens") is not None:
        cache_hit = int(u.get("prompt_cache_hit_tokens") or 0)
    elif u.get("cache_read_tokens") is not None:
        cache_hit = int(u.get("cache_read_tokens") or 0)
    else:
        cache_hit = int(p_details.get("cached_tokens") or 0)
    cache_write = int(
        u.get("cache_write_tokens")
        if u.get("cache_write_tokens") is not None
        else (p_details.get("cache_creation_tokens") or 0)
    )
    if u.get("prompt_cache_miss_tokens") is not None:
        cache_miss = int(u.get("prompt_cache_miss_tokens") or 0)
    elif cache_hit > 0:
        cache_miss = max(0, prompt - cache_hit)
    else:
        cache_miss = prompt
    reasoning = int(
        c_details.get("reasoning_tokens")
        if c_details.get("reasoning_tokens") is not None
        else (u.get("reasoning_tokens") or 0)
    )
    cost_micros = int(u.get("cost_micros") or 0)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cache_hit_tokens": cache_hit,
        "cache_miss_tokens": cache_miss,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "cost_micros": cost_micros,
    }


def make_cache_affinity_key(
    *,
    session_id: str | None = None,
    workspace: Path | str | None = None,
    model: str = "",
    system_prompt: str = "",
) -> str:
    """Return a stable, ASCII-safe cache affinity key for prompt_cache_key / x-session-id."""
    if session_id:
        safe = _safe_session_id(session_id)
        if safe:
            return f"ar-{safe}"[:64]
    raw = f"{workspace or ''}|{model}|{system_prompt[:256]}"
    digest = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:20]
    return f"ar-{digest}"


def _is_cache_key_param_error(exc: Exception) -> bool:
    s = str(exc).lower()
    if "api http 400" not in s and "api http 422" not in s:
        return False
    return "prompt_cache_key" in s


def _is_cache_control_param_error(exc: Exception) -> bool:
    s = str(exc).lower()
    if "api http 400" not in s and "api http 422" not in s:
        return False
    return "cache_control" in s or "ephemeral" in s


def _is_tool_choice_none_error(exc: Exception) -> bool:
    s = str(exc).lower()
    if "api http 400" not in s and "api http 422" not in s:
        return False
    return "tool_choice" in s


def _call_http_json(
    http_json_fn: Callable[..., dict[str, Any]],
    path: str,
    *,
    method: str = "POST",
    payload: dict[str, Any] | None = None,
    timeout: int = 180,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Call http_json_fn passing extra_headers only when supported by its signature."""
    if extra_headers:
        try:
            sig = inspect.signature(http_json_fn)
            if "extra_headers" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                return http_json_fn(
                    path,
                    method=method,
                    payload=payload,
                    timeout=timeout,
                    extra_headers=extra_headers,
                )
        except (TypeError, ValueError):
            pass
    return http_json_fn(path, method=method, payload=payload, timeout=timeout)


def compute_prefix_fingerprint(
    *,
    sys_prompt: str,
    tools: list[dict[str, Any]],
    model: str,
    thinking_label: str,
    read_only: bool,
    allow_commands: bool,
    allow_browser: bool,
) -> dict[str, str]:
    """Compute stable hashes of cache-sensitive prompt prefix components."""
    def _h(val: str) -> str:
        return hashlib.sha256(val.encode("utf-8", errors="ignore")).hexdigest()[:12]

    return {
        "sys": _h(sys_prompt),
        "tools": _h(json.dumps(tools, ensure_ascii=False, separators=(",", ":"))),
        "model": model,
        "thinking": thinking_label,
        "flags": f"ro={int(read_only)},cmd={int(allow_commands)},br={int(allow_browser)}",
    }


def apply_anthropic_cache_control(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
    """Add ephemeral cache_control breakpoints for Claude models on OpenAI-compatible gateways."""
    cc = {"type": "ephemeral"}
    out_tools: list[dict[str, Any]] | None = None
    if tools:
        out_tools = [dict(t) for t in tools]
        out_tools[-1] = {**out_tools[-1], "cache_control": dict(cc)}

    out_msgs: list[dict[str, Any]] = []
    for idx, m in enumerate(messages):
        cm = dict(m)
        if idx == 0 and cm.get("role") == "system" and isinstance(cm.get("content"), str) and cm["content"]:
            cm["content"] = [{"type": "text", "text": cm["content"], "cache_control": dict(cc)}]
        out_msgs.append(cm)

    if len(out_msgs) >= 3:
        target_idx = len(out_msgs) - 2
        tm = out_msgs[target_idx]
        content = tm.get("content")
        if isinstance(content, str) and content:
            out_msgs[target_idx] = {
                **tm,
                "content": [{"type": "text", "text": content, "cache_control": dict(cc)}],
            }
        elif isinstance(content, list) and content:
            parts = [dict(p) if isinstance(p, dict) else p for p in content]
            for j in range(len(parts) - 1, -1, -1):
                if isinstance(parts[j], dict) and parts[j].get("type") == "text":
                    parts[j] = {**parts[j], "cache_control": dict(cc)}
                    out_msgs[target_idx] = {**tm, "content": parts}
                    break
    return out_msgs, out_tools


def apply_thinking_controls(
    payload: dict[str, Any],
    *,
    is_deepseek_off: bool,
    supports_thinking_toggle: bool = False,
    thinking_enabled: bool | None = None,
    reasoning_effort: str | None = None,
) -> tuple[str, bool]:
    """Apply DeepSeek thinking controls safely (api.deepseek.com & compatible gateways).

    Returns (label, thinking_is_disabled).
    Never mixes thinking={'type':'disabled'} with a non-'none' reasoning_effort.
    """
    payload.pop("thinking", None)
    payload.pop("reasoning_effort", None)
    effort = str(reasoning_effort or "").strip().lower()
    if effort and effort not in VALID_REASONING_EFFORTS:
        effort = ""

    if not (is_deepseek_off or supports_thinking_toggle):
        return "default", False

    if thinking_enabled is False or (thinking_enabled is None and effort == "none"):
        payload["thinking"] = {"type": "disabled"}
        return "off", True

    if thinking_enabled is True or effort in ("low", "high", "max"):
        payload["thinking"] = {"type": "enabled"}
        if effort in ("low", "high", "max"):
            payload["reasoning_effort"] = effort
            label = f"on:{effort}"
        else:
            label = "on"
        payload.pop("temperature", None)
        payload.pop("presence_penalty", None)
        payload.pop("frequency_penalty", None)
        return label, False

    return "default", False


def _is_thinking_param_error(exc: Exception) -> bool:
    s = str(exc).lower()
    if "api http 400" not in s and "api http 422" not in s:
        return False
    return any(k in s for k in ("thinking", "reasoning_effort"))


def get_model_io_profile(
    server_name: str,
    model: str,
    compact_io: bool = False,
    *,
    is_deepseek_off: bool = False,
) -> dict[str, Any]:
    """Return I/O budget caps (standard high-ceiling, dso-cost-safe for api.deepseek.com, compact when enabled)."""
    _ = server_name, model

    if is_deepseek_off and not compact_io:
        return {
            "name": "dso-harness",
            "max_read_lines": MAX_READ_LINES,
            "max_read_chars": MAX_READ_CHARS,
            "max_cmd_chars": MAX_CMD_OUTPUT_CHARS,
            "max_browser_chars": 40_000,
            "max_web_chars": 80_000,
            "max_input_chars": MAX_INPUT_CHARS_1M,
            "max_output_tokens": 65_536,
            "default_max_steps": 50,
        }

    if compact_io:
        return {
            "name": "compact",
            "max_read_lines": 200,
            "max_read_chars": 12_000,
            "max_cmd_chars": 6_500,
            "max_browser_chars": 4_000,
            "max_web_chars": 8_000,
            "max_input_chars": 64_000,
            "max_output_tokens": 8_192,
            "default_max_steps": 14,
        }

    return {
        "name": "standard",
        "max_read_lines": MAX_READ_LINES,
        "max_read_chars": MAX_READ_CHARS,
        "max_cmd_chars": MAX_CMD_OUTPUT_CHARS,
        "max_browser_chars": 40_000,
        "max_web_chars": 80_000,
        "max_input_chars": MAX_INPUT_CHARS_1M,
        "max_output_tokens": 0,
        "default_max_steps": 50,
    }


def _estimate_messages_chars(messages: list[dict[str, Any]]) -> int:
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for p in content:
                if isinstance(p, dict):
                    if p.get("type") == "text":
                        total += len(str(p.get("text") or ""))
                    elif p.get("type") == "image_url":
                        total += 2_000
        tcs = m.get("tool_calls")
        if tcs:
            total += len(json.dumps(tcs, ensure_ascii=False))
        rc = m.get("reasoning_content")
        if isinstance(rc, str):
            total += len(rc)
    return total


def _spill_large_text(
    workspace: Path,
    text: str,
    *,
    prefix: str,
    max_inline_chars: int,
    keep_tail: bool = True,
) -> tuple[str, str | None]:
    """Keep huge tool outputs out of KV history by spilling full content to .agent_spill/.

    Returns (inline_text, spill_rel_path_or_None).
    """
    if len(text) <= max_inline_chars:
        return text, None
    digest = hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:10]
    safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", prefix).strip("_") or "output"
    spill_dir = workspace / SPILL_DIR_NAME
    rel_path: str | None = None
    try:
        spill_dir.mkdir(parents=True, exist_ok=True)
        spill_file = spill_dir / f"{safe_prefix}_{digest}.txt"
        spill_file.write_text(text, encoding="utf-8")
        rel_path = spill_file.relative_to(workspace).as_posix()
    except OSError:
        rel_path = None

    total_lines = text.count("\n") + 1
    note = (
        f"\n... [spilled full output ({len(text)} chars, {total_lines} lines) to {rel_path}; "
        "use read_file(start_line, end_line) or search_files on it if needed] ...\n"
        if rel_path
        else f"\n... [truncated {len(text) - max_inline_chars} chars to keep KV cache clean] ...\n"
    )
    budget = max(800, max_inline_chars - len(note))
    if keep_tail:
        head = max(300, int(budget * 0.25))
        tail = max(300, budget - head)
        return text[:head] + note + text[-tail:], rel_path
    return text[:budget] + note, rel_path


def _compact_messages_to_budget(
    messages: list[dict[str, Any]],
    max_chars: int,
    *,
    low_water_ratio: float = COMPACTION_RETAIN_RATIO,
    preserve_reasoning_on_tool_calls: bool = True,
    prune_in_place: bool = False,
) -> int:
    """Compact cleanly with hysteresis to preserve KV prefix cache.

    In-place pruning of old tool results is disabled by default (`prune_in_place=False`)
    so history stays strictly append-only until the hard threshold is reached. When
    triggered, drops oldest completed user turns down to `max_chars * low_water_ratio`.
    """
    if len(messages) <= 2 or _estimate_messages_chars(messages) <= max_chars:
        return 0

    target_chars = max(8_000, int(max_chars * max(0.15, min(0.95, low_water_ratio))))
    actions = 0
    protected_from = len(messages)
    while protected_from > 1 and messages[protected_from - 1].get("role") == "tool":
        protected_from -= 1
    if protected_from > 1 and messages[protected_from - 1].get("role") == "assistant" and messages[protected_from - 1].get("tool_calls"):
        protected_from -= 1

    # Pass 0: downgrade older inline images during compaction sweep (keep only latest image).
    image_indices = [idx for idx in range(1, protected_from) if _message_has_image(messages[idx])]
    if len(image_indices) > 1:
        for idx in image_indices[:-1]:
            actions += _downgrade_images_to_text([messages[idx]])

    # Pass 1 (opt-in only): in-place pruning of older tool results is disabled by default
    # to avoid invalidating KV prefix cache on retained history.
    if prune_in_place:
        for idx in range(1, protected_from):
            m = messages[idx]
            if m.get("role") == "tool":
                content = str(m.get("content") or "")
                if len(content) > 600 and not content.startswith("[compacted earlier tool output]"):
                    m["content"] = "[compacted earlier tool output] " + content[:420] + " ..."
                    actions += 1
            elif (
                m.get("role") == "assistant"
                and isinstance(m.get("reasoning_content"), str)
                and len(m["reasoning_content"]) > 300
                and not (preserve_reasoning_on_tool_calls and m.get("tool_calls"))
            ):
                m["reasoning_content"] = m["reasoning_content"][:250] + " ..."
                actions += 1
            if _estimate_messages_chars(messages) <= target_chars:
                return actions

    # Pass 2: drop oldest completed turns strictly on a user-message boundary.
    sys_msg = messages[0]
    rest = messages[1:]
    while len(rest) > 2 and _estimate_messages_chars([sys_msg, *rest]) > target_chars:
        next_user = None
        for idx in range(1, len(rest)):
            if rest[idx].get("role") == "user" and not isinstance(rest[idx].get("content"), list):
                next_user = idx
                break
        if next_user is None:
            for idx in range(1, len(rest)):
                if rest[idx].get("role") == "user":
                    next_user = idx
                    break
        if next_user is None:
            break
        rest = rest[next_user:]
        actions += 1

    if len(rest) < len(messages) - 1:
        messages[:] = [sys_msg, *rest]

    # Pass 3 (last resort): truncate the largest remaining non-system tool output if still over hard max_chars.
    if _estimate_messages_chars(messages) > max_chars:
        for idx in range(1, len(messages)):
            m = messages[idx]
            if m.get("role") == "tool":
                content = str(m.get("content") or "")
                if len(content) > 1_200:
                    m["content"] = content[:1_100] + "\n... [compacted for context budget]"
                    actions += 1
                    if _estimate_messages_chars(messages) <= max_chars:
                        break
    return actions


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    s = str(exc).lower()
    keywords = (
        "timed out",
        "timeout",
        "time out",
        "api http 504",
        "api http 524",
        "api http 408",
    )
    return any(k in s for k in keywords)


def _is_output_limit_error(exc: Exception) -> bool:
    s = str(exc).lower()
    if "api http 400" not in s:
        return False
    has_field = any(k in s for k in ("max_tokens", "max_completion_tokens", "output token"))
    has_limit = any(
        k in s
        for k in ("exceed", "maximum", "at most", "too large", "must be <=", "less than", "greater than", "invalid")
    )
    return has_field and has_limit


def _parse_suggested_output_cap(exc: Exception, current: int) -> int | None:
    """Extract an integer max_tokens cap mentioned in a 400 error if smaller than current."""
    s = str(exc)
    nums = [int(n) for n in re.findall(r"\b(\d{4,6})\b", s)]
    candidates = [n for n in nums if 128 <= n < (current if current > 0 else MAX_OUTPUT_TOKENS_CEILING)]
    return max(candidates) if candidates else None


def _next_stepdown_output_tokens(current: int) -> int | None:
    """Step down max_tokens aggressively on timeout (cutting >= 50% along OUTPUT_TIMEOUT_LADDER)."""
    if current <= 0:
        return 32_768
    target = current // 2
    for cap in OUTPUT_TIMEOUT_LADDER:
        if cap <= target and cap < current:
            return cap
    return None


def _is_context_overflow_error(exc: Exception) -> bool:
    if _is_output_limit_error(exc):
        return False
    s = str(exc).lower()
    if "api http 413" in s:
        return True
    if "api http 400" in s:
        keywords = (
            "context length",
            "maximum context",
            "too many tokens",
            "token limit",
            "payload too large",
            "input is too long",
        )
        return any(k in s for k in keywords)
    return False


def _add_split_retry_hint(messages: list[dict[str, Any]], new_cap: int) -> list[dict[str, Any]]:
    hint = (
        f"[System note: The previous request timed out. Output cap has been automatically lowered to "
        f"{new_cap} tokens. Keep this response concise and split large outputs or edits into smaller chunks; "
        f"if truncated, it will continue automatically.]"
    )
    out = list(messages)
    out.append({"role": "user", "content": hint})
    return out


def call_completion_with_timeout_split(
    http_json_fn: Callable[..., dict[str, Any]],
    base_payload: dict[str, Any],
    initial_max_tokens: int = 0,
    *,
    on_log: Callable[[str], None] | None = None,
    allow_continue: bool = True,
    max_continuations: int = MAX_AUTO_CONTINUATIONS,
    extra_headers: dict[str, str] | None = None,
) -> tuple[dict[str, Any], int, list[str]]:
    """Send a chat completion request; on timeout/output-limit step down max_tokens and auto-continue if truncated."""
    active_cap = int(initial_max_tokens or 0)
    events: list[str] = []
    started = time.monotonic()

    def _log(msg: str) -> None:
        if on_log is not None:
            on_log(msg)

    def _send_once(messages_list: list[dict[str, Any]], strip_tools: bool = False) -> dict[str, Any]:
        nonlocal active_cap
        use_hint = False
        attempt_idx = 0
        output_limit_retries = 0
        stripped_thinking_param = False
        stripped_cache_key = False
        stripped_tools_cont = False
        while True:
            timeout_sec = TIMEOUT_RETRY_SECONDS[min(attempt_idx, len(TIMEOUT_RETRY_SECONDS) - 1)]
            payload = dict(base_payload)
            payload["messages"] = _add_split_retry_hint(messages_list, active_cap) if use_hint and active_cap > 0 else messages_list
            if stripped_thinking_param:
                payload.pop("thinking", None)
                payload.pop("reasoning_effort", None)
            if stripped_cache_key:
                payload.pop("prompt_cache_key", None)
            if strip_tools:
                if stripped_tools_cont or not payload.get("tools"):
                    payload.pop("tools", None)
                    payload.pop("tool_choice", None)
                else:
                    payload["tool_choice"] = "none"
            if active_cap > 0:
                payload["max_tokens"] = active_cap
            else:
                payload.pop("max_tokens", None)

            try:
                return _call_http_json(
                    http_json_fn,
                    "/chat/completions",
                    method="POST",
                    payload=payload,
                    timeout=timeout_sec,
                    extra_headers=extra_headers,
                )
            except Exception as exc:  # noqa: BLE001
                if (
                    strip_tools
                    and not stripped_tools_cont
                    and payload.get("tool_choice") == "none"
                    and _is_tool_choice_none_error(exc)
                ):
                    stripped_tools_cont = True
                    events.append("cont_strip_tools")
                    _log(f"[cont-fallback] stripped tools after tool_choice=none rejected: {exc}")
                    continue
                if (
                    not stripped_cache_key
                    and "prompt_cache_key" in payload
                    and _is_cache_key_param_error(exc)
                ):
                    stripped_cache_key = True
                    events.append("cache_key_fallback")
                    _log(f"[cache-key-fallback] stripped prompt_cache_key after: {exc}")
                    continue
                if (
                    not stripped_thinking_param
                    and ("thinking" in payload or "reasoning_effort" in payload)
                    and _is_thinking_param_error(exc)
                ):
                    stripped_thinking_param = True
                    events.append("thinking_param_fallback")
                    _log(f"[thinking-fallback] stripped thinking/reasoning_effort after: {exc}")
                    continue
                if _is_output_limit_error(exc) and output_limit_retries < 4:
                    suggested = _parse_suggested_output_cap(exc, active_cap)
                    nxt = suggested if suggested is not None else _next_stepdown_output_tokens(active_cap)
                    if nxt is not None:
                        old_cap = active_cap
                        active_cap = nxt
                        output_limit_retries += 1
                        ev = f"cap:{old_cap}->{active_cap}"
                        events.append(ev)
                        _log(f"[output-limit-stepdown] {ev} after: {exc}")
                        continue
                if _is_timeout_error(exc):
                    elapsed = time.monotonic() - started
                    nxt = _next_stepdown_output_tokens(active_cap)
                    if (
                        nxt is not None
                        and attempt_idx + 1 < len(TIMEOUT_RETRY_SECONDS)
                        and elapsed < MAX_STEP_WALL_SECONDS - 30
                    ):
                        old_cap = active_cap
                        active_cap = nxt
                        attempt_idx += 1
                        use_hint = True
                        ev = f"timeout:{old_cap or 'auto'}->{active_cap}"
                        events.append(ev)
                        _log(f"[timeout-stepdown] {ev} (attempt={attempt_idx + 1}, timeout={TIMEOUT_RETRY_SECONDS[attempt_idx]}s)")
                        continue
                raise

    result = _send_once(list(base_payload.get("messages") or []))
    if not allow_continue:
        return result, active_cap, events

    choices = result.get("choices") or []
    if not choices:
        return result, active_cap, events

    first_choice = choices[0]
    first_msg = first_choice.get("message") or {}
    finish_reason = str(first_choice.get("finish_reason") or "").lower()
    if finish_reason != "length" or first_msg.get("tool_calls"):
        return result, active_cap, events

    merged_content = str(first_msg.get("content") or "")
    merged_reasoning = str(first_msg.get("reasoning_content") or "")
    usage = dict(result.get("usage") or {})
    u0 = extract_usage_metrics(usage)
    total_prompt = u0["prompt_tokens"]
    total_completion = u0["completion_tokens"]
    total_cache_hit = u0["cache_hit_tokens"]
    total_cache_miss = u0["cache_miss_tokens"]
    total_cache_write = u0["cache_write_tokens"]
    total_reasoning_tokens = u0["reasoning_tokens"]
    total_cost_micros = u0["cost_micros"]
    cont_count = 0

    while finish_reason == "length" and cont_count < max_continuations:
        if time.monotonic() - started >= MAX_STEP_WALL_SECONDS - 40:
            break
        cont_count += 1
        _log(f"[auto-continue] chunk {cont_count + 1} (finish_reason=length, max_tokens={active_cap})")
        cont_messages = list(base_payload.get("messages") or []) + [
            {"role": "assistant", "content": merged_content},
            {
                "role": "user",
                "content": (
                    "Your previous answer was truncated at the output token limit. "
                    "Continue strictly from the exact character/word where it stopped. "
                    "Do NOT repeat any already-written text."
                ),
            },
        ]
        nxt_res = _send_once(cont_messages, strip_tools=True)
        nxt_choices = nxt_res.get("choices") or []
        if not nxt_choices:
            break
        nxt_choice = nxt_choices[0]
        nxt_msg = nxt_choice.get("message") or {}
        nxt_content = str(nxt_msg.get("content") or "")
        nxt_reasoning = str(nxt_msg.get("reasoning_content") or "")
        un = extract_usage_metrics(nxt_res.get("usage"))
        total_prompt += un["prompt_tokens"]
        total_completion += un["completion_tokens"]
        total_cache_hit += un["cache_hit_tokens"]
        total_cache_miss += un["cache_miss_tokens"]
        total_cache_write += un["cache_write_tokens"]
        total_reasoning_tokens += un["reasoning_tokens"]
        total_cost_micros += un["cost_micros"]
        if nxt_reasoning:
            merged_reasoning = (merged_reasoning + "\n" + nxt_reasoning).strip()
        if not nxt_content:
            finish_reason = str(nxt_choice.get("finish_reason") or "").lower()
            break
        merged_content += nxt_content
        finish_reason = str(nxt_choice.get("finish_reason") or "").lower()

    if cont_count > 0:
        events.append(f"cont:{cont_count}")
        merged_choice = dict(first_choice)
        merged_msg = dict(first_msg)
        merged_msg["content"] = merged_content
        if merged_reasoning:
            merged_msg["reasoning_content"] = merged_reasoning
        merged_choice["message"] = merged_msg
        merged_choice["finish_reason"] = finish_reason
        result = dict(result)
        result["choices"] = [merged_choice]
        merged_usage = {
            **usage,
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_prompt + total_completion,
            "prompt_cache_hit_tokens": total_cache_hit,
            "prompt_cache_miss_tokens": total_cache_miss,
            "cache_read_tokens": total_cache_hit,
            "cache_write_tokens": total_cache_write,
        }
        if total_cost_micros > 0:
            merged_usage["cost_micros"] = total_cost_micros
        if total_reasoning_tokens > 0:
            merged_usage["completion_tokens_details"] = {
                **(usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}),
                "reasoning_tokens": total_reasoning_tokens,
            }
        result["usage"] = merged_usage

    return result, active_cap, events


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, x))


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated, {len(text) - limit} more chars]"


def _safe_session_id(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip("._-")
    if not cleaned:
        return None
    return cleaned[:64]


def _resolve_workspace(workspace_dir: str | None) -> Path:
    if isinstance(workspace_dir, str) and workspace_dir.strip():
        ws = Path(workspace_dir.strip()).expanduser()
    else:
        ws = DEFAULT_WORKSPACE
    ws = ws.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def _resolve_in_workspace(workspace: Path, raw_path: str) -> Path:
    if not isinstance(raw_path, str):
        raise ValueError("Path must be a string.")
    cleaned = raw_path.strip() or "."
    candidate = Path(cleaned)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = (workspace / candidate).resolve()
    if not resolved.is_relative_to(workspace):
        raise ValueError(
            f"Path escapes workspace boundary ({workspace}): {raw_path}"
        )
    return resolved


def _safe_filename(name: str, default: str = "screenshot.png") -> str:
    base = Path(str(name or default)).name
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not base:
        base = default
    if not base.lower().endswith(".png"):
        base += ".png"
    return base


def _encode_image_data_uri(path: Path, max_bytes: int = MAX_IMAGE_BYTES) -> str:
    if not path.exists():
        raise FileNotFoundError(f"Image file not found: {path}")
    if not path.is_file():
        raise IsADirectoryError(f"Not a file: {path}")
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(
            f"Image exceeds max size ({size} bytes > {max_bytes} bytes): {path}"
        )
    ext = path.suffix.lower()
    mime = IMAGE_EXT_MIME.get(ext) or mimetypes.guess_type(str(path))[0] or ""
    if not mime.startswith("image/"):
        raise ValueError(
            f"Unsupported image type ({ext or mime or 'unknown'}). "
            "Supported: PNG, JPEG, WEBP, GIF."
        )
    raw = path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _session_path(session_id: str) -> Path:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    return SESSIONS_DIR / f"{session_id}.json"


def _strip_images_from_messages(
    messages: list[dict[str, Any]],
    *,
    drop_all_reasoning: bool = False,
) -> list[dict[str, Any]]:
    """Strip inline base64 image payloads (and dead reasoning_content) before persisting session history."""
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")
        if isinstance(content, list):
            new_parts: list[dict[str, Any]] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    new_parts.append({"type": "text", "text": "[image previously inspected]"})
                else:
                    new_parts.append(part)
            text_only = "\n".join(
                str(p.get("text", "")) for p in new_parts if isinstance(p, dict) and p.get("type") == "text"
            ).strip()
            copy_msg = dict(msg)
            copy_msg["content"] = text_only or "[image previously inspected]"
            if drop_all_reasoning:
                copy_msg.pop("reasoning_content", None)
            cleaned.append(copy_msg)
        else:
            copy_msg = dict(msg)
            # Keep reasoning_content out of persisted cross-turn history to reduce bloat.
            if role == "assistant" and "reasoning_content" in copy_msg and (
                drop_all_reasoning or not copy_msg.get("tool_calls")
            ):
                copy_msg.pop("reasoning_content", None)
            cleaned.append(copy_msg)
    return cleaned


def _trim_messages_at_user_boundary(
    non_system_messages: list[dict[str, Any]],
    max_messages: int = MAX_SESSION_MESSAGES,
) -> list[dict[str, Any]]:
    """Keep at most the latest max_messages starting on a user-message boundary."""
    if len(non_system_messages) <= max_messages:
        # Ensure we never start with an orphaned tool message even on short histories.
        start = 0
        while start < len(non_system_messages) and non_system_messages[start].get("role") != "user":
            start += 1
        return non_system_messages[start:]

    candidate_start = len(non_system_messages) - max_messages
    for idx in range(candidate_start, len(non_system_messages)):
        if non_system_messages[idx].get("role") == "user":
            return non_system_messages[idx:]

    # Fallback: scan backward for the nearest user message.
    for idx in range(candidate_start - 1, -1, -1):
        if non_system_messages[idx].get("role") == "user":
            return non_system_messages[idx:]
    return []


def _load_session_with_meta(
    session_id: str,
    reset_session: bool,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    path = _session_path(session_id)
    if reset_session:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
        return [], {}
    if not path.exists():
        return [], {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        saved = data.get("messages") if isinstance(data, dict) else None
        meta = data.get("prefix_fingerprint") if isinstance(data, dict) else None
        fp = {str(k): str(v) for k, v in meta.items()} if isinstance(meta, dict) else {}
        if isinstance(saved, list):
            non_sys = [m for m in saved if isinstance(m, dict) and m.get("role") != "system"]
            return _trim_messages_at_user_boundary(non_sys), fp
    except Exception:  # noqa: BLE001
        return [], {}
    return [], {}


def _load_session_messages(session_id: str, reset_session: bool) -> list[dict[str, Any]]:
    msgs, _ = _load_session_with_meta(session_id, reset_session=reset_session)
    return msgs


def _save_session_messages(
    session_id: str,
    messages: list[dict[str, Any]],
    model: str,
    workspace: Path,
    *,
    drop_all_reasoning: bool = False,
    prefix_fingerprint: dict[str, str] | None = None,
) -> None:
    path = _session_path(session_id)
    non_sys = [m for m in messages if isinstance(m, dict) and m.get("role") != "system"]
    stripped = _strip_images_from_messages(non_sys, drop_all_reasoning=drop_all_reasoning)
    trimmed = _trim_messages_at_user_boundary(stripped)
    payload: dict[str, Any] = {
        "session_id": session_id,
        "updated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "model": model,
        "workspace": str(workspace),
        "messages": trimmed,
    }
    if prefix_fingerprint:
        payload["prefix_fingerprint"] = prefix_fingerprint
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _message_has_image(msg: dict[str, Any]) -> bool:
    content = msg.get("content")
    if not isinstance(content, list):
        return False
    return any(isinstance(p, dict) and p.get("type") == "image_url" for p in content)


def _downgrade_images_to_text(messages: list[dict[str, Any]]) -> int:
    """Replace multimodal image_url parts with plain text fallback notices."""
    replaced = 0
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        if not any(isinstance(p, dict) and p.get("type") == "image_url" for p in content):
            continue
        labels: list[str] = []
        text_parts: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                t = str(part.get("text") or "").strip()
                if t:
                    text_parts.append(t)
            elif part.get("type") == "image_url":
                replaced += 1
                labels.append(str(part.get("_label") or "saved image"))
        note = (
            "[Vision unsupported by this model; image saved at "
            + ", ".join(labels)
            + ". Rely on browser_snapshot DOM/text instead.]"
        )
        msg["content"] = ("\n".join(text_parts) + "\n" + note).strip()
    return replaced


def _is_vision_rejection_error(exc: Exception) -> bool:
    s = str(exc).lower()
    return "api http 400" in s or "api http 422" in s


def _make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        pass
    return ctx


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """Force IPv4 TCP connections to avoid intermittent IPv6 resets on Windows networks."""

    def connect(self) -> None:
        infos = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
        if not infos:
            raise OSError(f"No IPv4 address found for {self.host}")
        ctx = getattr(self, "_context", None) or _make_ssl_context()
        last_err: OSError | None = None
        for _, _, _, _, sockaddr in infos:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.settimeout(self.timeout)
                if self.source_address:
                    sock.bind(self.source_address)
                sock.connect(sockaddr)
                self.sock = ctx.wrap_socket(sock, server_hostname=self.host)
                return
            except OSError as exc:
                sock.close()
                last_err = exc
        if last_err is not None:
            raise last_err


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_IPv4HTTPSConnection, req, context=self._context)


def _open_web_request(req: urllib.request.Request, timeout: int = 25):
    parsed = urllib.parse.urlparse(req.full_url)
    if parsed.scheme == "https":
        ctx = _make_ssl_context()
        ipv4_opener = urllib.request.build_opener(_IPv4HTTPSHandler(context=ctx))
        try:
            return ipv4_opener.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError):
            # Fallback to default opener if IPv4 route failed.
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
    return urllib.request.urlopen(req, timeout=timeout)


class _HTMLTextExtractor(HTMLParser):
    """Strip scripts/styles/tags and produce compact readable text."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "template"}
    _BLOCK_TAGS = {
        "p",
        "div",
        "br",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "header",
        "footer",
        "pre",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        compact = "\n".join(ln for ln in lines if ln)
        return _html.unescape(compact)


class _BrowserSession:
    """Lazy-initialized Playwright Chrome controller."""

    def __init__(self, workspace: Path, headless: bool = False) -> None:
        self._workspace = workspace
        self._headless = headless
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._persistent = False

    def ensure_page(self) -> Any:
        if self._page is not None:
            try:
                if not self._page.is_closed():
                    return self._page
            except Exception:  # noqa: BLE001
                pass

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is not installed. Run: python -m pip install playwright"
            ) from exc

        if self._pw is None:
            self._pw = sync_playwright().start()

        if self._context is None:
            CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            try:
                self._context = self._pw.chromium.launch_persistent_context(
                    user_data_dir=str(CHROME_PROFILE_DIR),
                    channel="chrome",
                    headless=self._headless,
                    viewport={"width": 1280, "height": 800},
                )
                self._persistent = True
            except Exception:  # noqa: BLE001
                self._browser = self._pw.chromium.launch(
                    channel="chrome",
                    headless=self._headless,
                )
                self._context = self._browser.new_context(
                    viewport={"width": 1280, "height": 800},
                )
                self._persistent = False

        pages = self._context.pages
        self._page = pages[0] if pages else self._context.new_page()
        self._page.set_default_timeout(20_000)
        return self._page

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> dict[str, Any]:
        parsed = urllib.parse.urlparse(url.strip())
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("Only http:// and https:// URLs are allowed.")
        allowed_waits = {"load", "domcontentloaded", "networkidle", "commit"}
        wu = wait_until if wait_until in allowed_waits else "domcontentloaded"
        page = self.ensure_page()
        page.goto(url.strip(), wait_until=wu, timeout=30_000)
        page.wait_for_timeout(400)
        return self.snapshot(max_text_chars=4000)

    def navigate(self, action: str = "reload") -> dict[str, Any]:
        page = self.ensure_page()
        act = (action or "reload").strip().lower()
        if act == "back":
            page.go_back(wait_until="domcontentloaded", timeout=20_000)
        elif act == "forward":
            page.go_forward(wait_until="domcontentloaded", timeout=20_000)
        elif act == "reload":
            page.reload(wait_until="domcontentloaded", timeout=20_000)
        else:
            raise ValueError("action must be one of: 'back', 'forward', 'reload'.")
        page.wait_for_timeout(350)
        return {"action": act, "url": page.url, "title": page.title()}

    def snapshot(self, max_text_chars: int = 6000) -> dict[str, Any]:
        page = self.ensure_page()
        limit = _clamp_int(max_text_chars, 6000, 500, 20_000)
        data = page.evaluate(
            """({maxEls, maxText}) => {
                document.querySelectorAll('[data-ag-idx]').forEach(el => el.removeAttribute('data-ag-idx'));

                const selector = 'a, button, input, textarea, select, [role="button"], [role="link"]';
                const nodes = Array.from(document.querySelectorAll(selector));
                const elements = [];
                let idx = 1;
                for (const el of nodes) {
                    if (idx > maxEls) break;
                    const rect = el.getBoundingClientRect();
                    if (rect.width <= 0 || rect.height <= 0) continue;
                    const style = window.getComputedStyle(el);
                    if (style.visibility === 'hidden' || style.display === 'none') continue;
                    el.setAttribute('data-ag-idx', String(idx));
                    const tag = el.tagName.toLowerCase();
                    const type = el.getAttribute('type') || '';
                    const text = (el.innerText || el.value || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
                    const placeholder = el.getAttribute('placeholder') || '';
                    const aria = el.getAttribute('aria-label') || '';
                    const href = tag === 'a' ? (el.getAttribute('href') || '').slice(0, 120) : '';
                    elements.push({idx, tag, type, text, placeholder, aria, href});
                    idx++;
                }

                const h1 = document.querySelector('h1');
                const bodyText = (document.body && document.body.innerText ? document.body.innerText : '')
                    .replace(/\\n{3,}/g, '\\n\\n')
                    .trim()
                    .slice(0, maxText);

                return {
                    url: location.href,
                    title: document.title || '',
                    h1: h1 ? h1.innerText.replace(/\\s+/g, ' ').trim() : '',
                    text: bodyText,
                    elements
                };
            }""",
            {"maxEls": MAX_BROWSER_ELEMENTS, "maxText": limit},
        )
        lines: list[str] = []
        for el in data.get("elements", []):
            parts = [f"[{el['idx']}] <{el['tag']}>"]
            if el.get("type"):
                parts.append(f"type={el['type']}")
            if el.get("text"):
                parts.append(repr(el["text"]))
            elif el.get("aria"):
                parts.append(f"aria={el['aria']!r}")
            if el.get("placeholder"):
                parts.append(f"placeholder={el['placeholder']!r}")
            if el.get("href"):
                parts.append(f"href={el['href']}")
            lines.append(" ".join(parts))

        return {
            "url": data.get("url", ""),
            "title": data.get("title", ""),
            "h1": data.get("h1", ""),
            "text": data.get("text", ""),
            "interactive_elements": "\n".join(lines),
            "element_count": len(lines),
            "profile_mode": "persistent" if self._persistent else "ephemeral",
        }

    def _locate(self, index: int | None, selector: str | None) -> Any:
        page = self.ensure_page()
        if index is not None:
            return page.locator(f'[data-ag-idx="{int(index)}"]').first
        if isinstance(selector, str) and selector.strip():
            return page.locator(selector.strip()).first
        raise ValueError("Provide either 'index' (from browser_snapshot) or 'selector'.")

    def click(self, index: int | None = None, selector: str | None = None) -> dict[str, Any]:
        page = self.ensure_page()
        loc = self._locate(index, selector)
        loc.click(timeout=15_000)
        page.wait_for_timeout(500)
        return {"url": page.url, "title": page.title()}

    def fill(
        self,
        text: str,
        index: int | None = None,
        selector: str | None = None,
        press_enter: bool = False,
    ) -> dict[str, Any]:
        page = self.ensure_page()
        loc = self._locate(index, selector)
        loc.fill(str(text), timeout=15_000)
        if press_enter:
            loc.press("Enter")
            page.wait_for_timeout(500)
        return {"filled": True, "url": page.url, "title": page.title()}

    def press(self, key: str) -> dict[str, Any]:
        page = self.ensure_page()
        page.keyboard.press(str(key))
        page.wait_for_timeout(300)
        return {"pressed": str(key), "url": page.url, "title": page.title()}

    def scroll(self, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        page = self.ensure_page()
        d = (direction or "down").strip().lower()
        amt = _clamp_int(amount, 600, 50, 5000)
        if d == "top":
            page.evaluate("() => window.scrollTo(0, 0)")
        elif d == "bottom":
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        elif d == "up":
            page.evaluate("(y) => window.scrollBy(0, -y)", amt)
        else:
            page.evaluate("(y) => window.scrollBy(0, y)", amt)
        page.wait_for_timeout(250)
        return {"scrolled": d, "amount": amt, "url": page.url}

    def wait(self, seconds: float = 2.0) -> dict[str, Any]:
        page = self.ensure_page()
        secs = _clamp_float(seconds, 2.0, 0.2, 15.0)
        time.sleep(secs)
        return {"waited_seconds": secs, "url": page.url, "title": page.title()}

    def screenshot(
        self,
        filename: str = "screenshot.png",
        full_page: bool = False,
        inspect: bool = True,
    ) -> tuple[dict[str, Any], tuple[str, str] | None]:
        page = self.ensure_page()
        shot_dir = self._workspace / ".agent_screenshots"
        shot_dir.mkdir(parents=True, exist_ok=True)
        out_path = shot_dir / _safe_filename(filename)
        page.screenshot(path=str(out_path), full_page=bool(full_page))
        info = {
            "path": str(out_path),
            "bytes": out_path.stat().st_size,
            "url": page.url,
            "title": page.title(),
            "attached_for_vision": False,
        }
        img_item: tuple[str, str] | None = None
        if inspect:
            data_uri = _encode_image_data_uri(out_path)
            info["attached_for_vision"] = True
            img_item = (str(out_path), data_uri)
        return info, img_item

    def close(self) -> None:
        try:
            if self._context is not None:
                self._context.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:  # noqa: BLE001
            pass
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None


def _build_agent_tool_schemas(
    *,
    read_only: bool,
    allow_commands: bool,
    allow_browser: bool,
) -> list[dict[str, Any]]:
    schemas: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "list_dir",
                "description": "List files and directories inside the workspace.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "default": "."},
                        "max_depth": {"type": "integer", "default": 2},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "glob_files",
                "description": "Find files in the workspace matching a glob pattern (e.g. '*.py', '**/*.js').",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string"},
                        "path": {"type": "string", "default": "."},
                        "max_results": {"type": "integer", "default": 100},
                    },
                    "required": ["pattern"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_files",
                "description": "Search text files in the workspace by regex (falls back to literal match).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string"},
                        "path": {"type": "string", "default": "."},
                        "file_glob": {"type": "string", "default": "*"},
                        "max_results": {"type": "integer", "default": 50},
                    },
                    "required": ["pattern"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a text file from the workspace with line numbers.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer", "default": 1},
                        "end_line": {"type": "integer", "default": 250},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_image",
                "description": "Load a local PNG/JPEG/WEBP/GIF image from the workspace and attach it for visual inspection.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_fetch",
                "description": "Fetch an http/https URL (IPv4-resilient) and return cleaned readable text.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "max_chars": {"type": "integer", "default": 12000},
                    },
                    "required": ["url"],
                },
            },
        },
    ]

    if not read_only:
        schemas.extend(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "edit_file",
                        "description": (
                            "Replace target text with replacement text inside a workspace file. "
                            "Fails if target matches more than once unless replace_all=true."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "target": {"type": "string"},
                                "replacement": {"type": "string"},
                                "replace_all": {"type": "boolean", "default": False},
                            },
                            "required": ["path", "target", "replacement"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "description": "Create or overwrite a UTF-8 text file inside the workspace.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "content": {"type": "string"},
                                "overwrite": {"type": "boolean", "default": True},
                            },
                            "required": ["path", "content"],
                        },
                    },
                },
            ]
        )

    if not read_only and allow_commands:
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": "run_command",
                    "description": "Execute a Windows PowerShell command inside the workspace and return exit code, stdout, and stderr.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "cwd": {"type": "string", "default": "."},
                            "timeout_seconds": {"type": "integer", "default": 60},
                        },
                        "required": ["command"],
                    },
                },
            }
        )

    if allow_browser:
        schemas.extend(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "browser_goto",
                        "description": "Open an http/https URL in real Google Chrome via Playwright and return a page snapshot.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "url": {"type": "string"},
                                "wait_until": {
                                    "type": "string",
                                    "default": "domcontentloaded",
                                    "enum": ["load", "domcontentloaded", "networkidle", "commit"],
                                },
                            },
                            "required": ["url"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "browser_navigate",
                        "description": "Navigate browser history or reload the current page.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "action": {
                                    "type": "string",
                                    "default": "reload",
                                    "enum": ["back", "forward", "reload"],
                                },
                            },
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "browser_snapshot",
                        "description": "Capture current page URL, title, h1, visible text, and numbered interactive elements [1..N].",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "max_text_chars": {"type": "integer", "default": 6000},
                            },
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "browser_click",
                        "description": "Click an interactive element by snapshot index or CSS selector.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "index": {"type": "integer"},
                                "selector": {"type": "string"},
                            },
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "browser_fill",
                        "description": "Fill an input/textarea by snapshot index or CSS selector, optionally pressing Enter.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "index": {"type": "integer"},
                                "selector": {"type": "string"},
                                "press_enter": {"type": "boolean", "default": False},
                            },
                            "required": ["text"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "browser_press",
                        "description": "Press a keyboard key (e.g. Enter, Escape, Tab) on the active page.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "key": {"type": "string"},
                            },
                            "required": ["key"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "browser_scroll",
                        "description": "Scroll the active browser page.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "direction": {
                                    "type": "string",
                                    "default": "down",
                                    "enum": ["down", "up", "top", "bottom"],
                                },
                                "amount": {"type": "integer", "default": 600},
                            },
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "browser_wait",
                        "description": "Wait briefly (0.2 to 15 seconds) for dynamic content to settle.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "seconds": {"type": "number", "default": 2},
                            },
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "browser_screenshot",
                        "description": (
                            "Save a PNG screenshot into <workspace>/.agent_screenshots/<filename> "
                            "and attach it for visual inspection when inspect=true (default)."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "filename": {"type": "string", "default": "screenshot.png"},
                                "full_page": {"type": "boolean", "default": False},
                                "inspect": {"type": "boolean", "default": True},
                            },
                        },
                    },
                },
            ]
        )

    return schemas


def _tool_list_dir(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    target = _resolve_in_workspace(workspace, args.get("path", "."))
    if not target.exists():
        raise FileNotFoundError(f"Directory does not exist: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {target}")
    max_depth = _clamp_int(args.get("max_depth"), 2, 1, 4)

    entries: list[str] = []

    def _walk(cur: Path, depth: int) -> None:
        if len(entries) >= MAX_LIST_ENTRIES:
            return
        try:
            children = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for child in children:
            if len(entries) >= MAX_LIST_ENTRIES:
                return
            if child.is_dir() and child.name in SKIP_DIRS:
                continue
            rel = child.relative_to(workspace).as_posix()
            suffix = "/" if child.is_dir() else ""
            entries.append(f"{rel}{suffix}")
            if child.is_dir() and depth < max_depth:
                _walk(child, depth + 1)

    _walk(target, 1)
    return {
        "root": str(target),
        "count": len(entries),
        "truncated": len(entries) >= MAX_LIST_ENTRIES,
        "entries": entries,
    }


def _tool_glob_files(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        raise ValueError("'pattern' must be a non-empty string.")
    base = _resolve_in_workspace(workspace, args.get("path", "."))
    if not base.exists():
        raise FileNotFoundError(f"Path does not exist: {base}")
    if not base.is_dir():
        raise NotADirectoryError(f"Not a directory: {base}")
    max_results = _clamp_int(args.get("max_results"), 100, 1, 300)

    matches: list[str] = []
    match_name_only = "/" not in pattern and "\\" not in pattern
    norm_pattern = pattern.replace("\\", "/")

    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in sorted(dirs) if d not in SKIP_DIRS]
        for fname in sorted(files):
            fpath = Path(root) / fname
            rel_base = fpath.relative_to(base).as_posix()
            rel_ws = fpath.relative_to(workspace).as_posix()
            hit = (
                fnmatch.fnmatch(fname, norm_pattern)
                if match_name_only
                else fnmatch.fnmatch(rel_base, norm_pattern)
            )
            if hit:
                matches.append(rel_ws)
                if len(matches) >= max_results:
                    return {
                        "pattern": pattern,
                        "count": len(matches),
                        "truncated": True,
                        "files": matches,
                    }

    return {
        "pattern": pattern,
        "count": len(matches),
        "truncated": False,
        "files": matches,
    }


def _tool_search_files(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    pattern = args.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("'pattern' must be a non-empty string.")
    target = _resolve_in_workspace(workspace, args.get("path", "."))
    file_glob = str(args.get("file_glob") or "*")
    max_results = _clamp_int(args.get("max_results"), 50, 1, 200)

    try:
        regex = re.compile(pattern, re.IGNORECASE)
        use_regex = True
    except re.error:
        regex = None
        needle = pattern.lower()
        use_regex = False

    matches: list[str] = []

    files_to_scan: list[Path]
    if target.is_file():
        files_to_scan = [target]
    else:
        files_to_scan = []
        for root, dirs, files in os.walk(target):
            dirs[:] = [d for d in sorted(dirs) if d not in SKIP_DIRS]
            for fname in sorted(files):
                if fnmatch.fnmatch(fname, file_glob):
                    files_to_scan.append(Path(root) / fname)

    for fpath in files_to_scan:
        if len(matches) >= max_results:
            break
        try:
            if fpath.stat().st_size > 2_000_000:
                continue
            raw = fpath.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = fpath.relative_to(workspace).as_posix()
        for lineno, line in enumerate(raw.splitlines(), start=1):
            hit = bool(regex.search(line)) if use_regex and regex else (needle in line.lower())
            if hit:
                snippet = line.strip()[:240]
                matches.append(f"{rel}:{lineno}: {snippet}")
                if len(matches) >= max_results:
                    break

    return {
        "pattern": pattern,
        "mode": "regex" if use_regex else "literal",
        "count": len(matches),
        "truncated": len(matches) >= max_results,
        "matches": matches,
    }


def _tool_read_file(
    workspace: Path,
    args: dict[str, Any],
    *,
    max_lines: int = MAX_READ_LINES,
    max_chars: int = MAX_READ_CHARS,
) -> dict[str, Any]:
    target = _resolve_in_workspace(workspace, args.get("path", ""))
    if not target.exists():
        raise FileNotFoundError(f"File not found: {target}")
    if not target.is_file():
        raise IsADirectoryError(f"Not a file: {target}")
    start_line = _clamp_int(args.get("start_line"), 1, 1, 1_000_000)
    default_span = min(249, max_lines - 1)
    end_line = _clamp_int(
        args.get("end_line"),
        start_line + default_span,
        start_line,
        start_line + max_lines - 1,
    )

    all_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    total_lines = len(all_lines)
    slice_lines = all_lines[start_line - 1 : end_line]
    numbered = [f"{idx}: {line}" for idx, line in enumerate(slice_lines, start=start_line)]
    joined = "\n".join(numbered)
    inline_cap = min(max_chars, SPILL_READ_INLINE_CHARS)
    content, spill_path = _spill_large_text(
        workspace,
        joined,
        prefix=f"read_{target.stem}",
        max_inline_chars=inline_cap,
        keep_tail=False,
    )
    out: dict[str, Any] = {
        "path": target.relative_to(workspace).as_posix(),
        "total_lines": total_lines,
        "start_line": start_line,
        "end_line": min(end_line, total_lines),
        "content": content,
    }
    if spill_path:
        out["spill_path"] = spill_path
    return out


def _tool_read_image(workspace: Path, args: dict[str, Any]) -> tuple[dict[str, Any], tuple[str, str]]:
    target = _resolve_in_workspace(workspace, args.get("path", ""))
    data_uri = _encode_image_data_uri(target)
    info = {
        "path": target.relative_to(workspace).as_posix(),
        "bytes": target.stat().st_size,
        "attached_for_vision": True,
    }
    return info, (str(target), data_uri)


def _tool_edit_file(
    workspace: Path,
    args: dict[str, Any],
    *,
    read_only: bool,
    files_modified: list[str],
) -> dict[str, Any]:
    if read_only:
        raise PermissionError("edit_file is disabled in read_only mode.")
    target_path = _resolve_in_workspace(workspace, args.get("path", ""))
    if not target_path.exists():
        raise FileNotFoundError(f"File not found: {target_path}")
    target = args.get("target")
    replacement = args.get("replacement")
    replace_all = bool(args.get("replace_all", False))
    if not isinstance(target, str) or target == "":
        raise ValueError("'target' must be a non-empty string.")
    if not isinstance(replacement, str):
        raise ValueError("'replacement' must be a string.")

    original = target_path.read_text(encoding="utf-8")
    occurrences = original.count(target)
    if occurrences == 0:
        raise ValueError("Target text not found in file. Read the file first and match exact text.")
    if occurrences > 1 and not replace_all:
        raise ValueError(
            f"Target matched {occurrences} times; include more surrounding context or set replace_all=true."
        )
    updated = original.replace(target, replacement) if replace_all else original.replace(target, replacement, 1)
    applied_count = occurrences if replace_all else 1
    target_path.write_text(updated, encoding="utf-8")
    rel = target_path.relative_to(workspace).as_posix()
    if rel not in files_modified:
        files_modified.append(rel)
    return {"path": rel, "replacements": applied_count}


def _tool_write_file(
    workspace: Path,
    args: dict[str, Any],
    *,
    read_only: bool,
    files_modified: list[str],
) -> dict[str, Any]:
    if read_only:
        raise PermissionError("write_file is disabled in read_only mode.")
    target_path = _resolve_in_workspace(workspace, args.get("path", ""))
    content = args.get("content")
    if not isinstance(content, str):
        raise ValueError("'content' must be a string.")
    overwrite = bool(args.get("overwrite", True))
    if target_path.exists() and not overwrite:
        raise FileExistsError(f"File already exists and overwrite=false: {target_path}")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(content, encoding="utf-8")
    rel = target_path.relative_to(workspace).as_posix()
    if rel not in files_modified:
        files_modified.append(rel)
    return {"path": rel, "bytes": len(content.encode("utf-8"))}


def _tool_run_command(
    workspace: Path,
    args: dict[str, Any],
    *,
    read_only: bool,
    allow_commands: bool,
    commands_run: list[str],
    max_output_chars: int = MAX_CMD_OUTPUT_CHARS,
) -> dict[str, Any]:
    if read_only or not allow_commands:
        raise PermissionError("run_command is disabled.")
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ValueError("'command' must be a non-empty string.")
    cwd_path = _resolve_in_workspace(workspace, args.get("cwd", "."))
    if not cwd_path.is_dir():
        raise NotADirectoryError(f"cwd is not a directory: {cwd_path}")
    timeout_s = _clamp_int(args.get("timeout_seconds"), 60, 5, 180)

    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        cwd=str(cwd_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )
    commands_run.append(command[:200])
    stdout_cap = min(max_output_chars, SPILL_CMD_INLINE_CHARS)
    stderr_cap = min(max_output_chars, max(4_000, SPILL_CMD_INLINE_CHARS // 2))
    stdout_txt, stdout_spill = _spill_large_text(
        workspace,
        proc.stdout or "",
        prefix="cmd_stdout",
        max_inline_chars=stdout_cap,
        keep_tail=True,
    )
    stderr_txt, stderr_spill = _spill_large_text(
        workspace,
        proc.stderr or "",
        prefix="cmd_stderr",
        max_inline_chars=stderr_cap,
        keep_tail=True,
    )
    out: dict[str, Any] = {
        "exit_code": proc.returncode,
        "cwd": str(cwd_path),
        "stdout": stdout_txt,
        "stderr": stderr_txt,
    }
    if stdout_spill:
        out["stdout_spill"] = stdout_spill
    if stderr_spill:
        out["stderr_spill"] = stderr_spill
    return out


def _tool_web_fetch(args: dict[str, Any], *, max_chars_cap: int = 12_000) -> dict[str, Any]:
    url = str(args.get("url") or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Only http:// and https:// URLs are allowed.")
    max_chars = _clamp_int(args.get("max_chars"), max_chars_cap, 500, max(500, max_chars_cap))

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0",
            "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.8",
        },
        method="GET",
    )
    try:
        with _open_web_request(req, timeout=25) as resp:
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {_truncate(body, 2000)}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to fetch URL: {exc.reason}") from exc

    if "html" in ctype.lower() or raw.lstrip().lower().startswith(("<!doctype", "<html")):
        extractor = _HTMLTextExtractor()
        extractor.feed(raw)
        text = extractor.get_text()
    else:
        text = raw

    return {
        "url": url,
        "status": status,
        "content_type": ctype,
        "text": _truncate(text, max_chars),
    }


def _default_system_prompt(
    workspace: Path,
    *,
    read_only: bool,
    allow_commands: bool,
    allow_browser: bool,
    io_profile: dict[str, Any] | None = None,
) -> str:
    caps = ["list_dir", "glob_files", "search_files", "read_file", "read_image", "web_fetch"]
    if not read_only:
        caps.extend(["edit_file", "write_file"])
    if not read_only and allow_commands:
        caps.append("run_command (Windows PowerShell)")
    if allow_browser:
        caps.append("browser_* (real Google Chrome via Playwright with Vision screenshots)")
    compact_rules = ""
    profile_name = str(io_profile.get("name", "")) if io_profile else ""
    if io_profile and (profile_name.startswith("compact") or profile_name == "dso-cost-safe"):
        compact_rules = (
            "\nLow-I/O & cache discipline (cost efficiency):\n"
            f"- Read narrow line slices (<= {io_profile['max_read_lines']} lines) via start_line/end_line instead of full large files.\n"
            "- Use small targeted edit_file patches instead of rewriting large files via write_file.\n"
            "- Filter noisy shell output (e.g. Select-Object -First/-Last) so tool results stay small.\n"
            "- Keep replies concise and focused; avoid repeating large code blocks in the final answer.\n"
        )
    return (
        "You are an autonomous software engineering and browser agent.\n\n"
        "Working rules:\n"
        "1. Inspect relevant files before editing.\n"
        "2. Make minimal, exact edits matching the existing style (edit_file requires unique target unless replace_all=true).\n"
        "3. When you change code and run_command is available, run real tests/syntax checks to verify.\n"
        "4. If a test or command fails, read the error, fix the issue, and re-run until verified.\n"
        "5. When using browser_screenshot(inspect=true) or read_image, the image is attached on the next turn for visual inspection.\n"
        "6. Never solve, click through, or bypass CAPTCHAs, anti-bot checks, login walls, or payment pages. "
        "If you encounter one, stop that action immediately and report clearly to the user.\n"
        "7. Remember Windows PowerShell 5.1 syntax (use ';' instead of '&&'/'||').\n"
        "8. When finished, reply concisely in the user's language with exact file paths, verified test/command "
        "outputs, or browser/visual findings."
        f"\n\nRuntime context:\n"
        f"- Workspace: {workspace}\n"
        f"- Available tool groups: {', '.join(caps)}."
        f"{compact_rules}"
    )


def _append_log(line: str) -> None:
    try:
        with AGENT_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def run_agent(
    args: dict[str, Any],
    default_model: str,
    http_json_fn: Callable[..., dict[str, Any]],
    server_name: str,
) -> str:
    """Execute an autonomous multi-step tool-calling loop with an OpenAI-compatible API."""
    task = args.get("task")
    if not isinstance(task, str) or not task.strip():
        raise ValueError("'task' must be a non-empty string.")

    workspace = _resolve_workspace(args.get("workspace_dir"))
    model = str(args.get("model") or default_model).strip() or default_model
    compact_io = bool(args.get("compact_io", False))
    is_deepseek_off = bool(args.get("_is_deepseek_official", False))
    is_ds_flash = "deepseek" in model.lower() and "flash" in model.lower()
    is_claude_model = "claude" in model.lower()
    supports_thinking_toggle = is_deepseek_off or is_ds_flash
    raw_thinking = args.get("thinking_enabled")
    thinking_enabled: bool | None = raw_thinking if isinstance(raw_thinking, bool) else None
    raw_effort = args.get("reasoning_effort")
    reasoning_effort = str(raw_effort).strip().lower() if isinstance(raw_effort, str) and raw_effort.strip() else None
    if supports_thinking_toggle and thinking_enabled is None and reasoning_effort is None:
        if "flash" in model.lower():
            thinking_enabled = False
    probe_payload: dict[str, Any] = {}
    thinking_label, thinking_is_disabled = apply_thinking_controls(
        probe_payload,
        is_deepseek_off=is_deepseek_off,
        supports_thinking_toggle=supports_thinking_toggle,
        thinking_enabled=thinking_enabled,
        reasoning_effort=reasoning_effort,
    )
    peak_hour_now = is_deepseek_off and is_deepseek_peak_hour()
    io_profile = get_model_io_profile(
        server_name,
        model,
        compact_io=compact_io,
        is_deepseek_off=is_deepseek_off,
    )
    default_steps = int(io_profile["default_max_steps"])
    max_steps = _clamp_int(args.get("max_steps"), default_steps, 1, 100)
    caller_max_out = args.get("max_output_tokens")
    max_output_tokens = int(io_profile["max_output_tokens"])
    if caller_max_out is not None:
        parsed_out = _clamp_int(caller_max_out, max_output_tokens or 0, 128, MAX_OUTPUT_TOKENS_CEILING)
        max_output_tokens = min(max_output_tokens, parsed_out) if max_output_tokens > 0 else parsed_out
    active_max_output_tokens = max_output_tokens
    split_events: list[str] = []
    read_only = bool(args.get("read_only", False))
    allow_commands = bool(args.get("allow_commands", True))
    allow_browser = bool(args.get("allow_browser", True))
    browser_headless = bool(args.get("browser_headless", False))
    session_id = _safe_session_id(args.get("session_id"))
    reset_session = bool(args.get("reset_session", False))
    extra_sys = str(args.get("system_prompt") or "").strip()

    sys_prompt = _default_system_prompt(
        workspace,
        read_only=read_only,
        allow_commands=allow_commands,
        allow_browser=allow_browser,
        io_profile=io_profile,
    )
    history: list[dict[str, Any]] = []
    prev_fp: dict[str, str] = {}
    if session_id:
        history, prev_fp = _load_session_with_meta(session_id, reset_session=reset_session)

    user_task_content = task.strip()
    if extra_sys:
        if history:
            user_task_content = f"[Additional instructions for this turn]\n{extra_sys}\n\n{user_task_content}"
        else:
            sys_prompt = f"{sys_prompt}\n\nAdditional instructions:\n{extra_sys}"

    tools = _build_agent_tool_schemas(
        read_only=read_only,
        allow_commands=allow_commands,
        allow_browser=allow_browser,
    )

    cur_fp = compute_prefix_fingerprint(
        sys_prompt=sys_prompt,
        tools=tools,
        model=model,
        thinking_label=thinking_label,
        read_only=read_only,
        allow_commands=allow_commands,
        allow_browser=allow_browser,
    )
    cache_drift_keys = [k for k in ("sys", "tools", "model", "thinking", "flags") if prev_fp and prev_fp.get(k) != cur_fp.get(k)]

    cache_key = make_cache_affinity_key(
        session_id=session_id,
        workspace=workspace,
        model=model,
        system_prompt=sys_prompt,
    )
    affinity_headers = {"x-session-id": cache_key, "x-prompt-cache-key": cache_key}

    messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
    messages.extend(history)
    messages.append({"role": "user", "content": user_task_content})

    files_modified: list[str] = []
    commands_run: list[str] = []
    urls_visited: list[str] = []
    images_inspected = 0
    compactions = 0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_cache_hit_tokens = 0
    total_cache_miss_tokens = 0
    total_cache_write_tokens = 0
    total_reasoning_tokens = 0
    total_cost_micros = 0
    steps_used = 0
    final_answer = ""
    vision_disabled_fallback = False
    thinking_param_disabled = False
    cache_key_param_disabled = False
    cache_ctrl_disabled = False
    browser = _BrowserSession(workspace, headless=browser_headless)

    ts = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        drift_line = (
            f"[cache-warn] prefix drift on session={session_id}: changed={','.join(cache_drift_keys)}\n"
            if cache_drift_keys
            else ""
        )
        AGENT_LOG_PATH.write_text(
            f"=== {server_name} agent v2.1.0 run @ {ts} ===\n"
            f"model={model} io_profile={io_profile['name']} thinking={thinking_label} "
            f"cache_key={cache_key} peak_hour={peak_hour_now} max_input_chars={io_profile['max_input_chars']} "
            f"max_output_tokens={max_output_tokens} workspace={workspace} session_id={session_id} reset_session={reset_session} "
            f"history_loaded={len(history)} max_steps={max_steps} "
            f"read_only={read_only} allow_commands={allow_commands} "
            f"allow_browser={allow_browser} browser_headless={browser_headless}\n"
            f"{drift_line}"
            f"task={task.strip()[:500]}\n",
            encoding="utf-8",
        )
    except OSError:
        pass

    def _exec_tool(name: str, targs: dict[str, Any], pending_images: list[tuple[str, str]]) -> dict[str, Any]:
        nonlocal images_inspected
        if name == "list_dir":
            return _tool_list_dir(workspace, targs)
        if name == "glob_files":
            return _tool_glob_files(workspace, targs)
        if name == "search_files":
            return _tool_search_files(workspace, targs)
        if name == "read_file":
            return _tool_read_file(
                workspace,
                targs,
                max_lines=int(io_profile["max_read_lines"]),
                max_chars=int(io_profile["max_read_chars"]),
            )
        if name == "read_image":
            info, img_item = _tool_read_image(workspace, targs)
            if vision_disabled_fallback:
                info["attached_for_vision"] = False
                info["note"] = "Vision disabled after prior model rejection."
            else:
                pending_images.append(img_item)
                images_inspected += 1
            return info
        if name == "edit_file":
            return _tool_edit_file(
                workspace, targs, read_only=read_only, files_modified=files_modified
            )
        if name == "write_file":
            return _tool_write_file(
                workspace, targs, read_only=read_only, files_modified=files_modified
            )
        if name == "run_command":
            return _tool_run_command(
                workspace,
                targs,
                read_only=read_only,
                allow_commands=allow_commands,
                commands_run=commands_run,
                max_output_chars=int(io_profile["max_cmd_chars"]),
            )
        if name == "web_fetch":
            res = _tool_web_fetch(targs, max_chars_cap=int(io_profile["max_web_chars"]))
            u = res.get("url")
            if u and u not in urls_visited:
                urls_visited.append(u)
            if isinstance(res.get("text"), str) and len(res["text"]) > SPILL_WEB_INLINE_CHARS:
                sp_txt, sp_path = _spill_large_text(
                    workspace,
                    res["text"],
                    prefix="web_fetch",
                    max_inline_chars=SPILL_WEB_INLINE_CHARS,
                    keep_tail=False,
                )
                res["text"] = sp_txt
                if sp_path:
                    res["spill_path"] = sp_path
            return res
        if allow_browser and name == "browser_goto":
            res = browser.goto(targs.get("url", ""), targs.get("wait_until", "domcontentloaded"))
            u = res.get("url")
            if u and u not in urls_visited:
                urls_visited.append(u)
            return res
        if allow_browser and name == "browser_navigate":
            res = browser.navigate(targs.get("action", "reload"))
            u = res.get("url")
            if u and u not in urls_visited:
                urls_visited.append(u)
            return res
        if allow_browser and name == "browser_snapshot":
            b_cap = int(io_profile["max_browser_chars"])
            req_chars = _clamp_int(targs.get("max_text_chars"), b_cap, 500, b_cap)
            snap = browser.snapshot(req_chars)
            if isinstance(snap.get("text"), str) and len(snap["text"]) > SPILL_BROWSER_INLINE_CHARS:
                sp_txt, sp_path = _spill_large_text(
                    workspace,
                    snap["text"],
                    prefix="browser_snapshot",
                    max_inline_chars=SPILL_BROWSER_INLINE_CHARS,
                    keep_tail=False,
                )
                snap["text"] = sp_txt
                if sp_path:
                    snap["spill_path"] = sp_path
            return snap
        if allow_browser and name == "browser_click":
            return browser.click(targs.get("index"), targs.get("selector"))
        if allow_browser and name == "browser_fill":
            return browser.fill(
                targs.get("text", ""),
                targs.get("index"),
                targs.get("selector"),
                bool(targs.get("press_enter", False)),
            )
        if allow_browser and name == "browser_press":
            return browser.press(targs.get("key", ""))
        if allow_browser and name == "browser_scroll":
            return browser.scroll(targs.get("direction", "down"), targs.get("amount", 600))
        if allow_browser and name == "browser_wait":
            return browser.wait(targs.get("seconds", 2.0))
        if allow_browser and name == "browser_screenshot":
            inspect_flag = bool(targs.get("inspect", True)) and not vision_disabled_fallback
            info, img_item = browser.screenshot(
                targs.get("filename", "screenshot.png"),
                bool(targs.get("full_page", False)),
                inspect=inspect_flag,
            )
            if img_item is not None:
                pending_images.append(img_item)
                images_inspected += 1
            elif bool(targs.get("inspect", True)) and vision_disabled_fallback:
                info["note"] = "Vision disabled after prior model rejection."
            return info
        raise ValueError(f"Unknown or disabled tool: {name}")

    def _call_model() -> dict[str, Any]:
        nonlocal vision_disabled_fallback, compactions, active_max_output_tokens, thinking_param_disabled, cache_key_param_disabled, cache_ctrl_disabled
        is_compact_prof = str(io_profile.get("name", "")).startswith("compact")
        thresh_ratio = 0.95 if is_compact_prof else COMPACTION_THRESHOLD_RATIO
        retain_ratio = 0.40 if is_compact_prof else COMPACTION_RETAIN_RATIO
        compact_budget = max(8_000, int(io_profile["max_input_chars"] * thresh_ratio))
        c = _compact_messages_to_budget(
            messages,
            compact_budget,
            low_water_ratio=retain_ratio,
            preserve_reasoning_on_tool_calls=not thinking_is_disabled,
            prune_in_place=False,
        )
        if c:
            compactions += c
            _append_log(
                f"[compact] dropped/compacted {c} item(s) at threshold={compact_budget} "
                f"(ratio={int(thresh_ratio * 100)}%, retain={int(retain_ratio * 100)}%)"
            )

        def _build_wire(extra_hint: str | None = None) -> list[dict[str, Any]]:
            wire: list[dict[str, Any]] = []
            for m in messages:
                if isinstance(m.get("content"), list):
                    clean_parts = []
                    for p in m["content"]:
                        if isinstance(p, dict):
                            clean_parts.append({k: v for k, v in p.items() if k != "_label"})
                        else:
                            clean_parts.append(p)
                    cm = dict(m)
                    cm["content"] = clean_parts
                    if thinking_is_disabled:
                        cm.pop("reasoning_content", None)
                    wire.append(cm)
                elif thinking_is_disabled and "reasoning_content" in m:
                    cm = dict(m)
                    cm.pop("reasoning_content", None)
                    wire.append(cm)
                else:
                    wire.append(m)
            if extra_hint:
                wire.append({"role": "user", "content": extra_hint})
            return wire

        started = time.monotonic()
        attempt_idx = 0
        output_limit_retries = 0
        overflow_retried = False
        extra_hint: str | None = None

        while True:
            timeout_sec = TIMEOUT_RETRY_SECONDS[min(attempt_idx, len(TIMEOUT_RETRY_SECONDS) - 1)]
            wire_msgs = _build_wire(extra_hint)
            wire_tools = tools
            if is_claude_model and not cache_ctrl_disabled:
                wire_msgs, wire_tools = apply_anthropic_cache_control(wire_msgs, tools)
            payload: dict[str, Any] = {
                "model": model,
                "messages": wire_msgs,
                "tools": wire_tools,
                "tool_choice": "auto",
                "stream": False,
            }
            if not cache_key_param_disabled and cache_key:
                payload["prompt_cache_key"] = cache_key
            if not thinking_param_disabled:
                apply_thinking_controls(
                    payload,
                    is_deepseek_off=is_deepseek_off,
                    supports_thinking_toggle=supports_thinking_toggle,
                    thinking_enabled=thinking_enabled,
                    reasoning_effort=reasoning_effort,
                )
            if active_max_output_tokens > 0:
                payload["max_tokens"] = active_max_output_tokens
            try:
                return _call_http_json(
                    http_json_fn,
                    "/chat/completions",
                    method="POST",
                    payload=payload,
                    timeout=timeout_sec,
                    extra_headers=affinity_headers,
                )
            except Exception as exc:  # noqa: BLE001
                if (
                    is_claude_model
                    and not cache_ctrl_disabled
                    and _is_cache_control_param_error(exc)
                ):
                    cache_ctrl_disabled = True
                    split_events.append("cache_ctrl_fallback")
                    _append_log(f"[cache-ctrl-fallback] model={model} rejected cache_control ({exc}); retrying without")
                    continue
                if (
                    not cache_key_param_disabled
                    and "prompt_cache_key" in payload
                    and _is_cache_key_param_error(exc)
                ):
                    cache_key_param_disabled = True
                    split_events.append("cache_key_fallback")
                    _append_log(f"[cache-key-fallback] model={model} rejected prompt_cache_key ({exc}); retrying without")
                    continue
                if (
                    not thinking_param_disabled
                    and ("thinking" in payload or "reasoning_effort" in payload)
                    and _is_thinking_param_error(exc)
                ):
                    thinking_param_disabled = True
                    split_events.append("thinking_param_fallback")
                    _append_log(f"[thinking-fallback] model={model} rejected thinking/reasoning_effort ({exc}); retrying without")
                    continue
                if (
                    not vision_disabled_fallback
                    and _is_vision_rejection_error(exc)
                    and any(_message_has_image(m) for m in messages)
                ):
                    count = _downgrade_images_to_text(messages)
                    vision_disabled_fallback = True
                    _append_log(f"[vision-fallback] model={model} rejected images ({exc}); downgraded {count} image(s) to text")
                    continue
                if _is_output_limit_error(exc) and output_limit_retries < 4:
                    suggested = _parse_suggested_output_cap(exc, active_max_output_tokens)
                    nxt = suggested if suggested is not None else _next_stepdown_output_tokens(active_max_output_tokens)
                    if nxt is not None:
                        old_cap = active_max_output_tokens
                        active_max_output_tokens = nxt
                        output_limit_retries += 1
                        ev = f"cap:{old_cap}->{active_max_output_tokens}"
                        split_events.append(ev)
                        _append_log(f"[output-limit-stepdown] {ev} after: {exc}")
                        continue
                if not overflow_retried and _is_context_overflow_error(exc):
                    overflow_retried = True
                    tight_budget = max(8_000, int(io_profile["max_input_chars"] * 0.55))
                    c2 = _compact_messages_to_budget(
                        messages,
                        tight_budget,
                        low_water_ratio=COMPACTION_RETAIN_RATIO,
                        preserve_reasoning_on_tool_calls=not thinking_is_disabled,
                        prune_in_place=False,
                    )
                    compactions += c2
                    _append_log(f"[overflow-retry] compacted {c2} item(s) to budget={tight_budget} after: {exc}")
                    continue
                if _is_timeout_error(exc):
                    elapsed = time.monotonic() - started
                    nxt = _next_stepdown_output_tokens(active_max_output_tokens)
                    if (
                        nxt is not None
                        and attempt_idx + 1 < len(TIMEOUT_RETRY_SECONDS)
                        and elapsed < MAX_STEP_WALL_SECONDS - 30
                    ):
                        old_cap = active_max_output_tokens
                        active_max_output_tokens = nxt
                        attempt_idx += 1
                        ev = f"timeout:{old_cap or 'auto'}->{active_max_output_tokens}"
                        split_events.append(ev)
                        extra_hint = (
                            f"[System note: The previous request timed out. Output limit was automatically lowered "
                            f"to {active_max_output_tokens} tokens. Keep this step's output smaller and split large "
                            f"edits or long answers across multiple turns.]"
                        )
                        _append_log(f"[timeout-stepdown] {ev} (attempt={attempt_idx + 1}, timeout={TIMEOUT_RETRY_SECONDS[attempt_idx]}s)")
                        continue
                raise

    try:
        for step in range(1, max_steps + 1):
            steps_used = step
            result = _call_model()
            u_step = extract_usage_metrics(result.get("usage"))
            total_prompt_tokens += u_step["prompt_tokens"]
            total_completion_tokens += u_step["completion_tokens"]
            total_cache_hit_tokens += u_step["cache_hit_tokens"]
            total_cache_miss_tokens += u_step["cache_miss_tokens"]
            total_cache_write_tokens += u_step["cache_write_tokens"]
            total_reasoning_tokens += u_step["reasoning_tokens"]
            total_cost_micros += u_step["cost_micros"]
            if u_step["prompt_tokens"] > 0:
                step_pct = round(100.0 * u_step["cache_hit_tokens"] / u_step["prompt_tokens"], 1)
                cost_bit = f" micros={u_step['cost_micros']}" if u_step["cost_micros"] > 0 else ""
                _append_log(
                    f"[step {step}] USAGE pt={u_step['prompt_tokens']} hit={u_step['cache_hit_tokens']} "
                    f"miss={u_step['cache_miss_tokens']} ({step_pct}%) ct={u_step['completion_tokens']} "
                    f"rt={u_step['reasoning_tokens']}{cost_bit}"
                )
            model_used = result.get("model", model)

            choices = result.get("choices") or []
            if not choices:
                raise RuntimeError(f"Unexpected API response: {json.dumps(result)}")

            msg = choices[0].get("message") or {}
            finish_reason = str(choices[0].get("finish_reason") or "").lower()
            content = msg.get("content")
            content_str = content if isinstance(content, str) else ""
            tool_calls = msg.get("tool_calls") or []
            reasoning = msg.get("reasoning_content")

            if not tool_calls:
                final_answer = content_str or (str(reasoning) if reasoning else "")
                if finish_reason == "length" and content_str:
                    cont_count = 0
                    cont_started = time.monotonic()
                    base_wire: list[dict[str, Any]] = []
                    for m in messages:
                        if isinstance(m.get("content"), list):
                            cm = {
                                **m,
                                "content": [
                                    {k: v for k, v in p.items() if k != "_label"} if isinstance(p, dict) else p
                                    for p in m["content"]
                                ],
                            }
                        else:
                            cm = dict(m)
                        if thinking_is_disabled:
                            cm.pop("reasoning_content", None)
                        base_wire.append(cm)
                    while (
                        finish_reason == "length"
                        and cont_count < MAX_AUTO_CONTINUATIONS
                        and (time.monotonic() - cont_started) < MAX_STEP_WALL_SECONDS - 40
                    ):
                        cont_count += 1
                        _append_log(f"[step {step}] auto-continue chunk {cont_count + 1} (max_tokens={active_max_output_tokens})")
                        cont_payload: dict[str, Any] = {
                            "model": model_used,
                            "messages": base_wire + [
                                {"role": "assistant", "content": final_answer},
                                {
                                    "role": "user",
                                    "content": (
                                        "Your previous answer was truncated at the output token limit. "
                                        "Continue strictly from where it stopped without repeating prior text."
                                    ),
                                },
                            ],
                            "tools": tools,
                            "tool_choice": "none",
                            "stream": False,
                        }
                        if not cache_key_param_disabled and cache_key:
                            cont_payload["prompt_cache_key"] = cache_key
                        if not thinking_param_disabled:
                            apply_thinking_controls(
                                cont_payload,
                                is_deepseek_off=is_deepseek_off,
                                supports_thinking_toggle=supports_thinking_toggle,
                                thinking_enabled=thinking_enabled,
                                reasoning_effort=reasoning_effort,
                            )
                        nxt_res, active_max_output_tokens, nxt_events = call_completion_with_timeout_split(
                            http_json_fn,
                            cont_payload,
                            initial_max_tokens=active_max_output_tokens,
                            on_log=_append_log,
                            allow_continue=False,
                            extra_headers=affinity_headers,
                        )
                        split_events.extend(nxt_events)
                        u_nxt = extract_usage_metrics(nxt_res.get("usage"))
                        total_prompt_tokens += u_nxt["prompt_tokens"]
                        total_completion_tokens += u_nxt["completion_tokens"]
                        total_cache_hit_tokens += u_nxt["cache_hit_tokens"]
                        total_cache_miss_tokens += u_nxt["cache_miss_tokens"]
                        total_cache_write_tokens += u_nxt["cache_write_tokens"]
                        total_reasoning_tokens += u_nxt["reasoning_tokens"]
                        total_cost_micros += u_nxt["cost_micros"]
                        nxt_choices = nxt_res.get("choices") or []
                        if not nxt_choices:
                            break
                        nxt_msg = nxt_choices[0].get("message") or {}
                        nxt_text = str(nxt_msg.get("content") or "")
                        if not nxt_text:
                            break
                        final_answer += nxt_text
                        finish_reason = str(nxt_choices[0].get("finish_reason") or "").lower()
                    if cont_count > 0:
                        split_events.append(f"cont:{cont_count}")
                messages.append({"role": "assistant", "content": final_answer})
                _append_log(f"[step {step}] DONE model={model_used} final_len={len(final_answer)}")
                model = model_used
                break

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": content_str,
                "tool_calls": tool_calls,
            }
            if reasoning is not None and not thinking_is_disabled:
                assistant_msg["reasoning_content"] = reasoning
            messages.append(assistant_msg)

            pending_images: list[tuple[str, str]] = []
            for tc in tool_calls:
                tc_id = tc.get("id") or f"call_{step}"
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    targs = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError as exc:
                    trunc_note = (
                        " Output was truncated (finish_reason=length). Split this file write/edit into smaller chunks across multiple turns."
                        if finish_reason == "length"
                        else ""
                    )
                    tool_result: dict[str, Any] = {"error": f"Invalid JSON arguments: {exc}.{trunc_note}"}
                    _append_log(f"[step {step}] TOOL {fn_name} BAD_ARGS: {exc}{trunc_note}")
                else:
                    try:
                        tool_result = _exec_tool(fn_name, targs, pending_images)
                        _append_log(f"[step {step}] TOOL {fn_name} OK args={str(targs)[:180]}")
                    except Exception as exc:  # noqa: BLE001
                        tool_result = {"error": f"{type(exc).__name__}: {exc}"}
                        _append_log(f"[step {step}] TOOL {fn_name} ERR: {exc}")

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": json.dumps(tool_result, ensure_ascii=False, separators=(",", ":")),
                    }
                )

            if pending_images and not vision_disabled_fallback:
                labels = [lbl for lbl, _ in pending_images]
                parts: list[dict[str, Any]] = [
                    {
                        "type": "text",
                        "text": f"Attached image(s) for visual inspection: {', '.join(labels)}",
                    }
                ]
                for lbl, uri in pending_images:
                    parts.append({"type": "image_url", "image_url": {"url": uri}, "_label": lbl})
                messages.append({"role": "user", "content": parts})

            model = model_used
        else:
            final_answer = (
                f"Reached max_steps ({max_steps}) before the model returned a final answer. "
                f"Check log: {AGENT_LOG_PATH}"
            )
            _append_log(f"[stopped] reached max_steps={max_steps}")

        if session_id:
            _save_session_messages(
                session_id,
                messages,
                model=model,
                workspace=workspace,
                drop_all_reasoning=thinking_is_disabled,
                prefix_fingerprint=cur_fp,
            )
    finally:
        browser.close()

    session_part = f"session_id={session_id}, " if session_id else ""
    split_part = f"auto_split=[{', '.join(split_events)}], " if split_events else ""
    cache_part = ""
    if total_prompt_tokens > 0:
        hit_pct = round(100.0 * total_cache_hit_tokens / total_prompt_tokens, 1)
        cw_bit = f", cache_write={total_cache_write_tokens}" if total_cache_write_tokens > 0 else ""
        cache_part = (
            f"cache_hit={total_cache_hit_tokens}, cache_miss={total_cache_miss_tokens} ({hit_pct}%){cw_bit}, "
        )
    reason_part = f"reasoning_tokens={total_reasoning_tokens}, " if total_reasoning_tokens > 0 else ""
    cost_part = f"cost=${total_cost_micros / 1_000_000:.6f}, " if total_cost_micros > 0 else ""
    drift_part = f"cache_warn=drift({','.join(cache_drift_keys)}), " if cache_drift_keys else ""
    peak_part = "cost_note=PEAK_2X, " if peak_hour_now else ""
    _append_log(
        f"[usage] prompt={total_prompt_tokens} completion={total_completion_tokens} "
        f"cache_hit={total_cache_hit_tokens} cache_miss={total_cache_miss_tokens} "
        f"cache_write={total_cache_write_tokens} reasoning={total_reasoning_tokens} "
        f"cost_micros={total_cost_micros} thinking={thinking_label} peak={peak_hour_now}"
    )
    footer = (
        f"[agent={server_name}, model={model}, io_profile={io_profile['name']}, "
        f"thinking={thinking_label}, {peak_part}{cost_part}{drift_part}"
        f"max_output_tokens={active_max_output_tokens}, {split_part}"
        f"compactions={compactions}, {session_part}steps={steps_used}, "
        f"prompt_tokens={total_prompt_tokens}, {cache_part}"
        f"completion_tokens={total_completion_tokens}, {reason_part}"
        f"files_modified={files_modified}, commands_run={len(commands_run)}, "
        f"urls_visited={urls_visited}, images_inspected={images_inspected}, "
        f"log={AGENT_LOG_PATH}]"
    )
    return f"{final_answer.strip()}\n\n{footer}"
