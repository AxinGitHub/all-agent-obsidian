#!/usr/bin/env python3
"""all-agent-obsidian: 跨平台（macOS / Windows / Linux）全 AI Agent 会话归档到 Obsidian。

特性：
- 内置适配器：Antigravity / DeepSeek Harness(dsh) / WorkBuddy / Claude Code / Codex /
  Cline / Roo Code / Continue / Aider / Qoder / Gemini CLI
- 通用适配器：custom_agents 支持 generic_jsonl / generic_markdown，改配置即可接入新 Agent
- 类 claude-code-obsidian 排版：思考过程折进 `> [!thinking]-`，工具调用折进 `> [!tool]-`
- 三视图输出：Markdown 总/分索引 + Obsidian Bases (.base) + Obsidian JSON Canvas 地图 (.canvas)
- 真增量同步 + 自动去重 + 自动发现 (--discover) + 跨平台定时任务 (--install-schedule)

依赖：仅 Python 3.9+ 标准库（.zst 文件可选系统 zstd 命令或 pip install zstandard）
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import platform
import plistlib
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from shutil import which

HERE = Path(__file__).resolve().parent
CFG_PATH = HERE / "config.json"
AGY_META_FILE = HERE / ".antigravity_meta_cache.json"
STATE_PATH = HERE / ".state.json"
LOCK_PATH = HERE / ".sync.lock"
STATE_VERSION = 1

USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
SYS_REMINDER_RE = re.compile(r"<system-reminder\b[^>]*>.*?</system-reminder>", re.S | re.I)

DSH_NOISE_PREFIXES = (
    "Current runtime context.",
    "Time sampled while preparing turn",
    "background job ",
    "<system-reminder",
)

LAUNCHD_LABEL = "com.all-agent-obsidian.sync"
LEGACY_LAUNCHD_LABELS = ("com.xx.agentlog-export",)  # 旧版本安装的 label，安装/卸载时一并清理
WIN_TASK_NAME = "AllAgentObsidianSync"
LOG_MAX_BYTES = 1_000_000
LOG_KEEP = 3
VERBOSE = os.environ.get("AAO_VERBOSE", "").strip().lower() not in ("", "0", "false", "no")


def debug(msg: str) -> None:
    """--verbose 或 AAO_VERBOSE=1 时，把原本静默忽略的异常打印到 stderr；默认不输出。"""
    if VERBOSE:
        print(f"[debug] {msg}", file=sys.stderr)

DISCOVERY_CANDIDATES = {
    "antigravity": ["~/.gemini/antigravity/brain"],
    "dsh": ["~/.dsh/sessions"],
    "workbuddy": ["~/.workbuddy/projects"],
    "claude": ["~/.claude/projects"],
    "codex": ["~/.codex/sessions", "~/.codex/archived_sessions"],
    "cline": [
        "~/Library/Application Support/Code/User/globalStorage/saoudrizwan.claude-dev/tasks",
        "~/AppData/Roaming/Code/User/globalStorage/saoudrizwan.claude-dev/tasks",
        "~/.config/Code/User/globalStorage/saoudrizwan.claude-dev/tasks",
    ],
    "roo": [
        "~/Library/Application Support/Code/User/globalStorage/rooveterinaryinc.roo-cline/tasks",
        "~/AppData/Roaming/Code/User/globalStorage/rooveterinaryinc.roo-cline/tasks",
        "~/.config/Code/User/globalStorage/rooveterinaryinc.roo-cline/tasks",
    ],
    "continue": ["~/.continue/sessions"],
    "qoder": ["~/.qoder/projects"],
    "gemini": ["~/.gemini/logs"],
}


def load_cfg() -> dict:
    cfg: dict = {}
    if CFG_PATH.exists():
        cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    cfg.setdefault("vault", os.path.expanduser("~/Documents/Obsidian"))
    cfg.setdefault("out_dir", "01_AI会话")
    cfg.setdefault("lookback_days", 30)
    cfg.setdefault("max_chars_per_message", 0)
    cfg.setdefault("max_messages_per_session", 0)
    cfg.setdefault("fold_thinking", True)
    cfg.setdefault("fold_tools", True)
    cfg.setdefault("max_thinking_chars", 8000)
    cfg.setdefault("generate_canvas", True)
    cfg.setdefault("canvas_recent_per_agent", 5)
    cfg.setdefault("skip_workbuddy_automations", True)
    cfg.setdefault("redact_secrets", True)
    cfg.setdefault("agents", {})
    cfg.setdefault("custom_agents", [])
    return cfg


def find_zstd() -> str | None:
    candidates = ("/opt/homebrew/bin/zstd", "/usr/local/bin/zstd", "/usr/bin/zstd")
    for p in candidates:
        if Path(p).exists():
            return p
    return which("zstd") or which("zstd.exe")


ZSTD = find_zstd()


def decompress_zstd(path: Path, raw: bytes) -> str:
    # 1. 系统 zstd 命令（macOS / Linux / Windows）
    if ZSTD:
        try:
            res = subprocess.run([ZSTD, "-dc", str(path)], capture_output=True, timeout=120)
            if res.returncode == 0:
                return res.stdout.decode("utf-8", "ignore")
            debug(f"zstd 命令解压失败（退出码 {res.returncode}）{path}")
        except Exception as e:
            debug(f"zstd 命令调用失败 {path}: {e}")
    # 2. Python 3.14+ 内置 compression.zstd
    try:
        from compression import zstd as std_zstd  # type: ignore
        return std_zstd.decompress(raw).decode("utf-8", "ignore")
    except ImportError:
        pass
    except Exception as e:
        debug(f"compression.zstd 解压失败 {path}: {e}")
    # 3. 可选第三方 zstandard 包
    try:
        import zstandard as zstd_lib  # type: ignore
        dctx = zstd_lib.ZstdDecompressor()
        with dctx.stream_reader(raw) as reader:
            return reader.read().decode("utf-8", "ignore")
    except ImportError:
        pass
    except Exception as e:
        debug(f"zstandard 解压失败 {path}: {e}")
    # 解压失败会直接丢掉这个会话，所以总是提示（解析结果进了增量缓存，源文件不变就只提示一次）
    print(f"⚠ 无法解压，已跳过 {path}（安装 zstd 命令或 Python 包 zstandard 可解决）", file=sys.stderr)
    return ""


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    if path.suffix in (".zst", ".zstd") or raw[:4] == b"\x28\xb5\x2f\xfd":
        return decompress_zstd(path, raw)
    return raw.decode("utf-8", "ignore")


def iter_json_lines(text: str):
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            yield json.loads(line)
        except Exception:
            depth = 0
            for i, ch in enumerate(line):
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            yield json.loads(line[: i + 1])
                        except Exception:
                            pass
                        break


def clip(s: str, limit: int) -> str:
    s = re.sub(r"\r\n?", "\n", s or "").strip()
    if limit and limit > 0 and len(s) > limit:
        return s[:limit] + "\n\n…（已截断，完整内容见原始转录）"
    return s


def ts_to_local(ts) -> datetime | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        v = float(ts)
        if v > 1e12:
            v /= 1000.0
        try:
            return datetime.fromtimestamp(v, tz=timezone.utc).astimezone()
        except Exception:
            return None
    if isinstance(ts, str) and ts.strip():
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
        except Exception:
            return None
    return None


def fmt_tool_call(name: str, args) -> str:
    summary = ""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            # Codex 的 apply_patch 等自定义工具传的是纯文本补丁：只列出改动的文件
            files = re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", args, re.M)
            summary = "files=" + ", ".join(f.strip() for f in files) if files else args
    if isinstance(args, dict):
        parts = []
        for k in ("command", "CommandLine", "path", "Path", "file_path", "query", "url", "description", "toolSummary"):
            if k in args and args[k]:
                val = str(args[k]).replace("\n", " ").strip()
                if len(val) > 100:
                    val = val[:100] + "…"
                parts.append(f"{k}={val}")
                if len(parts) >= 2:
                    break
        if not parts and args:
            first_k = next(iter(args))
            val = str(args[first_k]).replace("\n", " ").strip()
            if len(val) > 100:
                val = val[:100] + "…"
            parts.append(f"{first_k}={val}")
        summary = ", ".join(parts)
    summary = re.sub(r"\s+", " ", summary).strip()
    if len(summary) > 200:
        summary = summary[:200] + "…"
    return f"`{name}` — {summary}" if summary else f"`{name}`"


def render_callout(kind: str, title: str, body: str) -> str:
    body = re.sub(r"\r\n?", "\n", body or "").strip()
    if not body:
        return ""
    lines = [f"> [!{kind}]- {title}"]
    for ln in body.splitlines():
        lines.append(f"> {ln}" if ln.strip() else ">")
    return "\n".join(lines)


def slug(s: str, n: int = 60) -> str:
    s = re.sub(r"[\r\n\t]+", " ", s or "").strip()
    s = re.sub(r'[\\/:*?"<>|#^\[\]]+', " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return (s[:n] or "未命名").rstrip(" .")


def derive_project(cwd: str | None) -> str:
    if not cwd:
        return ""
    return Path(cwd).name or ""


def hex_id(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def yq(value) -> str:
    """转成合法的 YAML 双引号标量。JSON 字符串是 YAML 的子集，能正确处理 Windows 反斜杠、引号和换行。"""
    return json.dumps("" if value is None else str(value), ensure_ascii=False)


def atomic_write(path: Path, content: str) -> None:
    """先写同目录临时文件再 os.replace，避免同步工具读到写了一半的文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件名带 PID：两个进程同时写同一个文件时，不会互相截断对方的临时文件
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def write_if_changed(path: Path, content: str) -> bool:
    """内容没变就不写：保留 mtime，减少多端同步流量和冲突。返回是否实际写入。"""
    try:
        if path.exists() and path.read_text(encoding="utf-8", errors="ignore") == content:
            return False
    except OSError as e:
        debug(f"读取旧文件失败，直接覆盖 {path}: {e}")
    atomic_write(path, content)
    return True


