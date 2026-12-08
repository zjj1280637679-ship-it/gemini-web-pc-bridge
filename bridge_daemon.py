from __future__ import annotations
import argparse, ctypes, hashlib, json, os, re, secrets, signal, subprocess, sys, threading, time, urllib.request, zipfile
from ctypes import wintypes
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH, RUNTIME_PATH, SERVER_PY = BASE_DIR / "config.json", BASE_DIR / "runtime.json", BASE_DIR / "server.py"
SKILL_DIR, SKILL_ZIP = BASE_DIR / "skill_template", BASE_DIR / "windows-pc-bridge-skill.zip"
MUTEX_NAME, URL_RE = "Local\\GeminiWebPCBridge_Daemon", re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
VALID_MODES = ("ngrok", "worker_fixed", "named", "quick")
NO_WIN, DETACHED = 0x08000000, 0x08000000 | 0x00000008 | 0x00000200

_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
for _n, _a, _r in (
    ("CreateMutexW", [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
    ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
    ("GetExitCodeProcess", [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
    ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
):
    setattr(getattr(_K32, _n), "argtypes", _a)
    setattr(getattr(_K32, _n), "restype", _r)


def is_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0 or not (h := _K32.OpenProcess(0x1000, False, int(pid))):
        return False
    try:
        c = wintypes.DWORD(0)
        return bool(_K32.GetExitCodeProcess(h, ctypes.byref(c))) and c.value == 259
    finally:
        _K32.CloseHandle(h)


def kill_tree(pid: int | None) -> None:
    if pid and pid != os.getpid() and is_pid_alive(pid):
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WIN,
            timeout=5,
        )


def write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load_config() -> dict[str, Any]:
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig")) if CONFIG_PATH.exists() else {}
    except Exception:
        cfg = {}
    cfg.setdefault("host", "127.0.0.1")
    cfg.setdefault("port", 18765)
    cfg.setdefault("auth", {}).setdefault("token", "")
    t = cfg.setdefault("tunnel", {})
    r = cfg.setdefault("relay", {})
    r.setdefault("enabled", False)
    r.setdefault("url", "")
    r.setdefault("secret", "")
    t.setdefault("ngrok_domain", "")
    t.setdefault("named_tunnel", "")
    t.setdefault("public_url", "")
    raw_mode = t.get("mode", "")
    if raw_mode not in VALID_MODES:
        raw_mode = "ngrok" if t.get("ngrok_domain") else "quick"
    t["mode"] = raw_mode
    d = cfg.setdefault("defaults", {})
    d.setdefault("shell_timeout_sec", 30)
    d.setdefault("max_output_bytes", 65536)
    cfg.setdefault("engine", {}).setdefault("enable_b_transaction", True)
    return cfg


def ensure_token(cfg: dict[str, Any]) -> str:
    if tok := str((cfg.get("auth") or {}).get("token") or "").strip():
        return tok
    tok = secrets.token_urlsafe(32)
    cfg.setdefault("auth", {})["token"] = tok
    write_json(CONFIG_PATH, cfg)
    return tok


def _as_mcp_url(raw: str) -> str:
    u = raw.strip().rstrip("/")
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u if u.endswith("/mcp") else u + "/mcp"


def effective_public_url(cfg: dict[str, Any], rt: dict[str, Any] | None = None) -> str:
    """Single source of truth for the public endpoint URL of the configured mode."""
    tun = cfg.get("tunnel") or {}
    rel = cfg.get("relay") or {}
    mode = tun.get("mode", "ngrok")
    if mode == "ngrok":
        return _as_mcp_url(str(tun.get("ngrok_domain") or ""))
    if mode == "worker_fixed":
        return str(rel.get("url") or "").strip().rstrip("/")
    if mode == "named":
        return _as_mcp_url(str(tun.get("public_url") or ""))
    if rt and rt.get("status") == "online" and rt.get("mode") == "quick":
        return _as_mcp_url(str(rt.get("url") or ""))
    return ""


def read_runtime() -> dict[str, Any]:
    try:
        rt = json.loads(RUNTIME_PATH.read_text(encoding="utf-8-sig")) if RUNTIME_PATH.exists() else {"status": "offline"}
    except Exception:
        return {"status": "offline"}
    if not is_pid_alive(rt.get("pid")):
        rt["status"] = "offline"
    return rt


def skill_zip_status(expected_url: str, expected_token: str) -> tuple[bool, str]:
    """Check whether windows-pc-bridge-skill.zip on disk matches template + expected URL/token."""
    if not SKILL_ZIP.exists():
        return False, "尚未生成 Skill.zip"
    if not expected_url:
        return False, "当前模式尚未获得有效 PC_URL"
    try:
        files = [
            p for p in sorted(SKILL_DIR.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
            and p.relative_to(SKILL_DIR).as_posix() != "assets/endpoint.json" and not p.name.endswith(".example.json")
        ]
        zm = SKILL_ZIP.stat().st_mtime
        if any(p.stat().st_mtime > zm for p in files):
            return False, "Skill 模板已更新，需要刷新 Skill.zip"
        with zipfile.ZipFile(SKILL_ZIP, "r") as zf:
            ep = json.loads(zf.read("assets/endpoint.json").decode("utf-8"))
            if ep.get("mcp_url") != expected_url or ep.get("auth_key") != expected_token:
                return False, "Skill.zip 内的 MCP 地址或密钥与当前配置不一致"
        return True, "Skill.zip 已同步（标准 MCP 端点与密钥一致）"
    except Exception as exc:
        return False, f"Skill.zip 校验失败: {exc}"


def build_skill_zip(url: str, token: str, force: bool = False) -> bool:
    if not SKILL_DIR.exists():
        return False
    final_url = url.strip().rstrip("/") if ".workers.dev" in url else _as_mcp_url(url)
    ep = (json.dumps({"mcp_url": final_url, "auth_key": token}, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    files = [
        p for p in sorted(SKILL_DIR.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        and p.relative_to(SKILL_DIR).as_posix() != "assets/endpoint.json" and not p.name.endswith(".example.json")
    ]
    want = {p.relative_to(SKILL_DIR).as_posix() for p in files} | {"assets/endpoint.json"}
    if not force and SKILL_ZIP.exists():
        try:
            zm = SKILL_ZIP.stat().st_mtime
            if all(p.stat().st_mtime <= zm for p in files):
                with zipfile.ZipFile(SKILL_ZIP, "r") as zf:
                    pi = zf.getinfo("scripts/pc_bridge.py")
                    if (
                        set(zf.namelist()) == want
                        and zf.read("assets/endpoint.json") == ep
                        and pi.create_system == 3
                        and ((pi.external_attr >> 16) & 0o777) == 0o755
                    ):
                        return False
        except Exception:
            pass
    tmp = SKILL_ZIP.with_name(f".skill.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in files:
                rel = p.relative_to(SKILL_DIR).as_posix()
                zi = zipfile.ZipInfo(rel, max((1980, 1, 1, 0, 0, 0), time.localtime(p.stat().st_mtime)[:6]))
                zi.create_system = 3
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = (0o100755 if rel == "scripts/pc_bridge.py" else 0o100644) << 16
                zf.writestr(zi, p.read_bytes())
            ei = zipfile.ZipInfo("assets/endpoint.json", time.localtime()[:6])
            ei.create_system = 3
            ei.compress_type = zipfile.ZIP_DEFLATED
            ei.external_attr = 0o100644 << 16
            zf.writestr(ei, ep)
        os.replace(tmp, SKILL_ZIP)
        return True
    finally:
        tmp.unlink(missing_ok=True)


def python_exe() -> str:
    return str(e) if (e := Path(sys.executable).with_name("python.exe")).exists() else sys.executable


def start_daemon_detached() -> None:
    subprocess.Popen(
        [python_exe(), str(Path(__file__).resolve())],
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=DETACHED,
        close_fds=True,
    )


def _sync_relay(relay_url: str, secret: str, target: str | None, token: str = "") -> tuple[bool, str]:
    base = relay_url.strip().rstrip("/")
    if not base or not secret:
        return False, "Worker 中继未配置 URL 或 Secret"
    method = "PUT" if target else "DELETE"
    body = json.dumps({"target": target, "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest()}).encode("utf-8") if target else None
    hdrs = {"X-Register-Token": secret, "User-Agent": "GeminiWebPCBridge/2.3", "Content-Type": "application/json"}
    req = urllib.request.Request(f"{base}/_register", data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return 200 <= r.status < 300, ""
    except Exception as exc:
        return False, str(exc)


def stop_daemon(wait_sec: float = 4.0) -> None:
    rt = read_runtime() if RUNTIME_PATH.exists() else {}
    cfg = load_config()
    rel = cfg.get("relay") or {}
    if rel.get("url") and rel.get("secret"):
        _sync_relay(rel["url"], rel["secret"], None)
    old_pid = rt.get("pid")
    for k in ("cf_pid", "server_pid", "pid"):
        kill_tree(rt.get(k))
    deadline = time.monotonic() + wait_sec
    while old_pid and is_pid_alive(old_pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    write_json(
        RUNTIME_PATH,
        {
            "pid": None,
            "server_pid": None,
            "cf_pid": None,
            "status": "offline",
            "url": "",
            "upstream_url": "",
            "token": "",
            "mode": rt.get("mode", (cfg.get("tunnel") or {}).get("mode", "worker_fixed")),
            "named_tunnel": "",
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        },
    )


def restart_daemon() -> None:
    """Strictly serialized stop -> wait-exit -> start to prevent Mutex(183) races."""
    stop_daemon(wait_sec=4.0)
    time.sleep(0.2)
    start_daemon_detached()


def _health(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def run_daemon(stop_evt: threading.Event | None = None) -> None:
    mutex = _K32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == 183:
        if mutex:
            _K32.CloseHandle(mutex)
        return
    stop_evt = stop_evt or threading.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(s, lambda *_: stop_evt.set())
        except Exception:
            pass
    cfg = load_config()
    host = str(cfg.get("host", "127.0.0.1")).strip()
    if host.lower() not in {"127.0.0.1", "localhost", "::1"}:
        host = "127.0.0.1"
    port, token = int(cfg.get("port", 18765)), ensure_token(cfg)
    tun, rel = cfg["tunnel"], cfg.get("relay") or {}
    mode = tun.get("mode") if tun.get("mode") in VALID_MODES else "ngrok"
    ngrok_dom = str(tun.get("ngrok_domain") or "").strip().replace("https://", "").replace("http://", "").strip("/")
    named = str(tun.get("named_tunnel") or "").strip()
    pub_url = _as_mcp_url(str(tun.get("public_url") or ""))
    ngrok_url = _as_mcp_url(ngrok_dom)
    relay_url = str(rel.get("url") or "").strip().rstrip("/")
    relay_secret = str(rel.get("secret") or "").strip()
    local_url = f"http://{f'[{host}]' if ':' in host else host}:{port}"
    sproc = cproc = None
    cf_url = cf_err = synced_cf = ""
    cf_reg = False
    cf_t0 = 0.0
    backoff = 2.0
    last_rt = last_zip = None

    def write_rt(status: str, url: str = "", error: str = "") -> None:
        nonlocal last_rt, last_zip
        sp = sproc.pid if sproc and sproc.poll() is None else None
        cp = cproc.pid if cproc and cproc.poll() is None else None
        sig = (status, url, cf_url, error, sp, cp)
        if sig != last_rt:
            write_json(
                RUNTIME_PATH,
                {
                    "pid": os.getpid(),
                    "server_pid": sp,
                    "cf_pid": cp,
                    "status": status,
                    "url": url,
                    "upstream_url": cf_url,
                    "token": token,
                    "mode": mode,
                    "ngrok_domain": ngrok_dom if mode == "ngrok" else "",
                    "named_tunnel": named if mode == "named" else "",
                    "port": port,
                    "error": error,
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                },
            )
            last_rt = sig
        if status == "online" and url and (url != last_zip or not SKILL_ZIP.exists()):
            try:
                build_skill_zip(url, token)
                last_zip = url
            except Exception:
                pass

    def pump_cf(p: subprocess.Popen) -> None:
        nonlocal cf_url, cf_err, cf_reg
        for ln in iter(p.stdout.readline, "") if p.stdout else []:
            if (m := URL_RE.search(ln)) and not cf_url:
                cf_url = m.group(0) if mode == "worker_fixed" else _as_mcp_url(m.group(0))
            elif "Registered tunnel connection" in ln or "started tunnel" in ln:
                cf_reg = True
            elif "ERR" in ln or "lvl=eror" in ln or "failed" in ln.lower():
                cf_err = ln.strip()[-180:]
        if p.stdout:
            p.stdout.close()

    try:
        init_url = ngrok_url if mode == "ngrok" else (relay_url if mode == "worker_fixed" else (pub_url if mode == "named" else ""))
        if init_url:
            build_skill_zip(init_url, token)
        write_rt("starting", init_url)
        while not stop_evt.is_set():
            if sproc is None or sproc.poll() is not None:
                write_rt("starting" if sproc is None else "reconnecting", init_url or cf_url)
                sproc = subprocess.Popen(
                    [python_exe(), str(SERVER_PY)],
                    cwd=str(BASE_DIR),
                    env={**os.environ, "BRIDGE_TOKEN": token},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=NO_WIN,
                )
                for _ in range(32):
                    if stop_evt.is_set() or sproc.poll() is not None or _health(local_url):
                        break
                    stop_evt.wait(0.25)
                if not _health(local_url):
                    write_rt("reconnecting", init_url, error="server.py 健康检查失败")
                    kill_tree(sproc.pid)
                    sproc = None
                    stop_evt.wait(2.0)
                    continue
            if mode == "ngrok" and not ngrok_dom:
                write_rt("error", "", error="ngrok 模式必须填写固定域名")
                stop_evt.wait(2.0)
                continue
            if mode == "worker_fixed" and (not relay_url or not relay_secret):
                write_rt("error", relay_url, error="Worker 固定入口未配置 url 或 secret")
                stop_evt.wait(2.0)
                continue
            if mode == "named" and (not named or not pub_url):
                write_rt("error", pub_url, error="自有域名模式必须填写隧道名称和固定域名")
                stop_evt.wait(2.0)
                continue
            if cproc is None or cproc.poll() is not None:
                if cproc is not None:
                    backoff = 2.0 if (time.monotonic() - cf_t0) > 30 else min(10.0, backoff * 1.5)
                    write_rt("reconnecting", init_url, error=cf_err or f"隧道进程退出 ({cproc.returncode})")
                    if stop_evt.wait(backoff):
                        break
                cf_url, cf_err, cf_reg, cf_t0 = (init_url if mode in ("ngrok", "named") else ""), "", False, time.monotonic()
                synced_cf = ""
                if mode == "ngrok":
                    cmd = ["ngrok", "http", f"--url={ngrok_dom}", str(port), "--log=stdout", "--log-format=logfmt"]
                elif mode == "named":
                    cmd = ["cloudflared", "tunnel", "--protocol", "http2", "run", named]
                else:
                    cmd = ["cloudflared", "tunnel", "--url", local_url, "--protocol", "http2", "--no-autoupdate"]
                try:
                    cproc = subprocess.Popen(
                        cmd,
                        cwd=str(BASE_DIR),
                        env={k: v for k, v in os.environ.items() if k != "BRIDGE_TOKEN"},
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=NO_WIN,
                    )
                    threading.Thread(target=pump_cf, args=(cproc,), daemon=True).start()
                    write_rt("starting", init_url)
                except Exception as exc:
                    write_rt("reconnecting", init_url, error=str(exc))
                    cproc = None
                    stop_evt.wait(backoff)
                    continue
            if mode in ("ngrok", "named"):
                if (cf_reg or (time.monotonic() - cf_t0) >= 3.0) and cproc.poll() is None:
                    write_rt("online", init_url)
            elif mode == "worker_fixed":
                if cf_url and (cf_reg or (time.monotonic() - cf_t0) >= 8.0):
                    if synced_cf != cf_url:
                        ok, rerr = _sync_relay(relay_url, relay_secret, cf_url, token)
                        if ok:
                            synced_cf = cf_url
                            write_rt("online", relay_url)
                        else:
                            write_rt("reconnecting", relay_url, error=f"Worker 注册失败: {rerr}")
                            stop_evt.wait(2.0)
                    else:
                        write_rt("online", relay_url)
                elif (time.monotonic() - cf_t0) > 35:
                    kill_tree(cproc.pid)
            else:  # quick
                if cf_url and (cf_reg or (time.monotonic() - cf_t0) >= 8.0):
                    write_rt("online", cf_url)
                elif (time.monotonic() - cf_t0) > 35:
                    kill_tree(cproc.pid)
            stop_evt.wait(0.5)
    finally:
        if mode == "worker_fixed" and relay_url and relay_secret:
            _sync_relay(relay_url, relay_secret, None)
        kill_tree(cproc.pid if cproc else None)
        kill_tree(sproc.pid if sproc else None)
        write_json(
            RUNTIME_PATH,
            {
                "pid": None,
                "server_pid": None,
                "cf_pid": None,
                "status": "offline",
                "url": "",
                "upstream_url": "",
                "token": "",
                "mode": mode,
                "ngrok_domain": "",
                "named_tunnel": "",
                "port": port,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            },
        )
        if mutex:
            _K32.CloseHandle(mutex)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--restart", action="store_true")
    ap.add_argument("--mode", choices=VALID_MODES)
    ap.add_argument("--named-tunnel")
    ap.add_argument("--public-url")
    a = ap.parse_args()
    if a.stop:
        stop_daemon()
    elif a.restart:
        restart_daemon()
    else:
        if a.mode or a.named_tunnel is not None or a.public_url is not None:
            c = load_config()
            upd = {
                k: v
                for k, v in (
                    ("mode", a.mode),
                    ("named_tunnel", a.named_tunnel.strip() if a.named_tunnel is not None else None),
                    ("public_url", a.public_url.strip().rstrip("/") if a.public_url is not None else None),
                )
                if v is not None
            }
            c["tunnel"].update(upd)
            write_json(CONFIG_PATH, c)
        run_daemon()
