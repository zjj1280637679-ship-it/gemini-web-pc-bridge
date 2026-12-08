from __future__ import annotations
import ctypes, secrets, subprocess, threading, tkinter as tk
from tkinter import messagebox
import bridge_daemon as bd

BG, PANEL, INP, FG, MUTED, ACCENT = "#0b0d12", "#12161f", "#0d1017", "#f1f5f9", "#94a3b8", "#38bdf8"
OK, WARN, ERR, BTN = "#10b981", "#f59e0b", "#dc2626", "#1e293b"
FONT, FONT_B, MONO = ("Segoe UI", 9), ("Segoe UI", 9, "bold"), ("Consolas", 9)


class BridgeViewer(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Gemini Web PC Bridge (v2.3 A/B Dual Engine)")
        self.configure(bg=BG)
        self.geometry("740x685")
        self.minsize(700, 650)
        if (ico := bd.BASE_DIR / "app.ico").exists():
            try:
                self.iconbitmap(str(ico))
            except Exception:
                pass
        cfg = bd.load_config()
        bd.ensure_token(cfg)
        tun = cfg["tunnel"]
        eng = cfg.get("engine") if isinstance(cfg.get("engine"), dict) else {}
        self.mode_var = tk.StringVar(value=tun.get("mode", "ngrok"))
        self.b_engine_var = tk.BooleanVar(value=bool(eng.get("enable_b_transaction", True)))
        self.ngrok_var = tk.StringVar(value=tun.get("ngrok_domain", ""))
        self.tunnel_var = tk.StringVar(value=tun.get("named_tunnel", ""))
        self.domain_var = tk.StringVar(value=tun.get("public_url", ""))
        self.url_var, self.up_var, self.tok_var = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.show_tok, self.alive, self.busy = False, False, False
        self._build()
        self._sync_mode_fields()
        self._refresh()

    def _btn(self, p, txt, cmd, bg=BTN):
        return tk.Button(
            p, text=txt, command=cmd, bg=bg, fg="#fff" if bg != BTN else FG,
            activebackground="#334155", activeforeground="#fff", relief="flat",
            padx=12, pady=6, font=FONT_B, cursor="hand2", bd=0,
        )

    def _ent(self, p, var, ro=False, show=""):
        e = tk.Entry(
            p, textvariable=var, bg=INP, fg=FG, insertbackground=FG, readonlybackground=INP,
            relief="flat", font=MONO, show=show, highlightthickness=1,
            highlightbackground="#253047", highlightcolor=ACCENT,
        )
        if ro:
            e.configure(state="readonly")
        return e

    def _build(self) -> None:
        top = tk.Frame(self, bg=BG, padx=18, pady=14)
        top.pack(fill="x")
        tk.Label(top, text="Gemini Web PC Bridge", bg=BG, fg="#fff", font=("Segoe UI", 14, "bold")).pack(side="left")
        self.toggle_btn = self._btn(top, "启动后台守护", self._toggle_daemon, "#0284c7")
        self.toggle_btn.pack(side="right")
        self.status_lbl = tk.Label(top, text="● 离线", bg=BG, fg=MUTED, font=("Segoe UI", 10, "bold"), padx=12)
        self.status_lbl.pack(side="right")

        card = tk.Frame(self, bg=PANEL, padx=16, pady=14, highlightthickness=1, highlightbackground="#1f293d")
        card.pack(fill="x", padx=18)

        tk.Label(card, text="入口模式（点击切换，自动保存）", bg=PANEL, fg=MUTED, font=FONT).pack(anchor="w")
        mrow = tk.Frame(card, bg=PANEL)
        mrow.pack(fill="x", pady=(4, 6))
        modes = (
            ("ngrok", "ngrok 固定域名（直连 /mcp · 推荐）"),
            ("worker_fixed", "Cloudflare Worker 固定入口"),
            ("named", "Cloudflare 自有域名 (Named)"),
            ("quick", "Cloudflare 临时隧道 (Quick)"),
        )
        for idx, (v, l) in enumerate(modes):
            tk.Radiobutton(
                mrow, text=l, value=v, variable=self.mode_var, command=self._on_mode,
                bg=PANEL, fg=FG, selectcolor=INP, activebackground=PANEL, activeforeground="#fff",
                font=FONT, anchor="w",
            ).grid(row=idx // 2, column=idx % 2, sticky="w", padx=(0, 22), pady=2)

        # Hot-switchable A/B Dual-System bar (live without restarting tunnel)
        erow = tk.Frame(card, bg="#0f172a", padx=10, pady=6, highlightthickness=1, highlightbackground="#1e3a5f")
        erow.pack(fill="x", pady=(2, 8))
        tk.Checkbutton(
            erow,
            text="启用 B 核本地微事务 (Transaction · 失败自动回滚磁盘；取消勾选则实时回退纯 A 核静态原语，免重启)",
            variable=self.b_engine_var,
            command=self._on_engine_toggle,
            bg="#0f172a", fg=FG, selectcolor=INP, activebackground="#0f172a", activeforeground="#fff",
            font=FONT, anchor="w",
        ).pack(fill="x")

        self.ngrok_box = tk.Frame(card, bg=PANEL)
        nr = tk.Frame(self.ngrok_box, bg=PANEL)
        nr.pack(fill="x", pady=3)
        tk.Label(nr, text="ngrok 域名", width=10, anchor="w", bg=PANEL, fg=MUTED, font=FONT).pack(side="left")
        ne = self._ent(nr, self.ngrok_var)
        ne.pack(side="left", fill="x", expand=True, ipady=4)
        ne.bind("<FocusOut>", lambda *_: self._save_config())
        ne.bind("<Return>", lambda *_: self._save_config())

        self.named_box = tk.Frame(card, bg=PANEL)
        for lbl, var in (("隧道名称", self.tunnel_var), ("自有域名", self.domain_var)):
            r = tk.Frame(self.named_box, bg=PANEL)
            r.pack(fill="x", pady=3)
            tk.Label(r, text=lbl, width=10, anchor="w", bg=PANEL, fg=MUTED, font=FONT).pack(side="left")
            e = self._ent(r, var)
            e.pack(side="left", fill="x", expand=True, ipady=4)
            e.bind("<FocusOut>", lambda *_: self._save_config())
            e.bind("<Return>", lambda *_: self._save_config())
        tk.Label(self.named_box, text="提示：仅当你已在 Cloudflare 托管了自有域名时使用；否则请选「ngrok 固定域名」。", bg=PANEL, fg=WARN, font=("Segoe UI", 9), anchor="w").pack(fill="x", pady=(2, 4))

        self.drift_bar = tk.Frame(card, bg="#2a2112", padx=10, pady=6, highlightthickness=1, highlightbackground="#78350f")
        self.drift_lbl = tk.Label(self.drift_bar, text="配置已变更，需重启后台守护生效", bg="#2a2112", fg="#fbbf24", font=FONT)
        self.drift_lbl.pack(side="left")
        self.apply_btn = self._btn(self.drift_bar, "应用并重启守护", self._restart_daemon, "#b45309")
        self.apply_btn.pack(side="right")

        self.url_row = tk.Frame(card, bg=PANEL)
        self.url_row.pack(fill="x", pady=4)
        tk.Label(self.url_row, text="PC_URL", width=10, anchor="w", bg=PANEL, fg=ACCENT, font=("Consolas", 9, "bold")).pack(side="left")
        self._ent(self.url_row, self.url_var, True).pack(side="left", fill="x", expand=True, ipady=4)

        up_row = tk.Frame(card, bg=PANEL)
        up_row.pack(fill="x", pady=4)
        tk.Label(up_row, text="底层通道", width=10, anchor="w", bg=PANEL, fg=MUTED, font=FONT).pack(side="left")
        self._ent(up_row, self.up_var, True).pack(side="left", fill="x", expand=True, ipady=4)

        trow = tk.Frame(card, bg=PANEL)
        trow.pack(fill="x", pady=4)
        tk.Label(trow, text="PC_TOKEN", width=10, anchor="w", bg=PANEL, fg=ACCENT, font=("Consolas", 9, "bold")).pack(side="left")
        self.tok_ent = self._ent(trow, self.tok_var, True, "•")
        self.tok_ent.pack(side="left", fill="x", expand=True, ipady=4)
        self.eye_btn = self._btn(trow, "显示", self._toggle_tok)
        self.eye_btn.pack(side="left", padx=(6, 0))

        acts = tk.Frame(card, bg=PANEL)
        acts.pack(fill="x", pady=(12, 2))
        self._btn(acts, "复制 URL + Token", self._copy, "#0284c7").pack(side="left", padx=(0, 8))
        self._btn(acts, "刷新并打开 Skill.zip", self._open_zip).pack(side="left", padx=(0, 8))
        self._btn(acts, "轮换 Token", self._rotate).pack(side="left")

        scard = tk.Frame(self, bg=PANEL, padx=16, pady=10, highlightthickness=1, highlightbackground="#1f293d")
        scard.pack(fill="x", padx=18, pady=(10, 0))
        self.zip_lbl = tk.Label(scard, text="Skill.zip 状态检查中...", bg=PANEL, fg=MUTED, font=FONT, anchor="w")
        self.zip_lbl.pack(fill="x")

        self.msg_lbl = tk.Label(self, text="就绪", bg=BG, fg=MUTED, font=FONT, anchor="w", padx=18, pady=8)
        self.msg_lbl.pack(fill="x")
        tk.Label(
            self,
            text="生命周期提示：关闭此窗口仅关闭查看器，后台守护与隧道持续在线；只有点「停止后台守护」才会断开连接。",
            bg=BG, fg="#64748b", font=("Segoe UI", 9), anchor="w", padx=18,
        ).pack(fill="x", side="bottom", pady=(0, 12))

    def _sync_mode_fields(self) -> None:
        self.ngrok_box.pack_forget()
        self.named_box.pack_forget()
        m = self.mode_var.get()
        if m == "ngrok":
            self.ngrok_box.pack(fill="x", pady=(0, 6), before=self.url_row)
        elif m == "named":
            self.named_box.pack(fill="x", pady=(0, 6), before=self.url_row)

    def _save_config(self) -> None:
        c = bd.load_config()
        m = self.mode_var.get()
        c["engine"] = {"enable_b_transaction": bool(self.b_engine_var.get())}
        c["tunnel"] = {
            "mode": m,
            "ngrok_domain": self.ngrok_var.get().strip().replace("https://", "").replace("http://", "").strip("/"),
            "named_tunnel": self.tunnel_var.get().strip(),
            "public_url": self.domain_var.get().strip().rstrip("/"),
        }
        bd.write_json(bd.CONFIG_PATH, c)

    def _on_engine_toggle(self) -> None:
        self._save_config()
        if self.b_engine_var.get():
            self.msg_lbl.configure(text="已启用 A+B 可回退双系统（本地 Transaction 微事务 + 失败自动回滚已实时激活）")
        else:
            self.msg_lbl.configure(text="已回退至纯 A 核线性确定性系统（Transaction 已实时禁用，无需重启隧道）")

    def _on_mode(self) -> None:
        self._sync_mode_fields()
        self._save_config()
        self.msg_lbl.configure(text=f"已切换入口模式为 {self.mode_var.get()}")

    def _toggle_tok(self) -> None:
        self.show_tok = not self.show_tok
        self.tok_ent.configure(show="" if self.show_tok else "•")
        self.eye_btn.configure(text="隐藏" if self.show_tok else "显示")

    def _run_bg(self, label: str, fn) -> None:
        if self.busy:
            return
        self.busy = True
        self.toggle_btn.configure(state="disabled")
        self.apply_btn.configure(state="disabled")
        self.msg_lbl.configure(text=label)

        def _worker():
            try:
                fn()
            finally:
                self.after(0, self._clear_busy)

        threading.Thread(target=_worker, daemon=True).start()

    def _clear_busy(self) -> None:
        self.busy = False
        self.toggle_btn.configure(state="normal")
        self.apply_btn.configure(state="normal")

    def _validate_before_start(self) -> bool:
        self._save_config()
        m = self.mode_var.get()
        if m == "ngrok" and not self.ngrok_var.get().strip():
            messagebox.showwarning("缺少 ngrok 域名", "请先填写你的 ngrok 固定域名（例如 your-static-domain.ngrok-free.app）。")
            return False
        if m == "worker_fixed":
            rel = bd.load_config().get("relay") or {}
            if not rel.get("url") or not rel.get("secret"):
                messagebox.showwarning("缺少 Worker 配置", "config.json 中的 relay.url 或 relay.secret 为空。")
                return False
        if m == "named" and (not self.tunnel_var.get().strip() or not self.domain_var.get().strip()):
            messagebox.showwarning("缺少自有域名配置", "自有域名模式需要同时填写「隧道名称」和「自有域名」。")
            return False
        return True

    def _toggle_daemon(self) -> None:
        if self.alive:
            self._run_bg("正在停止后台守护与隧道...", bd.stop_daemon)
            return
        if not self._validate_before_start():
            return
        self._run_bg("正在启动后台守护与隧道...", bd.start_daemon_detached)

    def _restart_daemon(self) -> None:
        if not self._validate_before_start():
            return
        self._run_bg("正在按新配置重启后台守护...", bd.restart_daemon)

    def _copy(self) -> None:
        u, t = self.url_var.get().strip(), self.tok_var.get().strip()
        if not u or u.startswith("（") or not t:
            self.msg_lbl.configure(text="当前模式尚未获取到有效 PC_URL，请先启动后台守护或填写域名。")
            return
        self.clipboard_clear()
        self.clipboard_append(f'WIN_MCP_URL = "{u}"\nWIN_MCP_KEY = "{t}"')
        self.update()
        suffix = "" if self.alive else "（注意：守护当前离线，请先点右上角启动）"
        self.msg_lbl.configure(text=f"已复制 WIN_MCP_URL + WIN_MCP_KEY 到剪贴板{suffix}")

    def _open_zip(self) -> None:
        cfg, rt = bd.load_config(), bd.read_runtime()
        u = bd.effective_public_url(cfg, rt)
        t = bd.ensure_token(cfg)
        if not u:
            messagebox.showinfo("提示", "当前模式下尚无有效 PC_URL（请先启动临时隧道，或切换到 Worker 固定入口）。")
            return
        bd.build_skill_zip(u, t, force=True)
        subprocess.Popen(f'explorer.exe /select,"{bd.SKILL_ZIP}"')
        self.msg_lbl.configure(text=f"已刷新并定位 {bd.SKILL_ZIP.name}（URL: {u}）")

    def _rotate(self) -> None:
        if not messagebox.askyesno("确认轮换 Token", "轮换后旧令牌立即失效，需重新上传 Skill.zip 或更新网页端令牌。是否继续？"):
            return
        was_alive = self.alive

        def _do():
            if was_alive:
                bd.stop_daemon(wait_sec=4.0)
            c = bd.load_config()
            tok = secrets.token_urlsafe(32)
            c.setdefault("auth", {})["token"] = tok
            bd.write_json(bd.CONFIG_PATH, c)
            u = bd.effective_public_url(c, None)
            if u:
                bd.build_skill_zip(u, tok, force=True)
            if was_alive:
                bd.start_daemon_detached()
            self.after(0, lambda: self.msg_lbl.configure(text="已轮换并持久化新 PC_TOKEN，并同步刷新 Skill.zip"))

        self._run_bg("正在安全轮换 Token 并重建 Skill.zip...", _do)

    def _refresh(self) -> None:
        rt, cfg = bd.read_runtime(), bd.load_config()
        st = rt.get("status", "offline")
        self.alive = st != "offline"
        eng_tag = " [A+B 双核]" if self.b_engine_var.get() else " [纯 A 核]"
        txt, col = {
            "online": ("● 在线" + eng_tag, OK),
            "starting": ("● 启动中...", WARN),
            "reconnecting": ("● 重连中...", WARN),
            "error": ("● 异常", ERR),
        }.get(st, ("● 离线", MUTED))
        self.status_lbl.configure(text=txt, fg=col)
        if not self.busy:
            self.toggle_btn.configure(text="停止后台守护" if self.alive else "启动后台守护", bg=ERR if self.alive else "#0284c7")

        pub_url = bd.effective_public_url(cfg, rt)
        tok = (cfg.get("auth") or {}).get("token", "")
        disp_url = pub_url or ("（启动后台守护后自动分配临时地址）" if self.mode_var.get() == "quick" else "（请填写自有域名）")
        if self.url_var.get() != disp_url:
            self.url_var.set(disp_url)
        if self.tok_var.get() != tok:
            self.tok_var.set(tok)

        if not self.alive:
            up_disp = "未连接（点击右上角「启动后台守护」上线）"
        elif rt.get("mode") == "ngrok":
            up_disp = f"ngrok 直连 -> {rt.get('ngrok_domain') or self.ngrok_var.get()}  [标准 /mcp]"
        elif rt.get("mode") == "worker_fixed":
            up = rt.get("upstream_url", "")
            up_disp = f"{up}  [已注册到 Cloudflare Worker]" if (st == "online" and up) else (f"{up}  [正在同步到 Worker...]" if up else "正在连接 Cloudflare 边缘...")
        elif rt.get("mode") == "named":
            up_disp = f"Cloudflare Named: {rt.get('named_tunnel') or self.tunnel_var.get()}  [标准 /mcp]"
        else:
            up_disp = f"{rt.get('url') or '分配中...'}  [Cloudflare 临时直连]"
        if self.up_var.get() != up_disp:
            self.up_var.set(up_disp)

        cfg_mode = (cfg.get("tunnel") or {}).get("mode", "ngrok")
        drifted = self.alive and (
            rt.get("mode") != cfg_mode
            or (cfg_mode == "ngrok" and rt.get("ngrok_domain") != (cfg.get("tunnel") or {}).get("ngrok_domain", ""))
            or (cfg_mode == "named" and (rt.get("named_tunnel") != (cfg.get("tunnel") or {}).get("named_tunnel", "") or (rt.get("url") or "") != pub_url))
        )
        if drifted:
            if not self.drift_bar.winfo_ismapped():
                self.drift_bar.pack(fill="x", pady=(0, 6), before=self.url_row)
        elif self.drift_bar.winfo_ismapped():
            self.drift_bar.pack_forget()

        synced, zmsg = bd.skill_zip_status(pub_url, tok)
        self.zip_lbl.configure(text=("✓ " if synced else "⚠ ") + zmsg, fg=OK if synced else WARN)

        if rt.get("error") and st in ("reconnecting", "error") and not self.busy:
            self.msg_lbl.configure(text=f"守护提示: {rt['error']}")
        self.after(700, self._refresh)


if __name__ == "__main__":
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(1)
    except Exception:
        pass
    BridgeViewer().mainloop()
