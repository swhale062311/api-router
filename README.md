# API Router — Antigravity Plugin (v3.0.0)

Plugin **Antigravity** hợp nhất mọi API chuẩn OpenAI (OpenAI, DeepSeek, OpenRouter, hoặc bất kỳ endpoint tương thích OpenAI nào) vào **1 MCP Server duy nhất (`api-router_router`)** kèm **Native MCP App UI** và **Autonomous Agent Runtime**.

> **Sạch dữ liệu cá nhân:** Repo này không chứa API key, cấu hình cá nhân, đường dẫn máy riêng hay lịch sử phiên. Người dùng tự thêm provider và API key của mình ngay trong giao diện plugin sau khi cài.

## Tính năng chính
- **1 MCP Server thống nhất (`api-router_router`):** `router_status`, `router_chat`, `router_reasoner`, `router_agent`, `router_list_models`, `open_router`.
- **Native MCP App UI:** Mở trực tiếp trong sidebar **API Router** hoặc side pane `+` -> **API Router** để chọn provider, model, priority mode, quản lý API key (đã mask) và xem log.
- **4 Priority Modes:** `external_only`, `external_first`, `balanced`, `native_first`.
- **Hard Locks phía server:**
  - `allow_multi_provider=false`: khóa cứng đúng `default_provider`.
  - `single_model_only=true`: khóa cứng đúng `active_model`.
  - Hỗ trợ `tier_models` (`fast` / `standard` / `deep`) + allowlist `allowed_extra_models`.
- **Autonomous Agent Runtime (`server/agent_runtime.py`):**
  - Tool đọc/tìm/sửa file sandbox trong workspace, chạy lệnh PowerShell, `web_fetch`, và điều khiển trình duyệt Chrome qua Playwright (tùy chọn).
  - Context mặc định trần cao (`3_000_000` chars đầu vào, đọc file tối đa `2_000` dòng / `200_000` chars, terminal `100_000` chars).
  - **Tự động chia nhỏ output khi timeout (`call_completion_with_timeout_split`):** tự hạ dần `max_tokens` khi gặp timeout/`504`/`524`/`408` hoặc lỗi HTTP 400 `max_tokens`, và tự viết tiếp (`finish_reason == "length"`) tối đa 4 lượt.
  - **Tối ưu chi phí & KV Cache đa provider (`server/store.py`, `server/agent_runtime.py`):**
    - Pool kết nối HTTP/1.1 **keep-alive** theo host kèm idle TTL (`50s`), tự reconnect khi socket đóng/reset, gửi JSON compact deterministic (`separators=(",",":")`).
    - Định tuyến phiên (`prompt_cache_key` + header `x-session-id` / `x-prompt-cache-key`, tự fallback nếu provider từ chối).
    - Đặt phần hướng dẫn tĩnh lên đầu system prompt, đẩy `Workspace` / `tool groups` xuống cuối và đưa `extra_sys` theo lượt vào user turn khi nối session ấm để tránh phá KV prefix cache.
    - Theo dõi `prefix_fingerprint` trong session file và cảnh báo `[cache-warn]` nếu `model`/`thinking`/`tools`/`flags`/`sys` đổi giữa chừng.
    - Tự tắt thinking mode mặc định cho dòng `deepseek*flash*` trong `router_chat`/`router_agent` (bật lại qua `thinking_enabled=true` hoặc `reasoning_effort`, mặc định bật cho `router_reasoner`), tự fallback nếu HTTP 400/422 từ chối.
    - Hỗ trợ `cache_control: {"type": "ephemeral"}` cho model Claude qua gateway tương thích OpenAI (có fallback tự động).
    - Giữ nguyên `tools` với `tool_choice="none"` khi auto-continue (`finish_reason == "length"`) để giữ warm prefix cache.
    - Profile `dso-harness` cho `api.deepseek.com` (context trần 1M / `3_000_000` chars, `default_max_steps=50`, `max_output_tokens=65_536`, `MAX_SESSION_MESSAGES=400`, chạy liền mạch không compact sớm khi `auto_split_quests=false`), **spill policy** (`.agent_spill/` — chặn output terminal/web/snapshot/file khổng lồ làm phình history), **compaction không sửa ngược tool output cũ** (`prune_in_place=False`, ngưỡng `85%`, giữ lại `25%`), preset **Siêu Cache (≤ $1 / 100M)** 1-click trên UI, và telemetry đầy đủ (`cache_hit`, `cache_miss (%)`, `cache_write`, `reasoning_tokens`, `cost=$...`, `PEAK_2X`).
  - Hỗ trợ chế độ `compact_io` nếu bạn dùng provider giới hạn I/O thấp.

