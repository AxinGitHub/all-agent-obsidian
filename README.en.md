<div align="center">

# all-agent-obsidian

**Archive conversations from every AI agent you use into Obsidian, automatically.**

A single Python script with zero third-party dependencies, with scheduled background sync on macOS and Windows.

![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows-lightgrey)
![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![Obsidian](https://img.shields.io/badge/Obsidian-ready-7C3AED?logo=obsidian&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-blue)

[简体中文](README.md) · **English**

</div>

---

## Why

If you use Claude Code, Codex, Antigravity, WorkBuddy and others side by side, your conversations end up scattered across hidden folders, each in its own format. Finding "which AI did I ask about that?" is mostly luck.

`all-agent-obsidian` converts those sessions into clean Markdown notes, files them into your Obsidian vault by agent and month, and builds indexes, a database view and a visual map for you.

```mermaid
flowchart LR
    A["Local agents<br/>Claude Code / Codex / Antigravity / ..."] -->|scheduled scan| S["all_agent_obsidian.py"]
    C["Cloud agents<br/>AWS Quick / web agents / ..."] -->|write via SKILL.md| V
    S -->|parse · redact · incremental write| V[("Obsidian vault<br/>01_AI会话/")]
    V --> I["Global & per-agent index"]
    V --> B["Bases database view"]
    V --> M["Canvas session map"]
```

## ✨ Features

| | |
|---|---|
| 🔌 **Two ways in** | Local agents are **collected passively** by the script; cloud agents that can't expose local logs **write directly** after loading [`SKILL.md`](skills/all-agent-obsidian/SKILL.md). Both produce the same note format |
| 📖 **Readable notes** | Reasoning folds into `> [!thinking]-`, tool calls into `> [!tool]-`; long replies are kept in full; system prompts and sub-agent noise are filtered out |
| 🔒 **Redaction on by default** | API keys, AWS / GitHub / Slack / Google credentials, JWTs and PEM private keys become `‹已脱敏:type›` before anything is written |
| ⚡ **True incremental sync** | Tracks each source file's mtime / size plus a config signature; unchanged sessions are skipped |
| 🗂️ **Three views** | Markdown indexes, an Obsidian Bases database, and a JSON Canvas map colour-coded by agent |
| ⏰ **Background schedule** | One command installs it: LaunchAgent on macOS, Task Scheduler on Windows (no console window) |
| 🧩 **Extensible** | Built-in generic JSONL / Markdown parsers; add a new agent with a few lines of config |
| 🛡️ **Robust** | Atomic writes, a process lock, per-file error isolation, rotating logs |

## 🤖 Supported agents

| Agent | Config key | Default location |
|---|---|---|
| Antigravity | `antigravity` | `~/.gemini/antigravity/brain` |
| Claude Code | `claude` | `~/.claude/projects` |
| Codex | `codex` | `~/.codex/sessions`, `~/.codex/archived_sessions` (`.zst` supported) |
| WorkBuddy | `workbuddy` | `~/.workbuddy/projects` |
| DeepSeek Harness | `dsh` | `~/.dsh/sessions` |
| Qoder | `qoder` | `~/.qoder/projects` |
| Gemini CLI | `gemini` | `~/.gemini/logs` |
| Cline | `cline` | VS Code `globalStorage/saoudrizwan.claude-dev/tasks` |
| Roo Code | `roo` | VS Code `globalStorage/rooveterinaryinc.roo-cline/tasks` |
| Continue | `continue` | `~/.continue/sessions` |
| Aider | `aider` | Configure manually, see [below](#aider-and-custom-agents) |
| Any agent | `custom_agents` | Generic parsers `generic_jsonl` / `generic_markdown` |
| Cloud agents | — | Via [`SKILL.md`](skills/all-agent-obsidian/SKILL.md) (AWS Quick, Cursor, Windsurf, …) |

## 🚀 Quick start

```bash
# 1. Get the code
git clone https://github.com/AxinGitHub/all-agent-obsidian.git
cd all-agent-obsidian

# 2. Create your config and point "vault" at your Obsidian vault
cp config.example.json config.json

# 3. See which agents are installed on this machine
python3 all_agent_obsidian.py --discover

# 4. Preview without writing anything
python3 all_agent_obsidian.py --dry-run

# 5. Sync for real (last 30 days by default; use --days 3650 for everything)
python3 all_agent_obsidian.py

# 6. Sync in the background every 30 minutes
python3 all_agent_obsidian.py --install-schedule 30
```

> [!TIP]
> On Windows, use `python` instead of `python3` and `copy` instead of `cp`.

## 📁 Output layout

```
Obsidian/
└── 01_AI会话/
    ├── _总索引.md              # global index across all agents
    ├── Agent会话库.base        # Obsidian Bases database view
    ├── AI会话地图.canvas       # visual map grouped by agent
    ├── claude/
    │   ├── _索引.md            # per-agent index
    │   └── 2026-12/
    │       └── 2026-12-14 Refactor sync script a1b2c3.md
    ├── codex/
    └── antigravity/
```

Notes are named `<date> <title> <6-char session id>.md`. The unique suffix means several machines can share one vault without conflicts.

> Folder and index names are in Chinese by default (`01_AI会话` = "AI sessions"). You can change the output folder with `out_dir`.

## 📝 What a note looks like

```markdown
---
title: "Refactor sync script"
agent: "Claude Code"
session_id: "…"
date: "2026-12-14"
project: "all-agent-obsidian"
messages: 12
tags:
  - agent-log
  - agent/claude
---

## 🙋 用户 · 14:02:11

What could be improved in this project?

## 🤖 助手 · 14:02:30

> [!thinking]- 思考过程
> …

Short answer: …

> [!tool]- 工具调用（3 次）
> - `Read` — all_agent_obsidian.py
```

## ⚙️ Configuration

Common fields in `config.json` (full example in [`config.example.json`](config.example.json)):

| Field | Default | Description |
|---|---|---|
| `vault` | `~/Documents/Obsidian` | Path to your Obsidian vault |
| `out_dir` | `01_AI会话` | Folder for session notes |
| `lookback_days` | `30` | Default look-back window in days |
| `max_chars_per_message` | `0` | Max characters per message; `0` = no truncation |
| `max_messages_per_session` | `0` | Max messages kept per session; `0` = unlimited |
| `fold_thinking` / `fold_tools` | `true` | Fold reasoning / tool calls into callouts |
| `max_thinking_chars` | `8000` | Max characters of reasoning to keep |
| `generate_canvas` | `true` | Generate the Canvas map |
| `canvas_recent_per_agent` | `5` | Recent sessions per agent shown on the map |
| `skip_workbuddy_automations` | `true` | Skip sessions created by WorkBuddy automations |
| `redact_secrets` | `true` | Redact credentials before writing |
| `agents` | see example | Scan paths per agent; directories or single files |
| `custom_agents` | `[]` | Your own agents |

## 🧰 CLI reference

| Option | What it does |
|---|---|
| `--discover` | Detect installed agents and their log folders |
| `--days N` | Look back N days (overrides config) |
| `--agent KEY` | Process only this agent; repeatable |
| `--dry-run` | Count only, write nothing |
| `--force` | Ignore the incremental cache and rebuild everything |
| `--reindex-only` | Refresh indexes and the Canvas map only |
| `--install-schedule MIN` | Install / update the background schedule |
| `--uninstall-schedule` | Remove the background schedule |
| `--log FILE` | Append output to a rotating log file |
| `-v` / `--verbose` | Print exceptions that are normally ignored (or set `AAO_VERBOSE=1`) |

Background logs live in `~/Library/Logs/all-agent-obsidian.log` on macOS and `%LOCALAPPDATA%\all-agent-obsidian\` on Windows (1 MB each, 3 kept).

## Aider and custom agents

**Aider** writes `.aider.chat.history.md` into each project folder, so there is no single location and it is not scanned by default. Add the parent folder of your projects to `agents`; `node_modules`, `.git`, `.venv` and similar folders are skipped automatically:

```json
"aider": ["~/Projects", "~/Documents/code"]
```

**Custom agents** go in `custom_agents`:

```json
{
  "name": "my-agent",
  "display_name": "My Agent",
  "format": "generic_jsonl",
  "paths": ["~/.my-agent/sessions"]
}
```

`format` is `generic_jsonl` or `generic_markdown`. Files where `generic_jsonl` finds no messages are skipped; add `"raw_fallback": true` if you want them archived as raw text.

## 🧠 Agent Skill: let cloud agents write too

Tools like AWS Quick or web-based agents can't expose local logs. Have them load [`skills/all-agent-obsidian/SKILL.md`](skills/all-agent-obsidian/SKILL.md) and they can:

1. Archive the current conversation into `01_AI会话/` in the same format
2. Distil useful content into knowledge notes under `02_知识库/`
3. Search what you discussed with other AI agents

## 🪟 Windows notes

1. Use a Windows path for `vault`, e.g. `C:/Users/<you>/Documents/Obsidian`.
2. Reading Codex / DeepSeek `.zst` logs needs zstd: `winget install facebook.zstd` (recommended) or `pip install zstandard`.
3. The scheduled task runs via `pythonw`, so no console window pops up.
4. If macOS and Windows share one vault (Obsidian Sync / OneDrive / Git / Syncthing), file names carry the session ID, so they merge cleanly.

## 🔐 Privacy & security

- Session data is read and written on your machine only and is never uploaded. The only network request goes to the Antigravity service running locally, to fetch session titles, and only when `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` are set.
- Redaction is on by default but rule-based, so it **cannot guarantee it catches every secret**. Review your vault before sharing or syncing it.
- Redaction applies to the generated notes only; the agents' original session files are never modified. If you ever pasted a real key into a chat, revoke it and issue a new one.
- Local files such as `config.json` and `.state.json` are in `.gitignore` and never committed.

## 🧪 Development

```bash
python3 -m unittest discover -s tests -v
```

Tests use only the standard library and synthetic fixtures; they never touch your real sessions.

See [CHANGELOG.md](CHANGELOG.md) for changes. Issues and PRs are welcome, especially parsers for new agents.

## 📄 License

[MIT](LICENSE)
