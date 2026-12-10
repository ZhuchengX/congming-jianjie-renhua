"""回复检查（发给人之前拦一下）的测试：python3 -m unittest discover -s tests"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 隔离：不读本机真实的用户级配置，也不受 shell 里的开关影响
for _k in [k for k in os.environ if k.startswith(("CONGMING_JIANJIE_RENHUA", "SMART_BREVITY"))]:  # 后者是旧名
    del os.environ[_k]
os.environ["CONGMING_JIANJIE_RENHUA_CONFIG"] = os.path.join(tempfile.mkdtemp(), "no-user-config.json")
sys.path.insert(0, os.path.join(ROOT, "hooks"))
sys.path.insert(0, ROOT)

import sb_hook  # noqa: E402
from lib import reply as R  # noqa: E402
from lib.sbconfig import load_config  # noqa: E402
from lib.units import units  # noqa: E402

HOOK = os.path.join(ROOT, "hooks", "sb_hook.py")
ENV_KEYS = ("CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_ENTRYPOINT")
BAD_FILE = "# 关于下周例会安排进行调整以及其他相关事项的通知\n\n各位好，经过讨论。我们决定调整例会。\n\n" + \
           ("这次调整可能会影响到一部分同学的安排，我们也考虑过很多其他的方案。" * 12) + "\n"
# 开头一段 100 多字、全文 700 多字、开头有客套：H1、H3、H4 都会中
BAD_REPLY = ("好的，我已经把例会的事情整理完了，下面是这次整理的全部过程和结果，包括我们讨论过的每一个方案、每个方案的优缺点、"
             "最后为什么选了周四晚上、以及接下来每个人要做的事情和截止时间，都写在下面了，请你慢慢看。\n\n"
             + "".join("- 第%d条：这一条讲的是例会调整以后各个小组需要配合做的一件具体事情，写得比较长。\n" % i for i in range(1, 21))
             + "\n希望对你有帮助！")
# 只有全文太长（H3）：开头短、全是条目、没有客套
LONG_ONLY = ("例会改到周四晚 8 点，已在群里通知。\n\n"
             + "".join("- 第%d组：周三前回「收到」，有冲突私聊会议负责人，周五交表。\n" % i for i in range(1, 41)))
GOOD_REPLY = ("例会改到周四晚 8 点，已在群里通知。\n\n**为什么重要：** 周二三门课撞期，挪后人能到齐。\n\n"
              + "".join("- 第%d组：周三前回「收到」，有冲突私聊负责人。\n" % i for i in range(1, 15)))


def cfg():
    c = load_config(ROOT)
    c["exclude"] = [x for x in c["exclude"] if "tmp" not in x and "folders" not in x]
    return c


def line(d):
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))


def user(text, origin="human", meta=None):
    d = {"type": "user", "isSidechain": False, "message": {"role": "user", "content": text}}
    if origin:
        d["turnOrigin"] = origin
    if meta:
        d["isMeta"] = True
    return d


def tool_result():
    return {"type": "user", "isSidechain": False,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}}


def assistant(text=None, tool=False, thinking=False):
    blocks = []
    if thinking:
        blocks.append({"type": "thinking", "thinking": "想一想"})
    if text is not None:
        blocks.append({"type": "text", "text": text})
    if tool:
        blocks.append({"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "ls"}})
    return {"type": "assistant", "isSidechain": False, "message": {"role": "assistant", "content": blocks}}


class Base(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.state = tempfile.mkdtemp()
        os.environ["CONGMING_JIANJIE_RENHUA_STATE_DIR"] = self.state
        self.saved = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ["CLAUDE_CODE_SESSION_ATTENDED"] = "1"
        os.environ["CLAUDE_CODE_ENTRYPOINT"] = "claude-desktop"
        self.cfg = cfg()

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        os.environ.pop("CONGMING_JIANJIE_RENHUA_STATE_DIR", None)
        shutil.rmtree(self.work, ignore_errors=True)
        shutil.rmtree(self.state, ignore_errors=True)

    def transcript(self, rows, name="t.jsonl"):
        path = os.path.join(self.work, name)
        with open(path, "w", encoding="utf-8") as fh:
            for i, d in enumerate(rows):
                fh.write(line(dict(d, uuid="u%d" % i)) + "\n")
                fh.write(line({"type": "system", "subtype": "noise"}) + "\n")  # 夹在中间的别的行
        return path

    def stop(self, **kw):
        p = {"session_id": "r1", "hook_event_name": "Stop", "stop_hook_active": False, "cwd": self.work}
        p.update(kw)
        return sb_hook.stop_output(p, self.cfg)


class MeasureTest(Base):
    def test_rules(self):
        skip, f = R.reply_findings(BAD_REPLY, self.cfg)
        self.assertEqual(skip, "")
        codes = [c for c, _ in f]
        self.assertEqual(codes, ["H1", "H3", "H4"])
        self.assertIn("开头「好的」", f[-1][1])
        self.assertIn("结尾「希望对你有帮助」", f[-1][1])
        self.assertEqual(R.reply_findings(GOOD_REPLY, self.cfg), ("", []))

    def test_long_paragraph_reported_once(self):
        text = "结果：改好了。\n\n" + ("这一段把很多事情挤在一起说，没有拆成条目，读的人要来回找，" * 6) + "\n\n" + ("另一段也很长，" * 30)
        skip, f = R.reply_findings(text, self.cfg)
        self.assertEqual([c for c, _ in f if c == "H2"], ["H2"])
        self.assertIn("第 2 段", dict(f)["H2"])

    def test_lead_paragraph_not_reported_twice(self):
        text = ("这是开头的第一段，" * 20) + "\n\n" + "".join("- 第%d条已经做完。\n" % i for i in range(12))
        codes = [c for c, _ in R.reply_findings(text, self.cfg)[1]]
        self.assertIn("H1", codes)
        self.assertNotIn("H2", codes)

    def test_skips(self):
        self.assertEqual(R.reply_findings("改好了，见文件。", self.cfg)[0], "短")
        self.assertEqual(R.reply_findings("This is an English reply about the meeting. " * 40, self.cfg)[0], "英文为主")
        code = "结果见下面的脚本，跑一下就行，改动只在第三步，前后两步原样，没有别的变化，输出会写进同一个目录，跑完看日志。\n\n```python\n" + \
               "\n".join("print('line %d of the long generated script that does many things')" % i for i in range(80)) + \
               "\n```\n" + "说明：" + "这是给人看的一句说明，" * 25
        self.assertEqual(R.reply_findings(code, self.cfg)[0], "代码为主")
        self.assertEqual(R.reply_findings("", self.cfg)[0], "空")

    def test_english_pleasantry_in_chinese_reply(self):
        text = "Sure，下面是结果。\n\n" + "".join("- 第%d项已经做完，文件在原来的目录里，没有改动别的地方。\n" % i for i in range(12))
        self.assertIn("开头「Sure」", dict(R.reply_findings(text, self.cfg)[1])["H4"])

    def test_human_session(self):
        self.assertTrue(R.human_session({"CLAUDE_CODE_SESSION_ATTENDED": "1", "CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}))
        self.assertFalse(R.human_session({"CLAUDE_CODE_SESSION_ATTENDED": "0"}))
        self.assertFalse(R.human_session({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}))
        self.assertTrue(R.human_session({"CLAUDE_CODE_SESSION_ATTENDED": "1", "CLAUDE_CODE_ENTRYPOINT": "sdk-ts"}))
        self.assertTrue(R.human_session({}))


class TranscriptTest(Base):
    def test_final_message_only_and_origin(self):
        path = self.transcript([
            user("帮我整理例会"), assistant("让我先看看文件，" * 30, tool=True), tool_result(),
            assistant(thinking=True), assistant(BAD_REPLY)])
        text, origin = R.final_reply(R.entries_reversed(R.read_tail(path, 10 ** 6)))
        self.assertEqual(text, BAD_REPLY)  # 夹在工具调用之间的旁白不算
        self.assertEqual(origin, "human")

    def test_origin_skips_tool_results_and_stop_feedback(self):
        rows = [user("别的会话发来的", origin="peer", meta=True), assistant("看一下", tool=True), tool_result(),
                assistant("第一稿"), user("Stop hook feedback:\n[x] 重写", origin=None, meta=True), assistant("第二稿")]
        text, origin = R.final_reply(R.entries_reversed(R.read_tail(self.transcript(rows), 10 ** 6)))
        self.assertEqual((text, origin), ("第二稿", "peer"))

    def test_queued_human_message_counts_as_human(self):
        rows = [user("别的会话发来的", origin="peer", meta=True),
                {"type": "attachment", "isSidechain": False,
                 "attachment": {"type": "queued_command", "prompt": "顺便看看这个", "origin": {"kind": "human"}}},
                assistant("回复")]
        self.assertEqual(R.final_reply(R.entries_reversed(R.read_tail(self.transcript(rows), 10 ** 6)))[1], "human")

    def test_old_transcript_without_turn_origin_is_human(self):
        rows = [user("旧版没有 turnOrigin", origin=None), assistant("回复")]
        self.assertEqual(R.final_reply(R.entries_reversed(R.read_tail(self.transcript(rows), 10 ** 6)))[1], "human")

    def test_tail_cut_and_sidechain_ignored(self):
        rows = [user("问"), assistant("x" * 5000), user("再问"), dict(assistant("子 agent 的话"), isSidechain=True),
                assistant("主线程的回复")]
        path = self.transcript(rows)
        text, origin = R.final_reply(R.entries_reversed(R.read_tail(path, 600)))
        self.assertEqual((text, origin), ("主线程的回复", "human"))


class StopTest(Base):
    def test_last_assistant_message_blocks(self):
        out = self.stop(last_assistant_message=BAD_REPLY)
        self.assertEqual(out["decision"], "block")
        r = out["reason"]
        self.assertTrue(r.startswith("[聪明简洁的人话] 这条回复发给人之前"))
        self.assertIn("开头", r)
        self.assertIn("跳过：原因", r)
        self.assertIn("不重跑工具", r)
        self.assertEqual(self.stop(last_assistant_message=GOOD_REPLY), {})

    def test_transcript_fallback(self):
        path = self.transcript([user("帮我整理"), assistant(BAD_REPLY)])
        self.assertEqual(self.stop(transcript_path=path)["decision"], "block")
        good = self.transcript([user("帮我整理"), assistant(BAD_REPLY, tool=True), tool_result(), assistant(GOOD_REPLY)], "g.jsonl")
        self.assertEqual(self.stop(transcript_path=good), {})

    def test_not_attended_and_sdk_skip(self):
        os.environ["CLAUDE_CODE_SESSION_ATTENDED"] = "0"
        self.assertEqual(self.stop(last_assistant_message=BAD_REPLY), {})
        del os.environ["CLAUDE_CODE_SESSION_ATTENDED"]
        os.environ["CLAUDE_CODE_ENTRYPOINT"] = "sdk-py"
        self.assertEqual(self.stop(last_assistant_message=BAD_REPLY), {})
        os.environ["CLAUDE_CODE_ENTRYPOINT"] = "cli"
        self.assertIn("decision", self.stop(last_assistant_message=BAD_REPLY))

    def test_stop_hook_active_and_subagent_skip(self):
        self.assertEqual(self.stop(last_assistant_message=BAD_REPLY, stop_hook_active=True), {})
        self.assertEqual(self.stop(last_assistant_message=BAD_REPLY, hook_event_name="SubagentStop"), {})
        self.assertEqual(self.stop(last_assistant_message=BAD_REPLY, agent_id="a1"), {})

    def test_merged_with_file_review(self):
        path = os.path.join(self.work, "bad.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(BAD_FILE)
        sb_hook.do_post({"session_id": "r1", "tool_name": "Write", "tool_input": {"file_path": path}, "cwd": self.work}, self.cfg)
        out = self.stop(last_assistant_message=BAD_REPLY)
        r = out["reason"]
        self.assertEqual(r.count("[聪明简洁的人话]"), 1)  # 合成一条
        self.assertIn("一、文件复核", r)
        self.assertIn("二、这条回复", r)
        self.assertIn(path, r)
        self.assertNotIn("改完直接给最终回复", r)  # 不和回复那一节打架
        self.assertEqual(self.stop(last_assistant_message=BAD_REPLY, stop_hook_active=True), {})

    def test_remind_and_off(self):
        self.cfg["reply_check"] = "remind"
        out = self.stop(last_assistant_message=BAD_REPLY)
        self.assertNotIn("decision", out)
        self.assertIn("只提示，不拦", out["systemMessage"])
        path = os.path.join(self.work, "bad.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(BAD_FILE)
        sb_hook.do_post({"session_id": "r1", "tool_name": "Write", "tool_input": {"file_path": path}, "cwd": self.work}, self.cfg)
        out = self.stop(last_assistant_message=BAD_REPLY)
        self.assertEqual(out["decision"], "block")
        self.assertNotIn("二、这条回复", out["reason"])
        self.assertIn("systemMessage", out)
        for off in ("off", False, "no"):
            self.cfg["reply_check"] = off
            self.assertEqual(self.stop(last_assistant_message=BAD_REPLY), {}, off)

    def test_project_config_sets_mode(self):
        """项目里的 .congming-jianjie-renhua.json 写 reply_check，从会话工作目录往上找。"""
        sub = os.path.join(self.work, "proj", "sub")
        os.makedirs(sub)
        conf = os.path.join(self.work, "proj", ".congming-jianjie-renhua.json")
        for mode, want in (("off", None), ("remind", "systemMessage")):
            with open(conf, "w", encoding="utf-8") as fh:
                json.dump({"reply_check": mode}, fh)
            out = self.stop(last_assistant_message=BAD_REPLY, cwd=sub, session_id="pc-" + mode)
            self.assertNotIn("decision", out, mode)
            if want:
                self.assertIn(want, out)
            else:
                self.assertEqual(out, {})
        with open(conf, "w", encoding="utf-8") as fh:
            json.dump({"reply_check": "off"}, fh)
        self.assertEqual(sb_hook.do_prompt({"session_id": "pc", "prompt": "问", "cwd": sub}, self.cfg), "")
        self.assertIn("decision", self.stop(last_assistant_message=BAD_REPLY, session_id="pc-out"))  # 项目外照查

    def test_dedupe_keys_compatible_with_1_0_0(self):
        """pre、post 的去重字段和 1.0.0 一样；stop 不一样，旧版的 Stop 不会吞掉回复检查。"""
        import hashlib

        def old_key(mode, p):  # 1.0.0 的算法
            raw = json.dumps([mode] + [p.get(k) for k in sb_hook.DUP_FIELDS], ensure_ascii=False, sort_keys=True, default=str)
            return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
        post = {"session_id": "dk", "hook_event_name": "PostToolUse", "tool_name": "Write", "tool_use_id": "w"}
        stop = {"session_id": "dk", "hook_event_name": "Stop"}
        self.assertFalse(sb_hook.already_ran("post", post))
        self.assertFalse(sb_hook.already_ran("stop", stop))
        with sb_hook.locked_state("dk") as state:
            keys = set(state["seen"])
        self.assertIn(old_key("post", post), keys)
        self.assertNotIn(old_key("stop", stop), keys)

    def test_skip_origins_config(self):
        path = self.transcript([user("别的会话发来的", origin="peer", meta=True), assistant(BAD_REPLY)])
        self.assertIn("decision", self.stop(transcript_path=path))  # 默认不跳过：这类回复多半也是写给人看的
        self.cfg["reply_skip_origins"] = ["peer"]
        self.assertEqual(self.stop(transcript_path=path), {})

    def test_log_has_no_reply_text(self):
        self.stop(last_assistant_message=BAD_REPLY)
        with open(os.path.join(self.state, "reply.log"), encoding="utf-8") as fh:
            rec = json.loads(fh.read().splitlines()[-1])
        self.assertEqual((rec["src"], rec["action"]), ("payload", "block"))
        self.assertEqual(rec["codes"], ["H1", "H3", "H4"])
        self.assertNotIn("例会", json.dumps(rec, ensure_ascii=False))

    def test_bad_transcript_is_silent(self):
        path = os.path.join(self.work, "broken.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not json\n\x00\x01\n")
        self.assertEqual(self.stop(transcript_path=path), {})
        self.assertEqual(self.stop(transcript_path="/no/such/file.jsonl"), {})


class CarryTest(Base):
    """只有「全文太长」时不拦，带到下一次提交时提醒（reply_total_mode = carry）。"""

    def carry(self, sid="r1"):
        with sb_hook.locked_state(sid) as state:
            return state.get("reply_carry")

    def prompt(self, sid="r1", c=None):
        return sb_hook.do_prompt({"session_id": sid, "prompt": "下一个问题", "cwd": self.work}, c or self.cfg)

    def test_only_total_is_carried_then_used_once(self):
        self.assertEqual([c for c, _ in R.reply_findings(LONG_ONLY, self.cfg)[1]], ["H3"])
        self.assertEqual(self.stop(last_assistant_message=LONG_ONLY), {})
        rec = self.carry()
        self.assertEqual(rec["max"], 600)
        self.assertGreater(rec["chars"], 600)
        text = self.prompt()
        self.assertTrue(text.startswith("[聪明简洁的人话] 这轮最后发给人的那条回复"))
        note = sb_hook.CARRY_NOTE % (rec["chars"], 600)
        self.assertIn(note, text)
        self.assertLessEqual(units(note), 40)
        self.assertIsNone(self.carry())
        self.assertNotIn("上一条回复", self.prompt())  # 用一次就清掉

    def test_total_with_other_rule_blocks_and_lists_both(self):
        r = self.stop(last_assistant_message=BAD_REPLY)["reason"]
        self.assertIn("开头", r)
        self.assertIn("全文", r)
        self.assertIsNone(self.carry())

    def test_block_mode_is_old_behaviour(self):
        self.cfg["reply_total_mode"] = "block"
        out = self.stop(last_assistant_message=LONG_ONLY)
        self.assertEqual(out["decision"], "block")
        self.assertIn("全文", out["reason"])
        self.assertIsNone(self.carry())

    def test_off_mode_drops_total(self):
        self.cfg["reply_total_mode"] = "off"
        self.assertEqual(self.stop(last_assistant_message=LONG_ONLY), {})
        self.assertIsNone(self.carry())
        r = self.stop(last_assistant_message=BAD_REPLY, session_id="r2")["reason"]
        self.assertIn("开头", r)
        self.assertNotIn("全文", r)

    def test_expired_carry_dropped(self):
        self.stop(last_assistant_message=LONG_ONLY)
        with sb_hook.locked_state("r1") as state:
            state["reply_carry"]["ts"] -= sb_hook.CARRY_KEEP + 60
        self.assertNotIn("上一条回复", self.prompt())
        self.assertIsNone(self.carry())

    def test_carry_without_remind_and_with_check_off(self):
        self.stop(last_assistant_message=LONG_ONLY)
        quiet = dict(self.cfg, reply_remind=False)
        text = self.prompt(c=quiet)
        self.assertTrue(text.startswith("[聪明简洁的人话] 上一条回复"))
        self.assertNotIn("这轮最后发给人", text)
        self.assertEqual(self.prompt(c=quiet), "")
        self.stop(last_assistant_message=LONG_ONLY, session_id="r3")
        self.assertEqual(self.prompt(sid="r3", c=dict(self.cfg, reply_check="off")), "")

    def test_remind_mode_unchanged(self):
        self.cfg["reply_check"] = "remind"
        out = self.stop(last_assistant_message=LONG_ONLY)
        self.assertIn("全文", out["systemMessage"])
        self.assertNotIn("decision", out)
        self.assertIsNone(self.carry())

    def test_carry_with_pending_file_blocks_files_only(self):
        path = os.path.join(self.work, "bad.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(BAD_FILE)
        sb_hook.do_post({"session_id": "r1", "tool_name": "Write", "tool_input": {"file_path": path}, "cwd": self.work}, self.cfg)
        r = self.stop(last_assistant_message=LONG_ONLY)["reason"]
        self.assertIn(path, r)
        self.assertNotIn("二、这条回复", r)
        self.assertIsNotNone(self.carry())

    def test_decide(self):
        h1, h3 = ("H1", "开头"), ("H3", "全文")
        self.assertEqual(R.decide([h3], "carry"), ("carry", [h3]))
        self.assertEqual(R.decide([h1, h3], "carry"), ("block", [h1, h3]))
        self.assertEqual(R.decide([h3], "block"), ("block", [h3]))
        self.assertEqual(R.decide([h3], "off"), ("pass", []))
        self.assertEqual(R.decide([h1, h3], "off"), ("block", [h1]))
        self.assertEqual(R.decide([], "carry"), ("pass", []))
        self.assertEqual(R.total_mode({}), "carry")
        self.assertEqual(R.total_mode({"reply_total_mode": False}), "off")
        self.assertEqual(R.total_mode({"reply_total_mode": "BLOCK"}), "block")


class PromptTest(Base):
    def test_remind_text(self):
        text = sb_hook.do_prompt({"session_id": "p", "prompt": "帮我整理例会"}, self.cfg)
        self.assertTrue(text.startswith("[聪明简洁的人话]"))
        self.assertLessEqual(units(text), 80)
        self.assertIn("写给 agent 的消息", text)

    def test_remind_skips(self):
        p = {"session_id": "p", "prompt": "帮我整理例会"}
        self.assertEqual(sb_hook.do_prompt(dict(p, agent_id="a"), self.cfg), "")
        os.environ["CLAUDE_CODE_SESSION_ATTENDED"] = "0"
        self.assertEqual(sb_hook.do_prompt(p, self.cfg), "")
        os.environ["CLAUDE_CODE_SESSION_ATTENDED"] = "1"
        self.assertEqual(sb_hook.do_prompt(p, dict(self.cfg, reply_remind=False)), "")
        self.assertEqual(sb_hook.do_prompt(p, dict(self.cfg, reply_check="off")), "")
        markers = dict(self.cfg, reply_agent_prompt_markers=["^\\s*<task-notification>"])
        self.assertEqual(sb_hook.do_prompt(dict(p, prompt="<task-notification>done"), markers), "")
        self.assertNotEqual(sb_hook.do_prompt(p, markers), "")

    def test_main_prints_user_prompt_submit_json(self):
        buf = io.StringIO()
        old = sb_hook.load_config
        sb_hook.load_config = lambda: self.cfg
        try:
            with redirect_stdout(buf):
                sys.stdin = io.StringIO(json.dumps({"session_id": "m", "hook_event_name": "UserPromptSubmit", "prompt": "问"}))
                sb_hook.main(["sb_hook.py", "prompt"])
                sys.stdin = io.StringIO(json.dumps({"session_id": "m", "hook_event_name": "Stop",
                                                    "last_assistant_message": BAD_REPLY}))
                sb_hook.main(["sb_hook.py", "stop"])
        finally:
            sb_hook.load_config = old
            sys.stdin = sys.__stdin__
        outs = [json.loads(x) for x in buf.getvalue().splitlines() if x.strip()]
        self.assertEqual(outs[0]["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertEqual(outs[1]["decision"], "block")

    def test_hooks_json_prompt_command_runs(self):
        cmd = json.load(open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8"))["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=ROOT, CONGMING_JIANJIE_RENHUA_STATE_DIR=self.state)
        payload = {"session_id": "h", "hook_event_name": "UserPromptSubmit", "prompt": "问一句"}
        res = subprocess.run(["sh", "-c", cmd], input=json.dumps(payload, ensure_ascii=False), capture_output=True,
                             text=True, env=env, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("UserPromptSubmit", res.stdout)
        res2 = subprocess.run(["sh", "-c", cmd], input=json.dumps(payload, ensure_ascii=False), capture_output=True,
                              text=True, env=env, timeout=30)
        self.assertEqual(res2.stdout.strip(), "")  # 两份挂法同时触发时只提醒一次
        quiet = dict(env, CLAUDE_CODE_SESSION_ATTENDED="0")
        res3 = subprocess.run(["sh", "-c", cmd], input=json.dumps(dict(payload, session_id="h2")), capture_output=True,
                              text=True, env=quiet, timeout=30)
        self.assertEqual(res3.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
