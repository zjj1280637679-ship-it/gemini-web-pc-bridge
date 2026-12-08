from __future__ import annotations

import atexit, base64, binascii, ctypes, fnmatch, io, json, math, ntpath, os, platform, re, shutil, subprocess, tempfile, time, uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from PIL import Image, ImageGrab
from pydantic import BaseModel, Field, ValidationError

from bridge_config import (
    HISTORY_DIR,
    _INTERACTIVE_TYPES,
    _SEARCH_SKIP_DIRS,
    get_defaults,
    is_b_enabled,
    load_config,
    verify_token,
)
from mcp_schemas import MCP_TOOLS_SYSTEM_A, MCP_TOOL_SYSTEM_B
from tx_snapshot import (
    _TX_LOCK,
    _TxSession,
    _ambient_tx,
    _list_saved_txs,
    _undo_saved_tx,
)
from win_runtime import (
    ASYNC_TASKS,
    _AsyncTask,
    _H,
    _INPUT,
    _INPUT_U,
    _KEYBDINPUT,
    _MOUSEINPUT,
    _PS_HDR,
    _RECT,
    _TASKS_LOCK,
    _compute_ui_delta,
    _enum_windows,
    _focus_window,
    _kill_tree,
    _parse_hotkey,
    _read_clipboard,
    _repl,
    _send_inputs,
    _virtual_screen,
    _win_snapshot,
    _write_clipboard,
    user32,
)


def _resolve_path(raw_path: str) -> Path:
    p = Path(raw_path).expanduser()
    if not p.is_absolute():
        p = Path(_repl.cwd) / p
    return p.resolve()


def _read_text_auto(p: Path, encoding: str = "auto") -> tuple[str, str]:
    raw = p.read_bytes()
    if encoding and encoding.lower() != "auto":
        try:
            return raw.decode(encoding), encoding
        except (LookupError, UnicodeDecodeError) as exc:
            raise HTTPException(400, f"Failed to decode {p.name} as {encoding}: {exc}")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        try:
            return raw.decode("gbk"), "gbk"
        except UnicodeDecodeError as exc:
            raise HTTPException(400, f"Binary or unsupported text encoding in {p.name}: {exc}")


def _shutdown() -> None:
    _repl.close()
    with _TASKS_LOCK:
        for t in list(ASYNC_TASKS.values()):
            if t.proc.poll() is None:
                _kill_tree(t.proc.pid)


atexit.register(_shutdown)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _repl.ensure()
    try:
        yield
    finally:
        _shutdown()


# --- FastAPI App, GZip Wire Compression & Dual-Engine A/B Models ---
app = FastAPI(title="Gemini Web PC Bridge", version="2.3.0", lifespan=_lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1024)


class FsReadReq(BaseModel):
    path: str
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    base64: bool = False
    max_output_bytes: Optional[int] = None
    encoding: str = "utf-8"


class FsWriteReq(BaseModel):
    path: str
    content: Optional[str] = None
    base64: Optional[str] = None
    append: bool = False
    encoding: str = "utf-8"


class EditItem(BaseModel):
    old_text: str
    new_text: str
    replace_all: bool = False


class FsEditReq(BaseModel):
    path: str
    edits: Optional[list[EditItem]] = None
    old_text: Optional[str] = None
    new_text: Optional[str] = None
    replace_all: bool = False
    encoding: str = "auto"


class FsSearchReq(BaseModel):
    pattern: str = ""
    path: str = "."
    glob: str = "*"
    regex: bool = True
    case_sensitive: bool = False
    context_lines: int = 0
    max_results: int = 80


class RollbackReq(BaseModel):
    action: str = "undo"
    tx_id: Optional[str] = None


class ShellReq(BaseModel):
    command: str
    mode: str = "repl"
    cwd: Optional[str] = None
    timeout_sec: Optional[int] = None
    max_output_bytes: Optional[int] = None


class GuiObserveReq(BaseModel):
    hwnd: Optional[int] = None
    title_contains: Optional[str] = None
    include_windows: bool = True
    include_uia: bool = True
    include_screenshot: bool = True
    crop_to_target: bool = False
    interactive_only: bool = False
    max_depth: int = 4
    max_nodes: int = 120
    max_width: Optional[int] = 1440
    format: str = "jpeg"
    quality: int = 80
    bbox: Optional[list[int]] = None


class GuiActReq(BaseModel):
    op: str
    hwnd: Optional[int] = None
    title_contains: Optional[str] = None
    name_contains: Optional[str] = None
    automation_id: Optional[str] = None
    control_type: Optional[str] = None
    index: int = 0
    max_depth: int = 5
    max_nodes: int = 200
    timeout_sec: float = 10.0
    poll_interval_sec: float = 0.25
    action: Optional[str] = None
    x: Optional[int] = None
    y: Optional[int] = None
    to_x: Optional[int] = None
    to_y: Optional[int] = None
    delta: int = 0
    text: Optional[str] = None
    hotkey: Optional[str] = None
    seconds: float = 1.0


class BatchStep(BaseModel):
    action: Optional[str] = None
    tool: Optional[str] = None
    params: Optional[dict[str, Any]] = None
    args: Optional[dict[str, Any]] = None


class BatchReq(BaseModel):
    steps: list[BatchStep]
    continue_on_error: bool = False
    auto_rollback: bool = False


class TransactionReq(BaseModel):
    code: str
    args: dict[str, Any] = Field(default_factory=dict)
    timeout_sec: float = 25.0
    auto_rollback: bool = True


# --- System A Endpoints & Deterministic Primitives ---
@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True}


@app.get("/info", dependencies=[Depends(verify_token)])
def info() -> dict[str, Any]:
    vx, vy, vw, vh = _virtual_screen()
    b_on = is_b_enabled()
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "cwd": _repl.cwd,
        "engine_mode": "dual_ab" if b_on else "strict_a",
        "b_transaction_enabled": b_on,
        "screen": {
            "width": int(user32.GetSystemMetrics(0)),
            "height": int(user32.GetSystemMetrics(1)),
            "virtual": {"x": vx, "y": vy, "width": vw, "height": vh},
        },
        "repl_pid": _repl.pid,
    }


