"""解析器、清洗、脱敏和单文件同步的样例测试。

只用标准库，不需要 pytest：
    python3 -m unittest discover -s tests -v
所有样例都在临时目录里生成，不读写真实的会话目录和笔记库。
"""
import json
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import all_agent_obsidian as m  # noqa: E402

CFG = {
    "out_dir": "01_AI会话",
    "max_chars_per_message": 0,
    "max_messages_per_session": 0,
    "max_thinking_chars": 8000,
    "fold_thinking": True,
    "fold_tools": True,
    "redact_secrets": True,
}
# 下面的凭据都是拼出来的假值，只用来测试脱敏
FAKE_KEY = "sk-" + "Ab3" * 10
FAKE_PEM = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIabc\n-----END " + "RSA PRIVATE KEY-----"
FAKE_JWT = "eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12


def write_jsonl(path: Path, recs: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")
    return path


def claude_msg(sid: str, role: str, text: str, ts: str = "2026-12-14T10:00:00Z", **extra) -> dict:
    content = text if role == "user" else [{"type": "text", "text": text}]
    return {"type": role, "sessionId": sid, "timestamp": ts, "message": {"role": role, "content": content}, **extra}


def texts(parsed: dict) -> list:
    return [(x["role"], x["text"]) for x in parsed["messages"] if x["text"]]


class TmpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class TestRedact(unittest.TestCase):
    def test_redacts_known_formats(self):
        samples = ("密钥" + FAKE_KEY, "key='" + FAKE_KEY + "'", "id AKIA" + "ABCDEFGHIJKLMNOP",
                   "ghp_" + "a1" * 18, "xoxb-" + "1234567890-abc", FAKE_JWT, FAKE_PEM)
        for raw in samples:
            out = m.redact_secrets(raw)
            self.assertIn("‹已脱敏:", out, raw[:12])
            self.assertNotIn(FAKE_KEY, out)
            self.assertNotIn("MIIabc", out)

    def test_keeps_ordinary_text(self):
        for raw in ("risk-assessment-framework-for-beginners", "sk-learn-tutorial-for-beginners-guide",
                    "task-1234567890abcdefghijklmn", "普通中文内容，没有密钥"):
            self.assertEqual(m.redact_secrets(raw), raw)


class TestHelpers(unittest.TestCase):
    ENV = "<environment_context>\n  <cwd>/x</cwd>\n</environment_context>"

    def test_clean_codex_user_text(self):
        self.assertEqual(m.clean_codex_user_text(self.ENV), "")
        self.assertEqual(m.clean_codex_user_text(self.ENV + "\n\n你好"), "你好")

    def test_clean_claude_user_text(self):
        self.assertEqual(m.clean_claude_user_text("<system-reminder>提醒</system-reminder>你好"), "你好")
        self.assertEqual(
            m.clean_claude_user_text("<command-name>/clear</command-name>\n<command-args></command-args>"), "`/clear`")

    def test_same_session(self):
        full = "01a27251-c5c3-7282-a948-d250b7f33cec"
        self.assertTrue(m.same_session(full, full))
        self.assertTrue(m.same_session(full, "d250b7f33cec"))
        self.assertFalse(m.same_session(full, "f33cec"))
        self.assertFalse(m.same_session("", full))

    def test_yaml_roundtrip(self):
        for v in ("C:\\Users\\a\\b.jsonl", 'he said "hi"', "多行\n文本", ""):
            self.assertEqual(m._yaml_scalar(m.yq(v)), v)

    def test_iter_json_lines_tolerates_garbage(self):
        text = '{"a": 1}\nnot json\n{"b": 2} trailing garbage\n'
        self.assertEqual(list(m.iter_json_lines(text)), [{"a": 1}, {"b": 2}])

    def test_generic_titles(self):
        self.assertTrue(m.is_generic_title("Side chat"))
        self.assertTrue(m.is_generic_title("Coding session"))
        self.assertFalse(m.is_generic_title("自动布局脚本优化"))

    def test_apply_patch_summary(self):
        s = m.fmt_tool_call("apply_patch", "*** Begin Patch\n*** Update File: a.py\n*** Add File: b.py\n*** End Patch")
        self.assertIn("a.py", s)
        self.assertIn("b.py", s)


class TestClaude(TmpCase):
    def test_basic_and_generic_title(self):
        sid = str(uuid.uuid4())
        path = write_jsonl(self.tmp / "proj" / f"{sid}.jsonl", [
            {"type": "custom-title", "customTitle": "Side chat", "sessionId": sid},
            {"type": "ai-title", "aiTitle": "真实标题", "sessionId": sid},
            claude_msg(sid, "user", "<system-reminder>提醒</system-reminder>你好"),
            claude_msg(sid, "assistant", "你好！"),
            claude_msg(sid, "user", "子代理里的内容", isSidechain=True),
        ])
        p = m.parse_claude(path, CFG)
        self.assertEqual(p["title"], "真实标题")
        self.assertEqual(p["session_id"], sid)
        self.assertEqual(texts(p), [("user", "你好"), ("assistant", "你好！")])

    def test_side_chat_drops_parent_history(self):
        parent, own = str(uuid.uuid4()), str(uuid.uuid4())
        path = write_jsonl(self.tmp / "proj" / f"{own}.jsonl", [
            claude_msg(parent, "user", "父会话问题"),
            claude_msg(parent, "assistant", "父会话回答"),
            claude_msg(own, "user", "新问题"),
            claude_msg(own, "assistant", "新回答"),
        ])
        p = m.parse_claude(path, CFG)
        self.assertEqual(p["session_id"], own)
        self.assertEqual(texts(p), [("user", "新问题"), ("assistant", "新回答")])

    def test_unstarted_side_chat_skipped_when_parent_exists(self):
        parent, own = str(uuid.uuid4()), str(uuid.uuid4())
        history = [claude_msg(parent, "user", "父会话问题"), claude_msg(parent, "assistant", "父会话回答")]
        write_jsonl(self.tmp / "proj" / f"{parent}.jsonl", history)
        path = write_jsonl(self.tmp / "proj" / f"{own}.jsonl", history)
        self.assertIsNone(m.parse_claude(path, CFG))

    def test_copy_kept_when_parent_missing(self):
        parent, own = str(uuid.uuid4()), str(uuid.uuid4())
        path = write_jsonl(self.tmp / "proj" / f"{own}.jsonl", [
            claude_msg(parent, "user", "父会话问题"), claude_msg(parent, "assistant", "父会话回答")])
        p = m.parse_claude(path, CFG)
        self.assertIsNotNone(p)
        self.assertEqual(p["session_id"], own)


class TestCodex(TmpCase):
    ENV = "<environment_context>\n  <cwd>/proj</cwd>\n</environment_context>"

    def setUp(self):
        super().setUp()
        self._saved = m._CODEX_TITLE_CACHE
        m._CODEX_TITLE_CACHE = {}  # 不读真实的 ~/.codex/session_index.jsonl
        self.sid = str(uuid.uuid4())

    def tearDown(self):
        m._CODEX_TITLE_CACHE = self._saved
        super().tearDown()

    def write(self, items: list) -> Path:
        meta = {"type": "session_meta", "payload": {"type": "session_meta", "id": self.sid, "cwd": "/proj"}}
        recs = [meta] + [{"type": "response_item", "timestamp": "2026-12-13T10:11:34Z", "payload": p} for p in items]
        return write_jsonl(self.tmp / f"rollout-2026-12-13T18-11-31-{self.sid}.jsonl", recs)

    @staticmethod
    def msg(role: str, text: str) -> dict:
        kind = "output_text" if role == "assistant" else "input_text"
        return {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}

    def test_injected_only_session_skipped(self):
        self.assertIsNone(m.parse_codex(self.write([self.msg("user", self.ENV)]), CFG))

    def test_real_conversation(self):
        p = m.parse_codex(self.write([
            self.msg("developer", "系统指令"),
            self.msg("user", self.ENV + "\n\n你好"),
            self.msg("assistant", "你好！"),
            {"type": "function_call", "name": "shell", "arguments": json.dumps({"command": ["ls"]})},
        ]), CFG)
        self.assertEqual(p["session_id"], self.sid)
        self.assertEqual(p["cwd"], "/proj")
        self.assertEqual(texts(p), [("user", "你好"), ("assistant", "你好！")])
        self.assertTrue(any(x["tools"] for x in p["messages"]))


class TestOtherParsers(TmpCase):
    def test_cline(self):
        path = self.tmp / "task1" / "api_conversation_history.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps([
            {"role": "user", "content": [{"type": "text", "text": "问题"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "回答"},
                                               {"type": "tool_use", "name": "read_file", "input": {"path": "a.py"}}]},
        ], ensure_ascii=False), encoding="utf-8")
        p = m.parse_cline(path, CFG)
        self.assertEqual(p["session_id"], "task1")
        self.assertEqual(texts(p), [("user", "问题"), ("assistant", "回答")])
        self.assertEqual(len(p["messages"][1]["tools"]), 1)

    def test_cline_invalid_json(self):
        path = self.tmp / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(m.parse_cline(path, CFG))

    def test_aider(self):
        path = self.tmp / ".aider.chat.history.md"
        path.write_text("# aider chat started at 2026-12-01\n\n#### 怎么改\n\n这样改\n", encoding="utf-8")
        self.assertEqual(texts(m.parse_aider(path, CFG)), [("user", "怎么改"), ("assistant", "这样改")])


