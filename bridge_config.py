from __future__ import annotations

import hmac, json, os, secrets, tempfile, threading
from pathlib import Path
from typing import Any, Optional

from fastapi import Header, HTTPException

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
HISTORY_DIR = BASE_DIR / ".bridge_history"
MAX_SNAPSHOT_TXS = 30
MAX_SNAPSHOT_FILE_BYTES = 32 * 1024 * 1024

_DEF_CFG: dict[str, Any] = {
    "host": "127.0.0.1",
    "port": 18765,
    "auth": {"token": ""},
    "engine": {"enable_b_transaction": True},
    "tunnel": {"mode": "quick", "named_tunnel": "", "public_url": ""},
    "defaults": {"shell_timeout_sec": 30, "max_output_bytes": 65536},
}
_CFG_LOCK, _LAST_CFG = threading.Lock(), {}
_INTERACTIVE_TYPES = frozenset({
    "button", "edit", "checkbox", "radiobutton", "combobox", "listitem",
    "menuitem", "tabitem", "hyperlink", "slider", "treeitem", "dataitem",
    "document", "splitbutton", "spinner",
})
_SEARCH_SKIP_DIRS = frozenset({
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".bridge_history",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build", ".idea", ".vscode",
})


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    try:
        parsed = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        if not isinstance(parsed, dict):
            raise ValueError("config root must be object")
        with _CFG_LOCK:
            _LAST_CFG.clear()
            _LAST_CFG.update(parsed)
        return parsed
    except (json.JSONDecodeError, OSError, ValueError):
        with _CFG_LOCK:
            return dict(_LAST_CFG)


def is_b_enabled() -> bool:
    eng = load_config().get("engine")
    if isinstance(eng, dict) and "enable_b_transaction" in eng:
        return bool(eng["enable_b_transaction"])
    return True


def save_config_atomic(cfg: dict[str, Any]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(CONFIG_PATH.parent), prefix=".cfg_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, CONFIG_PATH)
        with _CFG_LOCK:
            _LAST_CFG.clear()
            _LAST_CFG.update(cfg)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _init_token() -> str:
    if env_tok := (os.environ.pop("BRIDGE_TOKEN", None) or "").strip():
        return env_tok
    cfg = load_config()
    if cfg_tok := str((cfg.get("auth") or {}).get("token") or "").strip():
        return cfg_tok
    tok = secrets.token_urlsafe(32)
    save_config_atomic({**_DEF_CFG, **cfg, "auth": {**_DEF_CFG["auth"], **(cfg.get("auth") or {}), "token": tok}})
    return tok


RUNTIME_TOKEN: str = _init_token()


def get_defaults() -> dict[str, int]:
    d = load_config().get("defaults") or {}
    return {
        "shell_timeout_sec": int(d.get("shell_timeout_sec", 30)),
        "max_output_bytes": int(d.get("max_output_bytes", 65536)),
    }


def verify_token(authorization: Optional[str] = Header(default=None)) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing Bearer token")
    if not hmac.compare_digest(authorization[7:].strip(), RUNTIME_TOKEN):
        raise HTTPException(403, "Invalid token")


def trim_output(text: str, max_bytes: Optional[int]) -> tuple[str, bool]:
    cap = get_defaults()["max_output_bytes"] if max_bytes is None else int(max_bytes)
    if cap <= 0:
        return text, False
    raw = text.encode("utf-8", "replace")
    if len(raw) <= cap:
        return text, False
    tail = raw[-cap:]
    cut = 0
    while cut < min(4, len(tail)) and (tail[cut] & 0xC0) == 0x80:
        cut += 1
    return tail[cut:].decode("utf-8", "replace"), True
