from __future__ import annotations

import base64, ctypes, json, subprocess, threading, time, uuid
from collections import deque
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException

from bridge_config import trim_output

class _RingBuf:
    def __init__(self, cap: int = 2 * 1024 * 1024) -> None:
        self.cap, self.q, self.size, self.dropped = cap, deque(), 0, False

    def append(self, text: str) -> None:
        if self.cap <= 0:
            self.q.append((text, 0))
            return
        raw = text.encode("utf-8", "replace")
        if len(raw) > self.cap:
            tail = raw[-self.cap:]
            cut = 0
            while cut < min(4, len(tail)) and (tail[cut] & 0xC0) == 0x80:
                cut += 1
            text = tail[cut:].decode("utf-8", "replace")
            raw = text.encode("utf-8", "replace")
            self.q.clear()
            self.size = 0
            self.dropped = True
        self.q.append((text, len(raw)))
        self.size += len(raw)
        while self.size > self.cap and len(self.q) > 1:
            self.size -= self.q.popleft()[1]
            self.dropped = True

    def text(self) -> str:
        return "".join(c for c, _ in self.q)



# --- Isolated 64-bit Win32 ABI, DPI awareness, Input & Clipboard ---
user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
_H, _I, _U, _B, _D, _LP, _HG = wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.BOOL, wintypes.DWORD, wintypes.LPARAM, wintypes.HGLOBAL


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", _D), ("dwFlags", _D), ("time", _D), ("dwExtraInfo", ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", _D), ("time", _D), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT_U(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", _D), ("u", _INPUT_U)]


_ENUM_PROC = ctypes.WINFUNCTYPE(_B, _H, _LP)
for _dll, _sigs in (
    (
        user32,
        {
            "SetProcessDPIAware": ([], _B),
            "GetSystemMetrics": ([_I], _I),
            "GetForegroundWindow": ([], _H),
            "IsIconic": ([_H], _B),
            "ShowWindow": ([_H, _I], _B),
            "BringWindowToTop": ([_H], _B),
            "SetForegroundWindow": ([_H], _B),
            "AttachThreadInput": ([_D, _D, _B], _B),
            "IsWindowVisible": ([_H], _B),
            "GetWindowTextLengthW": ([_H], _I),
            "GetWindowTextW": ([_H, wintypes.LPWSTR, _I], _I),
            "GetWindowRect": ([_H, ctypes.POINTER(_RECT)], _B),
            "GetWindowThreadProcessId": ([_H, ctypes.POINTER(_D)], _D),
            "EnumWindows": ([_ENUM_PROC, _LP], _B),
            "SetCursorPos": ([_I, _I], _B),
            "SendInput": ([_U, ctypes.POINTER(_INPUT), _I], _U),
            "OpenClipboard": ([_H], _B),
            "CloseClipboard": ([], _B),
            "EmptyClipboard": ([], _B),
            "IsClipboardFormatAvailable": ([_U], _B),
            "GetClipboardData": ([_U], wintypes.HANDLE),
            "SetClipboardData": ([_U, wintypes.HANDLE], wintypes.HANDLE),
        },
    ),
    (
        kernel32,
        {
            "GetCurrentThreadId": ([], _D),
            "GlobalAlloc": ([_U, ctypes.c_size_t], _HG),
            "GlobalLock": ([_HG], ctypes.c_void_p),
            "GlobalUnlock": ([_HG], _B),
            "GlobalFree": ([_HG], _HG),
        },
    ),
):
    for _n, (_a, _r) in _sigs.items():
        _f = getattr(_dll, _n)
        _f.argtypes, _f.restype = _a, _r

try:
    _sh = ctypes.WinDLL("shcore", use_last_error=True)
    _sh.SetProcessDpiAwareness.argtypes, _sh.SetProcessDpiAwareness.restype = [_I], ctypes.c_long
    _sh.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

VK_MAP: dict[str, int] = {
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "backspace": 0x08, "bksp": 0x08, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
    "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13,
    "+": 0xBB, "plus": 0xBB, "=": 0xBB, "equals": 0xBB,
    "-": 0xBD, "minus": 0xBD, "_": 0xBD,
    ",": 0xBC, "comma": 0xBC, "<": 0xBC,
    ".": 0xBE, "period": 0xBE, "dot": 0xBE, ">": 0xBE,
    "/": 0xBF, "slash": 0xBF, "?": 0xBF,
    ";": 0xBA, "semicolon": 0xBA, ":": 0xBA,
    "'": 0xDE, "quote": 0xDE,
    "[": 0xDB, "lbracket": 0xDB, "{": 0xDB,
    "]": 0xDD, "rbracket": 0xDD, "}": 0xDD,
    "\\": 0xDC, "backslash": 0xDC, "|": 0xDC,
    "`": 0xC0, "~": 0xC0, "backtick": 0xC0, "tilde": 0xC0,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"},
}
_CLIP_LOCK = threading.Lock()


def _parse_hotkey(raw: str) -> list[int]:
    tokens: list[str] = []
    cur = ""
    for ch in raw.strip():
        if ch == "+":
            if cur.strip():
                tokens.append(cur.strip().lower())
                cur = ""
            else:
                tokens.append("+")
        else:
            cur += ch
    if cur.strip():
        tokens.append(cur.strip().lower())
    if not tokens:
        raise HTTPException(400, "Empty hotkey")
    if bad := next((k for k in tokens if k not in VK_MAP), None):
        raise HTTPException(400, f"Unknown key: {bad}")
    return [VK_MAP[k] for k in tokens]


def _send_inputs(items: list[_INPUT]) -> None:
    if items and (sent := user32.SendInput(len(items), (_INPUT * len(items))(*items), ctypes.sizeof(_INPUT))) != len(items):
        raise HTTPException(500, f"SendInput sent {sent}/{len(items)} (winerr={ctypes.get_last_error()})")


def _virtual_screen() -> tuple[int, int, int, int]:
    vx, vy = int(user32.GetSystemMetrics(76)), int(user32.GetSystemMetrics(77))
    vw, vh = int(user32.GetSystemMetrics(78)), int(user32.GetSystemMetrics(79))
    if vw <= 0 or vh <= 0:
        return 0, 0, int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
    return vx, vy, vw, vh


def _focus_window(target: int) -> bool:
    h = _H(target)
    if user32.IsIconic(h):
        user32.ShowWindow(h, 9)
    if int(user32.GetForegroundWindow() or 0) == target:
        return True
    if user32.SetForegroundWindow(h) and int(user32.GetForegroundWindow() or 0) == target:
        return True
    fg = user32.GetForegroundWindow()
    cur_tid = int(kernel32.GetCurrentThreadId() or 0)
    dummy_pid = _D()
    fg_tid = int(user32.GetWindowThreadProcessId(fg, ctypes.byref(dummy_pid)) or 0) if fg else 0
    attached = False
    try:
        if fg_tid and cur_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        user32.BringWindowToTop(h)
        user32.SetForegroundWindow(h)
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
    if int(user32.GetForegroundWindow() or 0) == target:
        return True
    _k_dn = _INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(0xE8, 0, 0, 0, 0)))
    _k_up = _INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(0xE8, 0, 0x0002, 0, 0)))
    user32.SendInput(2, (_INPUT * 2)(_k_dn, _k_up), ctypes.sizeof(_INPUT))
    user32.BringWindowToTop(h)
    user32.SetForegroundWindow(h)
    return int(user32.GetForegroundWindow() or 0) == target


