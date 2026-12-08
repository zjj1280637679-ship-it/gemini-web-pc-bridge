#!/usr/bin/env python3
"""Automated CI Gate for Gemini Web PC Bridge:
1. Forbidden private/runtime file tracking guard
2. Config template sanitization & loopback-binding guard
3. Multi-pattern API key, Bearer token, live tunnel domain & local PII path scanner
   (scans both working tree and full git commit history when .git is present)
4. Python bytecode compilation & MCP 2025-03-26 schema integrity check
"""
from __future__ import annotations

import argparse
import json
import math
import os
import py_compile
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_PATHS = {
    "config.json",
    "runtime.json",
    "windows-pc-bridge-skill.zip",
    "skill_template/assets/endpoint.json",
    ".env",
}
FORBIDDEN_SUFFIXES = (".secret", ".key", ".pem", ".pfx", ".p12")
FORBIDDEN_DIRS = {".bridge_history", "mcp_captures", "pc_captures", "arena_captures", "__pycache__"}

TEXT_EXTENSIONS = {
    ".py", ".ps1", ".md", ".json", ".txt", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".sh", ""
}

# Standard credential prefixes & private key headers
SECRET_REGEXES: list[tuple[str, re.Pattern[str]]] = [
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,255}\b")),
    ("GitHub Fine-Grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{50,255}\b")),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("OpenAI / Anthropic Key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{28,200}\b")),
    ("AWS Access Key ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{24,120}\b")),
    ("ngrok Authtoken", re.compile(r"\b2[A-Za-z0-9]{24,32}_[A-Za-z0-9]{16,32}\b")),
    (
        "Hardcoded Secret Assignment",
        re.compile(
            r"""(?i)(?<![A-Za-z0-9_])["']?(?:auth_key|pc_token|win_mcp_key|bridge_token|relay_secret|api_key|token|secret)["']?\s*[:=]\s*["']([A-Za-z0-9_-]{24,120})["']"""
        ),
    ),
]

ALLOWED_PLACEHOLDER_TOKENS = {
    "YOUR_AUTO_GENERATED_BEARER_TOKEN",
    "YOUR_NGROK_TOKEN",
    "YOUR_TOKEN",
    "YOUR_BEARER_TOKEN",
    "ci_ephemeral_test_token_00000000",
}

# Detect non-placeholder live tunnel domains
TUNNEL_DOMAIN_RE = re.compile(
    r"(?i)\b([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.(ngrok-free\.(?:app|dev)|ngrok\.(?:app|io|dev)|trycloudflare\.com|workers\.dev)\b"
)
ALLOWED_TUNNEL_SUBDOMAINS = {
    "your-static-domain",
    "your-domain",
    "your-worker",
    "your-relay",
    "example",
    "test",
}

# Detect hardcoded personal OS user profile paths (e.g., C:\Users\<user>\... or /Users/<user>/...)
USER_PATH_RE = re.compile(
    r"""(?:[A-Za-z]:\\Users\\|(?<![A-Za-z0-9_])/Users/|(?<![A-Za-z0-9_])/home/)([A-Za-z0-9._-]+)[\\/]"""
)
ALLOWED_OS_USERS = {"runner", "Public", "Default", "All Users", "your-user", "<user>", "username"}


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts: dict[str, int] = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def scan_text_content(text: str, source_label: str) -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for rule_name, rx in SECRET_REGEXES:
            for m in rx.finditer(line):
                if rule_name == "Hardcoded Secret Assignment":
                    candidate = m.group(1)
                    if candidate in ALLOWED_PLACEHOLDER_TOKENS or candidate.upper().startswith("YOUR_"):
                        continue
                    if shannon_entropy(candidate) < 3.3:
                        continue
                findings.append(f"{source_label}:{lineno}: [{rule_name}] suspicious credential pattern")

        for m in TUNNEL_DOMAIN_RE.finditer(line):
            sub = m.group(1).lower()
            dom = m.group(2).lower()
            # Allow regex definitions like [a-z0-9-]+\.trycloudflare\.com (won't match sub due to '+') or explicit placeholders
            if sub in ALLOWED_TUNNEL_SUBDOMAINS or sub.startswith(("your-", "example-")):
                continue
            findings.append(f"{source_label}:{lineno}: [Live Tunnel Domain] non-placeholder domain '{sub}.{dom}'")

        for m in USER_PATH_RE.finditer(line):
            uname = m.group(1)
            if uname in ALLOWED_OS_USERS or uname.startswith("$"):
                continue
            findings.append(f"{source_label}:{lineno}: [Personal Local Path] hardcoded user directory '{uname}'")
    return findings


def iter_repo_files(root: Path) -> list[Path]:
    git_dir = root / ".git"
    if git_dir.exists():
        res = subprocess.run(
            ["git", "-C", str(root), "ls-files"],
            capture_output=True,
            text=True,
            check=True,
        )
        return [root / ln for ln in res.stdout.splitlines() if ln.strip() and (root / ln).is_file()]
    out: list[Path] = []
    for p in sorted(root.rglob("*")):
        if ".git" in p.parts or "__pycache__" in p.parts:
            continue
        if p.is_file():
            out.append(p)
    return out


