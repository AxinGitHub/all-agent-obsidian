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
import hashlib
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from shutil import which

HERE = Path(__file__).resolve().parent
CFG_PATH = HERE / "config.json"
AGY_META_FILE = HERE / ".antigravity_meta_cache.json"

USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
SYS_REMINDER_RE = re.compile(r"<system-reminder\b[^>]*>.*?</system-reminder>", re.S | re.I)

DSH_NOISE_PREFIXES = (
    "Current runtime context.",
    "Time sampled while preparing turn",
    "background job ",
    "<system-reminder",
)

LAUNCHD_LABEL = "com.xx.agentlog-export"
WIN_TASK_NAME = "AllAgentObsidianSync"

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
        except Exception:
            pass
    # 2. Python 3.14+ 内置 compression.zstd
    try:
        from compression import zstd as std_zstd  # type: ignore
        return std_zstd.decompress(raw).decode("utf-8", "ignore")
    except Exception:
        pass
    # 3. 可选第三方 zstandard 包
    try:
        import zstandard as zstd_lib  # type: ignore
        dctx = zstd_lib.ZstdDecompressor()
        with dctx.stream_reader(raw) as reader:
            return reader.read().decode("utf-8", "ignore")
    except Exception:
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
            summary = args.strip()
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
        except Exception:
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
            AGY_META_FILE.write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass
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
        except Exception:
            pass
    _WB_META_CACHE = meta
    return meta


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
    title = cwd = sid = None
    for rec in iter_json_lines(read_text(path)):
        t = rec.get("type")
        if t == "custom-title":
            title = rec.get("customTitle") or title
        elif t == "agent-name" and not title:
            title = rec.get("agentName")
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
            thinking = "\n".join(p.strip() for p in thinking_parts if p.strip())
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
        "agent": agent_name,
        "agent_key": agent_key,
        "session_id": sid or path.stem,
        "title": title,
        "cwd": cwd,
        "messages": msgs,
        "source": str(path),
    }


def parse_codex(path: Path, cfg: dict) -> dict | None:
    msgs = []
    sid = cwd = None
    skip_roles = {"developer", "system"}
    for rec in iter_json_lines(read_text(path)):
        p = rec.get("payload") or {}
        if not isinstance(p, dict):
            continue
        if p.get("type") == "session_meta":
            sid = p.get("id")
            cwd = p.get("cwd")
            continue
        if rec.get("type") == "response_item":
            pt = p.get("type")
            if pt == "message":
                role = p.get("role") or "user"
                if role in skip_roles:
                    continue
                text = "\n".join(
                    c.get("text") or ""
                    for c in (p.get("content") or [])
                    if isinstance(c, dict) and c.get("type") in ("input_text", "output_text", "text")
                ).strip()
                if text:
                    msgs.append({
                        "role": role,
                        "time": ts_to_local(rec.get("timestamp")),
                        "text": clip(text, cfg["max_chars_per_message"]),
                        "thinking": "",
                        "tools": [],
                    })
            elif pt == "function_call":
                msgs.append({
                    "role": "assistant",
                    "time": ts_to_local(rec.get("timestamp")),
                    "text": "",
                    "thinking": "",
                    "tools": [fmt_tool_call(p.get("name") or "tool", p.get("arguments"))],
                })
    if not msgs:
        return None
    return {
        "agent": "Codex",
        "agent_key": "codex",
        "session_id": sid or re.sub(r"\.jsonl(\.zst)?$", "", path.name.split("-")[-1]),
        "title": None,
        "cwd": cwd,
        "messages": msgs,
        "source": str(path),
    }


def parse_cline(path: Path, cfg: dict, agent_name: str = "Cline", agent_key: str = "cline") -> dict | None:
    """解析 Cline / Roo Code 的 api_conversation_history.json。"""
    try:
        data = json.loads(read_text(path))
    except Exception:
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
    except Exception:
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


def parse_generic_jsonl(path: Path, cfg: dict, agent_name: str = "Custom Agent", agent_key: str = "custom") -> dict | None:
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