@app.post("/fs/read", dependencies=[Depends(verify_token)])
def fs_read(req: FsReadReq) -> dict[str, Any]:
    p = _resolve_path(req.path)
    if not p.is_file():
        raise HTTPException(404, f"File not found: {p}")
    file_bytes = p.stat().st_size
    if req.base64:
        cap_b = int(req.max_output_bytes) if (req.max_output_bytes and req.max_output_bytes > 0) else 0
        with p.open("rb") as bf:
            raw = bf.read(cap_b + 1) if cap_b > 0 else bf.read()
        tr = cap_b > 0 and len(raw) > cap_b
        if tr:
            raw = raw[:cap_b]
        return {
            "path": str(p),
            "bytes": len(raw),
            "file_bytes": file_bytes,
            "base64": base64.b64encode(raw).decode("ascii"),
            "truncated": tr,
        }
    cap = get_defaults()["max_output_bytes"] if req.max_output_bytes is None else int(req.max_output_bytes)
    s_ln = max(1, req.start_line or 1)
    e_ln = req.end_line
    chunks: list[str] = []
    used_bytes = 0
    truncated = False
    last_read_line = s_ln - 1
    next_line_out: Optional[int] = None
    total: Optional[int] = 0
    count_all = file_bytes <= 4 * 1024 * 1024
    try:
        with p.open("r", encoding=req.encoding, errors="replace") as f:
            for idx, ln in enumerate(f, 1):
                total = idx
                if idx < s_ln:
                    continue
                if e_ln is not None and idx > e_ln:
                    if not count_all:
                        total = None
                        break
                    continue
                if not truncated:
                    raw_ln = ln.encode("utf-8", "replace")
                    if cap > 0 and used_bytes + len(raw_ln) > cap:
                        if used_bytes > 0:
                            truncated = True
                            next_line_out = idx
                        else:
                            part = raw_ln[:cap].decode("utf-8", "ignore")
                            if part:
                                chunks.append(part)
                                last_read_line = idx
                            truncated = True
                            next_line_out = idx + 1
                        if not count_all:
                            total = None
                            break
                    else:
                        chunks.append(ln)
                        used_bytes += len(raw_ln)
                        last_read_line = idx
                elif not count_all:
                    total = None
                    break
    except LookupError as exc:
        raise HTTPException(400, f"Invalid encoding: {exc}")
    out: dict[str, Any] = {
        "path": str(p),
        "file_bytes": file_bytes,
        "total_lines": total,
        "start_line": s_ln,
        "end_line_read": last_read_line if chunks else None,
        "content": "".join(chunks),
        "truncated": truncated,
    }
    if truncated:
        out["next_line"] = next_line_out if next_line_out is not None else (last_read_line + 1)
    return out


