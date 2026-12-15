<div align="center">

# all-agent-obsidian

**把你用过的所有 AI Agent 会话，自动归档进 Obsidian。**

单个 Python 脚本，零第三方依赖，支持 macOS / Windows 后台定时同步。

![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows-lightgrey)
![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![Obsidian](https://img.shields.io/badge/Obsidian-ready-7C3AED?logo=obsidian&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-blue)

**简体中文** · [English](README.en.md)

</div>

---

## 为什么做这个

同时用 Claude Code、Codex、Antigravity、WorkBuddy……聊过的内容散落在各自的隐藏目录里，格式各不相同，想找"上次在哪个 AI 里问过那个问题"基本靠运气。

`all-agent-obsidian` 把这些会话统一转换成干净的 Markdown 笔记，按 Agent 和月份放进你的 Obsidian 库，并自动生成索引、数据库视图和可视化地图。

```mermaid
flowchart LR
    A["本地 Agent<br/>Claude Code / Codex / Antigravity / ..."] -->|定时扫描| S["all_agent_obsidian.py"]
    C["云端 Agent<br/>AWS Quick / 网页端 / ..."] -->|加载 SKILL.md 主动写入| V
    S -->|解析 · 脱敏 · 增量写入| V[("Obsidian 库<br/>01_AI会话/")]
    V --> I["总索引 / 分索引"]
    V --> B["Bases 数据库视图"]
    V --> M["Canvas 会话地图"]
```

## ✨ 特性

| | |
|---|---|
| 🔌 **两种接入方式** | 本地 Agent 由脚本**被动采集**；读不到本地日志的云端 Agent 加载 [`SKILL.md`](skills/all-agent-obsidian/SKILL.md) 后**主动写入**，两边格式一致 |
| 📖 **好读的笔记** | 思考过程折进 `> [!thinking]-`，工具调用折进 `> [!tool]-`；长回复完整保留，自动过滤系统提示词和子代理噪音 |
| 🔒 **默认脱敏** | API Key、AWS / GitHub / Slack / Google 凭据、JWT、PEM 私钥写入前替换为 `‹已脱敏:类型›` |
| ⚡ **真增量同步** | 记录每个源文件的 mtime / size 和配置签名，没变化的会话直接跳过 |
| 🗂️ **三种浏览视图** | Markdown 索引、Obsidian Bases 数据库、JSON Canvas 地图（按 Agent 分色） |
| ⏰ **后台定时** | 一条命令安装定时任务：macOS 用 LaunchAgent，Windows 用任务计划程序（不弹窗） |
| 🧩 **易扩展** | 内置通用 JSONL / Markdown 解析器，改几行配置就能接入新 Agent |
| 🛡️ **稳健** | 原子写入、进程锁、单个文件出错不影响整轮同步，日志自动轮转 |

## 🤖 支持的 Agent

| Agent | 配置键 | 默认读取位置 |
|---|---|---|
| Antigravity | `antigravity` | `~/.gemini/antigravity/brain` |
| Claude Code | `claude` | `~/.claude/projects` |
| Codex | `codex` | `~/.codex/sessions`、`~/.codex/archived_sessions`（支持 `.zst`） |
| WorkBuddy | `workbuddy` | `~/.workbuddy/projects` |
| DeepSeek Harness | `dsh` | `~/.dsh/sessions` |
| Qoder | `qoder` | `~/.qoder/projects` |
| Gemini CLI | `gemini` | `~/.gemini/logs` |
| Cline | `cline` | VS Code `globalStorage/saoudrizwan.claude-dev/tasks` |
| Roo Code | `roo` | VS Code `globalStorage/rooveterinaryinc.roo-cline/tasks` |
| Continue | `continue` | `~/.continue/sessions` |
| Aider | `aider` | 需手动配置，见[下文](#接入-aider-和自定义-agent) |
| 任意 Agent | `custom_agents` | 通用解析器 `generic_jsonl` / `generic_markdown` |
| 云端 Agent | — | 通过 [`SKILL.md`](skills/all-agent-obsidian/SKILL.md) 写入（AWS Quick、Cursor、Windsurf 等） |

## 🚀 快速开始

```bash
# 1. 获取代码
git clone https://github.com/AxinGitHub/all-agent-obsidian.git
cd all-agent-obsidian

# 2. 创建配置，把 vault 改成你的 Obsidian 库路径
cp config.example.json config.json

# 3. 看看本机装了哪些 Agent
python3 all_agent_obsidian.py --discover

# 4. 先预览，不写任何文件
python3 all_agent_obsidian.py --dry-run

# 5. 正式同步（默认最近 30 天；全部历史用 --days 3650）
python3 all_agent_obsidian.py

# 6. 开启后台定时同步，每 30 分钟一次
python3 all_agent_obsidian.py --install-schedule 30
```

> [!TIP]
> Windows 上把 `python3` 换成 `python`，`cp` 换成 `copy`。

## 📁 生成的目录结构

```
Obsidian/
└── 01_AI会话/
    ├── _总索引.md              # 所有 Agent 的会话总表
    ├── Agent会话库.base        # Obsidian Bases 数据库视图
    ├── AI会话地图.canvas       # 按 Agent 分组的可视化地图
    ├── claude/
    │   ├── _索引.md
    │   └── 2026-12/
    │       └── 2026-12-14 重构同步脚本 a1b2c3.md
    ├── codex/
    └── antigravity/
```

笔记文件名是 `<日期> <标题> <6 位会话 ID>.md`，带唯一后缀，多台电脑共用一个库也不会冲突。

## 📝 笔记长什么样

```markdown
---
title: "重构同步脚本"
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

帮我看看这个项目有哪些可以优化的

## 🤖 助手 · 14:02:30

> [!thinking]- 思考过程
> ……

先说结论：……

> [!tool]- 工具调用（3 次）
> - `Read` — all_agent_obsidian.py
```

## ⚙️ 配置说明

`config.json` 常用字段（完整示例见 [`config.example.json`](config.example.json)）：

| 字段 | 默认值 | 说明 |
|---|---|---|
| `vault` | `~/Documents/Obsidian` | Obsidian 库路径 |
| `out_dir` | `01_AI会话` | 会话笔记存放目录 |
| `lookback_days` | `30` | 默认回溯天数 |
| `max_chars_per_message` | `0` | 单条消息最大字数，`0` 表示不截断 |
| `max_messages_per_session` | `0` | 单个会话最多保留几条消息，`0` 表示不限 |
| `fold_thinking` / `fold_tools` | `true` | 是否把思考过程 / 工具调用折叠起来 |
| `max_thinking_chars` | `8000` | 思考过程最多保留的字数 |
| `generate_canvas` | `true` | 是否生成 Canvas 地图 |
| `canvas_recent_per_agent` | `5` | 地图上每个 Agent 显示几个最近会话 |
| `skip_workbuddy_automations` | `true` | 跳过 WorkBuddy 自动化任务产生的会话 |
| `redact_secrets` | `true` | 是否自动脱敏 |
| `agents` | 见示例 | 各 Agent 的扫描路径，可填目录或单个文件 |
| `custom_agents` | `[]` | 自定义 Agent |

## 🧰 命令一览

| 命令 | 作用 |
|---|---|
| `--discover` | 扫描本机已安装的 Agent 日志目录 |
| `--days N` | 回溯 N 天（覆盖配置） |
| `--agent KEY` | 只处理指定 Agent，可重复 |
| `--dry-run` | 只统计，不写文件 |
| `--force` | 忽略增量缓存，全部重建 |
| `--reindex-only` | 只刷新索引和 Canvas 地图 |
| `--install-schedule MIN` | 安装 / 修改后台定时同步 |
| `--uninstall-schedule` | 卸载后台定时同步 |
| `--log FILE` | 输出追加到日志文件（自动轮转） |
| `-v` / `--verbose` | 打印原本静默忽略的异常（也可设 `AAO_VERBOSE=1`） |

后台日志位置：macOS 在 `~/Library/Logs/all-agent-obsidian.log`，Windows 在 `%LOCALAPPDATA%\all-agent-obsidian\`。单个 1 MB，保留 3 份。

## 接入 Aider 和自定义 Agent

**Aider** 把历史写在每个项目目录下的 `.aider.chat.history.md`，没有统一位置，默认不扫描。在 `agents` 里填项目所在的父目录即可，扫描时会自动跳过 `node_modules`、`.git`、`.venv` 等目录：

```json
"aider": ["~/Projects", "~/Documents/code"]
```

**自定义 Agent** 写在 `custom_agents` 里：

```json
{
  "name": "my-agent",
  "display_name": "My Agent",
  "format": "generic_jsonl",
  "paths": ["~/.my-agent/sessions"]
}
```

`format` 可选 `generic_jsonl` 或 `generic_markdown`。`generic_jsonl` 认不出任何消息的文件会被跳过；如果确实想原文存档，加 `"raw_fallback": true`。

## 🧠 Agent Skill：让云端 Agent 也能写入

AWS Quick、网页端 Agent 这类工具读不到本地日志。让它们加载 [`skills/all-agent-obsidian/SKILL.md`](skills/all-agent-obsidian/SKILL.md)，就能：

1. 把当前对话按同样的格式归档到 `01_AI会话/`
2. 把有价值的内容整理成知识笔记，存到 `02_知识库/`
3. 搜索你在其他 AI 里聊过的内容

## 🪟 Windows 说明

1. `vault` 填 Windows 路径，例如 `C:/Users/你的用户名/Documents/Obsidian`。
2. 解析 Codex / DeepSeek 的 `.zst` 压缩日志需要 zstd，任选其一：`winget install facebook.zstd`（推荐）或 `pip install zstandard`。
3. 定时任务通过 `pythonw` 在后台运行，不会弹出窗口。
4. Mac 和 Windows 共用一个库（Obsidian Sync / OneDrive / Git / Syncthing）时，文件名都带会话 ID 后缀，可以直接合并。

## 🔐 隐私与安全

- 会话数据只在本机读取和写入，不会上传到任何服务器。唯一的网络请求是：设置了 `ANTIGRAVITY_LS_ADDRESS` 和 `ANTIGRAVITY_CSRF_TOKEN` 环境变量时，向本机运行的 Antigravity 服务读取会话标题。
- 脱敏默认开启，但它按规则匹配，**不能保证识别出所有敏感信息**。分享或同步笔记库之前，请自己再检查一遍。
- 脱敏只作用于生成的笔记，各 Agent 的原始会话文件不会被修改。如果在对话里发过真实的 Key，建议到对应平台作废后重新生成。
- `config.json`、`.state.json` 等本地文件已加入 `.gitignore`，不会被提交。

## 🧪 开发与测试

```bash
python3 -m unittest discover -s tests -v
```

测试只用标准库和构造的样例数据，不会读取你的真实会话。

改动记录见 [CHANGELOG.md](CHANGELOG.md)。欢迎提 Issue 和 PR，尤其是新 Agent 的解析器。

## 📄 许可证

[MIT](LICENSE)