## Cài đặt cho người mới

### Yêu cầu
- **Python 3.10+** (có sẵn trong `PATH` với tên lệnh `python`).
- *(Tùy chọn)* **Node.js 18+** nếu bạn muốn chỉnh sửa và build lại UI trong `ui/src/`.
- *(Tùy chọn)* `pip install certifi` (giúp HTTPS ổn định hơn) và `pip install playwright` + `playwright install chromium` (nếu bật điều khiển trình duyệt).

### Các bước cài
1. Clone repo vào thư mục plugin của Antigravity:
   - **Windows (PowerShell):**
     ```powershell
     git clone https://github.com/swhale062311/api-router.git "$HOME\.gemini\config\plugins\api-router"
     ```
   - **macOS / Linux:**
     ```bash
     git clone https://github.com/swhale062311/api-router.git "$HOME/.gemini/config/plugins/api-router"
     ```
2. *(Nếu Python không nằm trong `PATH`)* sửa trường `"command"` trong `mcp_config.json` thành đường dẫn đầy đủ tới file thực thi Python của bạn (và sửa `timeoutSeconds` nếu cần).
3. Khởi động lại Antigravity (hoặc bật plugin **API Router** trong **Plugins Manager**).
4. Mở panel **API Router** (từ sidebar trái, nút `+` trên side pane, hoặc yêu cầu agent gọi `open_router`).
5. Trong mục **4. Quản lý Provider & API Key**, thêm/sửa provider với `Base URL`, `API Key`, `Model mặc định` của bạn rồi bấm **Lưu Provider** và **Test kết nối**.

## Biến môi trường tùy chọn
- `API_ROUTER_DEFAULT_WORKSPACE`: thư mục workspace mặc định cho `router_agent` (mặc định: `~/.gemini/antigravity/scratch`).
- `API_ROUTER_DATA_DIR`: thư mục lưu `config.json`, `sessions/`, `chrome-profile/`, `agent_last_run.log` (mặc định Antigravity tự truyền `${PLUGIN_DATA}`).

## Build lại UI (chỉ khi sửa `ui/src/`)
Repo đã build sẵn `ui/dist/app.html`, nên cài mới **không cần chạy Node.js**. Nếu sửa `ui/src/`:
```powershell
cd ui
npm install
npm run build
```

## Tách biệt Code & Dữ liệu
- **Code (`${PLUGIN_ROOT}`):** `plugin.json`, `mcp_config.json`, `rules/AGENTS.md`, `skills/`, `server/`, `ui/dist/app.html`.
- **Dữ liệu cá nhân (`${PLUGIN_DATA}`):** `config.json` (API keys, provider list, settings), `sessions/`, `chrome-profile/`, `agent_last_run.log`.
- Khi update plugin bằng `git pull`, dữ liệu cá nhân trong `${PLUGIN_DATA}` không bị ghi đè.

## Tùy biến phím tắt `@`
Bạn có thể tự chỉnh bảng shortcut trong `rules/AGENTS.md` theo đúng các `provider ID` bạn đặt trong giao diện **API Router**.

## License
MIT License — xem [LICENSE](LICENSE).