@app.post("/fs/write", dependencies=[Depends(verify_token)])
def fs_write(req: FsWriteReq) -> dict[str, Any]:
    if (req.content is None) == (req.base64 is None):
        raise HTTPException(400, "Provide exactly one of 'content' or 'base64'")
    p = _resolve_path(req.path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with _ambient_tx("FileWrite") as (tx, owns_tx):
        tx.snapshot_before_write(p)
        if req.base64 is not None:
            try:
                data = base64.b64decode(req.base64, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise HTTPException(400, f"Invalid base64: {exc}")
            with p.open("ab" if req.append else "wb") as f:
                f.write(data)
        else:
            try:
                with p.open("a" if req.append else "w", encoding=req.encoding) as f:
                    f.write(req.content or "")
            except LookupError as exc:
                raise HTTPException(400, f"Invalid encoding: {exc}")
        committed_id = tx.commit() if owns_tx else tx.tx_id
    return {"ok": True, "path": str(p), "bytes": p.stat().st_size, "tx_id": committed_id}


@app.post("/fs/edit", dependencies=[Depends(verify_token)])
def fs_edit(req: FsEditReq) -> dict[str, Any]:
    p = _resolve_path(req.path)
    if not p.is_file():
        raise HTTPException(404, f"File not found: {p}")
    edit_list = list(req.edits or [])
    if req.old_text is not None:
        if req.new_text is None:
            raise HTTPException(400, "new_text is required when old_text is provided")
        edit_list.append(EditItem(old_text=req.old_text, new_text=req.new_text, replace_all=req.replace_all))
    if not edit_list:
        raise HTTPException(400, "Provide non-empty 'edits' list or 'old_text'/'new_text'")
    orig_text, detected_enc = _read_text_auto(p, req.encoding)
    use_crlf = "\r\n" in orig_text
    work = orig_text.replace("\r\n", "\n")
    total_replacements = 0
    for idx, ed in enumerate(edit_list, 1):
        old_n = ed.old_text.replace("\r\n", "\n")
        new_n = ed.new_text.replace("\r\n", "\n")
        if not old_n:
            raise HTTPException(400, f"Edit #{idx}: old_text cannot be empty")
        cnt = work.count(old_n)
        if cnt == 0:
            raise HTTPException(400, f"Edit #{idx}: old_text not found in {p.name}")
        if cnt > 1 and not ed.replace_all:
            raise HTTPException(
                400,
                f"Edit #{idx}: old_text matched {cnt} locations in {p.name}; include more context lines or set replace_all=true",
            )
        if ed.replace_all:
            work = work.replace(old_n, new_n)
            total_replacements += cnt
        else:
            work = work.replace(old_n, new_n, 1)
            total_replacements += 1
    final_text = work.replace("\n", "\r\n") if use_crlf else work
    with _ambient_tx("FileEdit") as (tx, owns_tx):
        tx.snapshot_before_write(p)
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".ed_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding=detected_enc, newline="") as wf:
                wf.write(final_text)
            os.replace(tmp, p)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        committed_id = tx.commit() if owns_tx else tx.tx_id
    return {
        "ok": True,
        "path": str(p),
        "encoding": detected_enc,
        "line_ending": "crlf" if use_crlf else "lf",
        "edits_applied": len(edit_list),
        "replacements": total_replacements,
        "bytes": p.stat().st_size,
        "tx_id": committed_id,
    }


@app.post("/fs/search", dependencies=[Depends(verify_token)])
def fs_search(req: FsSearchReq) -> dict[str, Any]:
    root = _resolve_path(req.path)
    if not root.exists():
        raise HTTPException(404, f"Path not found: {root}")
    cap_hits = max(1, min(500, int(req.max_results)))
    ctx_n = max(0, min(5, int(req.context_lines)))
    globs = [g.strip() for g in (req.glob or "*").split(",") if g.strip()] or ["*"]
    rx: Optional[re.Pattern[str]] = None
    if req.pattern:
        flags = 0 if req.case_sensitive else re.IGNORECASE
        pat_str = req.pattern if req.regex else re.escape(req.pattern)
        try:
            rx = re.compile(pat_str, flags)
        except re.error as exc:
            raise HTTPException(400, f"Invalid regex pattern: {exc}")

    def _iter_files() -> Iterator[Path]:
        if root.is_file():
            yield root
            return
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SEARCH_SKIP_DIRS]
            for fn in filenames:
                if any(fnmatch.fnmatch(fn, g) for g in globs):
                    yield Path(dirpath) / fn

    matches: list[dict[str, Any]] = []
    scanned = 0
    truncated = False
    for fp in _iter_files():
        if rx is None:
            scanned += 1
            rel = str(fp.relative_to(root)) if root.is_dir() else fp.name
            matches.append({"file": str(fp), "rel": rel})
            if len(matches) >= cap_hits:
                truncated = True
                break
            continue
        try:
            st_sz = fp.stat().st_size
            if st_sz > 4 * 1024 * 1024 or st_sz == 0:
                continue
            with fp.open("rb") as bf:
                head = bf.read(4096)
                if b"\x00" in head:
                    continue
                raw = head + bf.read()
            text = raw.decode("utf-8") if not raw.startswith(b"\xef\xbb\xbf") else raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = raw.decode("gbk")  # type: ignore[possibly-undefined]
            except Exception:
                continue
        except OSError:
            continue
        scanned += 1
        lines = text.splitlines()
        rel = str(fp.relative_to(root)) if root.is_dir() else fp.name
        for idx, ln in enumerate(lines):
            if rx.search(ln):
                item: dict[str, Any] = {"file": str(fp), "rel": rel, "line": idx + 1, "text": ln[:300]}
                if ctx_n > 0:
                    s_i, e_i = max(0, idx - ctx_n), min(len(lines), idx + ctx_n + 1)
                    item["context"] = lines[s_i:e_i]
                matches.append(item)
                if len(matches) >= cap_hits:
                    truncated = True
                    break
        if truncated:
            break
    return {"root": str(root), "files_scanned": scanned, "count": len(matches), "truncated": truncated, "matches": matches}


@app.post("/fs/rollback", dependencies=[Depends(verify_token)])
def fs_rollback(req: RollbackReq) -> dict[str, Any]:
    act = req.action.strip().lower()
    if act == "list":
        txs = _list_saved_txs()
        return {"count": len(txs), "transactions": txs}
    if act == "clear":
        with _TX_LOCK:
            if HISTORY_DIR.is_dir():
                shutil.rmtree(HISTORY_DIR, ignore_errors=True)
        return {"ok": True, "cleared": True}
    if act == "undo":
        return _undo_saved_tx(req.tx_id)
    raise HTTPException(400, f"Unknown rollback action: {req.action!r} (expected 'undo', 'list', or 'clear')")


@app.post("/shell", dependencies=[Depends(verify_token)])
def shell(req: ShellReq) -> dict[str, Any]:
    mode, cwd_str = req.mode.strip().lower(), None
    if req.cwd:
        p = _resolve_path(req.cwd)
        if not p.is_dir():
            raise HTTPException(400, f"Directory not found: {p}")
        cwd_str = str(p)
    if mode == "repl":
        to = get_defaults()["shell_timeout_sec"] if req.timeout_sec is None else req.timeout_sec
        return _repl.run(req.command, cwd_str, float(to) if to > 0 else None, req.max_output_bytes)
    if mode == "async":
        enc = base64.b64encode((_PS_HDR + req.command).encode("utf-16-le")).decode("ascii")
        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-OutputFormat", "Text", "-EncodedCommand", enc],
            cwd=cwd_str or _repl.cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        tid = uuid.uuid4().hex[:12]
        with _TASKS_LOCK:
            now = time.time()
            for k in [k for k, t in ASYNC_TASKS.items() if t.finished_at and now - t.finished_at > 3600]:
                ASYNC_TASKS.pop(k, None)
            ASYNC_TASKS[tid] = _AsyncTask(tid, proc)
        return {"mode": "async", "task_id": tid, "pid": proc.pid, "status": "running"}
    raise HTTPException(400, f"Unsupported mode: {req.mode!r}")


def _get_task(task_id: str) -> _AsyncTask:
    with _TASKS_LOCK:
        task = ASYNC_TASKS.get(task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    return task


@app.get("/shell/task/{task_id}", dependencies=[Depends(verify_token)])
def shell_task(task_id: str, max_output_bytes: Optional[int] = None) -> dict[str, Any]:
    return _get_task(task_id).snapshot(max_output_bytes)


@app.post("/shell/task/{task_id}/kill", dependencies=[Depends(verify_token)])
def shell_task_kill(task_id: str) -> dict[str, Any]:
    task = _get_task(task_id)
    _kill_tree(task.proc.pid)
    try:
        task.proc.kill()
    except OSError:
        pass
    return {"ok": True, "task_id": task_id}


@app.post("/shell/reset", dependencies=[Depends(verify_token)])
def shell_reset() -> dict[str, Any]:
    return {"ok": True, "repl_pid": _repl.reset()}


@app.post("/gui/observe", dependencies=[Depends(verify_token)])
def gui_observe(req: GuiObserveReq) -> dict[str, Any]:
    if req.max_width is not None and req.max_width <= 0:
        raise HTTPException(400, "max_width must be > 0")
    if not (1 <= req.quality <= 100):
        raise HTTPException(400, "quality must be 1..100")
    bbox: Optional[tuple[int, int, int, int]] = None
    if req.bbox is not None:
        if len(req.bbox) != 4 or req.bbox[2] <= req.bbox[0] or req.bbox[3] <= req.bbox[1]:
            raise HTTPException(400, "Invalid bbox: expected [left, top, right, bottom]")
        bbox = (int(req.bbox[0]), int(req.bbox[1]), int(req.bbox[2]), int(req.bbox[3]))
    wins, fg, target = _enum_windows(), int(user32.GetForegroundWindow() or 0), req.hwnd
    if target is None and req.title_contains:
        target = next((w["hwnd"] for w in wins if req.title_contains.lower() in w["title"].lower()), None)
        if target is None:
            raise HTTPException(404, f"Window not found: {req.title_contains!r}")
    target = fg if target is None else target
    vx, vy, vw, vh = _virtual_screen()
    if bbox is None and req.crop_to_target and target and not user32.IsIconic(_H(target)):
        wr = _RECT()
        if user32.GetWindowRect(_H(target), ctypes.byref(wr)):
            cl, ct = max(vx, int(wr.left)), max(vy, int(wr.top))
            cr, cb = min(vx + vw, int(wr.right)), min(vy + vh, int(wr.bottom))
            if cr > cl and cb > ct:
                bbox = (cl, ct, cr, cb)
    out: dict[str, Any] = {"foreground_hwnd": fg, "target_hwnd": target}
    if req.include_windows:
        out["windows"] = wins
    if req.include_uia:
        nodes = _repl.uia_dump(target, req.max_depth, req.max_nodes)
        if req.interactive_only:
            nodes = [
                n for n in nodes
                if isinstance(n, dict) and n.get("rect") and (
                    str(n.get("name") or "").strip()
                    or str(n.get("automation_id") or "").strip()
                    or str(n.get("control_type") or "").strip().lower() in _INTERACTIVE_TYPES
                )
            ]
        out["uia"] = {"hwnd": target, "count": len(nodes), "nodes": nodes}
    if req.include_screenshot:
        try:
            all_scr = True
            try:
                img = ImageGrab.grab(bbox=bbox, all_screens=True)
            except OSError:
                all_scr = False
                img = ImageGrab.grab(bbox=bbox, all_screens=False)
            ow, oh = img.size
            if req.max_width and ow > req.max_width:
                img = img.resize((req.max_width, max(1, int(round(oh * req.max_width / ow)))), Image.Resampling.LANCZOS)
            sw, sh = img.size
            req_fmt = req.format.strip().lower()
            fmt = "PNG" if req_fmt == "png" else ("WEBP" if req_fmt == "webp" else "JPEG")
            if fmt == "JPEG" and img.mode != "RGB":
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format=fmt, **({"quality": req.quality} if fmt in ("JPEG", "WEBP") else {}))
            data = buf.getvalue()
            origin = [bbox[0], bbox[1]] if bbox is not None else ([vx, vy] if all_scr else [0, 0])
            scale = [round(ow / max(1, sw), 4), round(oh / max(1, sh), 4)]
            out["screenshot"] = {
                "orig_size": [ow, oh],
                "size": [sw, sh],
                "origin": origin,
                "scale": scale,
                "coord_hint": "screen_x = origin[0] + img_x * scale[0]; screen_y = origin[1] + img_y * scale[1] (UIA cx/cy already use screen coords)",
                "format": fmt.lower(),
                "bytes": len(data),
                "base64": base64.b64encode(data).decode("ascii"),
            }
        except OSError as exc:
            out["screenshot"] = {"error": f"Screen grab unavailable: {exc}"}
    return out


def _exec_mouse_action(act: str, x: Optional[int], y: Optional[int], to_x: Optional[int] = None, to_y: Optional[int] = None, delta: int = 0) -> None:
    if x is not None and y is not None:
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.02)
    _m = lambda f, d=0: _INPUT(type=0, u=_INPUT_U(mi=_MOUSEINPUT(0, 0, d & 0xFFFFFFFF, f, 0, 0)))
    if act == "move":
        return
    if act in ("click", "left_click"):
        _send_inputs([_m(0x0002), _m(0x0004)])
    elif act == "double_click":
        _send_inputs([_m(0x0002), _m(0x0004)])
        time.sleep(0.05)
        _send_inputs([_m(0x0002), _m(0x0004)])
    elif act == "right_click":
        _send_inputs([_m(0x0008), _m(0x0010)])
    elif act == "drag":
        if to_x is None or to_y is None:
            raise HTTPException(400, "drag requires to_x and to_y")
        _send_inputs([_m(0x0002)])
        released = False
        try:
            time.sleep(0.05)
            user32.SetCursorPos(int(to_x), int(to_y))
            time.sleep(0.05)
            _send_inputs([_m(0x0004)])
            released = True
        finally:
            if not released:
                user32.SendInput(1, (_INPUT * 1)(_m(0x0004)), ctypes.sizeof(_INPUT))
    elif act in ("wheel", "scroll"):
        _send_inputs([_m(0x0800, int(delta))])
    else:
        raise HTTPException(400, f"Unknown mouse action: {act!r}")


