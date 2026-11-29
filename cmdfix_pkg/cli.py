#!/usr/bin/env python3
"""
cmdfix - Local-first CLI command corrector grounded in live --help and man pages.
Supports Ollama (default, 100% local) and any OpenAI-compatible endpoint.
Zero third-party Python dependencies.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "cmdfix"
CONFIG_FILE = CONFIG_DIR / "config.json"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "cmdfix"
SHELLS_DIR = Path(__file__).resolve().parent / "shells"

DEFAULT_CONFIG: dict[str, Any] = {
    "backend": "ollama",
    "ollama_host": "http://127.0.0.1:11434",
    "openai_base_url": "http://127.0.0.1:8080/v1",
    "openai_api_key": "",
    "model": "",
    "timeout": 30,
    "cache_ttl": 1800,
    "show_reason": True,
}

PREFERRED_MODELS = [
    "qwen2.5:3b",
    "qwen2.5-coder:1.5b-instruct-q8_0",
    "qwen2.5:7b-instruct-q4_K_M",
    "qwen2.5:7b-instruct",
    "qwen2.5-coder:7b",
    "qwen2.5-coder:3b",
    "llama3.2:3b",
    "qwen3:8b",
]

WRAPPER_CMDS = {"sudo", "doas", "env", "time", "nohup", "nice", "ionice", "timeout", "strace", "watch"}
STOPWORDS = {
    "the", "and", "for", "with", "from", "into", "this", "that", "set", "get",
    "yes", "no", "true", "false", "all", "one", "two", "use", "run", "add",
    "off", "on", "out", "in", "to", "of", "at", "by", "as", "is", "it",
}

SYSTEM_PROMPT = """Fix the failed Linux shell command using the local docs provided.
Return ONLY JSON: {"command": "<fixed command>", "reason": "<max 10 words>"}.
Rules:
- Use exact subcommands, flags, and values from the docs (replace wrong keywords/values with the real syntax).
- Keep user arguments (interfaces, paths, hosts, names).
- Single line, no markdown/backticks.
- Prefer non-destructive flags (e.g. `git reset --soft HEAD~1`, not `--hard`) unless the user explicitly asked to discard/delete.
- Add `sudo` only if user used `sudo` or root is required for system/network changes (uid != 0).
- If unfixable or already valid, return {"command": "", "reason": ""}."""

EXPLAIN_PROMPT = """Explain the given Linux shell command concisely for a terminal user.
Return ONLY JSON: {"command": "<the command>", "reason": "<clear 1-2 sentence plain-English explanation>"}."""


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass

    # Environment variables always take precedence
    if os.environ.get("CMDFIX_BACKEND"):
        cfg["backend"] = os.environ["CMDFIX_BACKEND"].strip().lower()
    if os.environ.get("CMDFIX_OLLAMA_HOST"):
        cfg["ollama_host"] = os.environ["CMDFIX_OLLAMA_HOST"].strip().rstrip("/")
    if os.environ.get("CMDFIX_OPENAI_BASE_URL"):
        cfg["openai_base_url"] = os.environ["CMDFIX_OPENAI_BASE_URL"].strip().rstrip("/")
    if os.environ.get("CMDFIX_API_KEY"):
        cfg["openai_api_key"] = os.environ["CMDFIX_API_KEY"].strip()
    elif not cfg.get("openai_api_key") and os.environ.get("OPENAI_API_KEY"):
        cfg["openai_api_key"] = os.environ["OPENAI_API_KEY"].strip()
    if os.environ.get("CMDFIX_MODEL"):
        cfg["model"] = os.environ["CMDFIX_MODEL"].strip()
    if os.environ.get("CMDFIX_TIMEOUT"):
        try:
            cfg["timeout"] = float(os.environ["CMDFIX_TIMEOUT"])
        except ValueError:
            pass
    if os.environ.get("CMDFIX_CACHE_TTL"):
        try:
            cfg["cache_ttl"] = int(os.environ["CMDFIX_CACHE_TTL"])
        except ValueError:
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")


def run_cmd_safe(argv: list[str], timeout: float = 1.5, env_extra: dict[str, str] | None = None) -> str:
    """Run a read-only help/man command safely and return combined output."""
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    env["PAGER"] = "cat"
    env["MANPAGER"] = "cat"
    if env_extra:
        env.update(env_extra)
    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
            env=env,
        )
        return proc.stdout or ""
    except (subprocess.TimeoutExpired, FileNotFoundError, PermissionError, OSError):
        return ""


def parse_command(raw_cmd: str) -> tuple[bool, str, list[str]]:
    """Return (used_sudo, base_binary, remaining_args)."""
    raw_cmd = raw_cmd.strip()
    if not raw_cmd:
        return False, "", []
    try:
        tokens = shlex.split(raw_cmd)
    except ValueError:
        tokens = raw_cmd.split()

    used_sudo = False
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("sudo", "doas"):
            used_sudo = True
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                if tokens[i] in ("-u", "-g", "-p", "-C", "-T") and i + 1 < len(tokens):
                    i += 2
                else:
                    i += 1
            continue
        if tok in WRAPPER_CMDS:
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                i += 1
            continue
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            i += 1
            continue
        break

    if i >= len(tokens):
        return used_sudo, "", []

    return used_sudo, tokens[i], tokens[i + 1 :]


def find_close_binaries(name: str, limit: int = 8) -> list[str]:
    """Find similarly named executables in PATH for command-not-found typos."""
    candidates: set[str] = set()
    for p in os.environ.get("PATH", "").split(os.pathsep):
        if not p:
            continue
        try:
            for entry in os.scandir(p):
                if entry.is_file() and os.access(entry.path, os.X_OK):
                    candidates.add(entry.name)
        except OSError:
            continue
    return difflib.get_close_matches(name, sorted(candidates), n=limit, cutoff=0.6)


def extract_search_terms(args: list[str]) -> list[str]:
    """Extract informative keywords and stems from command arguments."""
    terms: list[str] = []
    seen: set[str] = set()

    def add(term: str) -> None:
        t = term.lower().strip("-_.,:;/")
        if len(t) >= 3 and t not in STOPWORDS and t not in seen:
            seen.add(t)
            terms.append(t)

    for arg in args:
        cleaned = arg.lstrip("-")
        if not cleaned or cleaned.startswith("/") or cleaned.isdigit():
            continue
        if re.match(r"^(wlan|eth|enp|wlp|tun|tap|wg|br|docker|veth|sd|nvme)\w*\d", cleaned):
            continue
        add(cleaned)
        for part in re.split(r"[-_=:/]+", cleaned):
            add(part)
            for prefix in ("un", "dis", "non", "no"):
                if part.startswith(prefix) and len(part) - len(prefix) >= 4:
                    add(part[len(prefix) :])
    return terms[:10]


def compact_help(text: str, terms: list[str], max_chars: int = 550) -> str:
    """Keep Usage lines, matching keyword lines, and COMMAND/OBJECT sections."""
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    if not lines:
        return ""
    picked: list[str] = []
    seen: set[int] = set()

    for i, l in enumerate(lines[:3]):
        picked.append(l)
        seen.add(i)

    for i, l in enumerate(lines):
        if i in seen:
            continue
        low = l.lower()
        if any(t in low for t in terms):
            picked.append(l)
            seen.add(i)

    in_cmd_sec = False
    for i, l in enumerate(lines):
        if re.match(r"^(OBJECT|COMMAND|SUBCOMMAND|ACTION)S?\b", l.strip(), re.I):
            in_cmd_sec = True
        elif l and not l[0].isspace() and in_cmd_sec:
            in_cmd_sec = False
        if in_cmd_sec and i not in seen:
            picked.append(l)
            seen.add(i)

    out = "\n".join(picked)
    if len(out) < 80:
        out = "\n".join(lines)
    return out[:max_chars]


def get_man_excerpts(binary: str, terms: list[str], max_chars: int = 700) -> str:
    """Pull targeted sections from `man <binary>` matching user argument terms."""
    if not shutil.which("man"):
        return ""
    raw = run_cmd_safe(["man", binary], timeout=2.0, env_extra={"MANWIDTH": "120"})
    if not raw or len(raw) < 80:
        return ""
    cleaned = re.sub(r".\x08", "", raw)
    lines = cleaned.splitlines()
    if not lines:
        return ""

    headers: list[str] = [""] * len(lines)
    current_major = ""
    current_sub = ""
    for idx, line in enumerate(lines):
        if line and not line[0].isspace() and line.isupper() and len(line) < 60:
            current_major = line.strip()
            current_sub = ""
        elif re.match(r"^   [A-Za-z0-9_-]", line) and len(line.strip()) < 60:
            current_sub = line.strip()
        headers[idx] = f"{current_major} > {current_sub}".strip(" >")

    if not terms:
        return "\n".join(lines[:35])[:max_chars]

    scored_indices: list[tuple[int, int]] = []
    for idx, line in enumerate(lines):
        low = line.lower()
        hits = sum(1 for t in terms if t in low)
        if hits > 0:
            syntax_bonus = 1 if ("[" in line or "{" in line or "|" in line) else 0
            scored_indices.append((hits * 2 + syntax_bonus, idx))

    if not scored_indices:
        return "\n".join(lines[:30])[:max_chars]

    scored_indices.sort(key=lambda x: (-x[0], x[1]))

    chunks: list[str] = []
    used_ranges: list[tuple[int, int]] = []
    total_len = 0

    for _, idx in scored_indices:
        start = max(0, idx - 2)
        end = min(len(lines), idx + 5)
        if any(not (end <= s or start >= e) for s, e in used_ranges):
            continue
        used_ranges.append((start, end))
        hdr = headers[idx]
        block = "\n".join(lines[start:end]).strip()
        if hdr:
            block = f"[{hdr}]\n{block}"
        if total_len + len(block) + 4 > max_chars:
            if not chunks:
                chunks.append(block[:max_chars])
            break
        chunks.append(block)
        total_len += len(block) + 4
        if len(chunks) >= 3:
            break

    return "\n---\n".join(chunks)


def gather_help_context(binary: str, args: list[str], exit_code: int) -> str:
    """Gather compact local --help, subcommand help, and targeted man excerpts."""
    if not binary:
        return ""

    parts: list[str] = []
    resolved = shutil.which(binary)
    terms = extract_search_terms(args)

    if not resolved:
        close = find_close_binaries(binary)
        if close:
            parts.append(f"'{binary}' not found. Similar installed commands: {', '.join(close)}")
            top = run_cmd_safe([close[0], "--help"], timeout=1.2)
            if top:
                parts.append(f"=== {close[0]} --help ===\n{compact_help(top, terms, 450)}")
        else:
            parts.append(f"'{binary}' not found in PATH.")
        return "\n\n".join(parts)

    top_help = run_cmd_safe([binary, "--help"], timeout=1.5)
    if not top_help or len(top_help.strip()) < 20:
        top_help = run_cmd_safe([binary, "-h"], timeout=1.5)
    if top_help:
        parts.append(f"=== {binary} --help ===\n{compact_help(top_help, terms, 500)}")

    subcmds_tried: set[str] = set()
    if args and not args[0].startswith("-") and re.match(r"^[a-zA-Z][a-zA-Z0-9_-]*$", args[0]):
        candidate = args[0]
        if top_help and candidate.lower() in top_help.lower():
            subcmds_tried.add(candidate)
            sub_help = run_cmd_safe([binary, candidate, "--help"], timeout=1.5)
            if sub_help and sub_help != top_help:
                parts.append(f"=== {binary} {candidate} --help ===\n{compact_help(sub_help, terms, 500)}")

    if any(re.match(r"^(wlan|eth|enp|wlp|tun|wg)\w*", a) for a in args):
        for hint_sub in ("device", "link", "dev"):
            if hint_sub not in subcmds_tried and top_help and re.search(rf"\b{hint_sub}\b", top_help, re.I):
                sub_help = run_cmd_safe([binary, hint_sub, "help"], timeout=1.5)
                if not sub_help or len(sub_help.strip()) < 20:
                    sub_help = run_cmd_safe([binary, hint_sub, "--help"], timeout=1.5)
                if sub_help and sub_help != top_help:
                    parts.append(f"=== {binary} {hint_sub} help ===\n{compact_help(sub_help, terms, 550)}")
                    break

    man_text = get_man_excerpts(binary, terms, max_chars=700)
    if man_text:
        parts.append(f"=== man {binary} ===\n{man_text}")

    return "\n\n".join(parts)


def http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers: dict[str, str] = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def list_models(cfg: dict[str, Any]) -> list[str]:
    backend = cfg.get("backend", "ollama")
    if backend == "openai":
        base = str(cfg.get("openai_base_url", "")).rstrip("/")
        headers = {}
        if cfg.get("openai_api_key"):
            headers["Authorization"] = f"Bearer {cfg['openai_api_key']}"
        try:
            res = http_json(f"{base}/models", timeout=3.0, extra_headers=headers)
            return [m.get("id", "") for m in res.get("data", []) if m.get("id")]
        except Exception:
            return []
    host = str(cfg.get("ollama_host", "http://127.0.0.1:11434")).rstrip("/")
    try:
        res = http_json(f"{host}/api/tags", timeout=2.5)
        return [m.get("name", "") for m in res.get("models", []) if m.get("name")]
    except Exception:
        return []


def select_model(cfg: dict[str, Any], explicit_model: str | None) -> str:
    if explicit_model:
        return explicit_model
    if cfg.get("model"):
        return str(cfg["model"])
    installed = list_models(cfg)
    if not installed:
        return PREFERRED_MODELS[0]
    for pref in PREFERRED_MODELS:
        if pref in installed:
            return pref
    for m in installed:
        if "embed" not in m.lower() and not m.endswith(":cloud"):
            return m
    return installed[0]


def cache_key(kind: str, text: str, exit_code: int, model: str, backend: str) -> Path:
    h = hashlib.sha256(f"{backend}|{kind}|{model}|{exit_code}|{text}".encode("utf-8")).hexdigest()[:24]
    return CACHE_DIR / f"{h}.json"


def read_cache(path: Path, ttl: int) -> dict[str, str] | None:
    try:
        if not path.exists():
            return None
        if time.time() - path.stat().st_mtime > ttl:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "command" in data:
            return data
    except Exception:
        pass
    return None


def write_cache(path: Path, data: dict[str, str]) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    except Exception:
        pass


def sanitize_command(cmd: str) -> str:
    cmd = cmd.strip()
    if cmd.startswith("```"):
        lines = [l for l in cmd.splitlines() if not l.strip().startswith("```")]
        cmd = "\n".join(lines).strip()
    cmd = cmd.strip("`").strip()
    if cmd.startswith("$ "):
        cmd = cmd[2:].strip()
    if "\n" in cmd:
        cmd = cmd.splitlines()[0].strip()
    return cmd


def parse_model_json(content: str) -> dict[str, str]:
    content = content.strip()
    if not content:
        return {"command": "", "reason": ""}
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", content, re.DOTALL)
        if not m:
            return {"command": "", "reason": ""}
        try:
            parsed = json.loads(m.group(0))
        except json.JSONDecodeError:
            return {"command": "", "reason": ""}

    cmd = sanitize_command(str(parsed.get("command", "")))
    reason = str(parsed.get("reason", "")).strip().replace("\n", " ")[:180]
    return {"command": cmd, "reason": reason}


def query_llm(cfg: dict[str, Any], model: str, system_prompt: str, user_prompt: str) -> dict[str, str]:
    timeout = float(cfg.get("timeout", 30))
    backend = cfg.get("backend", "ollama")

    if backend == "openai":
        base = str(cfg.get("openai_base_url", "")).rstrip("/")
        headers = {}
        if cfg.get("openai_api_key"):
            headers["Authorization"] = f"Bearer {cfg['openai_api_key']}"
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 140,
            "response_format": {"type": "json_object"},
        }
        res = http_json(f"{base}/chat/completions", payload=payload, timeout=timeout, extra_headers=headers)
        choices = res.get("choices") or []
        content = ((choices[0].get("message") or {}).get("content", "")) if choices else ""
        return parse_model_json(content)

    host = str(cfg.get("ollama_host", "http://127.0.0.1:11434")).rstrip("/")
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "format": "json",
        "stream": False,
        "keep_alive": "15m",
        "options": {
            "temperature": 0.1,
            "num_ctx": 2048,
            "num_predict": 110,
        },
    }
    if model.startswith("qwen3"):
        payload["think"] = False

    res = http_json(f"{host}/api/chat", payload=payload, timeout=timeout)
    content = (res.get("message") or {}).get("content", "")
    return parse_model_json(content)


def fix_failed_command(
    cfg: dict[str, Any],
    raw_cmd: str,
    exit_code: int,
    stderr_text: str,
    cwd: str,
    model: str,
    no_cache: bool = False,
) -> dict[str, str]:
    backend = str(cfg.get("backend", "ollama"))
    ttl = int(cfg.get("cache_ttl", 1800))
    cache_input = f"{raw_cmd.strip()}|{stderr_text.strip()[:200]}"
    cpath = cache_key("fix", cache_input, exit_code, model, backend)
    if not no_cache:
        cached = read_cache(cpath, ttl)
        if cached is not None:
            return cached

    used_sudo, binary, args = parse_command(raw_cmd)
    if not binary:
        return {"command": "", "reason": ""}

    help_ctx = gather_help_context(binary, args, exit_code)
    uid = os.geteuid()

    prompt_parts = [
        f"Failed command: {raw_cmd}",
        f"Exit code: {exit_code}",
        f"Current user uid: {uid} ({'root' if uid == 0 else 'non-root'})",
        f"User already used sudo: {'yes' if used_sudo else 'no'}",
        f"Working directory: {cwd}",
    ]
    if stderr_text.strip():
        prompt_parts.append(f"Error output:\n{stderr_text.strip()[:600]}")
    if help_ctx:
        prompt_parts.append(f"Local documentation:\n{help_ctx}")

    result = query_llm(cfg, model, SYSTEM_PROMPT, "\n\n".join(prompt_parts))
    if result["command"].strip() == raw_cmd.strip():
        result = {"command": "", "reason": ""}
    if not no_cache and result["command"]:
        write_cache(cpath, result)
    return result


def ask_natural_language(cfg: dict[str, Any], query: str, cwd: str, model: str) -> dict[str, str]:
    help_ctx = ""
    common_english = STOPWORDS | {
        "show", "list", "make", "find", "kill", "stop", "start", "check", "test",
        "file", "files", "dir", "time", "date", "free", "top", "who", "last",
        "head", "tail", "sort", "cut", "paste", "join", "split", "open", "read",
        "write", "watch", "sleep", "wait", "echo", "print", "clear", "reset",
        "more", "less", "info", "help", "type", "which", "where", "what", "how",
        "turn", "down", "size", "disk", "port", "host", "user", "group", "mode",
    }
    for tok in re.findall(r"[A-Za-z0-9_.-]+", query):
        low = tok.lower()
        if len(low) >= 2 and low not in common_english and shutil.which(tok):
            help_ctx = gather_help_context(tok, query.split(), 1)
            if help_ctx:
                break

    uid = os.geteuid()
    prompt_parts = [
        f"User request: {query}",
        f"Current user uid: {uid} ({'root' if uid == 0 else 'non-root'})",
        f"Working directory: {cwd}",
    ]
    if help_ctx:
        prompt_parts.append(f"Local documentation:\n{help_ctx}")
    return query_llm(cfg, model, SYSTEM_PROMPT, "\n\n".join(prompt_parts))


def explain_command(cfg: dict[str, Any], raw_cmd: str, model: str) -> dict[str, str]:
    _, binary, args = parse_command(raw_cmd)
    help_ctx = gather_help_context(binary, args, 0) if binary else ""
    parts = [f"Command: {raw_cmd}"]
    if help_ctx:
        parts.append(f"Local documentation:\n{help_ctx[:900]}")
    return query_llm(cfg, model, EXPLAIN_PROMPT, "\n\n".join(parts))


def handle_init(shell: str) -> int:
    mapping = {"zsh": "zsh.zsh", "bash": "bash.bash", "fish": "fish.fish"}
    fname = mapping.get(shell.lower())
    if not fname:
        print(f"cmdfix: unsupported shell '{shell}' (choose: zsh, bash, fish)", file=sys.stderr)
        return 2
    path = SHELLS_DIR / fname
    if not path.exists():
        print(f"cmdfix: shell script missing at {path}", file=sys.stderr)
        return 1
    sys.stdout.write(path.read_text(encoding="utf-8"))
    return 0


def handle_config(args: argparse.Namespace) -> int:
    if args.reset:
        save_config(dict(DEFAULT_CONFIG))
        print(f"cmdfix: reset {CONFIG_FILE}")
        return 0
    cfg = load_config()
    if args.set_pairs:
        disk_cfg = dict(DEFAULT_CONFIG)
        if CONFIG_FILE.exists():
            try:
                disk_cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
            except Exception:
                pass
        for pair in args.set_pairs:
            if "=" not in pair:
                print(f"cmdfix: invalid --set '{pair}' (expected KEY=VALUE)", file=sys.stderr)
                return 2
            k, v = pair.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k not in DEFAULT_CONFIG:
                print(f"cmdfix: unknown config key '{k}' (valid: {', '.join(DEFAULT_CONFIG)})", file=sys.stderr)
                return 2
            if isinstance(DEFAULT_CONFIG[k], bool):
                disk_cfg[k] = v.lower() in ("1", "true", "yes", "on")
            elif isinstance(DEFAULT_CONFIG[k], int):
                disk_cfg[k] = int(v)
            else:
                disk_cfg[k] = v
        save_config(disk_cfg)
        print(f"cmdfix: saved {CONFIG_FILE}")
        return 0
    # Redact API key when displaying
    shown = dict(cfg)
    if shown.get("openai_api_key"):
        shown["openai_api_key"] = "***set***"
    shown["_config_file"] = str(CONFIG_FILE)
    print(json.dumps(shown, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    # Subcommand dispatch (`cmdfix init zsh`, `cmdfix config`, `cmdfix models`)
    if argv and argv[0] in ("init", "config", "models"):
        sub = argv[0]
        if sub == "init":
            p = argparse.ArgumentParser(prog="cmdfix init")
            p.add_argument("shell", choices=["zsh", "bash", "fish"])
            ns = p.parse_args(argv[1:])
            return handle_init(ns.shell)
        if sub == "config":
            p = argparse.ArgumentParser(prog="cmdfix config")
            p.add_argument("--set", dest="set_pairs", action="append", help="Set KEY=VALUE")
            p.add_argument("--reset", action="store_true", help="Reset config to defaults")
            ns = p.parse_args(argv[1:])
            return handle_config(ns)
        if sub == "models":
            p = argparse.ArgumentParser(prog="cmdfix models")
            p.add_argument("--json", dest="as_json", action="store_true")
            ns = p.parse_args(argv[1:])
            cfg = load_config()
            models = list_models(cfg)
            selected = select_model(cfg, None)
            if ns.as_json:
                print(json.dumps({"backend": cfg["backend"], "selected": selected, "models": models}))
            else:
                for m in models:
                    mark = "*" if m == selected else " "
                    print(f"{mark} {m}")
            return 0 if models else 1

    parser = argparse.ArgumentParser(
        prog="cmdfix",
        description="Local-first CLI command corrector grounded in live --help and man pages.",
    )
    parser.add_argument("--version", action="version", version=f"cmdfix {__version__}")
    parser.add_argument("--cmd", help="The failed shell command")
    parser.add_argument("--exit", dest="exit_code", type=int, default=1, help="Exit code of the failed command")
    parser.add_argument("--stderr", default="", help="Optional stderr/error output")
    parser.add_argument("--cwd", default=os.getcwd(), help="Working directory")
    parser.add_argument("--ask", help="Natural-language request to translate into a command")
    parser.add_argument("--explain", help="Explain what a shell command does")
    parser.add_argument("--model", default=None, help="Override model name")
    parser.add_argument("--backend", choices=["ollama", "openai"], default=None, help="Override backend")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output JSON")
    parser.add_argument("--no-cache", action="store_true", help="Bypass cache")
    parser.add_argument("--check", action="store_true", help="Verify backend connection and selected model")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.backend:
        cfg["backend"] = args.backend

    if args.check:
        models = list_models(cfg)
        endpoint = cfg["openai_base_url"] if cfg["backend"] == "openai" else cfg["ollama_host"]
        if not models and cfg["backend"] == "ollama":
            print(f"cmdfix: cannot reach {cfg['backend']} at {endpoint}", file=sys.stderr)
            return 1
        selected = select_model(cfg, args.model)
        print(f"cmdfix {__version__}: OK (backend={cfg['backend']}, host={endpoint}, model={selected}, models={len(models)})")
        return 0

    model = select_model(cfg, args.model)

    try:
        if args.explain:
            result = explain_command(cfg, args.explain, model)
        elif args.ask:
            result = ask_natural_language(cfg, args.ask, args.cwd, model)
        elif args.cmd:
            result = fix_failed_command(cfg, args.cmd, args.exit_code, args.stderr, args.cwd, model, no_cache=args.no_cache)
        else:
            parser.print_help()
            return 2
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if args.as_json:
            print(json.dumps({"command": "", "reason": "", "error": str(exc)}))
        else:
            print(f"cmdfix: backend error: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(result))
    elif args.explain and result.get("reason"):
        print(result["reason"])
    elif result.get("command"):
        print(result["command"])
    return 0 if (result.get("command") or result.get("reason")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
