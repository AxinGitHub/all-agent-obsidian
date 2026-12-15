# 改动说明

## 2026-12-14

涉及 `all_agent_obsidian.py`、`README.md`、`.gitignore`、`config.example.json`、`SKILL.md` 和新增的 `tests/`，分为五部分：数据正确性修复、增量缓存、解析器改进、定时任务改进、脱敏 / 调试日志 / 测试。

---

## 一、数据正确性与稳健性

- frontmatter 所有字段按 JSON 字符串转义（新增 `yq()`），Windows 路径里的反斜杠、引号和换行不再写坏 YAML。
- 清理旧笔记前先核对 `session_id` 完全一致（`same_session()` 兼容旧版 Codex 的短 ID），不再按 6 位后缀误删其他会话。
- 单个源文件解析出错不再中断整轮同步：打印 `✗` 日志后继续，结束时汇总失败数，并以 exit 1 退出。
- frontmatter 只解析文件开头的 `---` 块，`pinned` / `starred` 只从 `tags` 读取；兼容 CRLF 换行、UTF-8 BOM 和旧格式笔记。
- 所有写入改为原子写入：先写同目录临时文件（文件名带 PID），再 `os.replace`。索引、Canvas 和 Antigravity 元数据缓存内容没变时不重写。
- 整轮同步加进程锁（macOS / Linux 用 `fcntl.flock`，Windows 用 `msvcrt.locking`）。手动运行和后台任务重叠时，后启动的一方直接跳过本轮。
- Claude Code 跳过子代理（`isSidechain`）和元信息（`isMeta`）记录。Claude Code 和 Codex 的会话 ID 优先取文件名中的 UUID，fork 出来的会话不再覆盖原会话的笔记。
- `.antigravity_meta_cache.json`、`.sync.lock`、`*.tmp` 加入 `.gitignore`。

## 二、增量缓存

- 新增 `.state.json`，每个源文件按 `agent + 路径` 记录 `mtime_ns`、`size`、渲染签名、元数据指纹和生成的笔记路径。几项都没变且笔记仍存在时，直接跳过解析；解析不出消息的文件也会被记住，不再每轮重复读取和解压。
- 缓存自动失效的情况：
  - 影响笔记内容的配置项变化，或脚本本身被修改（签名包含脚本文件的哈希）；
  - Antigravity、WorkBuddy、Codex 的标题等元数据变化；
  - 笔记在 Obsidian 中被删除。
- `--dry-run` 不写缓存；`--force` 忽略缓存全部重建；出错的文件不记入缓存，下一轮重试。

## 三、解析器改进

### Codex

- 过滤以用户身份注入的内容：`<environment_context>`、`<turn_aborted>`、`<recommended_plugins>`、`<user_instructions>`、AGENTS.md 指令、历史压缩提示。
- `# Files mentioned by the user` 格式只保留 `My request for Codex` 之后的真实请求。
- 标题优先使用 Codex 自己生成的会话名（`~/.codex/session_index.jsonl`）。
- 修复 `session_meta` 匹配，`cwd` 和项目字段不再为空（`turn_context` 兜底）。
- 新增解析 `custom_tool_call`（如 `apply_patch`，摘要只列改动文件）、`local_shell_call` 和 `reasoning` 的明文摘要（加密的推理内容无法读取）。
- 没有任何真实用户输入的会话（自动审批、子任务）不再归档。
- 续接会话的文件名是 `rollout-<时间>-<原会话UUID>_<新UUID>`，现在取最后一个 UUID 作为会话 ID：每一段续接单独生成一篇笔记，标题沿用原会话的会话名，不再因为共用 ID 互相覆盖。

### Claude Code

- 用户消息去掉 `<system-reminder>`、`<task-notification>`、本地命令输出、`Caveat: ...`、`[Request interrupted by user...]`。
- 斜杠命令压成一行，例如 `` `/model opus` ``；生成标题时跳过斜杠命令。
- 标题优先级：自定义标题 → `ai-title` / `summary` → agent 名 → 首条用户消息。`Coding session`、`Side chat` 等占位标题会被忽略。
- side chat、fork 和 resume 生成的文件会复制父会话的历史（这部分记录带父会话的 `sessionId`），现在只归档本会话自己的消息，不再和父会话笔记重复；文件里还没有本会话自己的对话、且父会话文件仍在时，整个文件不归档。