def _enum_windows() -> list[dict[str, Any]]:
    wins: list[dict[str, Any]] = []

    def _cb(hwnd: int, _lp: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or (n := user32.GetWindowTextLengthW(hwnd)) <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if not (title := buf.value.strip()):
            return True
        r, pid = _RECT(), _D()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        wins.append({
            "hwnd": int(hwnd or 0),
            "pid": int(pid.value),
            "title": title,
            "minimized": bool(user32.IsIconic(hwnd)),
            "rect": {"x": r.left, "y": r.top, "w": r.right - r.left, "h": r.bottom - r.top},
        })
        return True

    user32.EnumWindows(_ENUM_PROC(_cb), 0)
    return wins


def _win_snapshot() -> tuple[int, dict[int, str]]:
    fg = int(user32.GetForegroundWindow() or 0)
    return fg, {w["hwnd"]: w["title"] for w in _enum_windows()}


def _compute_ui_delta(before: tuple[int, dict[int, str]]) -> dict[str, Any]:
    fg0, map0 = before
    fg1, map1 = _win_snapshot()
    opened = [{"hwnd": h, "title": t} for h, t in map1.items() if h not in map0]
    closed = [{"hwnd": h, "title": t} for h, t in map0.items() if h not in map1]
    return {
        "opened_windows": opened,
        "closed_windows": closed,
        "foreground_changed": fg0 != fg1,
        "foreground_hwnd": fg1,
        "foreground_title": map1.get(fg1, ""),
    }


def _open_clipboard(attempts: int = 10, delay: float = 0.025) -> None:
    err = 0
    for _ in range(attempts):
        if user32.OpenClipboard(None):
            return
        err = ctypes.get_last_error()
        time.sleep(delay)
    raise HTTPException(503, f"OpenClipboard failed (winerr={err})")


def _read_clipboard() -> str:
    with _CLIP_LOCK:
        _open_clipboard()
        try:
            if not user32.IsClipboardFormatAvailable(13) or not (h := user32.GetClipboardData(13)) or not (ptr := kernel32.GlobalLock(h)):
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(h)
        finally:
            user32.CloseClipboard()


def _write_clipboard(text: str) -> None:
    data = text.encode("utf-16-le") + b"\x00\x00"
    with _CLIP_LOCK:
        _open_clipboard()
        try:
            if not user32.EmptyClipboard():
                raise HTTPException(503, f"EmptyClipboard failed (winerr={ctypes.get_last_error()})")
            if not (hmem := kernel32.GlobalAlloc(0x0002, len(data))):
                raise HTTPException(500, f"GlobalAlloc failed (winerr={ctypes.get_last_error()})")
            owned = True
            try:
                if not (ptr := kernel32.GlobalLock(hmem)):
                    raise HTTPException(500, f"GlobalLock failed (winerr={ctypes.get_last_error()})")
                try:
                    ctypes.memmove(ptr, data, len(data))
                finally:
                    kernel32.GlobalUnlock(hmem)
                if not user32.SetClipboardData(13, hmem):
                    raise HTTPException(503, f"SetClipboardData failed (winerr={ctypes.get_last_error()})")
                owned = False
            finally:
                if owned:
                    kernel32.GlobalFree(hmem)
        finally:
            user32.CloseClipboard()


# --- Unified Persistent PowerShell REPL + Preloaded .NET UIA + Async Tasks ---
def _kill_tree(pid: int) -> None:
    if pid > 0:
        try:
            subprocess.run(["taskkill.exe", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=5, stdin=subprocess.DEVNULL)
        except Exception:
            pass


_PS_HDR = "$ProgressPreference='SilentlyContinue';[Console]::InputEncoding=[Text.Encoding]::UTF8;[Console]::OutputEncoding=[Text.Encoding]::UTF8;$OutputEncoding=[Text.Encoding]::UTF8\n"
_WORKER_PS = _PS_HDR + r"""Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
function __br_uia([int64]$hv,[int]$md,[int]$mn){$ErrorActionPreference='SilentlyContinue';$w=[Windows.Automation.TreeWalker]::ControlViewWalker;$ns=New-Object Collections.ArrayList
function _wk($e,$d){if($null -eq $e -or $d -gt $md -or $ns.Count -ge $mn){return};try{$c=$e.Current;$r=$c.BoundingRectangle;$ok=(-not [double]::IsInfinity($r.X)) -and (-not [double]::IsNaN($r.X)) -and ($r.Width -gt 0) -and ($r.Height -gt 0)
if($c.Name -or $c.AutomationId -or $ok){$rc=if($ok){@{x=[int]$r.X;y=[int]$r.Y;w=[int]$r.Width;h=[int]$r.Height;cx=[int]($r.X+$r.Width/2);cy=[int]($r.Y+$r.Height/2)}}else{$null}
[void]$ns.Add(@{depth=$d;name=$c.Name;control_type=($c.ControlType.ProgrammaticName -replace '^ControlType\.','');automation_id=$c.AutomationId;enabled=$c.IsEnabled;rect=$rc})}
$ch=$w.GetFirstChild($e);while($null -ne $ch -and $ns.Count -lt $mn){_wk $ch ($d+1);$ch=$w.GetNextSibling($ch)}}catch{}}
try{$h=[IntPtr]::new($hv);$rt=if($h -ne [IntPtr]::Zero){[Windows.Automation.AutomationElement]::FromHandle($h)}else{[Windows.Automation.AutomationElement]::RootElement};_wk $rt 0
if($ns.Count -eq 0){'[]'}elseif($ns.Count -eq 1){'['+($ns[0]|ConvertTo-Json -Depth 5 -Compress)+']'}else{$ns|ConvertTo-Json -Depth 5 -Compress}
}catch{'{"__error__":'+($_.Exception.Message|ConvertTo-Json -Compress)+'}'}}
$null=[scriptblock]::Create('');$null=__br_uia 0 0 1;[Console]::Out.WriteLine('READY');[Console]::Out.Flush()
while($null -ne ($__l=[Console]::In.ReadLine())){if($__l -eq ''){continue};$__p=$__l.Split('|',4);$__k=$__p[0];$__id=$__p[1]
if($__k -eq 'U'){[Console]::Out.WriteLine("__BR_UIA_${__id}__"+(__br_uia ([int64]$__p[2]) ([int]$__p[3].Split(' ')[0]) ([int]$__p[3].Split(' ')[1])));[Console]::Out.Flush();continue}
$__cb=$__p[2];$__mb=$__p[3];$LASTEXITCODE=$null;$__ok=$true
try{if($__cb){Set-Location -LiteralPath ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($__cb))) -ErrorAction Stop}
$__c=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($__mb));[void][scriptblock]::Create($__c);(. ([scriptblock]::Create($__c+"`n`n`$__ok=`$?")))|Out-Default
}catch{$__ok=$false;[Console]::Error.WriteLine(($_|Out-String).TrimEnd())}
$__rc=if($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0){[int]$LASTEXITCODE}elseif(-not $__ok){1}elseif($null -ne $LASTEXITCODE){[int]$LASTEXITCODE}else{0}
[Console]::Out.Write("`n__BR_END_${__id}__${__rc}__$((Get-Location).Path)`n");[Console]::Out.Flush();[Console]::Error.Write("`n__BR_END_${__id}__`n");[Console]::Error.Flush()}"""


class _PsRepl:
    def __init__(self) -> None:
        self._lock, self._proc, self.cwd = threading.Lock(), None, str(Path.cwd())

    def _spawn(self) -> subprocess.Popen[str]:
        p = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _WORKER_PS],
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        if not p.stdout or p.stdout.readline().strip() != "READY":
            _kill_tree(p.pid)
            raise RuntimeError("Persistent PowerShell worker failed to start")
        self._proc = p
        return p

    def _alive(self) -> subprocess.Popen[str]:
        return self._proc if (self._proc and self._proc.poll() is None) else self._spawn()

    def ensure(self) -> subprocess.Popen[str]:
        with self._lock:
            return self._alive()

    @property
    def pid(self) -> int:
        return self.ensure().pid

    def close(self) -> None:
        with self._lock:
            if self._proc:
                _kill_tree(self._proc.pid)
                self._proc = None

    def reset(self) -> int:
        with self._lock:
            if self._proc:
                _kill_tree(self._proc.pid)
                self._proc = None
            self.cwd = str(Path.cwd())
            return self._spawn().pid

    def _send(self, line: str) -> subprocess.Popen[str]:
        p = self._alive()
        try:
            p.stdin.write(line)  # type: ignore[union-attr]
            p.stdin.flush()  # type: ignore[union-attr]
        except OSError:
            _kill_tree(p.pid)
            p = self._spawn()
            p.stdin.write(line)  # type: ignore[union-attr]
            p.stdin.flush()  # type: ignore[union-attr]
        return p

    def uia_dump(self, hwnd: int, max_depth: int, max_nodes: int, timeout: float = 10.0) -> list[Any]:
        md, mn = max(1, min(8, int(max_depth))), max(10, min(400, int(max_nodes)))
        with self._lock:
            uid = uuid.uuid4().hex[:8]
            prefix = f"__BR_UIA_{uid}__"
            p, got = self._send(f"U|{uid}|{int(hwnd)}|{md} {mn}\n"), []

            def _read_tagged() -> None:
                while True:
                    ln = p.stdout.readline()  # type: ignore[union-attr]
                    if not ln:
                        return
                    idx = ln.find(prefix)
                    if idx != -1:
                        got.append(ln[idx + len(prefix):].strip())
                        return

            t = threading.Thread(target=_read_tagged, daemon=True)
            t.start()
            t.join(timeout)
            if t.is_alive():
                _kill_tree(p.pid)
                self._proc = None
                raise HTTPException(504, f"UIA timed out after {timeout}s")
            if not (raw := (got[0] if got else "").strip()):
                _kill_tree(p.pid)
                self._proc = None
                raise HTTPException(502, "UIA worker returned empty output")
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                _kill_tree(p.pid)
                self._proc = None
                raise HTTPException(502, f"UIA invalid JSON: {exc}")
            if isinstance(parsed, dict) and "__error__" in parsed:
                raise HTTPException(502, f"UIA error: {parsed['__error__']}")
            return parsed if isinstance(parsed, list) else [parsed]

    def run(self, command: str, cwd: Optional[str], timeout: Optional[float], max_bytes: Optional[int]) -> dict[str, Any]:
        with self._lock:
            rid, t0 = uuid.uuid4().hex[:8], time.perf_counter()
            p = self._send(
                f"S|{rid}|{base64.b64encode(cwd.encode()).decode() if cwd else ''}|{base64.b64encode(command.encode()).decode()}\n"
            )
            mark, bufs, st = f"__BR_END_{rid}__", {"out": _RingBuf(), "err": _RingBuf()}, {"rc": 0, "cwd": self.cwd, "eof": False}

            def _drain(pipe: Any, key: str) -> None:
                while True:
                    if not (ch := pipe.readline(65536)):
                        st["eof"] = True
                        return
                    if (idx := ch.find(mark)) != -1:
                        if idx > 0:
                            bufs[key].append(ch[:idx])
                        if key == "out":
                            parts = ch[idx + len(mark):].rstrip("\r\n").split("__", 1)
                            try:
                                st["rc"] = int(parts[0])
                            except ValueError:
                                st["rc"] = 0
                            if len(parts) > 1 and parts[1]:
                                st["cwd"] = parts[1]
                        return
                    bufs[key].append(ch)

            t1 = threading.Thread(target=_drain, args=(p.stdout, "out"), daemon=True)
            t2 = threading.Thread(target=_drain, args=(p.stderr, "err"), daemon=True)
            t1.start()
            t2.start()
            dl = None if (not timeout or timeout <= 0) else time.perf_counter() + timeout
            t1.join(None if dl is None else max(0.0, dl - time.perf_counter()))
            t2.join(None if dl is None else max(0.0, dl - time.perf_counter()))
            if t1.is_alive() or t2.is_alive():
                _kill_tree(p.pid)
                self._proc = None
                t1.join(1.5)
                t2.join(1.5)
                try:
                    self._spawn()
                except Exception:
                    pass
                out, _ = trim_output(bufs["out"].text(), max_bytes)
                err, _ = trim_output(bufs["err"].text(), max_bytes)
                return {
                    "mode": "repl",
                    "cwd": self.cwd,
                    "exit_code": -1,
                    "timed_out": True,
                    "elapsed_sec": round(time.perf_counter() - t0, 3),
                    "stdout": out,
                    "stderr": err,
                    "stdout_truncated": True,
                    "stderr_truncated": bufs["err"].dropped,
                    "hint": "REPL reset after timeout; use mode='async' for long or interactive tasks.",
                }
            os_, es_ = bufs["out"].text(), bufs["err"].text()
            if st["eof"]:
                rc, self._proc = p.wait(timeout=3), None
            else:
                os_ = os_[:-1] if os_.endswith("\n") else os_
                es_ = es_[:-1] if es_.endswith("\n") else es_
                rc = st["rc"]
                if st["cwd"] and Path(st["cwd"]).exists():
                    self.cwd = st["cwd"]
            out, ot = trim_output(os_, max_bytes)
            err, et = trim_output(es_, max_bytes)
            return {
                "mode": "repl",
                "cwd": self.cwd,
                "exit_code": rc,
                "elapsed_sec": round(time.perf_counter() - t0, 3),
                "stdout": out,
                "stderr": err,
                "stdout_truncated": ot or bufs["out"].dropped,
                "stderr_truncated": et or bufs["err"].dropped,
            }


def _pump_pipe(pipe: Any, buf: _RingBuf, lock: threading.Lock) -> None:
    if pipe is None:
        return
    try:
        while ch := pipe.readline(65536):
            with lock:
                buf.append(ch)
    finally:
        try:
            pipe.close()
        except Exception:
            pass


class _AsyncTask:
    def __init__(self, tid: str, proc: subprocess.Popen[str]) -> None:
        self.task_id, self.proc, self.started_at, self.finished_at = tid, proc, time.time(), None
        self.lock, self.bufs = threading.Lock(), {"out": _RingBuf(), "err": _RingBuf()}
        for pipe, key in ((proc.stdout, "out"), (proc.stderr, "err")):
            threading.Thread(target=_pump_pipe, args=(pipe, self.bufs[key], self.lock), daemon=True).start()
        threading.Thread(target=lambda: (proc.wait(), setattr(self, "finished_at", time.time())), daemon=True).start()

    def snapshot(self, max_bytes: Optional[int] = None) -> dict[str, Any]:
        with self.lock:
            os_, es_, od, ed = self.bufs["out"].text(), self.bufs["err"].text(), self.bufs["out"].dropped, self.bufs["err"].dropped
        out, ot = trim_output(os_, max_bytes)
        err, et = trim_output(es_, max_bytes)
        rc = self.proc.poll()
        return {
            "task_id": self.task_id,
            "status": "running" if rc is None else "finished",
            "exit_code": rc,
            "elapsed_sec": round((self.finished_at or time.time()) - self.started_at, 2),
            "stdout": out,
            "stderr": err,
            "stdout_truncated": ot or od,
            "stderr_truncated": et or ed,
        }


_repl, _TASKS_LOCK, ASYNC_TASKS = _PsRepl(), threading.Lock(), {}
