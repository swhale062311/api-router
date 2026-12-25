"""Unified data store, provider config, secret masking, and IPv4 HTTPS client for API Router plugin."""

from __future__ import annotations

import datetime as _dt
import http.client
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

FALLBACK_DATA_DIR = Path.home() / ".gemini" / "config" / "plugin-data" / "api-router"
VALID_PRIORITY_MODES = ("external_only", "external_first", "balanced", "native_first")
VALID_AUTH_STYLES = ("both", "bearer")
PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")

_DATA_DIR: Path = FALLBACK_DATA_DIR


def _default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "priority_mode": "balanced",
        "default_provider": "default",
        "use_session_memory": True,
        "allow_browser": True,
        "browser_headless": True,
        "auto_split_quests": True,
        "smart_model_routing": False,
        "allow_multi_provider": False,
        "single_model_only": True,
        "providers": {
            "default": {
                "label": "OpenAI-Compatible Provider",
                "base_url": "https://api.example.com/v1",
                "api_key": "",
                "default_model": "",
                "reasoner_model": "",
                "auth_style": "both",
                "force_ipv4": True,
                "compact_io": False,
                "show_all_models": True,
                "cached_models": [],
            }
        },
    }


def init_data_dir(cli_data_dir: str | None = None) -> Path:
    """Resolve persistent data directory and create a clean default config if missing."""
    global _DATA_DIR
    candidate = (cli_data_dir or "").strip() or os.environ.get("API_ROUTER_DATA_DIR", "").strip()
    if not candidate or "${PLUGIN_DATA}" in candidate:
        resolved = FALLBACK_DATA_DIR
    else:
        resolved = Path(candidate).expanduser().resolve()

    resolved.mkdir(parents=True, exist_ok=True)
    target_cfg = resolved / "config.json"

    if not target_cfg.exists():
        target_cfg.write_text(
            json.dumps(_default_config(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    _DATA_DIR = resolved
    return resolved


def get_data_dir() -> Path:
    return _DATA_DIR


def get_config_path() -> Path:
    return _DATA_DIR / "config.json"


def get_log_path() -> Path:
    return _DATA_DIR / "agent_last_run.log"


def mask_key(api_key: str) -> str:
    k = (api_key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "*" * len(k)
    return f"{k[:6]}...{k[-4:]}"


def _normalize_tier_models(raw: Any) -> dict[str, str]:
    r = raw if isinstance(raw, dict) else {}
    return {
        "fast": str(r.get("fast") or "").strip(),
        "standard": str(r.get("standard") or "").strip(),
        "deep": str(r.get("deep") or "").strip(),
    }


def _normalize_provider(pid: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    r = raw if isinstance(raw, dict) else {}
    label = str(r.get("label") or pid).strip() or pid
    base_url = str(r.get("base_url") or "").strip().rstrip("/")
    api_key = str(r.get("api_key") or "").strip()
    default_model = str(r.get("default_model") or "").strip()
    reasoner_model = str(r.get("reasoner_model") or default_model).strip() or default_model
    auth_style = str(r.get("auth_style") or "both").strip().lower()
    if auth_style not in VALID_AUTH_STYLES:
        auth_style = "both"
    cached_raw = r.get("cached_models")
    cached_models = (
        sorted({str(m).strip() for m in cached_raw if isinstance(m, str) and m.strip()})
        if isinstance(cached_raw, list)
        else []
    )
    extra_raw = r.get("allowed_extra_models")
    allowed_extra_models = (
        sorted({str(m).strip() for m in extra_raw if isinstance(m, str) and m.strip()})
        if isinstance(extra_raw, list)
        else []
    )
    return {
        "label": label,
        "base_url": base_url,
        "api_key": api_key,
        "default_model": default_model,
        "reasoner_model": reasoner_model,
        "auth_style": auth_style,
        "force_ipv4": bool(r.get("force_ipv4", True)),
        "compact_io": bool(r.get("compact_io", False)),
        "show_all_models": bool(r.get("show_all_models", True)),
        "cached_models": cached_models,
        "tier_models": _normalize_tier_models(r.get("tier_models")),
        "allowed_extra_models": allowed_extra_models,
    }


def _normalize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = _default_config()
    if not isinstance(raw, dict):
        return base

    pm = str(raw.get("priority_mode") or "").strip()
    priority_mode = pm if pm in VALID_PRIORITY_MODES else base["priority_mode"]

    raw_providers = raw.get("providers")
    providers: dict[str, dict[str, Any]] = {}
    if isinstance(raw_providers, dict):
        for pid, pval in raw_providers.items():
            clean_id = str(pid).strip().lower()
            if clean_id and PROVIDER_ID_RE.match(clean_id) and isinstance(pval, dict):
                providers[clean_id] = _normalize_provider(clean_id, pval)

    if not providers:
        providers = base["providers"]

    dp = str(raw.get("default_provider") or "").strip().lower()
    default_provider = dp if dp in providers else next(iter(providers))

    return {
        "version": 1,
        "priority_mode": priority_mode,
        "default_provider": default_provider,
        "use_session_memory": bool(raw.get("use_session_memory", True)),
        "allow_browser": bool(raw.get("allow_browser", True)),
        "browser_headless": bool(raw.get("browser_headless", True)),
        "auto_split_quests": bool(raw.get("auto_split_quests", True)),
        "smart_model_routing": bool(raw.get("smart_model_routing", False)),
        "allow_multi_provider": bool(raw.get("allow_multi_provider", False)),
        "single_model_only": bool(raw.get("single_model_only", True)),
        "providers": providers,
    }


def load_config() -> dict[str, Any]:
    cfg_path = get_config_path()
    if not cfg_path.exists():
        return _default_config()
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return _normalize_config(data)
    except Exception:  # noqa: BLE001
        return _default_config()


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    norm = _normalize_config(cfg)
    cfg_path = get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(norm, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(cfg_path)
    return norm


def resolve_provider(cfg: dict[str, Any], provider_id: str | None = None) -> tuple[str, dict[str, Any]]:
    providers = cfg.get("providers") or {}
    if not providers:
        raise ValueError("No API providers configured. Open API Router to add one.")
    pid = (provider_id or "").strip().lower() or str(cfg.get("default_provider") or "")
    if pid not in providers:
        available = ", ".join(providers.keys())
        raise ValueError(f"Unknown provider '{pid}'. Configured providers: {available}")
    return pid, providers[pid]


def resolve_effective_route(
    cfg: dict[str, Any],
    requested_provider: str | None = None,
    requested_model: str | None = None,
    use_reasoner: bool = False,
) -> tuple[str, dict[str, Any], str, list[str]]:
    """Resolve provider and model while enforcing hard-lock settings."""
    notes: list[str] = []
    default_pid = str(cfg.get("default_provider") or "").strip().lower()
    req_pid = (requested_provider or "").strip().lower()

    if not cfg.get("allow_multi_provider", False):
        pid, pcfg = resolve_provider(cfg, default_pid)
        if req_pid and req_pid != pid:
            notes.append(f"provider locked: '{req_pid}' -> '{pid}' (allow_multi_provider=false)")
    else:
        pid, pcfg = resolve_provider(cfg, req_pid or default_pid)

    default_model = str(pcfg.get("default_model") or "").strip()
    reasoner_model = str(pcfg.get("reasoner_model") or default_model).strip() or default_model
    req_model = (requested_model or "").strip()

    if cfg.get("single_model_only", True):
        model = default_model
        if req_model and req_model != model:
            notes.append(f"model locked: '{req_model}' -> '{model}' (single_model_only=true)")
        elif use_reasoner and reasoner_model != model:
            notes.append(f"reasoner model locked: '{reasoner_model}' -> '{model}' (single_model_only=true)")
    else:
        tiers = _normalize_tier_models(pcfg.get("tier_models"))
        extras = [str(m).strip() for m in (pcfg.get("allowed_extra_models") or []) if str(m).strip()]
        tier_vals = {v for v in tiers.values() if v}
        smart_on = bool(cfg.get("smart_model_routing", False))

        if use_reasoner and not req_model:
            base_model = tiers["deep"] or reasoner_model
        else:
            base_model = default_model
        candidate = req_model or base_model

        if smart_on:
            allowed = {m for m in ({default_model} | tier_vals | set(extras)) if m}
            if candidate not in allowed:
                notes.append(
                    f"model locked: '{candidate}' not in allowed tiers/extras -> '{default_model}'"
                )
                model = default_model
            else:
                model = candidate
        elif extras:
            allowed = {m for m in ({default_model, reasoner_model} | set(extras)) if m}
            if candidate not in allowed:
                notes.append(
                    f"model locked: '{candidate}' not in allowed_extra_models -> '{default_model}'"
                )
                model = default_model
            else:
                model = candidate
        else:
            model = candidate

    return pid, pcfg, model, notes


def get_public_state(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return UI/model-safe config state with NO raw API keys."""
    c = cfg if cfg is not None else load_config()
    pub_providers: dict[str, dict[str, Any]] = {}
    for pid, p in c["providers"].items():
        pub_providers[pid] = {
            "id": pid,
            "label": p["label"],
            "base_url": p["base_url"],
            "has_api_key": bool(p["api_key"]),
            "api_key_masked": mask_key(p["api_key"]),
            "default_model": p["default_model"],
            "reasoner_model": p["reasoner_model"],
            "auth_style": p["auth_style"],
            "force_ipv4": p["force_ipv4"],
            "compact_io": p["compact_io"],
            "show_all_models": p["show_all_models"],
            "cached_models": list(p["cached_models"]),
            "tier_models": dict(_normalize_tier_models(p.get("tier_models"))),
            "allowed_extra_models": list(p.get("allowed_extra_models") or []),
        }
    return {
        "version": c["version"],
        "priority_mode": c["priority_mode"],
        "default_provider": c["default_provider"],
        "use_session_memory": c["use_session_memory"],
        "allow_browser": c["allow_browser"],
        "browser_headless": c["browser_headless"],
        "auto_split_quests": c["auto_split_quests"],
        "smart_model_routing": c["smart_model_routing"],
        "allow_multi_provider": c["allow_multi_provider"],
        "single_model_only": c["single_model_only"],
        "providers": pub_providers,
        "updated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def update_preferences(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    if "priority_mode" in patch:
        pm = str(patch["priority_mode"]).strip()
        if pm not in VALID_PRIORITY_MODES:
            raise ValueError(f"Invalid priority_mode '{pm}'. Must be one of {VALID_PRIORITY_MODES}.")
        cfg["priority_mode"] = pm

    if "default_provider" in patch:
        dp = str(patch["default_provider"]).strip().lower()
        if dp not in cfg["providers"]:
            raise ValueError(f"Provider '{dp}' does not exist.")
        cfg["default_provider"] = dp

    for bkey in (
        "use_session_memory",
        "allow_browser",
        "browser_headless",
        "auto_split_quests",
        "smart_model_routing",
        "allow_multi_provider",
        "single_model_only",
    ):
        if bkey in patch:
            cfg[bkey] = bool(patch[bkey])

    if cfg.get("single_model_only", True):
        cfg["smart_model_routing"] = False

    prov_models = patch.get("provider_models")
    if isinstance(prov_models, dict):
        for pid, model_val in prov_models.items():
            clean_id = str(pid).strip().lower()
            if clean_id in cfg["providers"] and isinstance(model_val, str) and model_val.strip():
                m = model_val.strip()
                cfg["providers"][clean_id]["default_model"] = m

    reasoner_models = patch.get("provider_reasoner_models")
    if isinstance(reasoner_models, dict):
        for pid, model_val in reasoner_models.items():
            clean_id = str(pid).strip().lower()
            if clean_id in cfg["providers"] and isinstance(model_val, str) and model_val.strip():
                cfg["providers"][clean_id]["reasoner_model"] = model_val.strip()

    tier_map = patch.get("provider_tier_models")
    if isinstance(tier_map, dict):
        for pid, tval in tier_map.items():
            clean_id = str(pid).strip().lower()
            if clean_id in cfg["providers"] and isinstance(tval, dict):
                cfg["providers"][clean_id]["tier_models"] = _normalize_tier_models(tval)

    extra_map = patch.get("provider_allowed_extra_models")
    if isinstance(extra_map, dict):
        for pid, eval_list in extra_map.items():
            clean_id = str(pid).strip().lower()
            if clean_id in cfg["providers"] and isinstance(eval_list, list):
                cfg["providers"][clean_id]["allowed_extra_models"] = sorted(
                    {str(m).strip() for m in eval_list if isinstance(m, str) and m.strip()}
                )

    saved = save_config(cfg)
    return get_public_state(saved)


def upsert_provider(payload: dict[str, Any]) -> dict[str, Any]:
    """Create or update a provider. Blank api_key preserves the existing key on update."""
    cfg = load_config()
    pid = str(payload.get("id") or "").strip().lower()
    if not PROVIDER_ID_RE.match(pid):
        raise ValueError(
            "Provider ID must be lowercase letters/digits/hyphens/underscores (1-48 chars, start with letter/digit)."
        )

    existing = cfg["providers"].get(pid)
    base_url = str(payload.get("base_url") if "base_url" in payload else (existing["base_url"] if existing else "")).strip().rstrip("/")
    if not base_url or not (base_url.startswith("http://") or base_url.startswith("https://")):
        raise ValueError("base_url must be a valid http:// or https:// URL.")

    incoming_key = payload.get("api_key")
    if isinstance(incoming_key, str) and incoming_key.strip():
        api_key = incoming_key.strip()
    elif existing:
        api_key = existing["api_key"]
    else:
        api_key = ""

    default_model = str(
        payload.get("default_model")
        if "default_model" in payload
        else (existing["default_model"] if existing else "")
    ).strip()
    reasoner_model = str(
        payload.get("reasoner_model")
        if "reasoner_model" in payload
        else (existing["reasoner_model"] if existing else default_model)
    ).strip() or default_model

    auth_style = str(
        payload.get("auth_style")
        if "auth_style" in payload
        else (existing["auth_style"] if existing else "bearer")
    ).strip().lower()
    if auth_style not in VALID_AUTH_STYLES:
        auth_style = "both"

    cached = list(existing["cached_models"]) if existing else []
    if default_model and default_model not in cached:
        cached = sorted({*cached, default_model})

    cfg["providers"][pid] = _normalize_provider(
        pid,
        {
            "label": payload.get("label") if "label" in payload else (existing["label"] if existing else pid),
            "base_url": base_url,
            "api_key": api_key,
            "default_model": default_model,
            "reasoner_model": reasoner_model,
            "auth_style": auth_style,
            "force_ipv4": payload.get("force_ipv4") if "force_ipv4" in payload else (existing["force_ipv4"] if existing else True),
            "compact_io": payload.get("compact_io") if "compact_io" in payload else (existing["compact_io"] if existing else False),
            "show_all_models": payload.get("show_all_models") if "show_all_models" in payload else (existing["show_all_models"] if existing else True),
            "cached_models": cached,
            "tier_models": existing["tier_models"] if existing else _normalize_tier_models(None),
            "allowed_extra_models": existing["allowed_extra_models"] if existing else [],
        },
    )

    saved = save_config(cfg)
    return get_public_state(saved)


def delete_provider(provider_id: str) -> dict[str, Any]:
    cfg = load_config()
    pid = (provider_id or "").strip().lower()
    if pid not in cfg["providers"]:
        raise ValueError(f"Provider '{pid}' not found.")
    if len(cfg["providers"]) <= 1:
        raise ValueError("Cannot delete the last remaining provider.")
    del cfg["providers"][pid]
    if cfg["default_provider"] == pid:
        cfg["default_provider"] = next(iter(cfg["providers"]))
    saved = save_config(cfg)
    return get_public_state(saved)


def read_recent_log(tail_lines: int = 120) -> str:
    log_path = get_log_path()
    if not log_path.exists():
        return "(Chưa có log agent nào.)"
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        n = max(10, min(500, int(tail_lines)))
        return "\n".join(lines[-n:]) if lines else "(Log trống.)"
    except Exception as exc:  # noqa: BLE001
        return f"(Không đọc được log: {exc})"


def _make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        pass
    return ctx


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """Force IPv4 TCP connections to avoid intermittent IPv6 resets on CDNs."""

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


_KA_LOCK = threading.Lock()
_KA_IDLE_TTL_SECONDS = 50.0
_KA_POOL: dict[tuple[str, int, bool, bool], tuple[http.client.HTTPConnection, float]] = {}


def _close_conn_quiet(conn: http.client.HTTPConnection | None) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except OSError:
        pass


def _get_ka_conn(
    host: str,
    port: int,
    is_https: bool,
    force_ipv4: bool,
    timeout: int,
    ctx: ssl.SSLContext,
) -> http.client.HTTPConnection:
    key = (host, port, is_https, force_ipv4)
    now = time.monotonic()
    conn: http.client.HTTPConnection | None = None
    with _KA_LOCK:
        entry = _KA_POOL.pop(key, None)
    if entry is not None:
        cached_conn, last_used = entry
        if (now - last_used) <= _KA_IDLE_TTL_SECONDS:
            conn = cached_conn
        else:
            _close_conn_quiet(cached_conn)
    if conn is not None:
        conn.timeout = timeout
        if getattr(conn, "sock", None) is not None:
            try:
                conn.sock.settimeout(timeout)
            except OSError:
                _close_conn_quiet(conn)
                conn = None
    if conn is None:
        if is_https and force_ipv4:
            conn = _IPv4HTTPSConnection(host, port, timeout=timeout, context=ctx)
        elif is_https:
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
    return conn


def _put_ka_conn(
    host: str,
    port: int,
    is_https: bool,
    force_ipv4: bool,
    conn: http.client.HTTPConnection,
) -> None:
    key = (host, port, is_https, force_ipv4)
    with _KA_LOCK:
        old_entry = _KA_POOL.get(key)
        _KA_POOL[key] = (conn, time.monotonic())
    if old_entry is not None and old_entry[0] is not conn:
        _close_conn_quiet(old_entry[0])


def http_json_for_provider(
    provider_id: str,
    provider_cfg: dict[str, Any],
    path: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: int = 180,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    api_key = str(provider_cfg.get("api_key") or "").strip()
    if not api_key:
        raise ValueError(
            f"API key is not configured for provider '{provider_id}'. "
            "Open API Router panel and set the API key."
        )
    base_url = str(provider_cfg.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise ValueError(f"base_url is not configured for provider '{provider_id}'.")

    url = f"{base_url}{path}"
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    is_https = parsed.scheme == "https"
    port = parsed.port or (443 if is_https else 80)
    req_path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    data = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if payload is not None
        else None
    )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "api-router-mcp/3.0.0",
        "Connection": "keep-alive",
    }
    if str(provider_cfg.get("auth_style") or "both").lower() != "bearer":
        headers["x-api-key"] = api_key
    if data is not None:
        headers["Content-Type"] = "application/json"
    if isinstance(extra_headers, dict):
        for hk, hv in extra_headers.items():
            if hk and hv is not None and str(hv).strip():
                headers[str(hk)] = str(hv).strip()

    ctx = _make_ssl_context()
    force_ipv4 = bool(provider_cfg.get("force_ipv4", True))
    retryable_conn_errs = (
        http.client.RemoteDisconnected,
        http.client.BadStatusLine,
        BrokenPipeError,
        ConnectionResetError,
        ConnectionAbortedError,
    )

    last_err: Exception | None = None
    for attempt in range(2):
        conn: http.client.HTTPConnection | None = None
        try:
            conn = _get_ka_conn(host, port, is_https, force_ipv4, timeout, ctx)
            conn.request(method, req_path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            conn_hdr = str(resp.getheader("Connection") or "").lower()
            should_close = "close" in conn_hdr
            if resp.status >= 400:
                if should_close:
                    _close_conn_quiet(conn)
                else:
                    _put_ka_conn(host, port, is_https, force_ipv4, conn)
                body = raw.decode("utf-8", errors="replace")[:500]
                raise RuntimeError(f"API HTTP {resp.status}: {body}")
            if should_close:
                _close_conn_quiet(conn)
            else:
                _put_ka_conn(host, port, is_https, force_ipv4, conn)
            return json.loads(raw.decode("utf-8"))
        except RuntimeError:
            raise
        except retryable_conn_errs as exc:
            _close_conn_quiet(conn)
            last_err = exc
            if attempt == 0:
                continue
        except (urllib.error.URLError, OSError) as exc:
            _close_conn_quiet(conn)
            last_err = exc
            if is_https and force_ipv4 and attempt == 0:
                force_ipv4 = False
                continue
            break

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"API HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to reach API: {exc.reason}") from exc
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Failed to reach API: {last_err or exc}") from exc


def fetch_provider_models(provider_id: str | None = None, timeout: int = 20) -> tuple[str, list[str], int]:
    """Fetch live model IDs from provider /models and cache them in config.json."""
    cfg = load_config()
    pid, pcfg = resolve_provider(cfg, provider_id)
    res = http_json_for_provider(pid, pcfg, "/models", method="GET", timeout=timeout)
    raw_models = sorted(
        {
            str(m.get("id")).strip()
            for m in (res.get("data") or [])
            if isinstance(m, dict) and m.get("id")
        }
    )
    filtered = raw_models
    if not pcfg.get("show_all_models", True):
        ds_models = [m for m in raw_models if "deepseek" in m.lower()]
        if ds_models:
            filtered = ds_models

    if filtered:
        cfg["providers"][pid]["cached_models"] = filtered
        save_config(cfg)

    return pid, filtered, len(raw_models)