### 通用

- 工具调用摘要统一压成单行，最长 200 字。

## 四、定时任务与日志

- macOS 改用 `launchctl bootstrap` / `bootout`（旧版系统回退到 `load`），用 `plistlib` 生成 plist，以后台低优先级 IO 运行。
- LaunchAgent label 统一为 `com.all-agent-obsidian.sync`，安装和卸载时自动清理旧的 `com.xx.agentlog-export`。
- Windows 优先使用 `pythonw.exe`，后台运行不弹窗；任务命令超过 schtasks 261 字符上限时给出提示。
- 新增 `--log FILE`：日志超过 1MB 自动轮转，保留 3 份。
  - macOS：`~/Library/Logs/all-agent-obsidian.log`
  - Windows：`%LOCALAPPDATA%\all-agent-obsidian\all-agent-obsidian.log`
  - Linux：`~/.local/state/all-agent-obsidian/all-agent-obsidian.log`

## 五、脱敏、调试日志与测试

- **敏感信息脱敏**（新配置项 `redact_secrets`，默认开启）：写入笔记前，把消息正文、思考过程、工具调用摘要和标题里的凭据替换成 `‹已脱敏:类型›`，不保留任何原始字符。只匹配格式特征明确的凭据，宁可漏掉也不误伤正文：
  - `sk-` 开头且含数字的 API Key（`sk-learn-...` 这类普通词不受影响）、AWS Access Key、GitHub / Slack Token、Google API Key、JWT、PEM 私钥。
  - 设为 `false` 可关闭。该配置项计入渲染签名，改动后会自动重新生成笔记。
- **调试日志**：新增 `-v` / `--verbose`（或环境变量 `AAO_VERBOSE=1`）。原本静默忽略的异常（zstd 解压、增量缓存损坏、Antigravity 接口、WorkBuddy 数据库、JSON 解析、日志轮转等）会打印 `[debug]` 行到 stderr；默认不输出。
- zstd 三种解压方式都失败时，总是打印 `⚠ 无法解压` 提示，不再悄悄丢掉会话。
- **样例测试**：新增 `tests/test_parsers.py`，只用标准库，24 个用例覆盖 Claude（含 side chat / fork）、Codex（注入内容过滤）、Cline、Aider、清洗函数、YAML 转义、脱敏和单文件同步 + 增量缓存。样例都在临时目录生成，不碰真实数据：
  ```bash
  python3 -m unittest discover -s tests -v
  ```
- `SKILL.md`：去掉 `/path/to/` 占位路径，改为说明脚本位置和查找方法；手动归档时也要求替换凭据。
- **通用解析器不再生成兜底笔记**：`generic_jsonl` 认不出任何消息时默认跳过，不再把整个文件存成一条 `log`（之前 `~/.gemini/logs/install.log` 这类安装日志会被当成会话归档）。需要旧行为的自定义 Agent，在 `custom_agents` 里加 `"raw_fallback": true`。
- **扫描目录剪枝**：递归扫描时跳过 `node_modules`、`.git`、`.venv`、`__pycache__` 等目录，`agents` 里也可以直接填单个文件。
- **Aider**：历史记录存在各项目目录的 `.aider.chat.history.md`，没有统一位置，所以默认不扫描。`--discover` 检测到已安装 Aider 时会提示在 `agents.aider` 里填项目所在的父目录（例如 `["~/Projects"]`）。

---

## 升级提示

- 脚本签名变化后，首次运行会重新解析回溯窗口内的全部文件，之后才走缓存。
- macOS 访问 `~/Documents` 等目录的权限是按 Python 解释器单独授予的。重装定时任务时，请用原来后台任务使用的那个 Python 执行 `--install-schedule`。
- 旧日志 `~/Library/Logs/agentlog-export*.log` 不再增长，可以手动删除。
- 回溯窗口外的旧笔记不会自动重新生成。如需按新规则修正旧笔记，执行一次 `--days 3650`。源文件里没有真实用户输入的旧笔记不会被自动删除，需要手动清理。
- `Agent会话库.base` 不由脚本生成。

## 尚未完成

- 脱敏只覆盖常见凭据格式，密码、内网地址等没有固定格式的内容不会被识别