def _match_uia_node(req: GuiActReq) -> tuple[int, Optional[dict[str, Any]]]:
    if req.hwnd is not None:
        target = int(req.hwnd)
    elif req.title_contains:
        needle = req.title_contains.lower()
        target = next((w["hwnd"] for w in _enum_windows() if needle in w["title"].lower()), 0)
    else:
        target = int(user32.GetForegroundWindow() or 0)
    if not target:
        return 0, None
    nodes = _repl.uia_dump(target, req.max_depth, req.max_nodes)
    nm_q = (req.name_contains or "").strip().lower()
    aid_q = (req.automation_id or "").strip().lower()
    ct_q = (req.control_type or "").strip().lower()
    matches: list[dict[str, Any]] = []
    for n in nodes:
        if not isinstance(n, dict) or not isinstance(n.get("rect"), dict):
            continue
        if nm_q and nm_q not in str(n.get("name") or "").lower():
            continue
        if aid_q and aid_q != str(n.get("automation_id") or "").lower():
            continue
        if ct_q and ct_q != str(n.get("control_type") or "").lower():
            continue
        matches.append(n)
    if not matches:
        return target, None
    idx = req.index if req.index >= 0 else len(matches) + req.index
    return (target, matches[idx]) if 0 <= idx < len(matches) else (target, None)


