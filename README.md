# all-agent-obsidian

把本机**所有 AI Agent** 的会话自动归档到 Obsidian，并提供**被动定时采集 + 通用 `SKILL.md` 主动写入**双模式架构，支持 macOS 与 Windows。

## 核心能力

1. **双模式全覆盖**
   - **被动自动采集**：内置 Antigravity、DeepSeek Harness (`dsh`)、WorkBuddy、Claude Code、Codex、Cline、Roo Code、Continue、Aider、Qoder、Gemini CLI 等解析器，并提供 `generic_jsonl` / `generic_markdown` 通用适配器，改几行配置即可接入任意新 Agent。
   - **通用 Agent Skill**（[skills/all-agent-obsidian/SKILL.md](skills/all-agent-obsidian/SKILL.md)）：云端或无法离线读本地日志的工具（如 AWS Quick、网页端 Agent），只需加载该 Skill 即可按同一规范直接写入 `01_AI会话/` 或沉淀到 `02_知识库/`。
2. **类 `claude-code-obsidian` 阅读体验**
   - 思考过程自动折进 `> [!thinking]- 思考过程`
   - 工具调用自动折进 `> [!tool]- 工具调用（N 次）`
   - 默认完整保留长回复（不截断），自动过滤系统提示词与子代理噪音
   - 默认自动脱敏：API Key、AWS / GitHub / Slack / Google 凭据、JWT、PEM 私钥写入前替换为 `‹已脱敏:类型›`（`config.json` 里设 `"redact_secrets": false` 可关闭）
3. **三视图浏览**
   - Markdown 总索引 & 各 Agent 分索引（`_总索引.md` / `_索引.md`）
   - Obsidian Bases 数据库视图（`Agent会话库.base`）
   - Obsidian JSON Canvas 可视化地图（`AI会话地图.canvas`，按 Agent 颜色分组自动布局）
4. **跨平台（macOS + Windows）与真增量同步**
   - 纯 Python 3.9+ 标准库实现；`.state.json` 记录每个源文件的 mtime/size 与配置签名，未变化的会话直接跳过解析（`--force` 强制全部重建）
   - 一键安装/修改定时同步频率（macOS 用 `launchctl bootstrap` 配置 `LaunchAgent`；Windows 用 `pythonw` + 任务计划程序 `schtasks`，后台运行不弹窗）
   - 后台日志自动轮转（单个 1MB，保留 3 份）：macOS 在 `~/Library/Logs/all-agent-obsidian.log`，Windows 在 `%LOCALAPPDATA%\all-agent-obsidian\`

## 常用命令

```bash
# 1. 自动扫描本机已安装的 Agent 目录
python3 all_agent_obsidian.py --discover

# 2. 按 config.json 增量同步（默认最近 30 天）
python3 all_agent_obsidian.py

# 3. 全量同步全部历史会话
python3 all_agent_obsidian.py --days 3650

# 4. 只刷新总索引、分索引和 AI会话地图.canvas（不重新解析会话）
python3 all_agent_obsidian.py --reindex-only

# 5. 一键安装/修改后台定时同步（支持 macOS & Windows，例如每 30 分钟）
python3 all_agent_obsidian.py --install-schedule 30

# 6. 卸载后台定时任务
python3 all_agent_obsidian.py --uninstall-schedule

# 7. 排查问题：打印原本静默忽略的异常（也可设环境变量 AAO_VERBOSE=1）
python3 all_agent_obsidian.py --dry-run -v

# 8. 运行样例测试（只用标准库，不碰真实数据）
python3 -m unittest discover -s tests -v
```

## 接入 Aider 和自定义 Agent

- **Aider** 把历史记录写在每个项目目录下的 `.aider.chat.history.md`，默认不扫描。在 `config.json` 的 `agents` 里填项目所在的父目录即可，扫描时会自动跳过 `node_modules`、`.git`、`.venv` 等目录：
  ```json
  "aider": ["~/Projects", "~/Documents/code"]
  ```
- **自定义 Agent** 用 `custom_agents`，`format` 选 `generic_jsonl` 或 `generic_markdown`。`generic_jsonl` 认不出任何消息的文件会被跳过；如果确实想把这类文件原文存档，加 `"raw_fallback": true`。

## Windows 使用说明

1. 复制 `config.example.json` 为 `config.json`，把 `vault` 改成你的 Windows Obsidian 路径（例如 `C:/Users/你的用户名/Documents/Obsidian`）。
2. 如需解析 `.zst` / `.zstd` 压缩日志（Codex / DeepSeek），任选其一：
   - `winget install facebook.zstd`（推荐）
   - 或 `pip install zstandard`
3. 运行 `python all_agent_obsidian.py --discover` 检查本机 Agent，再运行 `python all_agent_obsidian.py --install-schedule 30` 开启后台定时同步。
4. 若 Mac 与 Windows 共用同一个 Obsidian 同步库（Obsidian Sync / OneDrive / Git / Syncthing），两边文件名均带唯一 `session_id` 后缀，自动合并互不冲突。