# ---------------------------------------------------------------- 增量缓存
def load_state() -> dict:
    """读取 .state.json：每个源文件上次处理时的 mtime/size/配置签名，以及生成的笔记路径。"""
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("version") == STATE_VERSION and isinstance(data.get("files"), dict):
            return data["files"]
        debug(f"增量缓存 {STATE_PATH.name} 版本不匹配，将全部重新解析")
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        debug(f"增量缓存 {STATE_PATH.name} 读取失败，将全部重新解析: {e}")
    return {}


def save_state(files: dict) -> None:
    atomic_write(STATE_PATH, json.dumps({"version": STATE_VERSION, "files": files}, ensure_ascii=False, indent=1, sort_keys=True))


def render_signature(cfg: dict) -> str:
    """影响笔记内容的配置项 + 脚本自身内容的哈希：改了配置或升级了脚本，缓存自动失效。"""
    keys = ("out_dir", "max_chars_per_message", "max_messages_per_session", "fold_thinking",
            "fold_tools", "max_thinking_chars", "skip_workbuddy_automations", "redact_secrets")
    h = hashlib.sha256(json.dumps({k: cfg.get(k) for k in keys}, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    try:
        h.update(Path(__file__).read_bytes())
    except OSError:
        pass
    return h.hexdigest()[:16]


def meta_fingerprint(agent: str, path: Path) -> str:
    """部分 Agent 的标题等元数据不在会话文件里（Antigravity 走 API 缓存，WorkBuddy 存在 SQLite），元数据变了也要重新生成。"""
    if agent == "antigravity":
        meta = load_antigravity_meta().get(path.parent.parent.parent.name)
    elif agent == "workbuddy":
        meta = load_workbuddy_meta().get(path.stem)
    elif agent == "codex":
        meta = codex_title_for(path)
    else:
        return ""
    return hex_id(json.dumps(meta or {}, sort_keys=True, ensure_ascii=False))


# ---------------------------------------------------------------- 元数据缓存
_AGY_META_CACHE: dict | None = None
_WB_META_CACHE: dict | None = None


def load_antigravity_meta() -> dict:
    global _AGY_META_CACHE
    if _AGY_META_CACHE is not None:
        return _AGY_META_CACHE
    meta: dict = {}
    if AGY_META_FILE.exists():
        try:
            meta = json.loads(AGY_META_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            debug(f"Antigravity 标题缓存读取失败: {e}")
            meta = {}

    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
    if addr and csrf:
        try:
            url = f"http://{addr}/product.v1.ConversationService/ListConversations"
            page_token = None
            while True:
                body: dict = {"pageSize": 100, "includeArchived": True}
                if page_token:
                    body["pageToken"] = page_token
                req = urllib.request.Request(
                    url,
                    data=json.dumps(body).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Connect-Protocol-Version": "1",
                        "x-antigravity-csrf-token": csrf,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                for c in data.get("conversations", []):
                    cid = c.get("id")
                    if not cid:
                        continue
                    ann = c.get("annotations") or {}
                    st = c.get("state") or {}
                    md = c.get("metadata") or {}
                    meta[cid] = {
                        "title": ann.get("title") or meta.get(cid, {}).get("title"),
                        "summary": st.get("summary") or "",
                        "pinned": bool(ann.get("pinned")),
                        "starred": bool(ann.get("starred")),
                        "archived": bool(ann.get("archived")),
                        "create_time": md.get("createTime") or "",
                    }
                page_token = data.get("nextPageToken")
                if not page_token:
                    break
            write_if_changed(AGY_META_FILE, json.dumps(meta, ensure_ascii=False, indent=2))
        except Exception as e:
            debug(f"Antigravity 会话列表接口调用失败，沿用本地缓存的标题: {type(e).__name__}: {e}")
    _AGY_META_CACHE = meta
    return meta


def load_workbuddy_meta() -> dict:
    global _WB_META_CACHE
    if _WB_META_CACHE is not None:
        return _WB_META_CACHE
    meta: dict = {}
    db = Path.home() / ".workbuddy/workbuddy.db"
    if db.exists():
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
            rows = conn.execute(
                "SELECT id, title, custom_title, cwd, is_background_automation, deleted_at FROM sessions"
            ).fetchall()
            conn.close()
            for sid, title, custom_title, cwd, is_auto, deleted_at in rows:
                meta[sid] = {
                    "title": custom_title or title or "",
                    "cwd": cwd or "",
                    "is_automation": bool(is_auto),
                    "deleted": deleted_at is not None,
                }
        except Exception as e:
            debug(f"WorkBuddy 数据库读取失败 {db}: {e}")
    _WB_META_CACHE = meta
    return meta


_CODEX_TITLE_CACHE: dict | None = None


def load_codex_titles() -> dict:
    """新版 Codex 会把会话名写进 ~/.codex/session_index.jsonl；不存在时返回空字典。"""
    global _CODEX_TITLE_CACHE
    if _CODEX_TITLE_CACHE is None:
        titles: dict = {}
        idx = Path.home() / ".codex/session_index.jsonl"
        try:
            for r in iter_json_lines(idx.read_text(encoding="utf-8", errors="ignore")):
                name = r.get("thread_name") or r.get("title")
                if r.get("id") and isinstance(name, str) and name.strip():
                    titles[r["id"]] = name.strip()
        except OSError:
            pass
        _CODEX_TITLE_CACHE = titles
    return _CODEX_TITLE_CACHE


# ---------------------------------------------------------------- 噪音清洗
UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
CODEX_UUID_RE = re.compile(f"({UUID_RE})")


def codex_file_ids(path: Path) -> list:
    """Codex 续接会话的文件名是 rollout-<时间>-<原会话UUID>_<新UUID>：最后一个是本段自己的 ID，前面的是原会话。"""
    return CODEX_UUID_RE.findall(path.name)


def codex_title_for(path: Path, sid: str | None = None) -> str | None:
    """优先用本段自己的会话名，没有就沿用原会话的会话名。"""
    titles = load_codex_titles()
    for i in [*reversed(codex_file_ids(path)), sid]:
        if i and titles.get(i):
            return titles[i]
    return None

CLAUDE_CMD_RE = re.compile(r"<command-name>\s*(.*?)\s*</command-name>", re.S)
CLAUDE_CMD_ARGS_RE = re.compile(r"<command-args>\s*(.*?)\s*</command-args>", re.S)
CLAUDE_NOISE_PREFIXES = (
    "<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>",
    "<task-notification>", "<bash-stdout>", "<bash-stderr>",
    "Caveat: The messages below were generated by the user while running local commands",
    "[Request interrupted by user",
)

# Codex 以 user 身份注入的 <snake_case> 块：environment_context / turn_aborted / recommended_plugins / user_instructions ...
CODEX_TAG_BLOCK_RE = re.compile(r"\A\s*<([a-z]+(?:_[a-z]+)+)\b[^>]*>.*?</\1>\s*", re.S)
CODEX_NOISE_PREFIXES = (
    "<environment_context>", "<turn_aborted>", "<user_instructions>", "<recommended_plugins>",
    "# AGENTS.md instructions", "The following is the Codex agent history",
)


def same_session(a: str, b: str) -> bool:
    """判断两个 session_id 是否是同一会话。兼容旧版 Codex 笔记只存了 UUID 最后一段的情况。"""
    a, b = (a or "").strip(), (b or "").strip()
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 12 and long_.endswith("-" + short)


GENERIC_TITLES = {"coding session", "side chat", "new session", "new chat", "untitled", "session", "chat"}


def is_generic_title(t) -> bool:
    """Claude Code 有时只生成 'Coding session' 这类占位标题，信息量不如首条用户消息。"""
    return not t or str(t).strip().lower() in GENERIC_TITLES


def clean_claude_user_text(text: str) -> str:
    """去掉 Claude Code 注入的系统提醒、本地命令输出、中断提示；斜杠命令压成一行 `/cmd args`。"""
    text = SYS_REMINDER_RE.sub("", text or "").strip()
    if not text or text.startswith(CLAUDE_NOISE_PREFIXES):
        return ""
    m = CLAUDE_CMD_RE.search(text)
    if m:
        a = CLAUDE_CMD_ARGS_RE.search(text)
        cmd = " ".join(x for x in (m.group(1), a.group(1) if a else "") if x).strip()
        return f"`{cmd}`" if cmd else ""
    return text


def clean_codex_user_text(text: str) -> str:
    """去掉 Codex 注入的环境信息、AGENTS.md 指令、中断提示等，只留下真正的用户输入。"""
    text = (text or "").strip()
    while True:
        m = CODEX_TAG_BLOCK_RE.match(text)
        if not m:
            break
        text = text[m.end():].strip()
    if not text or text.startswith(CODEX_NOISE_PREFIXES):
        return ""
    if text.startswith("# Files mentioned by the user"):
        m = re.search(r"^#+ My request for Codex:?[ \t]*\n?(.*)\Z", text, re.S | re.M)
        if m and m.group(1).strip():
            text = m.group(1).strip()
    return text


# ---------------------------------------------------------------- 内置解析器
def parse_antigravity(path: Path, cfg: dict) -> dict | None:
    text = read_text(path)
    if not text.strip():
        return None
    recs = list(iter_json_lines(text))
    if not recs:
        return None
    first = recs[0]
    if first.get("source") != "USER_EXPLICIT" or "<USER_REQUEST>" not in (
        first.get("content") or ""
    ):
        return None

    sid = path.parent.parent.parent.name
    meta = load_antigravity_meta().get(sid) or {}
    msgs = []
    for rec in recs:
        t = rec.get("type")
        if t == "USER_INPUT" and rec.get("source") == "USER_EXPLICIT":
            raw = rec.get("content") or ""
            m = USER_REQ_RE.search(raw)
            body = (m.group(1) if m else raw).strip()
            if body:
                msgs.append({
                    "role": "user",
                    "time": ts_to_local(rec.get("created_at")),
                    "text": clip(body, cfg["max_chars_per_message"]),
                    "thinking": "",
                    "tools": [],
                })
        elif t == "PLANNER_RESPONSE":
            body = (rec.get("content") or "").strip()
            thinking = (rec.get("thinking") or "").strip()
            tools = [
                fmt_tool_call(tc.get("name") or "tool", tc.get("args"))
                for tc in (rec.get("tool_calls") or [])
                if isinstance(tc, dict)
            ]
            if body or tools or thinking:
                msgs.append({
                    "role": "assistant",
                    "time": ts_to_local(rec.get("created_at")),
                    "text": clip(body, cfg["max_chars_per_message"]),
                    "thinking": clip(thinking, cfg["max_thinking_chars"]) if thinking else "",
                    "tools": tools,
                })
    if not msgs:
        return None
    return {
        "agent": "Antigravity",
        "agent_key": "antigravity",
        "session_id": sid,
        "title": meta.get("title") or None,
        "cwd": None,
        "pinned": bool(meta.get("pinned")),
        "starred": bool(meta.get("starred")),
        "messages": msgs,
        "source": str(path),
    }


def parse_dsh(path: Path, cfg: dict) -> dict | None:
    msgs = []
    sid = cwd = title = fallback_title = None
    for rec in iter_json_lines(read_text(path)):
        typ = rec.get("type")
        data = rec.get("data") or {}
        if typ == "session":
            sid = rec.get("id") or data.get("id")
            cwd = rec.get("cwd") or data.get("cwd")
        elif typ == "session/title":
            t_str = (data.get("title") or "").strip()
            kind = (data.get("source") or {}).get("kind") or ""
            if t_str:
                if kind == "fallback":
                    fallback_title = fallback_title or t_str
                else:
                    title = t_str
        elif typ == "user/message":
            raw_content = data.get("content")
            if raw_content is None and isinstance(data.get("message"), dict):
                raw_content = data["message"].get("content")
            if isinstance(raw_content, str):
                text = raw_content
            else:
                text = "\n".join(
                    c.get("text") or ""
                    for c in (raw_content or [])
                    if isinstance(c, dict) and c.get("type") in ("text", "input_text")
                )
            text = SYS_REMINDER_RE.sub("", text).strip()
            if not text or any(text.startswith(p) for p in DSH_NOISE_PREFIXES):
                continue
            msgs.append({
                "role": "user",
                "time": ts_to_local(rec.get("time")),
                "text": clip(text, cfg["max_chars_per_message"]),
                "thinking": "",
                "tools": [],
            })
        elif typ == "assistant/message":
            msg_obj = data.get("message") if isinstance(data.get("message"), dict) else data
            content = msg_obj.get("content")
            text_parts, thinking_parts, tools = [], [], []
            if isinstance(content, str):
                text_parts.append(content)
            else:
                for c in content or []:
                    if not isinstance(c, dict):
                        continue
                    ct = c.get("type")
                    if ct in ("text", "output_text"):
                        if (c.get("text") or "").strip():
                            text_parts.append(c.get("text") or "")
                    elif ct in ("reasoning", "thinking"):
                        th = c.get("text") or c.get("thinking") or c.get("reasoning") or ""
                        if th.strip():
                            thinking_parts.append(th)
                    elif ct in ("tool-call", "tool_use"):
                        tools.append(fmt_tool_call(
                            c.get("name") or "tool",
                            c.get("arguments") if "arguments" in c else c.get("input"),
                        ))
            text = "\n".join(p.strip() for p in text_parts if p.strip())
            thinking = "\n".join(p.strip() for p in thinking_parts if p.strip())
            if text or tools or thinking:
                msgs.append({
                    "role": "assistant",
                    "time": ts_to_local(rec.get("time")),
                    "text": clip(text, cfg["max_chars_per_message"]),
                    "thinking": clip(thinking, cfg["max_thinking_chars"]) if thinking else "",
                    "tools": tools,
                })
    if not msgs:
        return None
    return {
        "agent": "DeepSeek Harness",
        "agent_key": "dsh",
        "session_id": sid or path.parent.name,
        "title": title or fallback_title,
        "cwd": cwd,
        "messages": msgs,
        "source": str(path),
    }


def parse_workbuddy(path: Path, cfg: dict) -> dict | None:
    sid = path.stem
    wb_meta = load_workbuddy_meta().get(sid) or {}
    if wb_meta.get("deleted"):
        return None
    if cfg.get("skip_workbuddy_automations", True) and wb_meta.get("is_automation"):
        return None

    msgs = []
    title = wb_meta.get("title") or None
    cwd = wb_meta.get("cwd") or None
    pending_thinking = []

    for rec in iter_json_lines(read_text(path)):
        t = rec.get("type")
        cwd = cwd or rec.get("cwd")
        if t == "ai-title" and rec.get("aiTitle"):
            title = rec.get("aiTitle")
        elif t == "reasoning":
            rc = rec.get("content") or rec.get("rawContent") or ""
            if isinstance(rc, list):
                rc = "\n".join(c.get("text") or "" for c in rc if isinstance(c, dict))
            if isinstance(rc, str) and rc.strip():
                pending_thinking.append(rc.strip())
        elif t == "message":
            role = rec.get("role")
            if role not in ("user", "assistant"):
                continue
            content = rec.get("content")
            if content is None and isinstance(rec.get("message"), dict):
                content = rec["message"].get("content")
            text_parts, tools = [], []
            if isinstance(content, str):
                text_parts.append(content)
            else:
                for c in content or []:
                    if not isinstance(c, dict):
                        continue
                    ct = c.get("type")
                    if ct in ("input_text", "output_text", "text"):
                        txt = c.get("text") or ""
                        if role == "user":
                            txt = SYS_REMINDER_RE.sub("", txt)
                        if txt.strip():
                            text_parts.append(txt.strip())
                    elif ct in ("tool_use", "tool-call", "function_call"):
                        tools.append(fmt_tool_call(
                            c.get("name") or "tool",
                            c.get("input") if "input" in c else c.get("arguments"),
                        ))
            text = "\n\n".join(text_parts).strip()
            thinking = ""
            if role == "assistant" and pending_thinking:
                thinking = "\n\n".join(pending_thinking)
                pending_thinking = []
            if text or tools or thinking:
                msgs.append({
                    "role": role,
                    "time": ts_to_local(rec.get("timestamp")),
                    "text": clip(text, cfg["max_chars_per_message"]),
                    "thinking": clip(thinking, cfg["max_thinking_chars"]) if thinking else "",
                    "tools": tools,
                })
    if not msgs:
        return None
    return {
        "agent": "WorkBuddy",
        "agent_key": "workbuddy",
        "session_id": sid,
        "title": title,
        "cwd": cwd,
        "messages": msgs,
        "source": str(path),
    }


def parse_claude(path: Path, cfg: dict, agent_name: str = "Claude Code", agent_key: str = "claude") -> dict | None:
    msgs = []
    cwd = sid = None
    custom_title = ai_title = agent_title = None
    recs = list(iter_json_lines(read_text(path)))
    # side chat / fork / resume 出来的文件会复制父会话的历史，这部分记录带的是父会话的 sessionId。
    # 只要文件里有本会话自己的消息，就只保留本会话的消息，避免和父会话笔记重复
    own = path.stem if re.fullmatch(UUID_RE, path.stem) else None
    has_own = bool(own) and any(
        r.get("sessionId") == own and r.get("type") in ("user", "assistant") for r in recs
    )
    if own and not has_own:
        # 对话全部来自另一个会话（例如还没开始聊的 side chat）：父会话文件还在，就不重复归档
        ids = [r.get("sessionId") for r in recs if r.get("type") in ("user", "assistant") and r.get("sessionId")]
        if ids:
            parent = max(set(ids), key=ids.count)
            if parent != own and (
                (path.parent / f"{parent}.jsonl").exists()
                or any(path.parent.parent.glob(f"*/{parent}.jsonl"))
            ):
                return None
    for rec in recs:
        if has_own and rec.get("type") in ("user", "assistant") and rec.get("sessionId") not in (None, own):
            continue
        # 子代理（sidechain）和元信息记录不属于主对话：跳过，避免和父会话共用 session_id 导致笔记互相覆盖
        if rec.get("isSidechain") or rec.get("isMeta"):
            continue
        t = rec.get("type")
        if t == "custom-title":
            custom_title = rec.get("customTitle") or custom_title
        elif t == "ai-title":
            ai_title = rec.get("aiTitle") or rec.get("title") or ai_title
        elif t == "summary" and rec.get("summary"):
            ai_title = ai_title or rec.get("summary")
        elif t == "agent-name":
            agent_title = rec.get("agentName") or agent_title
        sid = sid or rec.get("sessionId")
        cwd = cwd or rec.get("cwd")
        if t in ("user", "assistant"):
            m = rec.get("message") or {}
            role = m.get("role") or t
            content = m.get("content")
            text_parts, thinking_parts, tools = [], [], []
            if isinstance(content, str):
                text_parts.append(content)
            else:
                for c in content or []:
                    if not isinstance(c, dict):
                        continue
                    ct = c.get("type")
                    if ct == "text":
                        if (c.get("text") or "").strip():
                            text_parts.append(c.get("text") or "")
                    elif ct == "thinking":
                        th = c.get("thinking") or c.get("text") or ""
                        if th.strip():
                            thinking_parts.append(th)
                    elif ct == "tool_use":
                        tools.append(fmt_tool_call(c.get("name") or "tool", c.get("input")))
            text = "\n".join(p.strip() for p in text_parts if p.strip())
            if role == "user":
                text = clean_claude_user_text(text)
            thinking = "\n".join(p.strip() for p in thinking_parts if p.strip())
            if text or tools or thinking:
                msgs.append({
                    "role": role,
                    "time": ts_to_local(rec.get("timestamp")),
                    "text": clip(text, cfg["max_chars_per_message"]),
                    "thinking": clip(thinking, cfg["max_thinking_chars"]) if thinking else "",
                    "tools": tools,
                })
    # 主转录的文件名就是会话 UUID。fork/续接出来的会话开头会带原会话的 sessionId，
    # 如果取第一条记录的值，就会和原会话撞 ID、互相覆盖，所以优先用文件名
    if re.fullmatch(UUID_RE, path.stem):
        sid = path.stem
    if not msgs:
        return None
    return {
        "agent": agent_name,
        "agent_key": agent_key,
        "session_id": sid or path.stem,
        "title": next((t for t in (custom_title, ai_title, agent_title) if not is_generic_title(t)), None),
        "cwd": cwd,
        "messages": msgs,
        "source": str(path),
    }


def parse_codex(path: Path, cfg: dict) -> dict | None:
    msgs = []
    sid = cwd = None
    ids = codex_file_ids(path)
    # 取最后一个 UUID：续接文件和原会话文件各自独立成笔记，不再共用 ID 互相覆盖
    file_sid = ids[-1] if ids else None
    mx = cfg["max_chars_per_message"]
    for rec in iter_json_lines(read_text(path)):
        p = rec.get("payload")
        if not isinstance(p, dict):
            continue
        rt, pt = rec.get("type"), p.get("type")
        if rt == "session_meta" or pt == "session_meta":
            # 只取第一条：续接 / fork 出来的文件里可能还带着原会话的 meta
            sid = sid or p.get("id")
            cwd = cwd or p.get("cwd")
            continue
        if rt == "turn_context":
            cwd = cwd or p.get("cwd")
            continue
        if rt != "response_item":
            continue
        ts = ts_to_local(rec.get("timestamp"))
        if pt == "message":
            role = p.get("role") or "user"
            if role not in ("user", "assistant"):
                continue  # developer / system 指令
            text = "\n".join(
                c.get("text") or ""
                for c in (p.get("content") or [])
                if isinstance(c, dict) and c.get("type") in ("input_text", "output_text", "text")
            ).strip()
            if role == "user":
                text = clean_codex_user_text(text)
            if text:
                msgs.append({"role": role, "time": ts, "text": clip(text, mx), "thinking": "", "tools": []})
        elif pt == "reasoning":
            # 多数推理内容是加密的（encrypted_content），只能拿到明文摘要
            parts = [s.get("text") or "" for s in (p.get("summary") or []) if isinstance(s, dict)]
            parts += [c.get("text") or "" for c in (p.get("content") or [])
                      if isinstance(c, dict) and c.get("type") in ("reasoning_text", "text")]
            thinking = "\n\n".join(x.strip() for x in parts if x.strip())
            if thinking:
                msgs.append({"role": "assistant", "time": ts, "text": "",
                             "thinking": clip(thinking, cfg["max_thinking_chars"]), "tools": []})
        elif pt in ("function_call", "custom_tool_call", "local_shell_call"):
            args = p.get("arguments") if "arguments" in p else p.get("input") if "input" in p else p.get("action")
            msgs.append({"role": "assistant", "time": ts, "text": "", "thinking": "",
                         "tools": [fmt_tool_call(p.get("name") or pt, args)]})
    # 没有任何真实用户输入的会话（例如 Codex 自动审批 / 子任务会话）不归档
    if not any(m["role"] == "user" for m in msgs):
        return None
    # 和 Claude 一样优先用文件名里的 UUID，避免 fork 会话和原会话撞 ID
    sid = file_sid or sid or path.stem
    return {
        "agent": "Codex",
        "agent_key": "codex",
        "session_id": sid,
        "title": codex_title_for(path, sid),
        "cwd": cwd,
        "messages": msgs,
        "source": str(path),
    }


def parse_cline(path: Path, cfg: dict, agent_name: str = "Cline", agent_key: str = "cline") -> dict | None:
    """解析 Cline / Roo Code 的 api_conversation_history.json。"""
    try:
        data = json.loads(read_text(path))
    except Exception as e:
        debug(f"JSON 解析失败 {path}: {e}")
        return None
    if not isinstance(data, list):
        return None
    msgs = []
    for item in data:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        content = item.get("content")
        text_parts, tools = [], []
        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            for c in content:
                if isinstance(c, dict):
                    if c.get("type") == "text" and (c.get("text") or "").strip():
                        text_parts.append(c["text"].strip())
                    elif c.get("type") == "tool_use":
                        tools.append(fmt_tool_call(c.get("name") or "tool", c.get("input")))
        text = "\n\n".join(text_parts).strip()
        if text or tools:
            msgs.append({
                "role": role,
                "time": ts_to_local(item.get("ts") or item.get("timestamp")),
                "text": clip(text, cfg["max_chars_per_message"]),
                "thinking": "",
                "tools": tools,
            })
    if not msgs:
        return None
    return {
        "agent": agent_name,
        "agent_key": agent_key,
        "session_id": path.parent.name,
        "title": None,
        "cwd": None,
        "messages": msgs,
        "source": str(path),
    }


def parse_continue(path: Path, cfg: dict) -> dict | None:
    """解析 Continue.dev 的 ~/.continue/sessions/*.json。"""
    try:
        data = json.loads(read_text(path))
    except Exception as e:
        debug(f"JSON 解析失败 {path}: {e}")
        return None
    if not isinstance(data, dict):
        return None
    msgs = []
    for item in data.get("history") or []:
        m = item.get("message") if isinstance(item, dict) else None
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        content = m.get("content")
        if isinstance(content, list):
            text = "\n".join(c.get("text") or "" for c in content if isinstance(c, dict))
        else:
            text = str(content or "")
        if text.strip():
            msgs.append({
                "role": role,
                "time": None,
                "text": clip(text, cfg["max_chars_per_message"]),
                "thinking": "",
                "tools": [],
            })
    if not msgs:
        return None
    return {
        "agent": "Continue",
        "agent_key": "continue",
        "session_id": data.get("sessionId") or path.stem,
        "title": data.get("title") or None,
        "cwd": data.get("workspaceDirectory") or None,
        "messages": msgs,
        "source": str(path),
    }


def parse_aider(path: Path, cfg: dict) -> dict | None:
    """解析 Aider 的 .aider.chat.history.md。"""
    text = read_text(path).strip()
    if not text:
        return None
    msgs = []
    blocks = re.split(r"(?m)^#### ", text)
    for b in blocks:
        b = b.strip()
        if not b or b.startswith("# aider chat started"):
            continue
        lines = b.splitlines()
        user_q = lines[0].strip()
        asst_a = "\n".join(lines[1:]).strip()
        if user_q:
            msgs.append({"role": "user", "time": None, "text": clip(user_q, cfg["max_chars_per_message"]), "thinking": "", "tools": []})
        if asst_a:
            msgs.append({"role": "assistant", "time": None, "text": clip(asst_a, cfg["max_chars_per_message"]), "thinking": "", "tools": []})
    if not msgs:
        return None
    return {
        "agent": "Aider",
        "agent_key": "aider",
        "session_id": hex_id(str(path)),
        "title": f"Aider · {path.parent.name}",
        "cwd": str(path.parent),
        "messages": msgs,
        "source": str(path),
    }


def parse_generic_jsonl(path: Path, cfg: dict, agent_name: str = "Custom Agent", agent_key: str = "custom",
                        raw_fallback: bool = False) -> dict | None:
    """通用启发式 JSONL/JSON 解析器：自动识别 role/content/message/text/timestamp。"""
    text = read_text(path)
    if not text.strip():
        return None
    msgs = []
    for rec in iter_json_lines(text):
        role = rec.get("role") or (rec.get("message") or {}).get("role") if isinstance(rec.get("message"), dict) else rec.get("role")
        cand = rec.get("content") or rec.get("text") or (rec.get("message") if isinstance(rec.get("message"), str) else None)
        if cand is None and isinstance(rec.get("message"), dict):
            cand = rec["message"].get("content")
        if isinstance(cand, list):
            cand = "\n".join(c.get("text") or "" for c in cand if isinstance(c, dict))
        if isinstance(cand, str) and cand.strip():
            r = role if role in ("user", "assistant") else "log"
            msgs.append({
                "role": r,
                "time": ts_to_local(rec.get("timestamp") or rec.get("created_at") or rec.get("time")),
                "text": clip(cand, cfg["max_chars_per_message"]),
                "thinking": "",
                "tools": [],
            })
    if not msgs:
        # 认不出任何消息时默认不归档（例如 ~/.gemini/logs/install.log 这类安装日志）。
        # custom_agents 里设 "raw_fallback": true，才把原文整段存成一条 log
        if not raw_fallback:
            debug(f"未识别出消息，跳过 {path}")
            return None
        msgs = [{"role": "log", "time": None, "text": clip(text, cfg["max_chars_per_message"] or 4000), "thinking": "", "tools": []}]
    return {
        "agent": agent_name,
        "agent_key": agent_key,
        "session_id": path.stem,
        "title": None,
        "cwd": None,
        "messages": msgs,
        "source": str(path),
    }


def parse_generic_markdown(path: Path, cfg: dict, agent_name: str = "Custom Agent", agent_key: str = "custom") -> dict | None:
    text = read_text(path).strip()
    if not text:
        return None
    return {
        "agent": agent_name,
        "agent_key": agent_key,
        "session_id": hex_id(str(path)),
        "title": path.stem,
        "cwd": str(path.parent),
        "messages": [{"role": "log", "time": None, "text": clip(text, cfg["max_chars_per_message"]), "thinking": "", "tools": []}],
        "source": str(path),
    }


PARSERS = {
    "antigravity": (parse_antigravity, ("transcript_full.jsonl",)),
    "dsh": (parse_dsh, (".jsonl.zstd", ".zstd", ".jsonl")),
    "workbuddy": (parse_workbuddy, (".jsonl",)),
    "claude": (parse_claude, (".jsonl",)),
    "codex": (parse_codex, (".jsonl.zst", ".zst", ".jsonl")),
    "cline": (parse_cline, ("api_conversation_history.json",)),
    "roo": (lambda p, c: parse_cline(p, c, agent_name="Roo Code", agent_key="roo"), ("api_conversation_history.json",)),
    "continue": (parse_continue, (".json",)),
    "aider": (parse_aider, (".aider.chat.history.md",)),
    "qoder": (lambda p, c: parse_claude(p, c, agent_name="Qoder", agent_key="qoder"), (".jsonl",)),
    "gemini": (lambda p, c: parse_generic_jsonl(p, c, agent_name="Gemini CLI", agent_key="gemini"), (".json", ".jsonl", ".log", ".txt")),
}


# ---------------------------------------------------------------- 渲染与索引
def compact_messages(msgs: list[dict]) -> list[dict]:
    out: list[dict] = []
    for m in msgs:
        if out and m["role"] == "assistant" and out[-1]["role"] == "assistant" and not out[-1]["text"]:
            prev = out[-1]
            if m["thinking"]:
                prev["thinking"] = (prev["thinking"] + "\n\n" + m["thinking"]).strip()
            prev["tools"].extend(m["tools"])
            if m["text"]:
                prev["text"] = m["text"]
            if m["time"]:
                prev["time"] = m["time"]
        else:
            out.append(dict(m, tools=list(m["tools"])))
    return out


# ---------------------------------------------------------------- 敏感信息脱敏
# 只匹配格式特征明确的凭据，宁可漏掉也不误伤正文；替换成 ‹已脱敏:类型›，不保留任何原始字符
_NB = r"(?<![A-Za-z0-9])"
SECRET_PATTERNS = (
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)),
    ("api-key", re.compile(_NB + r"sk-(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}")),
    ("aws-key", re.compile(_NB + r"AKIA[0-9A-Z]{16}(?![A-Za-z0-9])")),
    ("github-token", re.compile(_NB + r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("slack-token", re.compile(_NB + r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("google-api-key", re.compile(_NB + r"AIza[0-9A-Za-z_-]{35}")),
    ("jwt", re.compile(_NB + r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
)


def redact_secrets(s: str) -> str:
    if not s:
        return s
    for label, rx in SECRET_PATTERNS:
        s = rx.sub(f"‹已脱敏:{label}›", s)
    return s


def redact_parsed(parsed: dict) -> None:
    """把会话里的 API Key、Token、私钥替换掉，避免明文进入笔记库（笔记库通常会同步到云端）。"""
    for m in parsed["messages"]:
        for k in ("text", "thinking"):
            if isinstance(m.get(k), str):
                m[k] = redact_secrets(m[k])
        if m.get("tools"):
            m["tools"] = [redact_secrets(t) if isinstance(t, str) else t for t in m["tools"]]
    if isinstance(parsed.get("title"), str):
        parsed["title"] = redact_secrets(parsed["title"])


def session_times(parsed: dict) -> tuple[datetime, datetime]:
    times = [m["time"] for m in parsed["messages"] if m.get("time")]
    if times:
        return min(times), max(times)
    try:
        mt = datetime.fromtimestamp(Path(parsed["source"]).stat().st_mtime).astimezone()
        return mt, mt
    except Exception as e:
        debug(f"会话没有时间戳，源文件也读不到 mtime，使用当前时间 {parsed.get('source')}: {e}")
        now = datetime.now().astimezone()
        return now, now


def first_user_line(parsed: dict) -> str:
    for m in parsed["messages"]:
        if m["role"] == "user" and m["text"].strip() and not m["text"].startswith("`/"):
            return m["text"].splitlines()[0]
    return ""


def build_note(parsed: dict, cfg: dict, start_dt: datetime, end_dt: datetime, stats: dict) -> str:
    title = slug(parsed.get("title") or first_user_line(parsed) or parsed["session_id"], 80)
    project = derive_project(parsed.get("cwd"))
    agent_tag = parsed["agent_key"]
    tags = ["agent-log", f"agent/{agent_tag}"]
    if parsed.get("pinned"):
        tags.append("pinned")
    if parsed.get("starred"):
        tags.append("starred")

    fm_lines = [
        "---",
        f"title: {yq(title)}",
        f"agent: {yq(parsed['agent'])}",
        f"session_id: {yq(parsed['session_id'])}",
        f"date: {yq(start_dt.strftime('%Y-%m-%d'))}",
        f"updated: {yq(end_dt.strftime('%Y-%m-%d %H:%M'))}",
        f"project: {yq(project)}",
        f"cwd: {yq(parsed.get('cwd') or '')}",
        f"messages: {stats['kept']}",
        f"source: {yq(parsed['source'])}",
        "tags:",
    ]
    for tg in tags:
        fm_lines.append(f"  - {tg}")
    fm_lines.append("---")

    body = [f"# {parsed['agent']} · {title}", ""]
    meta_bits = [f"**日期**：{start_dt.strftime('%Y-%m-%d %H:%M')}"]
    if project:
        meta_bits.append(f"**项目**：`{project}`")
    if parsed.get("cwd"):
        meta_bits.append(f"**目录**：`{parsed['cwd']}`")
    body.append(" · ".join(meta_bits))
    if stats["dropped"]:
        body.append(f"\n> [!note] 本会话共 {stats['total']} 条消息，按配置保留最后 {stats['kept']} 条。")
    body.extend(["", "---", ""])

    fold_thinking = cfg.get("fold_thinking", True)
    fold_tools = cfg.get("fold_tools", True)

    for m in parsed["messages"]:
        who = {"user": "🙋 用户", "assistant": "🤖 助手"}.get(m["role"], f"• {m['role']}")
        when = m["time"].strftime("%H:%M:%S") if m.get("time") else ""
        body.append(f"## {who}" + (f" · {when}" if when else ""))
        body.append("")
        if fold_thinking and m.get("thinking"):
            body.append(render_callout("thinking", "思考过程", m["thinking"]))
            body.append("")
        if m.get("text"):
            body.append(m["text"])
            body.append("")
        if fold_tools and m.get("tools"):
            tool_md = "\n".join(f"- {t}" for t in m["tools"])
            body.append(render_callout("tool", f"工具调用（{len(m['tools'])} 次）", tool_md))
            body.append("")

    return "\n".join(fm_lines) + "\n\n" + "\n".join(body).rstrip() + "\n"


FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)


def _yaml_scalar(raw: str) -> str:
    """解析单行 YAML 标量：新格式按 JSON 解码，兼容旧格式（含未转义的 Windows 反斜杠）。"""
    raw = raw.strip()
    if raw.startswith('"'):
        try:
            return str(json.loads(raw))
        except Exception:
            return raw.strip('"')
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


def parse_note_frontmatter(md: Path) -> dict:
    """只解析文件开头 --- 与 --- 之间的 frontmatter，避免误匹配正文内容。"""
    # utf-8-sig 会去掉部分 Windows 编辑器写入的 BOM，否则开头的 --- 匹配不上
    text = md.read_text(encoding="utf-8-sig", errors="ignore")
    m = FM_RE.match(text)
    fields: dict = {}
    tags: list = []
    in_tags = False
    for line in (m.group(1) if m else "").splitlines():
        if in_tags:
            tm = re.match(r"^\s+-\s+(.*)$", line)
            if tm:
                tags.append(_yaml_scalar(tm.group(1)))
                continue
            in_tags = False
        km = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not km:
            continue
        key, val = km.group(1), km.group(2)
        if key == "tags" and not val.strip():
            in_tags = True
            continue
        fields[key] = _yaml_scalar(val)

    return {
        "title": fields.get("title") or md.stem,
        "agent": fields.get("agent", ""),
        "session_id": fields.get("session_id", ""),
        "date": fields.get("date") or md.name[:10],
        "updated": fields.get("updated", ""),
        "project": fields.get("project", ""),
        "messages": fields.get("messages") or "0",
        "pinned": "pinned" in tags,
        "starred": "starred" in tags,
    }


def write_canvas(out_root: Path, agent_stats: dict[str, int], all_items: list[dict], cfg: dict) -> Path:
    """生成符合 JSON Canvas 1.0 规范的 AI会话地图.canvas。"""
    out_name = out_root.name
    recent_n = int(cfg.get("canvas_recent_per_agent", 5))
    colors = ["4", "5", "6", "2", "3", "1"]

    group_nodes = []
    content_nodes = []
    edges = []

    # 顶部中枢分组
    hub_group_id = hex_id("group:hub")
    home_id = hex_id("node:home")
    total_idx_id = hex_id("node:total-index")

    group_nodes.append({
        "id": hub_group_id,
        "type": "group",
        "label": "🧭 AI 知识库中枢",
        "color": "5",
        "x": 220,
        "y": -340,
        "width": 840,
        "height": 260,
    })
    content_nodes.append({
        "id": home_id,
        "type": "file",
        "file": "00_首页.md",
        "x": 250,
        "y": -300,
        "width": 360,
        "height": 190,
    })
    content_nodes.append({
        "id": total_idx_id,
        "type": "file",
        "file": f"{out_name}/_总索引.md",
        "x": 660,
        "y": -300,
        "width": 370,
        "height": 190,
    })
    edges.append({
        "id": hex_id("edge:home->total"),
        "fromNode": home_id,
        "fromSide": "right",
        "toNode": total_idx_id,
        "toSide": "left",
    })

    # 按 Agent 分组网格布局（每行 3 列）
    by_agent: dict[str, list[dict]] = {}
    for it in all_items:
        by_agent.setdefault(it["agent_key"], []).append(it)

    sorted_agents = [ak for ak, _ in sorted(agent_stats.items(), key=lambda x: -x[1])]
    col_w = 460
    col_gap = 80
    row_gap = 100
    card_w = 400
    idx_h = 120
    item_h = 72
    item_gap = 16

    cols = 3
    row_heights: dict[int, int] = {}
    for idx, ak in enumerate(sorted_agents):
        r = idx // cols
        n_items = min(recent_n, len(by_agent.get(ak, [])))
        gh = 50 + idx_h + 24 + n_items * (item_h + item_gap) + 20
        row_heights[r] = max(row_heights.get(r, 0), gh)

    row_y: dict[int, int] = {}
    cur_y = 40
    for r in sorted(row_heights.keys()):
        row_y[r] = cur_y
        cur_y += row_heights[r] + row_gap

    for idx, ak in enumerate(sorted_agents):
        r, c = idx // cols, idx % cols
        gx = c * (col_w + col_gap)
        gy = row_y[r]
        items = sorted(by_agent.get(ak, []), key=lambda x: x["updated"], reverse=True)[:recent_n]
        gh = 50 + idx_h + 24 + len(items) * (item_h + item_gap) + 20
        color = colors[idx % len(colors)]

        gid = hex_id(f"group:{ak}")
        ag_idx_id = hex_id(f"idx:{ak}")
        group_nodes.append({
            "id": gid,
            "type": "group",
            "label": f"{ak}（{agent_stats[ak]} 条）",
            "color": color,
            "x": gx,
            "y": gy,
            "width": col_w,
            "height": gh,
        })
        content_nodes.append({
            "id": ag_idx_id,
            "type": "file",
            "file": f"{out_name}/{ak}/_索引.md",
            "color": color,
            "x": gx + 30,
            "y": gy + 40,
            "width": card_w,
            "height": idx_h,
        })
        edges.append({
            "id": hex_id(f"edge:total->{ak}"),
            "fromNode": total_idx_id,
            "fromSide": "bottom",
            "toNode": ag_idx_id,
            "toSide": "top",
        })

        iy = gy + 40 + idx_h + 24
        for it in items:
            nid = hex_id(f"file:{it['vault_path']}")
            content_nodes.append({
                "id": nid,
                "type": "file",
                "file": it["vault_path"],
                "x": gx + 30,
                "y": iy,
                "width": card_w,
                "height": item_h,
            })
            iy += item_h + item_gap

    canvas = {"nodes": group_nodes + content_nodes, "edges": edges}
    canvas_path = out_root / "AI会话地图.canvas"
    write_if_changed(canvas_path, json.dumps(canvas, ensure_ascii=False, indent=2))
    return canvas_path


def write_indexes(out_root: Path, cfg: dict) -> None:
    out_name = out_root.name
    all_items = []
    agent_stats: dict[str, int] = {}

    for sub in sorted(out_root.iterdir()):
        if not sub.is_dir() or sub.name.startswith("_"):
            continue
        agent_key = sub.name
        by_month: dict[str, list[dict]] = {}
        pinned_items: list[dict] = []
        count = 0

        for md in sorted(sub.rglob("*.md"), reverse=True):
            if md.name.startswith("_"):
                continue
            month = md.parent.name
            if not re.match(r"^\d{4}-\d{2}$", month):
                continue
            info = parse_note_frontmatter(md)
            safe_title = info["title"].replace("|", "\\|")
            rel_no_ext = md.relative_to(out_root).with_suffix("").as_posix()
            vault_path = f"{out_name}/{md.relative_to(out_root).as_posix()}"
            item = {
                "agent_key": agent_key,
                "agent": info["agent"] or agent_key,
                "date": info["date"],
                "updated": info["updated"] or info["date"],
                "title": safe_title,
                "project": info["project"],
                "messages": info["messages"],
                "vault_path": vault_path,
                "link": f"[[{out_name}/{rel_no_ext}\\|{safe_title}]]",
                "pinned": info["pinned"],
                "starred": info["starred"],
            }
            by_month.setdefault(month, []).append(item)
            if item["pinned"] or item["starred"]:
                pinned_items.append(item)
            all_items.append(item)
            count += 1

        if count == 0:
            continue
        agent_stats[agent_key] = count

        lines = [
            "---",
            f'title: "{agent_key} 会话索引"',
            f"total: {count}",
            "tags:",
            "  - agent-log",
            f"  - agent/{agent_key}",
            "  - moc",
            "---",
            "",
            f"# {agent_key} 会话索引",
            "",
            f"> [!info] 共收录 **{count}** 条会话。返回 [[{out_name}/_总索引|总索引]] · [[{out_name}/Agent会话库.base|数据库视图]] · [[{out_name}/AI会话地图.canvas|会话地图]]",
            "",
        ]
        if pinned_items:
            lines.extend(["## 置顶 / 星标", "", "| 日期 | 会话 | 消息数 |", "| --- | --- | ---: |"])
            for it in sorted(pinned_items, key=lambda x: x["updated"], reverse=True):
                lines.append(f"| {it['date']} | {it['link']} | {it['messages']} |")
            lines.append("")
        for month in sorted(by_month.keys(), reverse=True):
            items = sorted(by_month[month], key=lambda x: x["updated"], reverse=True)
            lines.extend([f"## {month}（{len(items)} 条）", "", "| 日期 | 会话 | 项目 | 消息数 |", "| --- | --- | --- | ---: |"])
            for it in items:
                lines.append(f"| {it['date']} | {it['link']} | {it['project']} | {it['messages']} |")
            lines.append("")
        write_if_changed(sub / "_索引.md", "\n".join(lines))

    total_all = sum(agent_stats.values())
    top_lines = [
        "---",
        'title: "全部 AI Agent 会话总索引"',
        f"total: {total_all}",
        "tags:",
        "  - agent-log",
        "  - moc",
        "---",
        "",
        "# 全部 AI Agent 会话总索引",
        "",
        f"> [!info] 共收录 **{total_all}** 条会话，覆盖 **{len(agent_stats)}** 个 Agent。返回 [[00_首页|知识库首页]]  ",
        f"> 视图切换：[[{out_name}/Agent会话库.base|打开数据库视图]] · [[{out_name}/AI会话地图.canvas|打开可视化地图]]",
        "",
        "## 各 Agent 概览",
        "",
        "| Agent | 会话数 | 分索引 |",
        "| --- | ---: | --- |",
    ]
    for ak, cnt in sorted(agent_stats.items(), key=lambda x: -x[1]):
        top_lines.append(f"| `{ak}` | {cnt} | [[{out_name}/{ak}/_索引\\|查看 {ak} 全部记录]] |")
    top_lines.extend(["", "## 最近活跃会话（Top 40）", "", "| 日期 | Agent | 会话 | 项目 | 消息数 |", "| --- | --- | --- | --- | ---: |"])
    for it in sorted(all_items, key=lambda x: x["updated"], reverse=True)[:40]:
        top_lines.append(
            f"| {it['date']} | `{it['agent_key']}` | {it['link']} | {it['project']} | {it['messages']} |"
        )
    top_lines.append("")
    write_if_changed(out_root / "_总索引.md", "\n".join(top_lines))

    if cfg.get("generate_canvas", True) and agent_stats:
        write_canvas(out_root, agent_stats, all_items, cfg)


# ---------------------------------------------------------------- 自动发现与跨平台定时任务
def cmd_discover() -> int:
    print(f"正在扫描本机（{platform.system()}）已安装的 AI Agent 日志目录...\n")
    found = {}
    for agent, paths in DISCOVERY_CANDIDATES.items():
        hits = []
        for raw in paths:
            p = Path(os.path.expanduser(raw))
            if p.exists():
                hits.append(raw)
        if hits:
            found[agent] = hits
            print(f"  ✓ {agent:12} -> {', '.join(hits)}")
        else:
            print(f"  · {agent:12} (未检测到)")
    if which("aider"):
        print("  ✓ aider        -> 已安装。历史记录在各项目目录的 .aider.chat.history.md，"
              "请在 config.json 的 agents.aider 里填项目所在的父目录（例如 [\"~/Projects\"]）")
    print(f"\n共检测到 {len(found)} 个 Agent，可将路径填入 {CFG_PATH}")
    return 0


def default_log_path() -> Path:
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library/Logs/all-agent-obsidian.log"
    if system == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local"))
        return base / "all-agent-obsidian" / "all-agent-obsidian.log"
    base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
    return base / "all-agent-obsidian" / "all-agent-obsidian.log"


def setup_log(path: Path) -> None:
    """后台运行时把输出追加到日志文件；超过 LOG_MAX_BYTES 自动轮转，保留 LOG_KEEP 份。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            for i in range(LOG_KEEP - 1, 0, -1):
                src = path.with_name(f"{path.name}.{i}")
                if src.exists():
                    os.replace(src, path.with_name(f"{path.name}.{i + 1}"))
            os.replace(path, path.with_name(f"{path.name}.1"))
    except OSError as e:
        debug(f"日志轮转跳过，下次再试: {e}")  # Windows 上文件被占用时常见
    fh = open(path, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = fh
    print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====")


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _remove_launch_agent(label: str) -> bool:
    plist = Path.home() / f"Library/LaunchAgents/{label}.plist"
    _launchctl("bootout", f"gui/{os.getuid()}/{label}")
    if plist.exists():
        _launchctl("unload", str(plist))  # 兼容旧版 macOS
        plist.unlink(missing_ok=True)
        return True
    return False


def cmd_install_schedule(minutes: int) -> int:
    system = platform.system()
    script_path = str(Path(__file__).resolve())
    py_path = sys.executable
    minutes = max(1, minutes)
    log_path = default_log_path()

    if system == "Darwin":
        for old in LEGACY_LAUNCHD_LABELS:
            if _remove_launch_agent(old):
                print(f"· 已移除旧版定时任务 {old}")
        plist_path = Path.home() / f"Library/LaunchAgents/{LAUNCHD_LABEL}.plist"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        plist = {
            "Label": LAUNCHD_LABEL,
            "ProgramArguments": [py_path, script_path, "--log", str(log_path)],
            "StartInterval": minutes * 60,
            "RunAtLoad": True,
            "ProcessType": "Background",
            "LowPriorityIO": True,
            # 正常输出由脚本自己写进轮转日志；这里只兜底 Python 启动前的崩溃
            "StandardErrorPath": str(log_path.with_name("all-agent-obsidian.launchd.err.log")),
            "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        }
        domain = f"gui/{os.getuid()}"
        _launchctl("bootout", f"{domain}/{LAUNCHD_LABEL}")
        plist_path.write_bytes(plistlib.dumps(plist))
        res = None
        for _ in range(3):  # bootout 是异步的，紧接着 bootstrap 偶尔会报 I/O error，重试即可
            res = _launchctl("bootstrap", domain, str(plist_path))
            if res.returncode == 0:
                break
            time.sleep(1)
        if res.returncode != 0:
            res = _launchctl("load", "-w", str(plist_path))  # 旧版 macOS 回退
        if res.returncode == 0:
            print(f"✓ 已安装 macOS LaunchAgent：每 {minutes} 分钟同步一次 ({plist_path})")
            print(f"  Python：{py_path}")
            print(f"  日志：{log_path}（超过 1MB 自动轮转，保留 {LOG_KEEP} 份）")
            return 0
        print(f"✗ launchctl 失败：{(res.stderr or res.stdout).strip()}")
        return 1

    if system == "Windows":
        exe = Path(py_path)
        pyw = exe.with_name("pythonw.exe")
        runner = pyw if pyw.exists() else exe
        tr = f'"{runner}" "{script_path}" --log "{log_path}"'
        if len(tr) > 261:
            print(f"⚠ 任务命令长度 {len(tr)} 超过 schtasks 的 261 字符上限，可能创建失败；建议把项目放到更短的路径")
        cmd = ["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", str(minutes), "/TN", WIN_TASK_NAME, "/TR", tr]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            print(f"✓ 已安装 Windows 任务计划程序 '{WIN_TASK_NAME}'：每 {minutes} 分钟同步一次")
            if runner != pyw:
                print("  ⚠ 没找到 pythonw.exe，后台运行时可能会闪一下命令行窗口")
            print(f"  日志：{log_path}")
            return 0
        print(f"✗ schtasks 失败：{(res.stderr or res.stdout).strip()}")
        return 1

    print(f"当前系统 {system} 请使用 cron：*/{minutes} * * * * {py_path} {script_path} --log {log_path}")
    return 0


def cmd_uninstall_schedule() -> int:
    system = platform.system()
    if system == "Darwin":
        removed = [lb for lb in (LAUNCHD_LABEL, *LEGACY_LAUNCHD_LABELS) if _remove_launch_agent(lb)]
        print(f"✓ 已卸载 macOS LaunchAgent：{', '.join(removed)}" if removed else "· 未找到已安装的 LaunchAgent")
        return 0
    if system == "Windows":
        res = subprocess.run(["schtasks", "/Delete", "/F", "/TN", WIN_TASK_NAME], capture_output=True, text=True)
        print("✓ 已卸载 Windows 定时任务" if res.returncode == 0 else f"· {res.stderr.strip()}")
        return 0
    print("· 请手动从 crontab 中删除对应的行")
    return 0


# ---------------------------------------------------------------- 主流程
def build_active_parsers(cfg: dict) -> dict[str, tuple]:
    active = dict(PARSERS)
    for item in cfg.get("custom_agents") or []:
        name = item.get("name")
        if not name:
            continue
        display = item.get("display_name") or name
        fmt = item.get("format") or "generic_jsonl"
        if fmt == "generic_markdown":
            active[name] = (
                lambda p, c, d=display, k=name: parse_generic_markdown(p, c, agent_name=d, agent_key=k),
                (".md",),
            )
        else:
            active[name] = (
                lambda p, c, d=display, k=name, rf=bool(item.get("raw_fallback")): parse_generic_jsonl(
                    p, c, agent_name=d, agent_key=k, raw_fallback=rf),
                (".jsonl", ".json", ".log", ".txt"),
            )
    return active


SCAN_SKIP_DIRS = {"node_modules", ".git", ".hg", ".svn", ".venv", "venv", "__pycache__", ".Trash"}


def iter_source_files(root: Path):
    """递归列出 root 下的文件，跳过依赖和版本库目录。Aider 这类按项目存放的记录需要扫描项目父目录，不剪枝会很慢。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SCAN_SKIP_DIRS]
        for fn in filenames:
            yield Path(dirpath) / fn


def acquire_sync_lock():
    """整轮同步加进程锁：手动运行和后台任务重叠时，后启动的一方直接跳过，避免抢 .state.json 和笔记文件。

    返回锁的文件描述符；锁被占用返回 None；锁文件建不了（如目录只读）返回 -1，此时不阻止同步。
    """
    try:
        fd = os.open(str(LOCK_PATH), os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return -1
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def release_sync_lock(fd) -> None:
    if fd is None or fd < 0:
        return
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    os.close(fd)


def sync_one(f: Path, agent: str, parser, cfg: dict, out_root: Path, cutoff: datetime,
             dry_run: bool, force: bool, cache: dict | None = None) -> tuple[str, Path, int] | None:
    """处理单个会话文件。返回 (状态, 笔记路径, 消息数)，状态为 new/upd/skip/dry；不需要处理时返回 None。

    cache 为 {"sig", "old", "new"}：源文件 mtime/size/签名/元数据都没变、且笔记还在时，直接跳过解析。
    """
    try:
        st = f.stat()
    except OSError:
        return None
    if datetime.fromtimestamp(st.st_mtime).astimezone() < cutoff:
        return None

    key = f"{agent}\t{f}"
    fp: dict = {}
    if cache is not None:
        fp = {"mtime_ns": st.st_mtime_ns, "size": st.st_size, "sig": cache["sig"], "meta": meta_fingerprint(agent, f)}
        prev = cache["old"].get(key)
        if not force and prev and all(prev.get(k) == v for k, v in fp.items()):
            if prev.get("note") is None:  # 上次就解析不出消息
                cache["new"][key] = prev
                return None
            note_path = out_root / prev["note"]
            if note_path.exists():
                cache["new"][key] = prev
                return "skip", note_path, int(prev.get("msgs") or 0)

    parsed = parser(f, cfg)
    if not parsed or not parsed["messages"]:
        if cache is not None:
            cache["new"][key] = dict(fp, note=None)
        return None
    parsed["messages"] = compact_messages(parsed["messages"])
    if cfg.get("redact_secrets", True):
        redact_parsed(parsed)
    start_dt, end_dt = session_times(parsed)
    if end_dt < cutoff:
        return None

    total = len(parsed["messages"])
    limit = cfg["max_messages_per_session"]
    kept = parsed["messages"][-limit:] if (limit and limit > 0) else parsed["messages"]
    stats = {"total": total, "kept": len(kept), "dropped": max(0, total - len(kept))}
    parsed["messages"] = kept

    out_dir = out_root / agent / start_dt.strftime("%Y-%m")
    sid_tail = parsed["session_id"][-6:]
    name = (
        f"{start_dt.strftime('%Y-%m-%d')} "
        f"{slug(parsed.get('title') or first_user_line(parsed) or parsed['session_id'], 50)} "
        f"{sid_tail}.md"
    )
    out_path = out_dir / name
    content = build_note(parsed, cfg, start_dt, end_dt, stats)

    def remember() -> None:
        if cache is not None:
            cache["new"][key] = dict(fp, note=out_path.relative_to(out_root).as_posix(), msgs=len(kept))

    if not force and out_path.exists():
        if out_path.read_text(encoding="utf-8", errors="ignore") == content:
            remember()
            return "skip", out_path, len(kept)
    if dry_run:
        return "dry", out_path, len(kept)

    # 标题变化会让文件名变化，需要清理旧文件；但只删 session_id 完全一致的，避免误删后缀碰巧相同的其他会话
    if out_dir.exists():
        for stale in out_dir.glob(f"* {glob.escape(sid_tail)}.md"):
            if stale != out_path and same_session(parse_note_frontmatter(stale)["session_id"], parsed["session_id"]):
                stale.unlink(missing_ok=True)
    is_new = not out_path.exists()
    atomic_write(out_path, content)
    remember()
    return ("new" if is_new else "upd"), out_path, len(kept)


def main() -> int:
    global VERBOSE
    ap = argparse.ArgumentParser(description="all-agent-obsidian: 跨平台全 AI Agent 会话归档到 Obsidian")
    ap.add_argument("--days", type=int, help="回溯天数（默认读 config.json）")
    ap.add_argument("--agent", action="append", help="只处理指定 agent，可重复")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写文件")
    ap.add_argument("--force", action="store_true", help="忽略增量缓存，全部重新解析并重写")
    ap.add_argument("--reindex-only", action="store_true", help="仅刷新索引与 AI会话地图.canvas")
    ap.add_argument("--discover", action="store_true", help="扫描本机已安装的 Agent 日志目录")
    ap.add_argument("--install-schedule", type=int, metavar="MINUTES", help="安装/更新后台定时同步（分钟）")
    ap.add_argument("--uninstall-schedule", action="store_true", help="卸载后台定时同步")
    ap.add_argument("--log", metavar="FILE", help="把输出追加到日志文件（自动轮转），后台定时任务使用")
    ap.add_argument("-v", "--verbose", action="store_true", help="打印原本静默忽略的异常，排查问题用（也可设环境变量 AAO_VERBOSE=1）")
    args = ap.parse_args()
    VERBOSE = VERBOSE or args.verbose
    if args.log:
        setup_log(Path(os.path.expanduser(args.log)))

    if args.discover:
        return cmd_discover()
    if args.install_schedule is not None:
        return cmd_install_schedule(args.install_schedule)
    if args.uninstall_schedule:
        return cmd_uninstall_schedule()

    lock = acquire_sync_lock()
    if lock is None:
        print("· 另一个同步进程正在运行，本轮跳过")
        return 0
    try:
        return run_sync(args)
    finally:
        release_sync_lock(lock)


def run_sync(args) -> int:
    cfg = load_cfg()
    vault = Path(os.path.expanduser(cfg["vault"]))
    out_root = vault / cfg["out_dir"]
    if not vault.is_dir():
        print(f"✗ Obsidian 仓库不存在：{vault}")
        return 1

    if args.reindex_only:
        write_indexes(out_root, cfg)
        print(f"✓ 已刷新索引与 Canvas 地图：{out_root}")
        return 0

    days = args.days if args.days is not None else cfg["lookback_days"]
    cutoff = datetime.now().astimezone() - timedelta(days=days)

    agent_paths = dict(cfg.get("agents") or {})
    for item in cfg.get("custom_agents") or []:
        if item.get("name") and item.get("paths"):
            agent_paths[item["name"]] = item["paths"]

    active_parsers = build_active_parsers(cfg)
    wanted = args.agent or list(agent_paths.keys())

    total_new = total_upd = total_skip = total_err = 0
    cache = {"sig": render_signature(cfg), "old": load_state(), "new": {}}
    per_agent: dict[str, int] = {}

    for agent in wanted:
        if agent not in active_parsers or agent not in agent_paths:
            print(f"· 跳过未配置的 agent：{agent}")
            continue
        parser, suffixes = active_parsers[agent]
        for root in agent_paths[agent]:
            rp = Path(os.path.expanduser(root))
            if not rp.exists():
                continue
            for f in (iter_source_files(rp) if rp.is_dir() else [rp]):
                if not f.is_file() or not any(str(f).endswith(s) for s in suffixes):
                    continue
                try:
                    res = sync_one(f, agent, parser, cfg, out_root, cutoff, args.dry_run, args.force, cache)
                except Exception as e:  # 单个文件出错不影响整轮同步
                    total_err += 1
                    print(f"✗ 处理失败 {agent:>11} | {f} | {type(e).__name__}: {e}", file=sys.stderr)
                    continue
                if res is None:
                    continue
                status, out_path, n_msgs = res
                per_agent[agent] = per_agent.get(agent, 0) + 1
                rel = out_path.relative_to(vault)
                if status == "skip":
                    total_skip += 1
                elif status == "dry":
                    print(f"[dry] {agent:>11} | {n_msgs:>3} msgs | {rel}")
                else:
                    print(f"{'新增' if status == 'new' else '更新'} {agent:>11} | {n_msgs:>3} msgs | {rel}")
                    if status == "new":
                        total_new += 1
                    else:
                        total_upd += 1

    if not args.dry_run:
        # 本轮没扫到的条目（超出回溯窗口、被 --agent 过滤）只要源文件还在就保留
        merged = {k: v for k, v in cache["old"].items()
                  if k not in cache["new"] and Path(k.split("\t", 1)[-1]).exists()}
        merged.update(cache["new"])
        save_state(merged)
        write_indexes(out_root, cfg)

    print("\n" + "=" * 60)
    summary = f"新增 {total_new} 篇 · 更新 {total_upd} 篇 · 跳过（无变化）{total_skip} 篇"
    if total_err:
        summary += f" · 失败 {total_err} 个（详见上方 ✗ 日志）"
    print(summary)
    for a, n in sorted(per_agent.items(), key=lambda x: -x[1]):
        print(f"  {a:>12}: {n}")
    print(f"总索引：{out_root / '_总索引.md'}")
    print(f"数据库视图：{out_root / 'Agent会话库.base'}")
    if cfg.get("generate_canvas", True):
        print(f"可视化地图：{out_root / 'AI会话地图.canvas'}")
    return 1 if total_err else 0


if __name__ == "__main__":
    sys.exit(main())