@app.post("/gui/act", dependencies=[Depends(verify_token)])
def gui_act(req: GuiActReq) -> dict[str, Any]:
    op = req.op.strip().lower()
    if op == "focus":
        target = (
            req.hwnd
            if req.hwnd is not None
            else (
                next((w["hwnd"] for w in _enum_windows() if req.title_contains.lower() in w["title"].lower()), None)
                if req.title_contains
                else None
            )
        )
        if not target:
            raise HTTPException(404, "Window not found")
        ok = _focus_window(int(target))
        return {"ok": ok, "focused": ok, "hwnd": int(target)}
    if op == "wait_window":
        if not req.title_contains:
            raise HTTPException(400, "wait_window requires title_contains")
        needle, dl = req.title_contains.lower(), time.time() + max(0.2, min(60.0, float(req.timeout_sec)))
        while time.time() <= dl:
            if hit := next((w for w in _enum_windows() if needle in w["title"].lower()), None):
                return {"found": True, "window": hit}
            time.sleep(max(0.05, float(req.poll_interval_sec)))
        return {"found": False, "title_contains": req.title_contains}
    if op in ("wait_uia", "click_uia"):
        if not any((req.name_contains, req.automation_id, req.control_type)):
            raise HTTPException(400, f"{op} requires at least one of name_contains, automation_id, or control_type")
        dl = time.time() + max(0.0, min(60.0, float(req.timeout_sec)))
        last_th, hit = 0, None
        while True:
            last_th, hit = _match_uia_node(req)
            if hit is not None or time.time() >= dl:
                break
            time.sleep(max(0.08, float(req.poll_interval_sec)))
        if op == "wait_uia":
            return {"found": hit is not None, "hwnd": last_th, "node": hit}
        if hit is None:
            raise HTTPException(
                404,
                f"UIA element not found (name_contains={req.name_contains!r}, automation_id={req.automation_id!r}, control_type={req.control_type!r})",
            )
        w_before = _win_snapshot()
        if last_th:
            _focus_window(last_th)
        act = (req.action or "click").strip().lower()
        cx, cy = int(hit["rect"]["cx"]), int(hit["rect"]["cy"])
        _exec_mouse_action(act, cx, cy)
        return {"ok": True, "action": act, "hwnd": last_th, "clicked": {"x": cx, "y": cy}, "node": hit, "ui_delta": _compute_ui_delta(w_before)}
    if op == "mouse":
        w_before = _win_snapshot()
        act = (req.action or "").strip().lower()
        _exec_mouse_action(act, req.x, req.y, req.to_x, req.to_y, req.delta)
        return {"ok": True, "action": act, "ui_delta": _compute_ui_delta(w_before)}
    if op == "keyboard":
        w_before = _win_snapshot()
        if req.text:
            norm = req.text.replace("\r\n", "\n").replace("\r", "\n")
            inputs: list[_INPUT] = []
            for idx, seg in enumerate(norm.split("\n")):
                if idx > 0:
                    inputs.append(_INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(0x0D, 0, 0, 0, 0))))
                    inputs.append(_INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(0x0D, 0, 0x0002, 0, 0))))
                if seg:
                    enc = seg.encode("utf-16-le")
                    for i in range(0, len(enc), 2):
                        u16 = int.from_bytes(enc[i : i + 2], "little")
                        inputs.append(_INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(0, u16, 0x0004, 0, 0))))
                        inputs.append(_INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(0, u16, 0x0006, 0, 0))))
            _send_inputs(inputs)
        if req.hotkey:
            vks = _parse_hotkey(req.hotkey)
            _send_inputs(
                [_INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(v, 0, 0, 0, 0))) for v in vks]
                + [_INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(v, 0, 0x0002, 0, 0))) for v in reversed(vks)]
            )
        return {"ok": True, "ui_delta": _compute_ui_delta(w_before)}
    if op == "clipboard_get":
        return {"text": _read_clipboard()}
    if op == "clipboard_set":
        if req.text is None:
            raise HTTPException(400, "clipboard_set requires text")
        _write_clipboard(req.text)
        return {"ok": True, "length": len(req.text)}
    if op == "sleep":
        sec = max(0.0, min(60.0, float(req.seconds)))
        time.sleep(sec)
        return {"ok": True, "slept": sec}
    raise HTTPException(400, f"Unknown gui_act op: {req.op!r}")


def _req_str(params: dict[str, Any], key: str) -> str:
    if not isinstance(val := params.get(key), str) or not val.strip():
        raise HTTPException(400, f"Missing required parameter: {key}")
    return val


def _control_status(release: bool = False) -> dict[str, Any]:
    inf = info()
    return {
        "ok": True,
        "released": bool(release),
        "engine_mode": inf["engine_mode"],
        "b_transaction_enabled": inf["b_transaction_enabled"],
        "screen": inf["screen"],
        "cwd": inf["cwd"],
        "repl_pid": inf["repl_pid"],
    }


