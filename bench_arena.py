#!/usr/bin/env python3
"""Standalone First-Principles Unsaturated Benchmark Arena for Gemini Web PC Bridge (v2.2+).

Usage on Windows PC (auto-reads local config.json and tests http://127.0.0.1:18765/mcp):
    python bench_arena.py

Or test through your public tunnel:
    python bench_arena.py --public
    python bench_arena.py --url https://your-domain/mcp --key YOUR_TOKEN
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
from pathlib import Path
import os
import statistics
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "skill_template" / "scripts"))
from pc_bridge import MCPClient, extract_and_save_images  # noqa: E402

# v2.1 Remote Tunnel Baseline Anchor (BCI = 100.0)
V21_ANCHOR = {
    "M1_batch32_speedup": 31.345,
    "M2_pipe_256KB_mb_s": 0.362,
    "M3_wire_efficiency": 0.7193,
    "M4_crop_perception_density": 0.4595,
    "M5_closed_loop_action_fps": 5.847,
}

ARENA_TK_CODE = r'''import ctypes, json, os, sys
try:
    ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
import tkinter as tk

arena_dir = os.path.dirname(os.path.abspath(__file__))
state_file = os.path.join(arena_dir, "arena_state.json")
stop_file = os.path.join(arena_dir, "stop.flag")
tag = sys.argv[1] if len(sys.argv) > 1 else "default"

root = tk.Tk()
root.title(f"GeminiArenaTarget_{tag}")
root.geometry("760x560+260+180")
root.configure(bg="#0f172a")
root.attributes("-topmost", True)

state = {
    "ready": False,
    "title": f"GeminiArenaTarget_{tag}",
    "clicks": {"TL": 0, "C": 0, "BR": 0},
    "click_coords": [],
    "hotkeys": [],
    "text_content": "",
    "targets": {},
}

def save_state():
    state["text_content"] = txt.get("1.0", "end-1c")
    tmp = state_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, state_file)

tk.Label(root, text=f"Gemini First-Principles Arena [{tag}] (Per-Monitor DPI)", bg="#0f172a", fg="#38bdf8", font=("Segoe UI", 11, "bold")).pack(pady=(10, 6))
grid_frame = tk.Frame(root, bg="#1e293b", width=700, height=220)
grid_frame.pack(padx=20, pady=6, fill="x")
grid_frame.pack_propagate(False)

def on_target(name, ev=None):
    state["clicks"][name] = state["clicks"].get(name, 0) + 1
    if ev is not None:
        state["click_coords"].append({"target": name, "x_root": ev.x_root, "y_root": ev.y_root})
    status_var.set(f"Clicked {name} ({state['clicks'][name]}) | Hotkeys: {','.join(state['hotkeys'])}")
    save_state()

btn_tl = tk.Button(grid_frame, text="Target_TL", bg="#0284c7", fg="white", font=("Consolas", 10, "bold"))
btn_tl.place(x=24, y=20, width=150, height=50)
btn_tl.bind("<Button-1>", lambda e: on_target("TL", e))

btn_c = tk.Button(grid_frame, text="Target_C", bg="#0d9488", fg="white", font=("Consolas", 10, "bold"))
btn_c.place(x=275, y=85, width=150, height=50)
btn_c.bind("<Button-1>", lambda e: on_target("C", e))

btn_br = tk.Button(grid_frame, text="Target_BR", bg="#7c3aed", fg="white", font=("Consolas", 10, "bold"))
btn_br.place(x=520, y=150, width=150, height=50)
btn_br.bind("<Button-1>", lambda e: on_target("BR", e))

txt = tk.Text(root, height=5, bg="#090d16", fg="#f8fafc", insertbackground="#38bdf8", font=("Segoe UI", 10))
txt.pack(padx=20, pady=10, fill="x")
txt.bind("<KeyRelease>", lambda e: save_state())

status_var = tk.StringVar(value="Arena Ready")
tk.Label(root, textvariable=status_var, bg="#0f172a", fg="#10b981", font=("Consolas", 9)).pack(pady=4)

def on_hk(label):
    state["hotkeys"].append(label)
    status_var.set(f"Hotkey: {label} | Clicks: {state['clicks']}")
    save_state()
    return "break"

for seq, name in (("<Control-plus>", "Ctrl+plus"), ("<Control-equal>", "Ctrl+plus"), ("<Control-minus>", "Ctrl+minus")):
    root.bind_all(seq, lambda e, n=name: on_hk(n))

def center_of(w):
    return {
        "x": w.winfo_rootx(), "y": w.winfo_rooty(), "w": w.winfo_width(), "h": w.winfo_height(),
        "cx": w.winfo_rootx() + w.winfo_width() // 2, "cy": w.winfo_rooty() + w.winfo_height() // 2,
    }

def mark_ready():
    root.update_idletasks()
    state["targets"] = {"TL": center_of(btn_tl), "C": center_of(btn_c), "BR": center_of(btn_br), "INPUT": center_of(txt)}
    state["ready"] = True
    save_state()

def poll_stop():
    if os.path.exists(stop_file):
        save_state()
        root.destroy()
        return
    root.after(120, poll_stop)

root.after(280, mark_ready)
root.after(120, poll_stop)
root.after(45000, root.destroy)
root.mainloop()
'''


def resolve_endpoint(ns: argparse.Namespace) -> tuple[str, str]:
    if ns.url and ns.key:
        return ns.url, ns.key
    cfg_path = ROOT / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig")) if cfg_path.exists() else {}
    tok = ns.key or str((cfg.get("auth") or {}).get("token") or "").strip()
    if ns.url:
        return ns.url, tok
    if ns.public:
        tun = cfg.get("tunnel") or {}
        mode = tun.get("mode", "ngrok")
        if mode == "ngrok" and tun.get("ngrok_domain"):
            return f"https://{str(tun['ngrok_domain']).strip('/')}/mcp", tok
        if mode == "named" and tun.get("public_url"):
            return f"{str(tun['public_url']).rstrip('/')}/mcp", tok
    host = cfg.get("host", "127.0.0.1")
    port = int(cfg.get("port", 18765))
    return f"http://{host}:{port}/mcp", tok


def parse_tool_json(res: dict) -> dict:
    if "error" in res:
        raise RuntimeError(f"JSON-RPC error: {res['error']}")
    r = res.get("result", {})
    txt = (r.get("content") or [{}])[0].get("text", "{}")
    if r.get("isError"):
        raise RuntimeError(f"Tool error: {txt}")
    return json.loads(txt)


def actual_wire_bytes(res: dict) -> int:
    return int(res.get("_wire_bytes") or len(json.dumps(res, ensure_ascii=False).encode("utf-8")))


def main() -> None:
    ap = argparse.ArgumentParser(description="Run First-Principles Unsaturated BCI Arena.")
    ap.add_argument("--url", default="")
    ap.add_argument("--key", default="")
    ap.add_argument("--public", action="store_true", help="Benchmark via configured public tunnel instead of localhost")
    ap.add_argument("--out-dir", default=str(ROOT / "arena_captures"))
    ns = ap.parse_args()

    url, key = resolve_endpoint(ns)
    if not url or not key:
        print("Missing endpoint URL or token (check config.json or pass --url / --key).", file=sys.stderr)
        sys.exit(2)

    client = MCPClient(url, key, timeout=65, retries=2)
    client.connect()
    init_info = parse_tool_json(client.call_tool("Info", {}, retryable=True))
    init_cwd = init_info["cwd"]
    init_clip = parse_tool_json(client.call_tool("Act", {"op": "clipboard_get"})).get("text", "")
    arena_tag = uuid.uuid4().hex[:6]
    arena_rel_dir = f"temp_arena_{arena_tag}"

    report: dict = {"endpoint": client.mcp_url, "server": client.server_info, "dimensions": {}}
    try:
        # 1. Transport & Batch Amortization
        lats = []
        for _ in range(4):
            t0 = time.perf_counter()
            parse_tool_json(client.call_tool("Info", {}))
            lats.append(time.perf_counter() - t0)
        t1 = statistics.median(lats)

        t0 = time.perf_counter()
        b32 = parse_tool_json(client.call_tool("Batch", {"steps": [{"tool": "Info", "args": {}} for _ in range(32)]}))
        tb32 = time.perf_counter() - t0
        assert b32["all_ok"]
        s32 = round((32 * t1) / max(1e-6, tb32), 3)
        report["dimensions"]["1_transport"] = {"single_median_ms": round(t1 * 1000, 2), "batch32_ms": round(tb32 * 1000, 2), "batch32_speedup": s32}

        # 2. Stateful Pipe + GZip Wire Throughput
        t0 = time.perf_counter()
        raw_256 = client.call_tool("Shell", {"command": "[Console]::Out.WriteLine(('A' * 262144))", "max_output_bytes": 270000})
        el_256 = time.perf_counter() - t0
        p256 = parse_tool_json(raw_256)
        mb_s = round((262144 / (1024 * 1024)) / max(1e-6, el_256), 3)
        report["dimensions"]["2_stateful_pipe"] = {
            "exact_256KB": len(p256["stdout"].strip()) == 262144,
            "wire_bytes_compressed": actual_wire_bytes(raw_256),
            "throughput_mb_s": mb_s,
        }

        # 3. Lossless Prime-Byte (1021B) Pagination + Binary Wire Efficiency
        parse_tool_json(client.call_tool("Shell", {"command": f"New-Item -ItemType Directory -Force -Path '{arena_rel_dir}' | Out-Null"}))
        full_utf8 = "".join(f"L{i:03d}|第一性原理·无损分页|Emoji🚀🎯🧬|Math∑∫∇|Tail_{i*7}\n" for i in range(1, 81))
        sha_exp = hashlib.sha256(full_utf8.encode("utf-8")).hexdigest()
        parse_tool_json(client.call_tool("FileWrite", {"path": f"{arena_rel_dir}/utf8_torture.txt", "content": full_utf8}))
        chunks, cur_ln, pages = [], 1, 0
        while pages < 40:
            pages += 1
            pd = parse_tool_json(client.call_tool("FileRead", {"path": f"{arena_rel_dir}/utf8_torture.txt", "start_line": cur_ln, "max_output_bytes": 1021}))
            chunks.append(pd["content"])
            if not pd["truncated"]:
                break
            cur_ln = pd["next_line"]
        joined = "".join(chunks)
        retention = round(len(joined.encode("utf-8")) / len(full_utf8.encode("utf-8")), 4)
        sha_exact = (hashlib.sha256(joined.encode("utf-8")).hexdigest() == sha_exp)

        bin_raw = os.urandom(32768)
        parse_tool_json(client.call_tool("FileWrite", {"path": f"{arena_rel_dir}/rand.bin", "base64": base64.b64encode(bin_raw).decode("ascii")}))
        bin_rpc = client.call_tool("FileRead", {"path": f"{arena_rel_dir}/rand.bin", "base64": True})
        eta_wire = round(len(bin_raw) / max(1, actual_wire_bytes(bin_rpc)), 4)
        report["dimensions"]["3_byte_stream"] = {
            "prime_1021B_pages": pages,
            "prime_pagination_sha256_exact": sha_exact,
            "prime_pagination_retention": retention,
            "binary_wire_efficiency": eta_wire,
        }

        # 4 & 5. Spatial Bijection (WebP + interactive_only + crop_to_target) & Closed-Loop Actuation
        setup = parse_tool_json(client.call_tool("Batch", {"steps": [
            {"tool": "FileWrite", "args": {"path": f"{arena_rel_dir}/arena_window.py", "content": ARENA_TK_CODE}},
            {"tool": "Shell", "args": {"command": f"python '{arena_rel_dir}/arena_window.py' '{arena_tag}'", "mode": "async"}},
            {"tool": "Act", "args": {"op": "wait_window", "title_contains": f"GeminiArenaTarget_{arena_tag}", "timeout_sec": 8.0}},
            {"tool": "Act", "args": {"op": "sleep", "seconds": 0.45}},
            {"tool": "FileRead", "args": {"path": f"{arena_rel_dir}/arena_state.json"}},
        ]}))
        arena_hwnd = setup["results"][2]["result"]["window"]["hwnd"]
        gt_state = json.loads(setup["results"][4]["result"]["content"])

        t_obs = time.perf_counter()
        rpc_crop = client.call_tool("Observe", {
            "hwnd": arena_hwnd, "crop_to_target": True, "interactive_only": True, "format": "webp", "max_width": 960, "max_depth": 4, "max_nodes": 50,
        })
        el_crop = time.perf_counter() - t_obs
        kb_crop = actual_wire_bytes(rpc_crop) / 1024.0
        obs_crop = parse_tool_json(rpc_crop)
        shot = obs_crop["screenshot"]
        ox, oy = shot["origin"]
        sx, sy = shot["scale"]
        valid_uia = max(1, obs_crop.get("uia", {}).get("count", 1))
        dens_crop = round(valid_uia / max(1e-6, kb_crop * el_crop), 4)
        report["dimensions"]["4_spatial_bijection"] = {"crop_webp_wire_kb": round(kb_crop, 2), "density_nodes_per_kb_s": dens_crop}

        def via_bijection(pt: dict) -> tuple[int, int]:
            return int(round(ox + round((pt["cx"] - ox) / sx) * sx)), int(round(oy + round((pt["cy"] - oy) / sy) * sy))

        tl_xy, c_xy, br_xy, inp_xy = (via_bijection(gt_state["targets"][k]) for k in ("TL", "C", "BR", "INPUT"))
        probe_text = "第一性原理_Arena🚀\n第二行_v2.2_OK"

        t_act0 = time.perf_counter()
        rpc_act = client.call_tool("Batch", {"steps": [
            {"tool": "Act", "args": {"op": "focus", "hwnd": arena_hwnd}},
            {"tool": "Act", "args": {"op": "mouse", "action": "click", "x": tl_xy[0], "y": tl_xy[1]}},
            {"tool": "Act", "args": {"op": "mouse", "action": "click", "x": c_xy[0], "y": c_xy[1]}},
            {"tool": "Act", "args": {"op": "mouse", "action": "click", "x": br_xy[0], "y": br_xy[1]}},
            {"tool": "Act", "args": {"op": "mouse", "action": "click", "x": inp_xy[0], "y": inp_xy[1]}},
            {"tool": "Act", "args": {"op": "keyboard", "text": probe_text}},
            {"tool": "Act", "args": {"op": "keyboard", "hotkey": "Ctrl++"}},
            {"tool": "Act", "args": {"op": "sleep", "seconds": 0.15}},
            {"tool": "Observe", "args": {"hwnd": arena_hwnd, "crop_to_target": True, "format": "webp", "max_width": 800}},
            {"tool": "FileRead", "args": {"path": f"{arena_rel_dir}/arena_state.json"}},
            {"tool": "FileWrite", "args": {"path": f"{arena_rel_dir}/stop.flag", "content": "stop"}},
        ]})
        t_act = time.perf_counter() - t_act0
        saved_imgs = extract_and_save_images(rpc_act, ns.out_dir, "arena_v22")
        act_res = parse_tool_json(rpc_act)
        final_st = json.loads(act_res["results"][9]["result"]["content"])
        clicks_ok = sum(1 for k in ("TL", "C", "BR") if final_st["clicks"].get(k) == 1)
        verified_ops = (1 if act_res["results"][0]["result"]["focused"] else 0) + clicks_ok + (1 if final_st["text_content"] == probe_text else 0) + (1 if "Ctrl+plus" in final_st["hotkeys"] else 0)
        fps = round(verified_ops / max(1e-6, t_act), 3)
        report["dimensions"]["5_closed_loop_actuation"] = {
            "verified_ops": f"{verified_ops}/6",
            "closed_loop_sec": round(t_act, 3),
            "effective_action_fps": fps,
            "saved_screenshot": saved_imgs[0] if saved_imgs else None,
        }

        cur_vec = {
            "M1_batch32_speedup": s32,
            "M2_pipe_256KB_mb_s": mb_s,
            "M3_wire_efficiency": round(eta_wire * retention, 4),
            "M4_crop_perception_density": dens_crop,
            "M5_closed_loop_action_fps": fps,
        }
        ratios = [cur_vec[k] / V21_ANCHOR[k] for k in V21_ANCHOR]
        bci = round(100.0 * (math.prod(ratios) ** (1.0 / len(ratios))), 2)
        report["bci_score_vs_v21_tunnel_100"] = {"BCI": bci, "current_vector": cur_vec, "v21_anchor": V21_ANCHOR}
    finally:
        time.sleep(0.35)
        client.call_tool("Act", {"op": "clipboard_set", "text": init_clip})
        clean = parse_tool_json(client.call_tool("Shell", {
            "command": f"Set-Location -LiteralPath '{init_cwd}'; if (Test-Path '{arena_rel_dir}') {{ Remove-Item -Recurse -Force '{arena_rel_dir}' }}; Test-Path '{arena_rel_dir}'"
        }))
        report["zero_residue_temp_removed"] = (clean["stdout"].strip() == "False")
        client.close()

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
