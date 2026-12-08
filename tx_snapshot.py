from __future__ import annotations

import json, os, shutil, tempfile, threading, time, uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from fastapi import HTTPException

from bridge_config import HISTORY_DIR, MAX_SNAPSHOT_FILE_BYTES, MAX_SNAPSHOT_TXS

# --- Atomic File Transaction Snapshot & Rollback Manager (Shared by System A & System B) ---
_TX_LOCK = threading.Lock()
_TX_TLS = threading.local()


class _TxSession:
    def __init__(self, label: str) -> None:
        ts = time.strftime("%Y%m%d_%H%M%S")
        self.tx_id = f"tx_{ts}_{uuid.uuid4().hex[:6]}"
        self.label = label
        self.created_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.tx_dir = HISTORY_DIR / self.tx_id
        self.entries: dict[str, dict[str, Any]] = {}
        self.committed = False
        self.rolled_back = False

    def snapshot_before_write(self, p: Path) -> None:
        norm = os.path.normcase(str(p))
        with _TX_LOCK:
            if norm in self.entries:
                return
            if p.exists():
                if not p.is_file():
                    raise HTTPException(400, f"Target is not a regular file: {p}")
                sz = p.stat().st_size
                if sz <= MAX_SNAPSHOT_FILE_BYTES:
                    self.tx_dir.mkdir(parents=True, exist_ok=True)
                    bak_name = f"{len(self.entries):03d}_{p.name}.bak"
                    shutil.copy2(p, self.tx_dir / bak_name)
                    self.entries[norm] = {"path": str(p), "existed": True, "backup": bak_name, "orig_bytes": sz}
                else:
                    self.entries[norm] = {"path": str(p), "existed": True, "backup": None, "orig_bytes": sz, "unbacked_large": True}
            else:
                self.entries[norm] = {"path": str(p), "existed": False, "backup": None, "orig_bytes": 0}

    @property
    def touched_files(self) -> list[str]:
        return [e["path"] for e in self.entries.values()]

    def commit(self) -> Optional[str]:
        with _TX_LOCK:
            if not self.entries or self.rolled_back:
                if self.tx_dir.exists():
                    shutil.rmtree(self.tx_dir, ignore_errors=True)
                return None
            self.tx_dir.mkdir(parents=True, exist_ok=True)
            manifest = {
                "tx_id": self.tx_id,
                "label": self.label,
                "created_at": self.created_at,
                "files": list(self.entries.values()),
            }
            (self.tx_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            self.committed = True
            _prune_snapshots_locked()
            return self.tx_id

    def rollback(self) -> dict[str, Any]:
        with _TX_LOCK:
            restored, deleted, skipped = [], [], []
            for entry in reversed(list(self.entries.values())):
                target = Path(entry["path"])
                try:
                    if entry["existed"]:
                        bak = entry.get("backup")
                        if bak and (self.tx_dir / bak).is_file():
                            target.parent.mkdir(parents=True, exist_ok=True)
                            fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".rb_", suffix=".tmp")
                            os.close(fd)
                            shutil.copy2(self.tx_dir / bak, tmp)
                            os.replace(tmp, target)
                            restored.append(str(target))
                        else:
                            skipped.append(str(target))
                    else:
                        if target.is_file():
                            target.unlink()
                            deleted.append(str(target))
                except Exception as exc:
                    skipped.append(f"{target} ({exc})")
            self.rolled_back = True
            if self.tx_dir.exists():
                shutil.rmtree(self.tx_dir, ignore_errors=True)
            return {"tx_id": self.tx_id, "restored": restored, "deleted_new": deleted, "skipped": skipped}


def _prune_snapshots_locked() -> None:
    if not HISTORY_DIR.is_dir():
        return
    dirs = sorted([d for d in HISTORY_DIR.iterdir() if d.is_dir() and (d / "manifest.json").is_file()], key=lambda d: d.name)
    while len(dirs) > MAX_SNAPSHOT_TXS:
        old = dirs.pop(0)
        shutil.rmtree(old, ignore_errors=True)


@contextmanager
def _ambient_tx(label: str) -> Iterator[tuple[_TxSession, bool]]:
    cur = getattr(_TX_TLS, "session", None)
    if cur is not None:
        yield cur, False
        return
    tx = _TxSession(label)
    _TX_TLS.session = tx
    try:
        yield tx, True
    finally:
        _TX_TLS.session = None


def _list_saved_txs() -> list[dict[str, Any]]:
    if not HISTORY_DIR.is_dir():
        return []
    out = []
    for d in sorted([x for x in HISTORY_DIR.iterdir() if x.is_dir()], key=lambda x: x.name, reverse=True):
        mp = d / "manifest.json"
        if mp.is_file():
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
                out.append({
                    "tx_id": m["tx_id"],
                    "label": m.get("label", ""),
                    "created_at": m.get("created_at", ""),
                    "files": [f["path"] for f in m.get("files", [])],
                })
            except Exception:
                pass
    return out


def _undo_saved_tx(tx_id: Optional[str] = None) -> dict[str, Any]:
    with _TX_LOCK:
        txs = _list_saved_txs()
        if not txs:
            raise HTTPException(404, "No saved write transactions available to roll back")
        chosen_id = tx_id.strip() if (tx_id and tx_id.strip()) else txs[0]["tx_id"]
        tx_dir = HISTORY_DIR / chosen_id
        mp = tx_dir / "manifest.json"
        if not mp.is_file():
            raise HTTPException(404, f"Transaction not found: {chosen_id}")
        m = json.loads(mp.read_text(encoding="utf-8"))
        restored, deleted, skipped = [], [], []
        for entry in reversed(m.get("files", [])):
            target = Path(entry["path"])
            try:
                if entry.get("existed"):
                    bak = entry.get("backup")
                    if bak and (tx_dir / bak).is_file():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".rb_", suffix=".tmp")
                        os.close(fd)
                        shutil.copy2(tx_dir / bak, tmp)
                        os.replace(tmp, target)
                        restored.append(str(target))
                    else:
                        skipped.append(str(target))
                else:
                    if target.is_file():
                        target.unlink()
                        deleted.append(str(target))
            except Exception as exc:
                skipped.append(f"{target} ({exc})")
        shutil.rmtree(tx_dir, ignore_errors=True)
        return {"ok": True, "rolled_back_tx_id": chosen_id, "label": m.get("label", ""), "restored": restored, "deleted_new": deleted, "skipped": skipped}