_UNIFIED_DISPATCH: dict[str, Any] = {
    "info": lambda p: info(),
    "controlstatus": lambda p: _control_status(bool(p.get("release", False))),
    "fsread": lambda p: fs_read(FsReadReq(**p)),
    "fileread": lambda p: fs_read(FsReadReq(**p)),
    "fswrite": lambda p: fs_write(FsWriteReq(**p)),
    "filewrite": lambda p: fs_write(FsWriteReq(**p)),
    "fsedit": lambda p: fs_edit(FsEditReq(**p)),
    "fileedit": lambda p: fs_edit(FsEditReq(**p)),
    "fssearch": lambda p: fs_search(FsSearchReq(**p)),
    "filesearch": lambda p: fs_search(FsSearchReq(**p)),
    "fsrollback": lambda p: fs_rollback(RollbackReq(**p)),
    "rollback": lambda p: fs_rollback(RollbackReq(**p)),
    "shell": lambda p: shell(ShellReq(**p)),
    "shelltask": lambda p: shell_task(_req_str(p, "task_id"), p.get("max_output_bytes")),
    "shelltaskkill": lambda p: shell_task_kill(_req_str(p, "task_id")),
    "shellreset": lambda p: shell_reset(),
    "guiobserve": lambda p: gui_observe(GuiObserveReq(**p)),
    "observe": lambda p: gui_observe(GuiObserveReq(**p)),
    "guiact": lambda p: gui_act(GuiActReq(**p)),
    "act": lambda p: gui_act(GuiActReq(**p)),
}


@app.post("/batch", dependencies=[Depends(verify_token)])
def batch_run(req: BatchReq) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    w_before = _win_snapshot()
    had_gui = False
    with _ambient_tx("Batch") as (tx, owns_tx):
        for idx, step in enumerate(req.steps, 1):
            raw_name = (step.tool or step.action or "").strip()
            step_args = step.args if step.args is not None else (step.params if step.params is not None else {})
            key = raw_name.lower().replace("_", "")
            if key in ("act", "guiact", "observe", "guiobserve"):
                had_gui = True
            try:
                if not raw_name:
                    raise HTTPException(400, "Each batch step requires 'tool' (or 'action')")
                if key in ("batch", "transaction"):
                    raise HTTPException(400, f"Nested {raw_name} is not allowed inside Batch")
                if not (fn := _UNIFIED_DISPATCH.get(key)):
                    raise HTTPException(400, f"Unknown batch tool/action: {raw_name}")
                results.append({"step": idx, "tool": raw_name, "action": raw_name, "ok": True, "result": fn(step_args)})
            except HTTPException as exc:
                results.append({"step": idx, "tool": raw_name, "action": raw_name, "ok": False, "error": exc.detail, "status_code": exc.status_code})
                if not req.continue_on_error:
                    break
            except ValidationError as exc:
                results.append({"step": idx, "tool": raw_name, "action": raw_name, "ok": False, "error": str(exc), "status_code": 400})
                if not req.continue_on_error:
                    break
            except Exception as exc:
                results.append({"step": idx, "tool": raw_name, "action": raw_name, "ok": False, "error": repr(exc)})
                if not req.continue_on_error:
                    break
        all_ok = all(r["ok"] for r in results) and len(results) == len(req.steps)
        rb_info = None
        tx_id = None
        if not all_ok and req.auto_rollback and tx.entries:
            rb_info = tx.rollback()
        elif owns_tx:
            tx_id = tx.commit()
    out: dict[str, Any] = {
        "completed_steps": len(results),
        "total_steps": len(req.steps),
        "all_ok": all_ok,
        "tx_id": tx_id,
        "results": results,
    }
    if rb_info is not None:
        out["rolled_back"] = rb_info
    if had_gui:
        out["ui_delta"] = _compute_ui_delta(w_before)
    return out


# --- System B: Optional, Auto-Rollback & Fallback-Capable Micro-Transaction Engine ---
class _TxAbortError(Exception):
    pass


