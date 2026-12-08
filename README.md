# Gemini Web PC Bridge

[![CI Lint & Secret Gate](https://github.com/zjj1280637679-ship-it/gemini-web-pc-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/zjj1280637679-ship-it/gemini-web-pc-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-38bdf8.svg)](https://www.python.org/)
[![MCP Streamable-HTTP](https://img.shields.io/badge/MCP-2025--03--26_Streamable--HTTP-8b5cf6.svg)](https://modelcontextprotocol.io/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows_10%2F11-0284c7.svg)](#)

**English** | **[简体中文](./README.zh-CN.md)**

Turn **Gemini Web** (and any Streamable-HTTP MCP client) into a full-featured **Windows Computer-Use & Local Coding Agent** — **zero browser extensions**, **100% official MCP (`2025-03-26`)**, `.NET UIA` accessibility tree + WebP desktop vision, persistent PowerShell REPL, encoding-preserving block edits with atomic pre-write rollback, hot-switchable **A/B Dual Engine**, and auto-packaged `SKILL.md` zip bundles.

---

## Why Gemini Web PC Bridge?

Cloud AI sandboxes and web chat interfaces cannot directly see your Windows desktop, edit local repositories, or run local toolchains. Existing bridges typically force a brittle trade-off:
- **Browser-extension DOM injectors** break whenever web UI markup changes.
- **Pure CLI/coding bridges** lack Windows GUI perception (`.NET UIA` + DPI-bijective screen capture).
- **Pure screenshot computer-use servers** burn context tokens and round-trip latency on simple file searches or code edits.

`gemini-web-pc-bridge` resolves these tensions with a **hot-switchable, fallback-capable A/B Dual Engine** over standard HTTPS tunnels (`ngrok` static domains, Cloudflare Named Tunnels, Cloudflare Worker fixed relays, or Cloudflare Quick Tunnels):

| Capability Layer | Engine A (Always-On Deterministic Core) | Engine B (Hot-Switchable Micro-Transaction Core) |
| :--- | :--- | :--- |
| **Execution Model** | 14 static, schema-validated MCP primitives + single-RTT `Batch` | Sandboxed local Python micro-transaction (`Transaction`) with `pc.*` facade |
| **Round-Trips (RTT)** | 1 HTTP RTT per `Batch` pipeline | 1 HTTP RTT for multi-branch conditional loops & batch edits |
| **Safety & Fallback** | Pre-write snapshot ring (`Rollback`) + BOM/CRLF preservation | `auto_rollback=True` restores every touched file on exception; instant live fallback to Engine A without tunnel restart |
| **Wire Efficiency** | HTTP Keep-Alive + GZip (`>500 B`) + lossless line-boundary pagination | Structured summary output keeping large intermediates out of LLM context |

---

## Key Features

- **Zero-Extension Official MCP (`2025-03-26`)**: Standard `/mcp` Streamable-HTTP JSON-RPC 2.0 endpoint with session management, GZip compression, and constant-time Bearer authentication.
- **Hot-Switchable A/B Dual System**: Toggle Engine B (`Transaction`) live in the dark-mode Tkinter viewer (`launcher_ui.py`) or `config.json` with zero tunnel downtime. If Engine B is disabled or raises an exception, `auto_rollback` restores disk state and the agent seamlessly falls back to Engine A primitives.
- **Lossless Code & File Primitives**:
  - `FileSearch`: Regex/literal ripgrep-style search with glob filtering and context lines.
  - `FileRead`: Lossless line-boundary pagination (`next_line`) that never splits multibyte UTF-8 characters.
  - `FileEdit` & `FileWrite`: Exact block replacement automatically preserving `UTF-8`, `UTF-8-SIG` (BOM), or `GBK` encodings and `CRLF`/`LF` line endings, backed by `.bridge_history/` transaction snapshots (`Rollback`).
- **Persistent PowerShell REPL & Async Tasks**: `Shell` maintains working directory and session variables across calls, with async background job management (`ShellTask`, `ShellTaskKill`, `ShellReset`).
- **DPI-Bijective Windows Vision & `.NET UIA`**:
  - `Observe`: Captures active windows or target-cropped regions (`crop_to_target=True`) in WebP/JPEG/PNG alongside a filtered `.NET UI Automation` tree (`interactive_only=True`) and exact `origin` / `scale` physical coordinate bijection.
  - `Act`: Semantic UIA clicking (`click_uia`, `wait_uia`), window focus/wait, mouse, keyboard, and clipboard operations with `ui_delta` post-action verification.
- **One-Click `windows-pc-bridge-skill.zip` Sync**: `bridge_daemon.py` automatically packages `SKILL.md`, `scripts/pc_bridge.py`, and your active endpoint credentials into a ready-to-upload Gemini Skill zip whenever the tunnel goes online or the token rotates.

---

## Quickstart

### 1. Install Dependencies

Requires **Windows 10/11** and **Python 3.10+**:

```powershell
git clone https://github.com/zjj1280637679-ship-it/gemini-web-pc-bridge.git
cd gemini-web-pc-bridge
pip install -r requirements.txt
```

Make sure at least one tunnel binary is available in your `PATH`:
- **Recommended (Fixed URL, direct `/mcp`)**: [`ngrok`](https://ngrok.com/) with a free static domain (`ngrok config add-authtoken <YOUR_NGROK_TOKEN>`).
- **Alternative**: [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) for Named Tunnels, Quick Tunnels, or Worker Fixed Relays.

### 2. Configure & Launch

Copy `config.example.json` to `config.json` (or launch the GUI directly — a 256-bit `PC_TOKEN` is generated automatically on first run):

```powershell
Copy-Item config.example.json config.json
python launcher_ui.py
```

Or start headlessly from PowerShell:

```powershell
# Using your ngrok static domain configured in config.json
.\start.ps1 -Mode ngrok

# Or using a zero-config Cloudflare Quick Tunnel
.\start.ps1 -Mode quick

# Stop background daemon & tunnel cleanly
.\start.ps1 -Stop
```

### 3. Connect Gemini Web

1. In `Gemini Web PC Bridge` (`launcher_ui.py`), click **启动后台守护** (Start Daemon).
2. Click **刷新并打开 Skill.zip** to locate the auto-generated `windows-pc-bridge-skill.zip` (or copy `WIN_MCP_URL` + `WIN_MCP_KEY`).
3. Import `windows-pc-bridge-skill.zip` into Gemini Skills (or connect any MCP client to `https://<your-domain>/mcp` with header `Authorization: Bearer <PC_TOKEN>`).

---

## MCP Tool Matrix (15 Tools)

| Category | Tools | Highlights |
| :--- | :--- | :--- |
| **File & Code** | `FileSearch`, `FileRead`, `FileEdit`, `FileWrite`, `Rollback` | Encoding & BOM/CRLF preservation, lossless `next_line` pagination, atomic snapshot undo |
| **Terminal** | `Shell`, `ShellTask`, `ShellTaskKill`, `ShellReset` | Persistent PowerShell REPL state + non-blocking background job polling |
| **Desktop & UIA** | `Observe`, `Act` | Target-cropped WebP captures, `.NET UIA` control tree, physical coordinate bijection, `ui_delta` |
| **Orchestration** | `Batch`, `Transaction` *(Engine B, optional)* | Single-RTT pipeline execution + conditional Python micro-transactions with `auto_rollback` |
| **Diagnostics** | `Info`, `ControlStatus` | Live `engine_mode` inspection, screen DPI geometry, control lock release |

---

## Security Architecture

- **Loopback-Only Binding**: `server.py` binds exclusively to `127.0.0.1` (`localhost`); external traffic reaches it only through your TLS-terminated tunnel.
- **256-Bit Bearer Token + Constant-Time Verification**: Auto-generated via `secrets.token_urlsafe(32)` and verified with `secrets.compare_digest`. One-click token rotation in `launcher_ui.py` immediately invalidates old tokens and rebuilds `windows-pc-bridge-skill.zip`.
- **Zero Credential Tracking**: `config.json`, `runtime.json`, `skill_template/assets/endpoint.json`, `.bridge_history/`, and `windows-pc-bridge-skill.zip` are strictly git-ignored. Never commit those files to version control.
- **Environment Isolation**: `BRIDGE_TOKEN` is stripped from child tunnel processes (`ngrok` / `cloudflared`) so tunnel logs and sub-environments cannot leak your MCP token.

---

## Benchmark Arena

Run the included unsaturated First-Principles Bridge Capability Index (`BCI`) benchmark locally against your running server:

```powershell
python bench_arena.py
```

Evaluates 4 orthogonal axes: **Wire & Transport Efficiency** (GZip ratio), **Pagination & Code Edit Fidelity** (multibyte prime-chunk `1021 B` lossless assembly + UTF-8 BOM/CRLF preservation + rollback), **Multi-Step RTT Latency** (`Batch` & `Transaction`), and **Visual Perception & Coordinate Bijection**.

---

## Repository Layout

```text
gemini-web-pc-bridge/
├── server.py               # FastAPI Streamable-HTTP /mcp server & A/B orchestration routes
├── win_runtime.py          # 64-bit Win32 ctypes ABI, DPI/clipboard & persistent PowerShell + .NET UIA REPL
├── tx_snapshot.py          # Atomic pre-write file snapshot ring & Rollback manager (.bridge_history/)
├── mcp_schemas.py          # Official MCP 2025-03-26 JSON-RPC tool schemas (System A + System B)
├── bridge_config.py        # Loopback config loader, constant-time Bearer token auth & UTF-8 output trimmer
├── bridge_daemon.py        # Single-instance mutex supervisor, tunnel watchdog & auto Skill.zip packager
├── launcher_ui.py          # Dark-mode Tkinter desktop control panel with live A/B engine toggle
├── start.ps1               # Headless PowerShell launcher & status poller
├── bench_arena.py          # First-Principles Bridge Capability Index (BCI) benchmark suite
├── scripts/ci_guard.py     # Zero-secret, PII & MCP schema CI gate (also scans git history)
├── .github/workflows/      # GitHub Actions CI (pyflakes + ci_guard + Gitleaks + Windows smoke)
├── config.example.json     # Sanitized configuration template
└── skill_template/         # Template auto-packaged into windows-pc-bridge-skill.zip
    ├── SKILL.md
    ├── assets/endpoint.example.json
    └── scripts/pc_bridge.py
```

## License

Released under the [MIT License](./LICENSE).