class TestGeneric(TmpCase):
    def test_unrecognized_skipped_unless_raw_fallback(self):
        path = self.tmp / "install.log"
        path.write_text("[INSTALL] checking updates\n", encoding="utf-8")
        self.assertIsNone(m.parse_generic_jsonl(path, CFG))
        p = m.parse_generic_jsonl(path, CFG, raw_fallback=True)
        self.assertEqual([x["role"] for x in p["messages"]], ["log"])

    def test_messages(self):
        path = write_jsonl(self.tmp / "s.jsonl", [{"role": "user", "content": "问题"},
                                                 {"role": "assistant", "content": "回答"}])
        self.assertEqual(texts(m.parse_generic_jsonl(path, CFG)), [("user", "问题"), ("assistant", "回答")])

    def test_custom_agent_raw_fallback_option(self):
        path = self.tmp / "x.log"
        path.write_text("plain text\n", encoding="utf-8")
        cfg = {"custom_agents": [{"name": "a", "format": "generic_jsonl"},
                                 {"name": "b", "format": "generic_jsonl", "raw_fallback": True}]}
        active = m.build_active_parsers(cfg)
        self.assertIsNone(active["a"][0](path, CFG))
        self.assertIsNotNone(active["b"][0](path, CFG))

    def test_scan_prunes_dependency_dirs(self):
        for d in ("proj", "proj/node_modules/pkg", "proj/.git"):
            (self.tmp / d).mkdir(parents=True, exist_ok=True)
            (self.tmp / d / ".aider.chat.history.md").write_text("x", encoding="utf-8")
        found = sorted(f.relative_to(self.tmp).as_posix() for f in m.iter_source_files(self.tmp))
        self.assertEqual(found, ["proj/.aider.chat.history.md"])


