from __future__ import annotations
from typing import Any

MCP_TOOLS_SYSTEM_A: list[dict[str, Any]] = [
    {
        "name": "ControlStatus",
        "description": "Check bridge connectivity, active engine_mode ('dual_ab' or 'strict_a'), screen geometry, current REPL cwd, and optional session release.",
        "inputSchema": {"type": "object", "properties": {"release": {"type": "boolean", "default": False}}},
    },
    {
        "name": "Info",
        "description": "Get OS, Python, engine_mode ('dual_ab' vs 'strict_a'), current REPL cwd, primary & virtual screen geometry, and REPL PID.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "FileRead",
        "description": "[System A] Read a local text file from start_line forward (100% lossless whole-line boundary pagination via next_line) or binary file as base64. Relative paths follow REPL cwd.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
                "base64": {"type": "boolean", "default": False},
                "max_output_bytes": {"type": "integer"},
                "encoding": {"type": "string", "default": "utf-8"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "FileEdit",
        "description": "[System A] Surgical exact-match code/text replacement preserving encoding (auto UTF-8/BOM/GBK) and CRLF/LF line endings, with automatic pre-write snapshot for Rollback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string", "description": "Single-block shorthand old text to replace."},
                "new_text": {"type": "string", "description": "Single-block shorthand replacement text."},
                "replace_all": {"type": "boolean", "default": False},
                "edits": {
                    "type": "array",
                    "description": "Multi-block atomic edits applied sequentially.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "old_text": {"type": "string"},
                            "new_text": {"type": "string"},
                            "replace_all": {"type": "boolean", "default": False},
                        },
                        "required": ["old_text", "new_text"],
                    },
                },
                "encoding": {"type": "string", "default": "auto"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "FileWrite",
        "description": "[System A] Write or append text or base64 binary data to a local file, recording a pre-write snapshot tx_id for Rollback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "base64": {"type": "string"},
                "append": {"type": "boolean", "default": False},
                "encoding": {"type": "string", "default": "utf-8"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "FileSearch",
        "description": "[System A] Fast in-process regex/literal content grep or filename glob search (leave pattern empty to list matching files).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "default": "", "description": "Regex or literal text to search (empty = filename search only)."},
                "path": {"type": "string", "default": "."},
                "glob": {"type": "string", "default": "*", "description": "Comma-separated filename globs, e.g. '*.py,*.md'."},
                "regex": {"type": "boolean", "default": True},
                "case_sensitive": {"type": "boolean", "default": False},
                "context_lines": {"type": "integer", "default": 0},
                "max_results": {"type": "integer", "default": 80},
            },
        },
    },
    {
        "name": "Rollback",
        "description": "[System A/B Safety] Undo a committed FileEdit/FileWrite/Batch/Transaction by restoring snapshotted files (action: 'undo' | 'list' | 'clear').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["undo", "list", "clear"], "default": "undo"},
                "tx_id": {"type": "string", "description": "Optional specific tx_id to undo (defaults to most recent)."},
            },
        },
    },
    {
        "name": "Observe",
        "description": "[System A] Atomically capture foreground/visible windows, .NET UIA tree with physical (cx, cy) centers, and screenshot (jpeg/png/webp) with origin/scale mapping.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hwnd": {"type": "integer"},
                "title_contains": {"type": "string"},
                "include_windows": {"type": "boolean", "default": True},
                "include_uia": {"type": "boolean", "default": True},
                "include_screenshot": {"type": "boolean", "default": True},
                "crop_to_target": {"type": "boolean", "default": False},
                "interactive_only": {"type": "boolean", "default": False},
                "bbox": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                "max_depth": {"type": "integer", "default": 4},
                "max_nodes": {"type": "integer", "default": 120},
                "max_width": {"type": "integer", "default": 1440},
                "format": {"type": "string", "enum": ["jpeg", "png", "webp"], "default": "jpeg"},
                "quality": {"type": "integer", "default": 80},
            },
        },
    },
    {
        "name": "Act",
        "description": "[System A] Perform a desktop UI action: focus, wait_window, click_uia / wait_uia, mouse, keyboard, clipboard_get, clipboard_set, or sleep (returns ui_delta on input actions).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["focus", "wait_window", "wait_uia", "click_uia", "mouse", "keyboard", "clipboard_get", "clipboard_set", "sleep"],
                },
                "hwnd": {"type": "integer"},
                "title_contains": {"type": "string"},
                "name_contains": {"type": "string"},
                "automation_id": {"type": "string"},
                "control_type": {"type": "string"},
                "index": {"type": "integer", "default": 0},
                "max_depth": {"type": "integer", "default": 5},
                "max_nodes": {"type": "integer", "default": 200},
                "action": {"type": "string", "enum": ["move", "click", "double_click", "right_click", "drag", "wheel"]},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "to_x": {"type": "integer"},
                "to_y": {"type": "integer"},
                "delta": {"type": "integer"},
                "text": {"type": "string"},
                "hotkey": {"type": "string"},
                "seconds": {"type": "number", "default": 1.0},
                "timeout_sec": {"type": "number", "default": 10.0},
                "poll_interval_sec": {"type": "number", "default": 0.25},
            },
            "required": ["op"],
        },
    },
    {
        "name": "Shell",
        "description": "[System A] Execute a PowerShell command in the persistent REPL (preserves cwd, variables, env) or as an async background task.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "mode": {"type": "string", "enum": ["repl", "async"], "default": "repl"},
                "cwd": {"type": "string"},
                "timeout_sec": {"type": "integer"},
                "max_output_bytes": {"type": "integer"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "ShellTask",
        "description": "[System A] Poll status and output of an async background task by task_id.",
        "inputSchema": {"type": "object", "properties": {"task_id": {"type": "string"}, "max_output_bytes": {"type": "integer"}}, "required": ["task_id"]},
    },
    {
        "name": "ShellTaskKill",
        "description": "[System A] Terminate a running async background task process tree.",
        "inputSchema": {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
    },
    {
        "name": "ShellReset",
        "description": "[System A] Restart the persistent PowerShell REPL cleanly.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "Batch",
        "description": "[System A] Deterministic linear multi-step execution in 1 HTTP round-trip with optional auto_rollback on error and automatic ui_delta summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {"type": "string"},
                            "args": {"type": "object"},
                            "action": {"type": "string"},
                            "params": {"type": "object"},
                        },
                    },
                },
                "continue_on_error": {"type": "boolean", "default": False},
                "auto_rollback": {"type": "boolean", "default": False},
            },
            "required": ["steps"],
        },
    },
]

MCP_TOOL_SYSTEM_B: dict[str, Any] = {
    "name": "Transaction",
    "description": "[System B · Optional Micro-Transaction] Run a compact Python control-flow snippet locally at 0.1ms memory speed using `pc` (pc.read_text, pc.edit, pc.write, pc.search, pc.shell, pc.observe, pc.click_uia, pc.focus, pc.keyboard, pc.ensure, pc.emit) and `args` dict. Automatically snapshots & rolls back all touched files on error/assertion failure (auto_rollback=true). Fall back to System A tools if disabled or aborted.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": "Compact Python snippet (no imports needed; assign output to `result` or call `pc.emit(val)`). Put large text blocks in `args`.",
            },
            "args": {"type": "object", "description": "Structured input dictionary accessible as `args` inside `code`."},
            "timeout_sec": {"type": "number", "default": 25.0},
            "auto_rollback": {"type": "boolean", "default": True},
        },
        "required": ["code"],
    },
}
