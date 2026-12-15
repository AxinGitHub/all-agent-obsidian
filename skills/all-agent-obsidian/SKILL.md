---
name: all-agent-obsidian
description: >-
  Universal Obsidian sync and knowledge-capture skill for ANY AI Agent
  (Antigravity, Claude Code, DeepSeek, Codex, WorkBuddy, AWS Quick, Cursor,
  Windsurf, etc.). Use when the user asks to archive the current conversation
  to Obsidian, save a summary/knowledge note to their Obsidian vault, search
  past AI conversations in Obsidian, or refresh the AI session index and Canvas map.
---

# All-Agent Obsidian Skill

Use this skill to read from or write compliant notes into the user's unified Obsidian knowledge base, regardless of which AI Agent you are running inside.

## Vault Layout

Default Obsidian vault path: `~/Documents/Obsidian`  
(Or check the `vault` field in `config.json` on macOS / Windows.)

| Directory | Purpose |
| --- | --- |
| `00_首页.md` | Vault home hub |
| `01_AI会话/<agent_key>/<YYYY-MM>/` | Archived AI conversations (auto-synced or manually archived) |
| `01_AI会话/_总索引.md` | Unified cross-agent index |
| `01_AI会话/Agent会话库.base` | Obsidian Bases database view |
| `01_AI会话/AI会话地图.canvas` | Visual JSON Canvas map of agents & recent sessions |
| `02_知识库/` | Distilled, reusable knowledge notes (guides, configs, postmortems) |
| `03_笔记与收集/` | Quick notes, clippings, ideas |
| `99_归档/` | Archived / inactive materials |

## Workflow 1: Archive Current Conversation to `01_AI会话/`

Use this especially for agents whose transcripts cannot be read offline (e.g., AWS Quick, web/cloud agents, or custom clients), or when the user asks to save the current session immediately.

1. Choose `agent_key` in lowercase kebab-case (e.g., `aws-quick`, `antigravity`, `dsh`, `workbuddy`, `claude`, `codex`, `cursor`).
2. Save the note to:
   `01_AI会话/<agent_key>/<YYYY-MM>/<YYYY-MM-DD> <Short Title> <6-char-id>.md`
3. Use this **exact YAML Frontmatter** so Obsidian Bases (`Agent会话库.base`) and `_总索引.md` pick it up automatically:

```yaml
---
title: "<Concise Chinese or English Title>"
agent: "<Display Name, e.g. AWS Quick>"
session_id: "<unique-id-or-timestamp>"
date: "YYYY-MM-DD"
updated: "YYYY-MM-DD HH:MM"
project: "<project-name-or-empty>"
cwd: "<working-directory-or-empty>"
messages: 6
source: "skill-archive"
tags:
  - agent-log
  - agent/<agent_key>
---
```

4. Format the body using Obsidian collapsible callouts (matching `all-agent-obsidian` style):

```markdown
# <Display Name> · <Title>

**日期**：YYYY-MM-DD HH:MM · **项目**：`<project>`

---

## 🙋 用户 · HH:MM:SS

<User message>

## 🤖 助手 · HH:MM:SS

> [!thinking]- 思考过程
> <Optional brief reasoning summary>

<Clean, complete assistant answer>

> [!tool]- 工具调用（N 次）
> - `tool_name` — brief summary
```

5. Never write API keys, tokens, passwords or private keys into the note. Replace them with `‹已脱敏:<type>›` (e.g. `‹已脱敏:api-key›`) — the sync script does the same for auto-synced notes.
6. If you have shell access, refresh indexes and the Canvas map. The script is `all_agent_obsidian.py` in the repo root. When this skill is used from the repo, it is two levels above this file (`../../all_agent_obsidian.py`); otherwise locate it first (e.g. `find ~ -name all_agent_obsidian.py -not -path '*/node_modules/*' 2>/dev/null | head -1`). Use `python` instead of `python3` on Windows.
   ```bash
   python3 "<repo>/all_agent_obsidian.py" --reindex-only
   ```

## Workflow 2: Distill Reusable Knowledge into `02_知识库/`

When the user asks to "整理成知识库笔记" / "沉淀到知识库" (rather than raw chat logs):

1. Write a clean, evergreen note in `02_知识库/<Topic Title>.md`.
2. Include YAML frontmatter with `title`, `date`, `tags` (e.g. `knowledge`, topic tags), and link back to the source conversation using `[[01_AI会话/...]]` if it exists.
3. Structure with clear headings, actionable steps, commands/code blocks, and `> [!tip]` / `> [!warning]` callouts.

## Workflow 3: Search Past AI Sessions in Obsidian

When the user asks "我之前在别的 AI 里问过 XXX" or "查一下我 Obsidian 里的记录":

1. Search across `01_AI会话/` and `02_知识库/` (via file search/grep or `obsidian search` if Obsidian CLI is enabled).
2. Read the matching note(s) and cite them cleanly so the user gets continuity across all their AI agents.