def session_times(parsed: dict) -> tuple[datetime, datetime]:
    times = [m["time"] for m in parsed["messages"] if m.get("time")]
    if times:
        return min(times), max(times)
    try:
        mt = datetime.fromtimestamp(Path(parsed["source"]).stat().st_mtime).astimezone()
        return mt, mt
    except Exception:
        now = datetime.now().astimezone()
        return now, now


def first_user_line(parsed: dict) -> str:
    for m in parsed["messages"]:
        if m["role"] == "user" and m["text"].strip():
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
        f'title: "{title.replace(chr(34), chr(39))}"',
        f'agent: "{parsed["agent"]}"',
        f'session_id: "{parsed["session_id"]}"',
        f'date: "{start_dt.strftime("%Y-%m-%d")}"',
        f'updated: "{end_dt.strftime("%Y-%m-%d %H:%M")}"',
        f'project: "{project.replace(chr(34), chr(39))}"',
        f'cwd: "{(parsed.get("cwd") or "").replace(chr(34), chr(39))}"',
        f'messages: {stats["kept"]}',
        f'source: "{parsed["source"].replace(chr(34), chr(39))}"',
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


def parse_note_frontmatter(md: Path) -> dict:
    text = md.read_text(encoding="utf-8", errors="ignore")
    def get(key: str, default: str = "") -> str:
        m = re.search(rf'^{key}:\s*"?([^"\n]+)"?', text, re.M)
        return m.group(1).strip() if m else default

    return {
        "title": get("title") or md.stem,
        "agent": get("agent"),
        "date": get("date") or md.name[:10],
        "updated": get("updated"),
        "project": get("project"),
        "messages": get("messages", "0"),
        "pinned": "  - pinned" in text,
        "starred": "  - starred" in text,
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
    canvas_path.write_text(json.dumps(canvas, ensure_ascii=False, indent=2), encoding="utf-8")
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
        (sub / "_索引.md").write_text("\n".join(lines), encoding="utf-8")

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
    (out_root / "_总索引.md").write_text("\n".join(top_lines), encoding="utf-8")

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
    print(f"\n共检测到 {len(found)} 个 Agent，可将路径填入 {CFG_PATH}")
    return 0


def cmd_install_schedule(minutes: int) -> int:
    system = platform.system()
    script_path = str(Path(__file__).resolve())
    py_path = sys.executable

    if system == "Darwin":
        plist_path = Path.home() / f"Library/LaunchAgents/{LAUNCHD_LABEL}.plist"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        seconds = max(60, minutes * 60)
        log_dir = Path.home() / "Library/Logs"
        plist_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{py_path}</string>
    <string>{script_path}</string>
  </array>
  <key>StartInterval</key><integer>{seconds}</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>{log_dir}/agentlog-export.log</string>
  <key>StandardErrorPath</key><string>{log_dir}/agentlog-export.err.log</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
</dict>
</plist>
"""
        plist_path.write_text(plist_xml, encoding="utf-8")
        subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
        res = subprocess.run(["launchctl", "load", str(plist_path)], capture_output=True, text=True)
        if res.returncode == 0:
            print(f"✓ 已安装 macOS LaunchAgent：每 {minutes} 分钟同步一次 ({plist_path})")
            return 0
        print(f"✗ launchctl load 失败：{res.stderr}")
        return 1

    if system == "Windows":
        cmd = [
            "schtasks", "/Create", "/F",
            "/SC", "MINUTE", "/MO", str(max(1, minutes)),
            "/TN", WIN_TASK_NAME,
            "/TR", f'"{py_path}" "{script_path}"',
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            print(f"✓ 已安装 Windows 任务计划程序 '{WIN_TASK_NAME}'：每 {minutes} 分钟同步一次")
            return 0
        print(f"✗ schtasks 失败：{res.stderr}")
        return 1

    print(f"当前系统 {system} 请使用 cron：*/{minutes} * * * * {py_path} {script_path}")
    return 0


def cmd_uninstall_schedule() -> int:
    system = platform.system()
    if system == "Darwin":
        plist_path = Path.home() / f"Library/LaunchAgents/{LAUNCHD_LABEL}.plist"
        if plist_path.exists():
            subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
            plist_path.unlink(missing_ok=True)
            print(f"✓ 已卸载 macOS LaunchAgent：{plist_path}")
        else:
            print("· 未找到已安装的 LaunchAgent")
        return 0
    if system == "Windows":
        res = subprocess.run(["schtasks", "/Delete", "/F", "/TN", WIN_TASK_NAME], capture_output=True, text=True)
        print("✓ 已卸载 Windows 定时任务" if res.returncode == 0 else f"· {res.stderr.strip()}")
        return 0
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
                lambda p, c, d=display, k=name: parse_generic_jsonl(p, c, agent_name=d, agent_key=k),
                (".jsonl", ".json", ".log", ".txt"),
            )
    return active


def main() -> int:
    ap = argparse.ArgumentParser(description="all-agent-obsidian: 跨平台全 AI Agent 会话归档到 Obsidian")
    ap.add_argument("--days", type=int, help="回溯天数（默认读 config.json）")
    ap.add_argument("--agent", action="append", help="只处理指定 agent，可重复")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写文件")
    ap.add_argument("--force", action="store_true", help="忽略增量判断，全部重写")
    ap.add_argument("--reindex-only", action="store_true", help="仅刷新索引与 AI会话地图.canvas")
    ap.add_argument("--discover", action="store_true", help="扫描本机已安装的 Agent 日志目录")
    ap.add_argument("--install-schedule", type=int, metavar="MINUTES", help="安装/更新后台定时同步（分钟）")
    ap.add_argument("--uninstall-schedule", action="store_true", help="卸载后台定时同步")
    args = ap.parse_args()

    if args.discover:
        return cmd_discover()
    if args.install_schedule is not None:
        return cmd_install_schedule(args.install_schedule)
    if args.uninstall_schedule:
        return cmd_uninstall_schedule()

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

    total_new = total_upd = total_skip = 0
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
            for f in rp.rglob("*"):
                if not f.is_file() or not any(str(f).endswith(s) for s in suffixes):
                    continue
                try:
                    mtime = datetime.fromtimestamp(f.stat().st_mtime).astimezone()
                except Exception:
                    continue
                if mtime < cutoff:
                    continue
                parsed = parser(f, cfg)
                if not parsed or not parsed["messages"]:
                    continue
                parsed["messages"] = compact_messages(parsed["messages"])
                start_dt, end_dt = session_times(parsed)
                if end_dt < cutoff:
                    continue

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
                digest = hashlib.sha256(content.encode("utf-8")).hexdigest()

                if out_path.exists() and not args.force:
                    old = out_path.read_text(encoding="utf-8", errors="ignore")
                    if hashlib.sha256(old.encode("utf-8")).hexdigest() == digest:
                        total_skip += 1
                        per_agent[agent] = per_agent.get(agent, 0) + 1
                        continue

                if args.dry_run:
                    print(f"[dry] {agent:>11} | {len(kept):>3} msgs | {out_path.relative_to(vault)}")
                else:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    for stale in out_dir.glob(f"* {sid_tail}.md"):
                        if stale != out_path:
                            stale.unlink(missing_ok=True)
                    is_new = not out_path.exists()
                    out_path.write_text(content, encoding="utf-8")
                    print(f"{'新增' if is_new else '更新'} {agent:>11} | {len(kept):>3} msgs | {out_path.relative_to(vault)}")
                    if is_new:
                        total_new += 1
                    else:
                        total_upd += 1
                per_agent[agent] = per_agent.get(agent, 0) + 1

    if not args.dry_run:
        write_indexes(out_root, cfg)

    print("\n" + "=" * 60)
    print(f"新增 {total_new} 篇 · 更新 {total_upd} 篇 · 跳过（无变化）{total_skip} 篇")
    for a, n in sorted(per_agent.items(), key=lambda x: -x[1]):
        print(f"  {a:>12}: {n}")
    print(f"总索引：{out_root / '_总索引.md'}")
    print(f"数据库视图：{out_root / 'Agent会话库.base'}")
    if cfg.get("generate_canvas", True):
        print(f"可视化地图：{out_root / 'AI会话地图.canvas'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
