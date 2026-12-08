# Gemini Web PC Bridge（Gemini 网页端 Windows 远程协作桥）

[![CI Lint & Secret Gate](https://github.com/zjj1280637679-ship-it/gemini-web-pc-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/zjj1280637679-ship-it/gemini-web-pc-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-38bdf8.svg)](https://www.python.org/)
[![MCP Streamable-HTTP](https://img.shields.io/badge/MCP-2025--03--26_Streamable--HTTP-8b5cf6.svg)](https://modelcontextprotocol.io/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows_10%2F11-0284c7.svg)](#)

**[English](./README.md)** | **简体中文**

无需任何浏览器篡改插件，通过 **100% 官方标准 MCP Streamable-HTTP（`2025-03-26`）** 加密隧道，让 **Gemini 网页端**（及任意 MCP 客户端）直连你的本地 Windows 电脑——同时具备 **精准代码读写与写前快照回滚**、**持久化 PowerShell REPL**、**`.NET UIA` 无障碍控件树 + WebP 桌面视觉感知**、**可热切换/可回退的 A/B 双核引擎**，以及一键自动打包同步的 `SKILL.md` 技能包。

---

## 架构设计：可回退的 A/B 双核系统

在跨公网隧道（高 RTT）的远程桌面与代码协作场景中，单一架构往往顾此失彼：纯静态工具在多步条件分支下受限于往返延迟，而纯动态脚本一旦出错容易污染工作区。本项目采用 **A 核常驻兜底 + B 核按需加速、随时无损回退** 的双系统架构：

| 维度 | A 核（常驻确定性基础原语） | B 核（可选热切换微事务层） |
| :--- | :--- | :--- |
| **执行模型** | 14 个强 Schema 静态工具 + 单次往返 `Batch` 流水线 | 受控本地 Python 微事务 `Transaction`（内置 `pc.*` 门面） |
| **网络往返 (RTT)** | 线性多步操作合并为 **1 次 HTTP 往返** | 含条件判断、循环检索与批量重构的复杂任务 **1 次往返** |
| **安全与回退机制** | `.bridge_history/` 写前快照环（`Rollback`）+ BOM/CRLF 无损保留 | `auto_rollback=True` 异常时自动回滚全部受影响文件；UI 取消勾选即可**免重启隧道实时回退纯 A 核** |
| **带宽与上下文效率** | HTTP Keep-Alive + GZip（`>500 B` 自动压缩）+ 整行无损分页 | 仅向模型返回精简结构化摘要，避免海量中间输出挤占上下文窗口 |

---

## 核心特性

- **零浏览器扩展，原生官方协议**：严格遵循 MCP `2025-03-26` Streamable-HTTP 规范，兼容 `ngrok` 免费固定域名、Cloudflare Named Tunnel、Cloudflare Worker 固定中继与 Cloudflare Quick Tunnel 四种入口模式。
- **编码与换行符无损保留**：`FileEdit` 自动识别并保留 `UTF-8`、`UTF-8 with BOM` 与 `GBK` 编码及 `CRLF`/`LF` 换行格式；`FileRead` 按整行边界分页（`next_line`），绝不截断多字节中文字符。
- **DPI 物理坐标双射的桌面视觉**：`Observe` 支持目标窗口精准裁切（`crop_to_target=True`）、WebP 高压缩截图与交互控件过滤（`interactive_only=True`），返回精确的 `origin` 与 `scale` 物理屏幕坐标映射；`Act` 支持 `click_uia` / `wait_uia` 语义点击并返回 `ui_delta` 焦点变化摘要。
- **一键自动打包 `windows-pc-bridge-skill.zip`**：每次隧道上线、切换域名或轮换密钥，`bridge_daemon.py` 自动将最新端点与密钥注入生成的 `windows-pc-bridge-skill.zip`，可直接导入 Gemini Skills 开箱即用。

---

## 快速上手

### 1. 安装依赖

环境要求：**Windows 10 / 11** 与 **Python 3.10+**：

```powershell
git clone https://github.com/zjj1280637679-ship-it/gemini-web-pc-bridge.git
cd gemini-web-pc-bridge
pip install -r requirements.txt
```

请确保系统 `PATH` 中已安装至少一种隧道客户端：
- **推荐（免费固定域名直连 `/mcp`）**：安装 [`ngrok`](https://ngrok.com/) 并执行 `ngrok config add-authtoken <你的令牌>`。
- **备选**：安装 [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)（支持自有域名 Named 隧道、免配置 Quick 临时隧道或 Worker 固定入口）。

### 2. 启动图形控制台或命令行守护

首次运行会自动创建本地 `config.json` 并生成 256 位高熵随机密钥（`PC_TOKEN`）：

```powershell
Copy-Item config.example.json config.json
python launcher_ui.py
```

或使用 PowerShell 无头启动：

```powershell
# 使用 config.json 中配置的 ngrok 固定域名模式
.\start.ps1 -Mode ngrok

# 或零配置启动 Cloudflare Quick 临时隧道
.\start.ps1 -Mode quick

# 停止后台守护进程与隧道
.\start.ps1 -Stop
```

### 3. 连接 Gemini 网页端

1. 在 `launcher_ui.py` 界面右上角点击 **启动后台守护**（可随时勾选或取消 **启用 B 核本地微事务** 实时切换双系统）。
2. 点击 **刷新并打开 Skill.zip**，获取本地自动生成的 `windows-pc-bridge-skill.zip`。
3. 将 `windows-pc-bridge-skill.zip` 导入 Gemini Skills，或将 `PC_URL` 与 `PC_TOKEN` 配置到任意支持 Streamable-HTTP 的 MCP 客户端。

---

## 安全与隐私隔离设计

- **仅环回地址监听**：`server.py` 强制仅绑定 `127.0.0.1`，不向局域网或公网裸露端口，所有外部请求必须经过 TLS 加密隧道。
- **常量时间令牌校验与一键轮换**：采用 `secrets.token_urlsafe(32)` 生成密钥，`secrets.compare_digest` 防时序攻击校验；点击界面 **轮换 Token** 即可秒级作废旧密钥并同步重打包 `Skill.zip`。
- **子进程环境变量脱敏**：启动 `ngrok` / `cloudflared` 子进程时自动剥离 `BRIDGE_TOKEN` 环境变量，防止隧道日志意外泄露密钥。
- **严格的 Git 忽略清单**：`.gitignore` 已默认屏蔽 `config.json`、`runtime.json`、`skill_template/assets/endpoint.json`、`windows-pc-bridge-skill.zip` 与 `.bridge_history/`，请勿手动强制提交上述文件。

---

## 本地基准评测场（Benchmark Arena）

仓库内置第一性原理桥接能力指数（`BCI`）评测脚本，可在本地一键回归测试压缩率、1021 字节素数分块无损分页、BOM/CRLF 保真度、事务自动回滚与视觉双射精度：

```powershell
python bench_arena.py
```

---

## 目录结构

```text
gemini-web-pc-bridge/
├── server.py               # FastAPI Streamable-HTTP /mcp 主服务与 A/B 双核编排路由
├── win_runtime.py          # 64 位 Win32 ABI、剪贴板与持久化 PowerShell + .NET UIA 进程池
├── tx_snapshot.py          # 原子写前文件快照环与 Rollback 回滚管理器 (.bridge_history/)
├── mcp_schemas.py          # MCP 2025-03-26 标准工具 JSON Schema 定义（A 核 + B 核）
├── bridge_config.py        # 本地配置热加载、常量时间 Bearer 鉴权与 UTF-8 安全截断
├── bridge_daemon.py        # 单实例互斥后台守护、四模式隧道看门狗与 Skill.zip 自动打包器
├── launcher_ui.py          # 深色主题 Tkinter 桌面控制台（支持免重启热切换 A/B 双核）
├── start.ps1               # PowerShell 命令行一键启停脚本
├── bench_arena.py          # 第一性原理桥接能力指数（BCI）基准评测场
├── scripts/ci_guard.py     # 防密钥/私有域名/本地路径泄漏与 Schema 校验 CI 门禁脚本
├── .github/workflows/      # GitHub Actions 自动化门禁（pyflakes + Gitleaks + Windows 冒烟）
├── config.example.json     # 零敏感信息配置模板
└── skill_template/         # 自动注入端点并打包为 windows-pc-bridge-skill.zip 的技能模板
    ├── SKILL.md
    ├── assets/endpoint.example.json
    └── scripts/pc_bridge.py
```

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
