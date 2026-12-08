#!/usr/bin/env python3
"""Standard Streamable-HTTP MCP client v2.2 with Keep-Alive, GZip decompression, WebP, Worker /_resolve, and single-roundtrip Batch."""
from __future__ import annotations

import argparse
import base64
import binascii
from datetime import datetime
import gzip
import http.client
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse

GOOGLE_AGENT_UA = (
    "Mozilla/5.0 (compatible; Google-Agent; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
)
RETRY_HTTP = frozenset({502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 530})


def load_defaults(explicit_cfg: str | None = None) -> tuple[str, str]:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = ([explicit_cfg] if explicit_cfg else []) + [
        os.path.join(root, "assets", "endpoint.json"),
        "assets/endpoint.json",
        "endpoint.json",
    ]
    url, key = "", ""
    for path in candidates:
        if not path:
            continue
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                url = url or str(data.get("mcp_url") or data.get("pc_url") or "").strip()
                key = key or str(data.get("auth_key") or data.get("pc_token") or "").strip()
        except (OSError, ValueError):
            pass
        if url and key:
            break
    return url, key


def normalize_mcp_url(raw_url: str) -> str:
    url = raw_url.strip().rstrip("/")
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if not url.endswith("/mcp"):
        url = url + "/mcp"
    return url


def parse_sse_or_json(raw: str, expected_id: int | None = None) -> dict | None:
    text = raw.strip()
    if not text:
        return None
    if text.startswith("{") or text.startswith("["):
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {"data": obj}
    fallback = None
    for block in re.split(r"\r?\n\r?\n", text):
        data_lines = [ln[5:].lstrip() for ln in block.splitlines() if ln.startswith("data:")]
        if not data_lines:
            continue
        payload = "\n".join(data_lines).strip()
        if not payload:
            continue
        try:
            msg = json.loads(payload)
        except ValueError:
            continue
        if isinstance(msg, dict):
            if expected_id is not None and msg.get("id") == expected_id:
                return msg
            if "id" in msg or "result" in msg or "error" in msg:
                fallback = msg
    return fallback


class MCPHTTPError(Exception):
    def __init__(self, code: int, reason: str, body: str) -> None:
        super().__init__(f"HTTP {code}: {reason}")
        self.code = code
        self.reason = reason
        self.body = body