def check_templates(root: Path) -> list[str]:
    errs: list[str] = []
    cfg_ex = root / "config.example.json"
    if not cfg_ex.is_file():
        errs.append("Missing config.example.json")
    else:
        data = json.loads(cfg_ex.read_text(encoding="utf-8"))
        if data.get("host") != "127.0.0.1":
            errs.append("config.example.json must bind host to '127.0.0.1' by default")
        if (data.get("auth") or {}).get("token") != "":
            errs.append("config.example.json auth.token must be empty string ''")
        if (data.get("relay") or {}).get("secret") != "":
            errs.append("config.example.json relay.secret must be empty string ''")

    ep_ex = root / "skill_template" / "assets" / "endpoint.example.json"
    if not ep_ex.is_file():
        errs.append("Missing skill_template/assets/endpoint.example.json")
    else:
        ep = json.loads(ep_ex.read_text(encoding="utf-8"))
        if ep.get("auth_key") not in ALLOWED_PLACEHOLDER_TOKENS:
            errs.append("endpoint.example.json auth_key must use placeholder token")
    return errs


def check_python_and_schemas(root: Path, files: list[Path]) -> list[str]:
    errs: list[str] = []
    py_files = [p for p in files if p.suffix == ".py"]
    with tempfile.TemporaryDirectory() as tmpdir:
        for idx, p in enumerate(py_files):
            cfile = os.path.join(tmpdir, f"m_{idx}.pyc")
            try:
                py_compile.compile(str(p), cfile=cfile, doraise=True)
            except py_compile.PyCompileError as exc:
                errs.append(f"Syntax error in {p.relative_to(root)}: {exc}")

    sys.path.insert(0, str(root))
    try:
        import mcp_schemas  # type: ignore

        tools_a = getattr(mcp_schemas, "MCP_TOOLS_SYSTEM_A", [])
        tool_b = getattr(mcp_schemas, "MCP_TOOL_SYSTEM_B", {})
        names = [t.get("name") for t in tools_a]
        if len(names) != 14 or len(set(names)) != 14:
            errs.append(f"Expected 14 unique System A MCP tools, found {len(names)}")
        if tool_b.get("name") != "Transaction":
            errs.append("Expected System B MCP tool to be 'Transaction'")
    except Exception as exc:
        errs.append(f"Failed to validate mcp_schemas.py: {exc}")
    return errs


def scan_git_history(root: Path) -> list[str]:
    if not (root / ".git").exists():
        return []
    res = subprocess.run(
        ["git", "-C", str(root), "log", "--all", "-p", "--unified=0"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    added_lines: list[str] = []
    for ln in res.stdout.splitlines():
        if ln.startswith("+") and not ln.startswith("+++"):
            added_lines.append(ln[1:])
    return scan_text_content("\n".join(added_lines), "git-history")


def run_self_test() -> None:
    fake_tok = "mK9vQ2xR7pL4nW8z" + "B3cF6hJ1tY5uA0dE9gH2kM4nP7q"
    fake_dom = "alpha-bravo-charlie" + "." + "ngrok-free.dev"
    fake_usr = "C:\\Users\\" + "johndoe\\.cache\\python.exe"
    sample_bad = "\n".join([
        f'{{"token": "{fake_tok}"}}',
        f'url = "https://{fake_dom}/mcp"',
        f'fallback = r"{fake_usr}"',
    ])
    hits = scan_text_content(sample_bad, "self_test_bad")
    assert len(hits) == 3, f"Self-test expected 3 detections, got {len(hits)}: {hits}"

    sample_good = "\n".join([
        '{"token": "", "auth_key": "YOUR_AUTO_GENERATED_BEARER_TOKEN"}',
        'url = "https://your-static-domain.ngrok-free.app/mcp"',
        'rx = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")',
    ])
    clean_hits = scan_text_content(sample_good, "self_test_good")
    assert not clean_hits, f"Self-test expected 0 false positives, got: {clean_hits}"


def main() -> int:
    ap = argparse.ArgumentParser(description="Run CI security, hygiene, and schema checks.")
    ap.add_argument("--self-test", action="store_true", help="Run built-in detector unit tests")
    ap.add_argument("--skip-git-history", action="store_true", help="Skip scanning full git commit history")
    ns = ap.parse_args()

    run_self_test()
    if ns.self_test:
        print("[OK] Detector self-tests passed (3/3 malicious patterns caught, 0 false positives).")
        return 0

    files = iter_repo_files(ROOT)
    failures: list[str] = []

    # 1. Forbidden file & directory check
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if rel in FORBIDDEN_PATHS or p.name.startswith(".env."):
            failures.append(f"Forbidden private/runtime file tracked: {rel}")
        if p.name.endswith(FORBIDDEN_SUFFIXES):
            failures.append(f"Forbidden secret key file tracked: {rel}")
        if any(part in FORBIDDEN_DIRS for part in p.relative_to(ROOT).parts):
            failures.append(f"Forbidden runtime directory artifact tracked: {rel}")

    # 2. Config template validation
    failures.extend(check_templates(ROOT))

    # 3. Working-tree secret & PII scan
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if p.suffix.lower() in TEXT_EXTENSIONS or p.name in (".gitignore", "LICENSE"):
            txt = p.read_text(encoding="utf-8", errors="replace")
            failures.extend(scan_text_content(txt, rel))

    # 4. Full git commit history scan
    if not ns.skip_git_history:
        failures.extend(scan_git_history(ROOT))

    # 5. Python bytecode compile & MCP schema validation
    failures.extend(check_python_and_schemas(ROOT, files))

    if failures:
        print("[CI GUARD FAILED] Security or static integrity violations detected:", file=sys.stderr)
        for item in failures:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"[CI GUARD PASSED] {len(files)} tracked files verified: 0 leaked secrets, 0 live tunnel domains, 0 personal paths, 15 MCP schemas valid.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