class TestSyncOne(TmpCase):
    def make_src(self) -> Path:
        sid = str(uuid.uuid4())
        return write_jsonl(self.tmp / "src" / f"{sid}.jsonl", [
            claude_msg(sid, "user", "我的密钥是 " + FAKE_KEY),
            claude_msg(sid, "assistant", "收到"),
        ])

    def test_new_then_skip_and_redacted(self):
        src = self.make_src()
        out_root = self.tmp / "vault" / "01_AI会话"
        cutoff = datetime.now().astimezone() - timedelta(days=3650)
        cache = {"sig": "t", "old": {}, "new": {}}
        status, path, n = m.sync_one(src, "claude", m.parse_claude, CFG, out_root, cutoff, False, False, cache)
        self.assertEqual((status, n), ("new", 2))
        content = path.read_text(encoding="utf-8")
        self.assertNotIn(FAKE_KEY, content)
        self.assertIn("‹已脱敏:api-key›", content)
        self.assertEqual(m.parse_note_frontmatter(path)["session_id"], src.stem)

        cache2 = {"sig": "t", "old": cache["new"], "new": {}}
        status2, path2, _ = m.sync_one(src, "claude", m.parse_claude, CFG, out_root, cutoff, False, False, cache2)
        self.assertEqual((status2, path2), ("skip", path))

    def test_redaction_can_be_disabled(self):
        src = self.make_src()
        cutoff = datetime.now().astimezone() - timedelta(days=3650)
        cfg = dict(CFG, redact_secrets=False)
        _, path, _ = m.sync_one(src, "claude", m.parse_claude, cfg, self.tmp / "out", cutoff, False, False, None)
        self.assertIn(FAKE_KEY, path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