class _PcFacade:
    """Controlled in-memory SDK exposed as `pc` inside System B Transaction scripts."""

    def __init__(self, deadline: float, tx: _TxSession, logs: list[str], captured_imgs: list[dict[str, Any]]) -> None:
        self._deadline = deadline
        self._tx = tx
        self._logs = logs
        self._imgs = captured_imgs
        self._emitted: Any = None
        self._has_emitted = False

    def _check(self) -> None:
        if time.perf_counter() > self._deadline:
            raise TimeoutError("Transaction exceeded timeout_sec")

    @property
    def cwd(self) -> str:
        self._check()
        return _repl.cwd

    def log(self, *vals: Any) -> None:
        self._check()
        if len(self._logs) < 200:
            self._logs.append(" ".join(str(v) for v in vals)[:1000])

    def emit(self, value: Any) -> Any:
        self._check()
        self._emitted = value
        self._has_emitted = True
        return value

    def ensure(self, condition: Any, message: str = "Transaction assertion failed") -> None:
        self._check()
        if not condition:
            raise _TxAbortError(str(message))

    def info(self) -> dict[str, Any]:
        self._check()
        return info()

    def read(self, path: str, start_line: Optional[int] = None, end_line: Optional[int] = None, encoding: str = "utf-8", max_output_bytes: Optional[int] = None) -> dict[str, Any]:
        self._check()
        return fs_read(FsReadReq(path=path, start_line=start_line, end_line=end_line, encoding=encoding, max_output_bytes=max_output_bytes))

    def read_text(self, path: str, encoding: str = "auto") -> str:
        self._check()
        p = _resolve_path(path)
        if not p.is_file():
            raise HTTPException(404, f"File not found: {p}")
        txt, _ = _read_text_auto(p, encoding)
        return txt

    def write(self, path: str, content: Optional[str] = None, base64: Optional[str] = None, append: bool = False, encoding: str = "utf-8") -> dict[str, Any]:
        self._check()
        return fs_write(FsWriteReq(path=path, content=content, base64=base64, append=append, encoding=encoding))

    def edit(self, path: str, old_text: Optional[str] = None, new_text: Optional[str] = None, edits: Optional[list[dict[str, Any]]] = None, replace_all: bool = False, encoding: str = "auto") -> dict[str, Any]:
        self._check()
        items = [EditItem(**e) for e in edits] if edits else None
        return fs_edit(FsEditReq(path=path, edits=items, old_text=old_text, new_text=new_text, replace_all=replace_all, encoding=encoding))

    def search(self, pattern: str = "", path: str = ".", glob: str = "*", regex: bool = True, case_sensitive: bool = False, context_lines: int = 0, max_results: int = 80) -> dict[str, Any]:
        self._check()
        return fs_search(FsSearchReq(pattern=pattern, path=path, glob=glob, regex=regex, case_sensitive=case_sensitive, context_lines=context_lines, max_results=max_results))

    def shell(self, command: str, cwd: Optional[str] = None, timeout_sec: Optional[int] = None, mode: str = "repl") -> dict[str, Any]:
        self._check()
        rem = max(1, int(self._deadline - time.perf_counter()))
        eff_to = min(rem, int(timeout_sec)) if timeout_sec else rem
        return shell(ShellReq(command=command, mode=mode, cwd=cwd, timeout_sec=eff_to))

    def observe(self, **kwargs: Any) -> dict[str, Any]:
        self._check()
        raw = gui_observe(GuiObserveReq(**kwargs))
        return _mcp_extract_images(raw, self._imgs)

    def act(self, op: str, **kwargs: Any) -> dict[str, Any]:
        self._check()
        return gui_act(GuiActReq(op=op, **kwargs))

    def focus(self, title_contains: Optional[str] = None, hwnd: Optional[int] = None) -> dict[str, Any]:
        return self.act("focus", title_contains=title_contains, hwnd=hwnd)

    def wait_window(self, title_contains: str, timeout_sec: float = 8.0) -> dict[str, Any]:
        rem = max(0.2, self._deadline - time.perf_counter())
        return self.act("wait_window", title_contains=title_contains, timeout_sec=min(rem, timeout_sec))

    def wait_uia(self, name_contains: Optional[str] = None, automation_id: Optional[str] = None, control_type: Optional[str] = None, title_contains: Optional[str] = None, hwnd: Optional[int] = None, timeout_sec: float = 8.0) -> dict[str, Any]:
        rem = max(0.2, self._deadline - time.perf_counter())
        return self.act("wait_uia", name_contains=name_contains, automation_id=automation_id, control_type=control_type, title_contains=title_contains, hwnd=hwnd, timeout_sec=min(rem, timeout_sec))

    def click_uia(self, name_contains: Optional[str] = None, automation_id: Optional[str] = None, control_type: Optional[str] = None, title_contains: Optional[str] = None, hwnd: Optional[int] = None, action: str = "click", index: int = 0, timeout_sec: float = 8.0) -> dict[str, Any]:
        rem = max(0.2, self._deadline - time.perf_counter())
        return self.act("click_uia", name_contains=name_contains, automation_id=automation_id, control_type=control_type, title_contains=title_contains, hwnd=hwnd, action=action, index=index, timeout_sec=min(rem, timeout_sec))

    def click(self, x: int, y: int, action: str = "click") -> dict[str, Any]:
        return self.act("mouse", action=action, x=x, y=y)

    def keyboard(self, text: Optional[str] = None, hotkey: Optional[str] = None) -> dict[str, Any]:
        return self.act("keyboard", text=text, hotkey=hotkey)

    def sleep(self, seconds: float = 0.5) -> None:
        self._check()
        end = time.perf_counter() + max(0.0, float(seconds))
        while time.perf_counter() < end:
            self._check()
            time.sleep(min(0.1, max(0.0, end - time.perf_counter())))


_SAFE_BUILTINS: dict[str, Any] = {
    "None": None, "True": True, "False": False,
    "bool": bool, "int": int, "float": float, "str": str, "bytes": bytes,
    "dict": dict, "list": list, "tuple": tuple, "set": set, "frozenset": frozenset,
    "len": len, "range": range, "enumerate": enumerate, "zip": zip, "reversed": reversed, "sorted": sorted,
    "min": min, "max": max, "sum": sum, "abs": abs, "round": round, "any": any, "all": all,
    "isinstance": isinstance, "repr": repr, "chr": chr, "ord": ord,
    "Exception": Exception, "ValueError": ValueError, "RuntimeError": RuntimeError, "KeyError": KeyError, "IndexError": IndexError, "TimeoutError": TimeoutError,
}

_SAFE_PATH_HELPERS: dict[str, Any] = {
    "join": ntpath.join, "dirname": ntpath.dirname, "basename": ntpath.basename, "splitext": ntpath.splitext,
}


class _TxExecutionFailure(Exception):
    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__(payload.get("error", "Transaction failed"))
        self.payload = payload


