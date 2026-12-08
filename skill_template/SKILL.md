---
name: windows-pc-bridge
description: 通过标准 MCP Streamable-HTTP 加密隧道与 Bearer 密钥连接用户本地 Windows 桌面协作服务（gemini-pc-bridge-mcp）。当用户要求在电脑上检索或编辑文件、运行命令、查看桌面状态、辅助操作软件界面、测试本地隧道是否在线，或更新连接地址与密钥时使用。
---

# windows-pc-bridge (v2.3)

通过标准 MCP Streamable-HTTP（`/mcp`，内置 HTTP Keep-Alive 与 GZip 压缩）连接用户本地运行的 `gemini-pc-bridge-mcp` v2.3 服务。基础确定性工具常驻可用；若需确认服务端是否启用了可选的高阶本地事务工具，可运行 `--action tools` 动态查看（若高阶工具未启用或中止回滚，立即平滑回退至基础静态工具）。

## Quickstart

1. **落盘并保留 `scripts/` 与 `assets/` 同级目录**
   读取 `scripts/pc_bridge.py` 与 `assets/endpoint.json`（临时覆盖用 `WIN_MCP_URL` / `WIN_MCP_KEY` 或 `--url` / `--key`）。

2. **精确文件操作与单次服务端 `Batch`**
   ```bash
   python3 scripts/pc_bridge.py --action call --tool FileSearch --params '{"pattern": "class ", "glob": "*.py"}'
   python3 scripts/pc_bridge.py --action call --tool FileEdit --params '{"path": "main.py", "old_text": "v = 1", "new_text": "v = 2"}'
   cat <<'EOF' | python3 scripts/pc_bridge.py --action batch --steps-file -
   [
     {"tool": "Act", "args": {"op": "focus", "title_contains": "记事本"}},
     {"tool": "Observe", "args": {"title_contains": "记事本", "crop_to_target": true, "format": "webp", "max_width": 960}}
   ]
   EOF
   ```

3. **写前快照回滚（`Rollback`）**
   ```bash
   python3 scripts/pc_bridge.py --action call --tool Rollback --params '{"action": "undo"}'
   ```

## Core Tools Cheat Sheet (`*` 必填)

- **`FileSearch`**：`pattern`（留空则按 `glob` 列文件名）, `path` (`"."`), `glob` (`"*"`), `regex` (`true`), `case_sensitive` (`false`), `context_lines` (`0`), `max_results` (`80`)
- **`FileEdit`**：`path*`, `old_text` + `new_text`（或 `edits` 数组）, `replace_all` (`false`), `encoding` (`"auto"`, 自动保留 UTF-8/BOM/GBK 与 CRLF/LF 并生成快照 `tx_id`)
- **`FileRead` / `FileWrite` / `Rollback`**：无损整行分页读取、文件写入与一键快照回滚（`undo` | `list` | `clear`）
- **`Shell` / `ShellTask` / `ShellTaskKill` / `ShellReset`**：持久化 PowerShell REPL 与异步任务管理
- **`Observe` / `Act` / `Batch`**：支持 `crop_to_target`、`interactive_only`、`webp`、`click_uia` / `wait_uia`、`ui_delta` 窗口变化摘要与单次往返批量执行

## Gotchas

- **终端与代码原语优先**：文件搜索与块编辑优先用 `FileSearch` + `FileEdit`，不要走慢速 GUI。
- **坐标双射**：UIA `(cx, cy)` 已是物理坐标；无 UIA 自绘画面按 `screen_x = round(origin[0] + img_x * scale[0])`, `screen_y = round(origin[1] + img_y * scale[1])` 换算。
- **高危确认**：删除重要文件、修改系统设置或停止用户工作进程前必须先向用户确认。