class MCPClient:
    """Keep-Alive + GZip Streamable-HTTP MCP client with Cloudflare Worker /_resolve discovery."""

    def __init__(self, mcp_url: str, auth_key: str, timeout: int = 65, retries: int = 2) -> None:
        self.raw_url = mcp_url.strip().rstrip("/")
        self.mcp_url = normalize_mcp_url(mcp_url)
        self.auth_key = auth_key.strip()
        self.timeout = max(1, int(timeout))
        self.retries = max(0, int(retries))
        self._next_id = 1
        self.connected = False
        self.server_info: dict = {}
        self._conn: http.client.HTTPConnection | None = None
        self._conn_origin: tuple[str, str, int] | None = None
        self._ssl_ctx = ssl.create_default_context()
        self.headers = {
            "User-Agent": GOOGLE_AGENT_UA,
            "Authorization": f"Bearer {self.auth_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
            "ngrok-skip-browser-warning": "true",
        }

    def _alloc_id(self) -> int:
        rid = self._next_id
        self._next_id += 1
        return rid

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
            self._conn_origin = None

    def _get_conn(self, target_url: str) -> tuple[http.client.HTTPConnection, str]:
        parsed = urllib.parse.urlsplit(target_url)
        scheme = (parsed.scheme or "https").lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        origin = (scheme, host, port)
        if self._conn is None or self._conn_origin != origin:
            self.close()
            if scheme == "https":
                self._conn = http.client.HTTPSConnection(host, port, timeout=self.timeout, context=self._ssl_ctx)
            else:
                self._conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
            self._conn_origin = origin
        return self._conn, path

    def _raw_request(self, method: str, target_url: str, body_bytes: bytes | None, extra_headers: dict | None = None) -> tuple[int, str, dict[str, str], str, int]:
        hdrs = dict(self.headers)
        if extra_headers:
            hdrs.update(extra_headers)
        if body_bytes is None:
            hdrs.pop("Content-Type", None)
        else:
            hdrs["Content-Length"] = str(len(body_bytes))
        for sock_try in range(2):
            conn, path = self._get_conn(target_url)
            try:
                conn.request(method, path, body=body_bytes, headers=hdrs)
                resp = conn.getresponse()
                raw_bytes = resp.read()
                wire_len = len(raw_bytes)
                resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                if "gzip" in resp_hdrs.get("content-encoding", "").lower() and raw_bytes:
                    raw_bytes = gzip.decompress(raw_bytes)
                raw = raw_bytes.decode("utf-8", errors="replace")
                if resp_hdrs.get("connection", "").lower() == "close":
                    self.close()
                return resp.status, resp.reason, resp_hdrs, raw, wire_len
            except (http.client.RemoteDisconnected, http.client.CannotSendRequest, http.client.ResponseNotReady, ConnectionResetError, BrokenPipeError):
                self.close()
                if sock_try == 1:
                    raise
            except Exception:
                self.close()
                raise
        raise RuntimeError("Unreachable")

    def _try_resolve_worker(self) -> bool:
        base = self.raw_url
        if not base.startswith(("http://", "https://")):
            base = "https://" + base
        if base.endswith("/mcp"):
            base = base[:-4]
        status, reason, _, raw, _ = self._raw_request("GET", f"{base}/_resolve", None, {"Accept": "application/json"})
        if status >= 400:
            raise MCPHTTPError(status, reason, raw[:500])
        data = json.loads(raw) if raw.strip() else {}
        target = str(data.get("target") or data.get("url") or data.get("mcp_url") or "").strip()
        if not target:
            return False
        self.close()
        self.mcp_url = normalize_mcp_url(target)
        return True

    def _post(self, payload: dict, expected_id: int | None = None, retryable: bool = False) -> dict | None:
        data = json.dumps(payload).encode("utf-8")
        attempts = (self.retries + 1) if retryable else 1
        for i in range(attempts):
            try:
                status, reason, resp_hdrs, raw, wire_len = self._raw_request("POST", self.mcp_url, data)
                if status == 404 and "/_resolve" in raw and self._try_resolve_worker():
                    status, reason, resp_hdrs, raw, wire_len = self._raw_request("POST", self.mcp_url, data)
                if status >= 400:
                    err = MCPHTTPError(status, reason, raw[:500])
                    if not (retryable and i + 1 < attempts and status in RETRY_HTTP):
                        raise err
                else:
                    sid = resp_hdrs.get("mcp-session-id")
                    if sid:
                        self.headers["mcp-session-id"] = sid
                    parsed = parse_sse_or_json(raw, expected_id=expected_id)
                    if isinstance(parsed, dict):
                        parsed["_wire_bytes"] = wire_len
                    return parsed
            except MCPHTTPError:
                if not (retryable and i + 1 < attempts):
                    raise
            except (OSError, TimeoutError, socket.timeout, http.client.HTTPException):
                self.close()
                if not (retryable and i + 1 < attempts):
                    raise
            time.sleep(min(0.5 * (2 ** i), 6.0))
        return None

    def connect(self) -> dict:
        if ".workers.dev" in self.raw_url and not self.raw_url.endswith("/mcp"):
            try:
                self._try_resolve_worker()
            except MCPHTTPError as e:
                if e.code != 404:
                    raise
        rid = self._alloc_id()
        res = self._post(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "windows-pc-bridge-skill", "version": "2.2.0"},
                },
            },
            expected_id=rid,
            retryable=True,
        ) or {}
        self.server_info = res.get("result", {}).get("serverInfo", {})
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Exception:
            pass
        self.connected = True
        return res

    def list_tools(self) -> dict:
        rid = self._alloc_id()
        return self._post({"jsonrpc": "2.0", "id": rid, "method": "tools/list", "params": {}}, expected_id=rid, retryable=True) or {}

    def call_tool(self, name: str, arguments: dict, retryable: bool = False) -> dict:
        rid = self._alloc_id()
        return (
            self._post(
                {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                expected_id=rid,
                retryable=retryable,
            )
            or {}
        )

    def safe_release(self) -> bool:
        if not self.connected:
            return False
        try:
            self.call_tool("ControlStatus", {"release": True})
            return True
        except Exception:
            return False


WindowsMCPClient = MCPClient


def extract_and_save_images(result_obj: dict, out_dir: str, step_tag: str = "s0") -> list[str]:
    saved: list[str] = []
    items = result_obj.get("result", {}).get("content", [])
    if not isinstance(items, list):
        return saved
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    for idx, item in enumerate(items):
        if isinstance(item, dict) and item.get("type") == "image" and isinstance(item.get("data"), str) and item["data"]:
            try:
                raw = base64.b64decode("".join(item["data"].split()), validate=True)
            except (ValueError, binascii.Error):
                continue
            os.makedirs(out_dir, exist_ok=True)
            mime = str(item.get("mimeType", "image/png")).lower()
            ext = "webp" if "webp" in mime else ("jpg" if ("jpeg" in mime or "jpg" in mime) else "png")
            out_path = os.path.join(out_dir, f"capture_{ts}_{step_tag}_{idx}.{ext}")
            with open(out_path, "wb") as f:
                f.write(raw)
            item["data"] = f"<saved to {out_path}>"
            saved.append(out_path)
    return saved


def read_json_input(file_arg: str | None, inline: str, expect: type, label: str):
    try:
        if file_arg is not None and file_arg != "-":
            with open(file_arg, "r", encoding="utf-8-sig") as f:
                raw = f.read()
        else:
            raw = sys.stdin.read().lstrip("\ufeff") if file_arg == "-" else inline
        obj = json.loads(raw)
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": f"Invalid {label}: {exc}"}, ensure_ascii=False))
        sys.exit(2)
    if not isinstance(obj, expect):
        print(json.dumps({"ok": False, "error": f"{label} must be a JSON {'object' if expect is dict else 'array'}"}, ensure_ascii=False))
        sys.exit(2)
    return obj


def emit(obj: object, out_dir: str, limit: int) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if limit > 0 and len(text) > limit:
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"response_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]}.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        summary: dict[str, object] = {"truncated": True, "saved_response_path": path, "total_chars": len(text)}
        if isinstance(obj, dict):
            for k in ("connected", "tool", "saved_images", "all_saved_images", "batch_completed_steps", "completed_steps", "total_steps", "all_ok"):
                if k in obj:
                    summary[k] = obj[k]
        text = json.dumps(summary, ensure_ascii=False, indent=2)
    print(text)


def is_tool_error(res: dict) -> bool:
    return "error" in res or bool(res.get("result", {}).get("isError", False))


def main() -> None:
    def_url, def_key = load_defaults()
    p = argparse.ArgumentParser(description="Call a remote Streamable-HTTP MCP server with Keep-Alive and GZip.")
    p.add_argument("--url", default=(os.environ.get("WIN_MCP_URL") or os.environ.get("PC_BRIDGE_URL") or "").strip() or def_url)
    p.add_argument("--key", "--token", dest="key", default=(os.environ.get("WIN_MCP_KEY") or os.environ.get("PC_BRIDGE_TOKEN") or "").strip() or def_key)
    p.add_argument("--action", choices=["ping", "tools", "call", "batch"], default="ping")
    p.add_argument("--tool", help="Tool name for --action=call")
    p.add_argument("--params", "--args", dest="params", default="{}")
    p.add_argument("--params-file", help="JSON file or '-' for stdin")
    p.add_argument("--steps", default="[]")
    p.add_argument("--steps-file", help="JSON file or '-' for stdin")
    p.add_argument("--continue-on-error", action="store_true")
    p.add_argument("--release", action="store_true")
    p.add_argument("--full-schema", action="store_true")
    p.add_argument("--out-dir", default="./mcp_captures")
    p.add_argument("--timeout", type=int, default=65)
    p.add_argument("--retries", type=int, default=2)
    p.add_argument("--max-stdout-chars", type=int, default=32768)
    ns = p.parse_args()

    if not (ns.url or "").strip() or not (ns.key or "").strip():
        print(json.dumps({"ok": False, "error": "Missing --url/WIN_MCP_URL or --key/WIN_MCP_KEY"}, ensure_ascii=False))
        sys.exit(2)

    client = MCPClient(ns.url, ns.key, timeout=ns.timeout, retries=ns.retries)
    try:
        init_info = client.connect()
        if ns.action == "ping":
            srv = init_info.get("result", {}).get("serverInfo", {})
            status = client.call_tool("ControlStatus", {"release": False}, retryable=True)
            emit({"connected": True, "endpoint": client.mcp_url, "server": srv, "control_status": status.get("result")}, ns.out_dir, ns.max_stdout_chars)
        elif ns.action == "tools":
            res = client.list_tools()
            tools = res.get("result", {}).get("tools", [])
            if ns.full_schema:
                out = {"tools": [{"name": t.get("name"), "description": t.get("description", ""), "inputSchema": t.get("inputSchema", {})} for t in tools]}
            else:
                out = {"tools": [{"name": t.get("name"), "description": t.get("description", ""), "params": list((t.get("inputSchema", {}).get("properties") or {}).keys())} for t in tools]}
            emit(out, ns.out_dir, ns.max_stdout_chars)
        elif ns.action == "call":
            if not ns.tool:
                print(json.dumps({"ok": False, "error": "--tool is required for --action=call"}))
                sys.exit(2)
            args = read_json_input(ns.params_file, ns.params, dict, "--params")
            retryable = ns.tool in ("Info", "ControlStatus", "Observe", "FileRead", "ShellTask")
            res = client.call_tool(ns.tool, args, retryable=retryable)
            saved = extract_and_save_images(res, ns.out_dir, step_tag="s1")
            emit({"tool": ns.tool, "saved_images": saved, "response": res}, ns.out_dir, ns.max_stdout_chars)
        else:
            steps = read_json_input(ns.steps_file, ns.steps, list, "--steps")
            srv_name = str(client.server_info.get("name") or "")
            srv_ver = str(client.server_info.get("version") or "")
            if srv_name == "gemini-pc-bridge-mcp" and srv_ver >= "2.1":
                res = client.call_tool("Batch", {"steps": steps, "continue_on_error": ns.continue_on_error})
                saved = extract_and_save_images(res, ns.out_dir, step_tag="batch")
                if not is_tool_error(res):
                    txt = (res.get("result", {}).get("content") or [{}])[0].get("text", "{}")
                    try:
                        parsed = json.loads(txt)
                    except ValueError:
                        parsed = {"raw": txt}
                    emit(
                        {
                            "mode": "server_batch",
                            "batch_completed_steps": parsed.get("completed_steps", len(steps)),
                            "total_steps": parsed.get("total_steps", len(steps)),
                            "all_ok": parsed.get("all_ok", True),
                            "all_saved_images": saved,
                            "results": parsed.get("results", parsed),
                        },
                        ns.out_dir,
                        ns.max_stdout_chars,
                    )
                    return
            results, all_saved = [], []
            for i, step in enumerate(steps, 1):
                tname = step.get("tool") or step.get("action")
                targs = step.get("args") if "args" in step else step.get("params", {})
                res = client.call_tool(str(tname), targs if isinstance(targs, dict) else {})
                saved = extract_and_save_images(res, ns.out_dir, step_tag=f"s{i}")
                all_saved.extend(saved)
                err = is_tool_error(res)
                results.append({"step": i, "tool": tname, "is_error": err, "saved_images": saved, "response": res})
                if err and not ns.continue_on_error:
                    break
            emit({"mode": "client_keepalive", "batch_completed_steps": len(results), "total_steps": len(steps), "all_saved_images": all_saved, "results": results}, ns.out_dir, ns.max_stdout_chars)
    except MCPHTTPError as e:
        emit({"connected": 400 <= e.code < 500, "http_error": e.code, "reason": e.reason, "body": e.body}, ns.out_dir, ns.max_stdout_chars)
        sys.exit(1)
    except Exception as e:
        emit({"connected": False, "error": repr(e)}, ns.out_dir, ns.max_stdout_chars)
        sys.exit(1)
    finally:
        if ns.release and client.connected:
            client.safe_release()
        client.close()


if __name__ == "__main__":
    main()