def _run_transaction_internal(req: TransactionReq) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not is_b_enabled():
        raise _TxExecutionFailure({
            "ok": False,
            "engine": "B_DISABLED",
            "fallback_to_system_a": True,
            "error": "System B (Transaction) is disabled by host switch. Immediately fall back to System A deterministic tools (Batch, FileEdit, FileSearch, Shell, Observe, Act).",
        })
    to = max(1.0, min(120.0, float(req.timeout_sec)))
    try:
        compiled = compile(req.code, "<transaction>", "exec")
    except SyntaxError as exc:
        raise _TxExecutionFailure({
            "ok": False,
            "engine": "B",
            "fallback_to_system_a": True,
            "error": f"SyntaxError in Transaction code (line {exc.lineno}): {exc.msg}",
        })

    t0 = time.perf_counter()
    deadline = t0 + to
    w_before = _win_snapshot()
    logs: list[str] = []
    tx_imgs: list[dict[str, Any]] = []

    with _ambient_tx("Transaction") as (tx, _):
        pc = _PcFacade(deadline, tx, logs, tx_imgs)
        env: dict[str, Any] = {
            "__builtins__": {**_SAFE_BUILTINS, "print": pc.log},
            "pc": pc,
            "args": dict(req.args or {}),
            "re": re,
            "json": json,
            "math": math,
            "os_path": _SAFE_PATH_HELPERS,
            "result": None,
        }
        try:
            exec(compiled, env, env)
            tx_id = tx.commit()
            out_val = pc._emitted if pc._has_emitted else env.get("result")
            return (
                {
                    "ok": True,
                    "engine": "B",
                    "elapsed_sec": round(time.perf_counter() - t0, 3),
                    "tx_id": tx_id,
                    "touched_files": tx.touched_files,
                    "logs": logs,
                    "ui_delta": _compute_ui_delta(w_before),
                    "result": out_val,
                },
                tx_imgs,
            )
        except Exception as exc:
            err_msg = exc.detail if isinstance(exc, HTTPException) else (str(exc) if isinstance(exc, (_TxAbortError, TimeoutError)) else repr(exc))
            rb_summary = tx.rollback() if (req.auto_rollback and tx.entries) else None
            tx_id = None if (req.auto_rollback or not tx.entries) else tx.commit()
            raise _TxExecutionFailure({
                "ok": False,
                "engine": "B",
                "elapsed_sec": round(time.perf_counter() - t0, 3),
                "error": str(err_msg),
                "rolled_back": rb_summary is not None,
                "rollback_details": rb_summary,
                "unrolled_tx_id": tx_id,
                "logs": logs,
                "ui_delta": _compute_ui_delta(w_before),
                "fallback_to_system_a": True,
                "fallback_hint": "Disk changes were rolled back cleanly (if auto_rollback=true). Fall back to System A tools (Batch / FileEdit / FileSearch) if step-by-step inspection is needed.",
            })


@app.post("/transaction", dependencies=[Depends(verify_token)])
def transaction_route(req: TransactionReq) -> JSONResponse:
    try:
        res, _ = _run_transaction_internal(req)
        return JSONResponse(res)
    except _TxExecutionFailure as fail:
        code = 403 if fail.payload.get("engine") == "B_DISABLED" else 400
        return JSONResponse(fail.payload, status_code=code)


def _active_mcp_tools() -> list[dict[str, Any]]:
    return (MCP_TOOLS_SYSTEM_A + [MCP_TOOL_SYSTEM_B]) if is_b_enabled() else list(MCP_TOOLS_SYSTEM_A)


def _mcp_extract_images(obj: Any, images: list[dict[str, Any]]) -> Any:
    if isinstance(obj, list):
        return [_mcp_extract_images(x, images) for x in obj]
    if isinstance(obj, dict):
        b64, fmt = obj.get("base64"), obj.get("format")
        if isinstance(b64, str) and b64 and not b64.startswith("<attached") and isinstance(fmt, str) and fmt.lower() in ("jpeg", "jpg", "png", "webp") and any(k in obj for k in ("bytes", "orig_size", "size")):
            fl = fmt.lower()
            mime = "image/png" if fl == "png" else ("image/webp" if fl == "webp" else "image/jpeg")
            images.append({"type": "image", "data": b64, "mimeType": mime})
            out = dict(obj)
            out["base64"] = f"<attached as MCP image #{len(images)}>"
            return out
        return {k: _mcp_extract_images(v, images) for k, v in obj.items()}
    return obj


def _mcp_call_tool(name: str, args: dict[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    key = name.strip().lower().replace("_", "")
    if key == "transaction":
        return _run_transaction_internal(TransactionReq(**args))
    if key == "batch":
        return batch_run(BatchReq(**args)), []
    if fn := _UNIFIED_DISPATCH.get(key):
        return fn(args), []
    raise HTTPException(404, f"Unknown MCP tool: {name}")


def _handle_rpc_item(msg: Any) -> Optional[dict[str, Any]]:
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = str(msg.get("method") or "")
    rid = msg.get("id")
    if method == "notifications/initialized" or ("id" not in msg and method.startswith("notifications/")):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "gemini-pc-bridge-mcp", "version": "2.3.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": _active_mcp_tools()}}
    if method == "tools/call":
        params = msg.get("params") or {}
        tname = str(params.get("name") or "")
        targs = params.get("arguments") or {}
        try:
            raw_res, pre_imgs = _mcp_call_tool(tname, targs if isinstance(targs, dict) else {})
            images: list[dict[str, Any]] = list(pre_imgs)
            cleaned = _mcp_extract_images(raw_res, images)
            content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(cleaned, ensure_ascii=False)}] + images
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": content, "isError": False}}
        except _TxExecutionFailure as tx_fail:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": json.dumps(tx_fail.payload, ensure_ascii=False)}], "isError": True},
            }
        except HTTPException as exc:
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": str(exc.detail)}], "isError": True}}
        except ValidationError as exc:
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True}}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": repr(exc)}], "isError": True}}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


@app.post("/mcp", dependencies=[Depends(verify_token)])
async def mcp_endpoint(request: Request) -> JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status_code=400)
    sid = request.headers.get("mcp-session-id") or uuid.uuid4().hex
    hdrs = {"mcp-session-id": sid}
    if isinstance(payload, list):
        if not payload:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Empty batch"}}, status_code=400, headers=hdrs)
        outs = [r for r in await run_in_threadpool(lambda: [_handle_rpc_item(item) for item in payload]) if r is not None]
        return JSONResponse(outs if outs else {}, status_code=200 if outs else 202, headers=hdrs)
    resp = await run_in_threadpool(_handle_rpc_item, payload)
    if resp is None:
        return JSONResponse({}, status_code=202, headers=hdrs)
    return JSONResponse(resp, headers=hdrs)


if __name__ == "__main__":
    import uvicorn

    cfg = load_config()
    host, port = cfg.get("host", "127.0.0.1"), int(cfg.get("port", 18765))
    print(f"[BRIDGE] Listening on http://{host}:{port} (Bearer token active; view in launcher_ui.py or config.json)")
    uvicorn.run(app, host=host, port=port, log_level="warning")
