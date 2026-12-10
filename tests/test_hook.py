"""hook 的单元测试与管道测试：python3 -m unittest discover -s tests"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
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
from lib.sbconfig import load_config  # noqa: E402

HOOK = os.path.join(ROOT, "hooks", "sb_hook.py")
BAD = "# 关于下周例会安排进行调整以及其他相关事项的通知\n\n各位好，经过讨论。我们决定调整例会。\n\n" + \
      ("这次调整可能会影响到一部分同学的安排，我们也考虑过很多其他的方案。" * 12) + "\n"
TEMPLATE = "# 社团周报\n\n本周各小组都有新进展。\n\n" + "".join(
    "- 第%d小组：完成了第%d项活动，下周接着办第%d项，预计周末交第%d份总结给社长看。\n" % (i, i, i + 1, i) for i in range(1, 13))
GOOD = "# 例会改到周四晚 8 点\n\n下周起例会从周二挪到周四晚 8 点，时长 30 分钟。\n\n**为什么重要：** 周二晚三门课撞期，挪后人能到齐。\n\n- 周三前回「收到」\n"


def test_cfg():
    cfg = load_config(ROOT)
    cfg["exclude"] = [x for x in cfg["exclude"] if "tmp" not in x and "folders" not in x]
    return cfg


class HookTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.state = tempfile.mkdtemp()
        os.environ["CONGMING_JIANJIE_RENHUA_STATE_DIR"] = self.state
        self.cfg = test_cfg()

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)
        shutil.rmtree(self.state, ignore_errors=True)
        os.environ.pop("CONGMING_JIANJIE_RENHUA_STATE_DIR", None)

    def write(self, name, text):
        path = os.path.join(self.work, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def payload(self, **kw):
        base = {"session_id": "t1", "cwd": self.work, "hook_event_name": "PostToolUse"}
        base.update(kw)
        return base

    def age(self, path, seconds=60):
        """把文件的修改时间往前拨，模拟「这次调用之前就改过」。"""
        t = time.time() - seconds
        os.utime(path, (t, t))

    def bash(self, cmd, during=None, stdout="", tid="b1", pre=True):
        """模拟一次 Bash 调用：pre → 命令执行期间做的事 → post。"""
        p = self.payload(tool_name="Bash", tool_input={"command": cmd}, tool_use_id=tid)
        if pre:
            sb_hook.do_pre(p, self.cfg)
        if during:
            during()
        p["tool_response"] = {"stdout": stdout}
        return sb_hook.do_post(p, self.cfg)

    def edit(self, path, new_text, tid="e1"):
        p = self.payload(tool_name="Edit", tool_input={"file_path": path}, tool_use_id=tid)
        sb_hook.do_pre(p, self.cfg)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new_text)
        return sb_hook.do_post(p, self.cfg)

    def test_write_bad_file_marks_pending_then_stop_blocks_once(self):
        path = self.write("bad.md", BAD)
        text = sb_hook.do_post(self.payload(tool_name="Write", tool_input={"file_path": path}), self.cfg)
        self.assertIn(path, text)
        reason = sb_hook.do_stop({"session_id": "t1"})
        self.assertIn(path, reason)
        self.assertIn("跳过：原因", reason)
        self.assertIn("congming-jianjie-renhua: skip", reason)
        self.assertEqual(sb_hook.do_stop({"session_id": "t1"}), "")

    def test_good_file_not_pending(self):
        path = self.write("good.md", GOOD)
        self.assertEqual(sb_hook.do_post(self.payload(tool_name="Edit", tool_input={"file_path": path}), self.cfg), "")
        self.assertEqual(sb_hook.do_stop({"session_id": "t1"}), "")

    def test_stop_hook_active_clears_pending(self):
        path = self.write("bad.md", BAD)
        sb_hook.do_post(self.payload(tool_name="Write", tool_input={"file_path": path}), self.cfg)
        self.assertEqual(sb_hook.do_stop({"session_id": "t1", "stop_hook_active": True}), "")
        self.assertEqual(sb_hook.do_stop({"session_id": "t1"}), "")

    def test_bash_build_script_outputs_found(self):
        script = self.write("build.py", "print('hi')\n")
        self.age(script)
        out = os.path.join(self.work, "out.html")
        page = "<h1>%s</h1><p>%s</p>" % ("很长很长的标题文字超过十二个字了吧", "导言。" * 30)
        text = self.bash("python3 %s" % os.path.basename(script), during=lambda: self.write("out.html", page))
        self.assertIn(out, text)
        reason = sb_hook.do_stop(self.payload())
        self.assertIn("（Bash 扫到）", reason)
        self.assertIn("跳过：非本会话所写", reason)

    def test_bash_scan_skips_unchanged(self):
        self.assertNotEqual(self.bash("python3 x.py", during=lambda: self.write("out.md", BAD), tid="b1"), "")
        self.assertEqual(self.bash("python3 x.py", tid="b2"), "")

    def test_bash_ignores_files_changed_before_the_call(self):
        """别的会话或定时任务早先改的文件，不算到这次 Bash 头上（只读命令扫到别人的页面不算）。"""
        other = self.write("others_page.md", BAD)
        self.age(other, 30)
        mine = os.path.join(self.work, "mine.md")
        text = self.bash("grep 标题 others_page.md && python3 build.py",
                         during=lambda: self.write("mine.md", BAD), stdout="%s\n" % other)
        self.assertIn(mine, text)
        self.assertNotIn(other, text)

    def test_bash_readonly_check_does_not_claim_file(self):
        """跑检查器读一个文件，不等于写了它。"""
        path = self.write("draft.md", BAD)
        self.age(path, 30)
        self.assertEqual(self.bash("python3 check.py %s" % path, stdout="═ %s\n" % path), "")

    def test_bash_without_pre_only_named_targets(self):
        """旧安装没有 pre：只认命令里写明的输出目标，不再扫目录、不再认输出里的路径。"""
        self.write("scanned.md", BAD)
        printed = self.write("printed.md", BAD)
        target = os.path.join(self.work, "report.md")
        text = self.bash("python3 gen.py > report.md", during=lambda: self.write("report.md", BAD),
                         stdout="see %s\n" % printed, pre=False)
        self.assertIn(target, text)
        self.assertNotIn("scanned.md", text)
        self.assertNotIn(printed, text)

    def test_write_targets_parser(self):
        ext = tuple(self.cfg["text_extensions"])
        os.makedirs(os.path.join(self.work, "dst"))
        self.write("a.md", "x")
        cases = {
            "echo hi > out.md 2>&1": {"out.md"},
            "cat a.md | tee -a log.txt >/dev/null": {"log.txt"},
            "cp a.md b.md && mv a.md dst/": {"b.md"},
            "pandoc a.md -o page.html": {"page.html"},
            "grep foo a.md 2> err.txt": set(),
        }
        for cmd, want in cases.items():
            got = {os.path.relpath(p, self.work) for p in sb_hook.write_targets(cmd, self.work, ext)}
            self.assertEqual(got & want, want, cmd)
            self.assertNotIn("a.md", got, cmd)
            self.assertNotIn("err.txt", got, cmd)

    def test_append_line_does_not_reblock_old_issues(self):
        """长文件只追加一行，不因改动前就有的问题再拦。"""
        path = self.write("long.md", BAD)
        self.assertIn(path, sb_hook.do_post(self.payload(tool_name="Write", tool_input={"file_path": path}), self.cfg))
        self.assertNotEqual(sb_hook.do_stop({"session_id": "t1"}), "")
        self.assertEqual(self.edit(path, BAD + "\n- 补一条：周五前交表\n"), "")
        self.assertEqual(sb_hook.do_stop({"session_id": "t1"}), "")

    def test_append_via_bash_uses_pre_snapshot(self):
        path = self.write("notes.md", BAD)
        self.age(path, 30)

        def append():
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("\n- 补一条：周五前交表\n")
        self.assertEqual(self.bash("cat >> notes.md <<'EOF'\n- 补一条\nEOF", during=append), "")
        self.assertEqual(sb_hook.do_stop({"session_id": "t1"}), "")

    def test_new_problem_in_old_file_reported(self):
        path = self.write("long.md", GOOD)
        sb_hook.do_post(self.payload(tool_name="Write", tool_input={"file_path": path}), self.cfg)
        sb_hook.do_stop({"session_id": "t1"})
        longp = "\n" + "这一段写得很长可能也许会让人读不下去，" * 12 + "到这里才停。\n"
        text = self.edit(path, GOOD + longp)
        self.assertIn("这次新出现", text)
        self.assertIn("长段×1", text)
        self.assertIn(path, sb_hook.do_stop({"session_id": "t1"}))

    def test_fix_within_batch_clears_pending(self):
        path = self.write("x.md", GOOD)
        self.edit(path, GOOD, tid="e0")
        sb_hook.do_stop({"session_id": "t1"})
        self.assertNotEqual(self.edit(path, BAD, tid="e1"), "")
        self.assertEqual(self.edit(path, GOOD, tid="e2"), "")
        self.assertEqual(sb_hook.do_stop({"session_id": "t1"}), "")

    def test_shared_snapshot_used_without_pre(self):
        """没有 pre 时用上一次检查（任何会话）留下的快照当基线。"""
        path = self.write("page.md", BAD)
        sb_hook.do_post(self.payload(session_id="other", tool_name="Write", tool_input={"file_path": path}), self.cfg)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n- 补一条：周五前交表\n")
        text = sb_hook.do_post(self.payload(tool_name="Write", tool_input={"file_path": path}), self.cfg)
        self.assertEqual(text, "")

    def test_pre_prints_nothing_and_survives_bad_input(self):
        for raw in ("{not json", json.dumps({"tool_name": "Bash", "tool_input": "oops"}),
                    json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "/no/such/dir/x.md"}, "session_id": "t1"})):
            res = subprocess.run([sys.executable, HOOK, "pre"], input=raw, capture_output=True, text=True,
                                 env=dict(os.environ, CONGMING_JIANJIE_RENHUA_STATE_DIR=self.state), timeout=20)
            self.assertEqual(res.returncode, 0)
            self.assertEqual(res.stdout, "")

    def test_call_key_pairs_pre_and_post(self):
        a = {"session_id": "s", "tool_name": "Bash", "tool_input": {"command": "ls"}}
        self.assertEqual(sb_hook.call_key(a), sb_hook.call_key(dict(a, tool_response={"stdout": "x"})))
        self.assertEqual(sb_hook.call_key(dict(a, tool_use_id="toolu_1")), "toolu_1")

    def test_agent_files_skip_option(self):
        path = self.write("draft.md", BAD)
        cfg = dict(self.cfg, agent_files="skip")
        p = self.payload(tool_name="Write", tool_input={"file_path": path}, agent_id="sub1")
        self.assertEqual(sb_hook.do_post(p, cfg), "")
        self.assertEqual(sb_hook.do_stop({"session_id": "t1"}), "")

    def test_default_skip_paths(self):
        cfg = load_config(ROOT)
        rx = [__import__("re").compile(x) for x in cfg["exclude"]]
        for name in ("voices/voice_1733.txt", "asr/out.txt", "book_ocr.txt", "ocr/p1.md", "plan.md.orig",
                     "notes.backup.md", "prompts/task.md", "jobs/a/prompt.md", "turn_1.prompt.md"):
            fake = os.path.join("/home/demo/proj", name)
            self.assertTrue(any(x.search(fake) for x in rx), "%s 应被跳过" % name)
        for name in ("周报.md", "README.md", "docs/guide.html", "会前准备.md", "Program.md"):
            self.assertFalse(any(x.search(os.path.join("/home/demo/proj", name)) for x in rx), "%s 不该被跳过" % name)

    def test_project_config_excludes_and_turns_off_rules(self):
        """项目里的 .congming-jianjie-renhua.json：排除一个目录；固定模板生成的页面关掉 W1、C1，其余照查。"""
        proj = os.path.join(self.work, "proj")
        for d in ("gen", "agentwork", "notes"):
            os.makedirs(os.path.join(proj, d))
        paths = {}
        for d, text in (("agentwork", BAD), ("gen", TEMPLATE), ("notes", TEMPLATE)):
            paths[d] = os.path.join(proj, d, "page.md")
            with open(paths[d], "w", encoding="utf-8") as fh:
                fh.write(text)

        def post(p, tid):
            return sb_hook.do_post(self.payload(tool_name="Write", tool_input={"file_path": p}, tool_use_id=tid), self.cfg)
        self.assertNotEqual(post(paths["agentwork"], "a0"), "")  # 没有项目配置时照查
        sb_hook.do_stop({"session_id": "t1"})
        with open(os.path.join(proj, ".congming-jianjie-renhua.json"), "w", encoding="utf-8") as fh:
            json.dump({"exclude": ["/proj/agentwork/"], "rule_off": [{"path": "/proj/gen/", "codes": ["W1", "C1"], "why": "固定模板"}]}, fh)
        self.assertEqual(post(paths["agentwork"], "a1"), "")
        self.assertEqual(post(paths["gen"], "g1"), "")
        self.assertIn("缺为什么重要", post(paths["notes"], "n1"))

    def test_project_config_root_stops_search(self):
        from lib.sbconfig import config_for
        outer = os.path.join(self.work, "outer")
        inner = os.path.join(outer, "inner")
        os.makedirs(inner)
        with open(os.path.join(outer, ".smart-brevity.json"), "w", encoding="utf-8") as fh:
            json.dump({"exclude": ["/outer-only/"]}, fh)
        with open(os.path.join(inner, ".smart-brevity.json"), "w", encoding="utf-8") as fh:
            json.dump({"root": True, "exclude": ["/inner-only/"]}, fh)
        merged = config_for(os.path.join(inner, "a.md"), self.cfg)
        self.assertIn("/inner-only/", merged["exclude"])
        self.assertNotIn("/outer-only/", merged["exclude"])
        self.assertIn("/outer-only/", config_for(os.path.join(outer, "a.md"), self.cfg)["exclude"])

    def test_bad_regex_in_config_is_skipped_and_logged(self):
        cfg = dict(self.cfg, exclude=self.cfg["exclude"] + ["(unclosed", "/skipme/"])
        os.makedirs(os.path.join(self.work, "skipme"))
        skipped = os.path.join(self.work, "skipme", "a.md")
        with open(skipped, "w", encoding="utf-8") as fh:
            fh.write(BAD)
        path = self.write("bad.md", BAD)
        for p in (skipped, path):
            sb_hook.do_post(self.payload(tool_name="Write", tool_input={"file_path": p}, tool_use_id=p), cfg)
        reason = sb_hook.do_stop({"session_id": "t1"})
        self.assertIn(path, reason)
        self.assertNotIn(skipped, reason)
        sb_hook._log_bad_patterns()
        with open(os.path.join(self.state, "errors.log"), encoding="utf-8") as fh:
            self.assertIn("(unclosed", fh.read())

    def test_check_cmd_points_to_this_skill(self):
        cmd_path = os.path.expanduser(sb_hook.CHECK_CMD[len("python3 "):].strip('"'))
        self.assertEqual(os.path.realpath(cmd_path), os.path.realpath(os.path.join(ROOT, "check.py")))

    def test_bash_readonly_ignored(self):
        self.write("out.md", BAD)
        p = self.payload(tool_name="Bash", tool_input={"command": "ls -la"}, tool_response={"stdout": "out.md"})
        self.assertEqual(sb_hook.do_post(p, self.cfg), "")

    def test_bash_stdout_absolute_path_found(self):
        """输出里点到的绝对路径：只有这次调用期间改过的才算（旧版只看 30 分钟内改过，会张冠李戴）。"""
        path = os.path.join(self.work, "sub", "report.md")
        os.makedirs(os.path.dirname(path))

        def gen():
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(BAD)
        self.assertIn(path, self.bash("echo done", during=gen, stdout="wrote %s\n" % path))

    def test_old_files_not_scanned(self):
        path = self.write("old.md", BAD)
        self.age(path, 4000)
        self.assertEqual(self.bash("python3 x.py"), "")

    def test_excluded_paths(self):
        cfg = load_config(ROOT)
        self.assertFalse(sb_hook.eligible("/home/demo/.claude/projects/x/memory/m.md", cfg, [__import__("re").compile(x) for x in cfg["exclude"]]))
        self.assertFalse(sb_hook.eligible("/home/demo/proj/CLAUDE.md", cfg, [__import__("re").compile(x) for x in cfg["exclude"]]))

    def test_main_survives_bad_json_and_off_switch(self):
        for raw, env in (("{not json", {}), (json.dumps({"tool_name": "Write"}), {"CONGMING_JIANJIE_RENHUA": "off"})):
            res = subprocess.run([sys.executable, HOOK, "post"], input=raw, capture_output=True, text=True,
                                 env=dict(os.environ, **env), timeout=20)
            self.assertEqual(res.returncode, 0)
            self.assertEqual(res.stdout.strip(), "")

    @unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "需要 jq")
    def test_install_adds_four_hooks_and_uninstall_removes_them(self):
        settings = os.path.join(self.work, "settings.json")
        with open(settings, "w", encoding="utf-8") as fh:
            json.dump({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "other"}]}]}}, fh)
        env = dict(os.environ, CLAUDE_SETTINGS=settings)
        for _ in range(2):  # 重复装不出两份
            subprocess.run(["bash", os.path.join(ROOT, "install.sh")], env=env, capture_output=True, check=True, timeout=30)
        with open(settings, encoding="utf-8") as fh:
            hooks = json.load(fh)["hooks"]
        for event, mode in (("PreToolUse", "pre"), ("PostToolUse", "post"), ("UserPromptSubmit", "prompt"), ("Stop", "stop")):
            cmds = [h["command"] for e in hooks[event] for h in e["hooks"] if "sb_hook.py" in h["command"]]
            self.assertEqual(len(cmds), 1, event)
            self.assertTrue(cmds[0].endswith(" " + mode), event)
        self.assertIn("other", json.dumps(hooks["PreToolUse"]))
        subprocess.run(["bash", os.path.join(ROOT, "uninstall.sh")], env=env, capture_output=True, check=True, timeout=30)
        with open(settings, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("sb_hook.py", text)
        self.assertIn("other", text)
        for name in os.listdir(self.work):
            if name.startswith("settings.json.bak_"):
                os.remove(os.path.join(self.work, name))

    def test_check_py_follows_project_config_and_notes_exclusion(self):
        proj = os.path.join(self.work, "site")
        os.makedirs(proj)
        with open(os.path.join(proj, ".smart-brevity.json"), "w", encoding="utf-8") as fh:
            json.dump({"rule_off": [{"path": "/site/", "codes": ["W1"]}], "exclude": ["/site/"]}, fh)
        path = os.path.join(proj, "page.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(TEMPLATE)
        res = subprocess.run([sys.executable, os.path.join(ROOT, "check.py"), "--json", path],
                             capture_output=True, text=True, timeout=20)
        rep = json.loads(res.stdout)[0]
        codes = {f["code"] for s in rep["sections"] for f in s["findings"]}
        self.assertNotIn("W1", codes)
        self.assertIn("C1", codes)
        self.assertEqual(rep["off"], ["W1"])
        res = subprocess.run([sys.executable, os.path.join(ROOT, "check.py"), path], capture_output=True, text=True, timeout=20)
        self.assertIn("hook 不会自动查", res.stderr)

    def test_main_prints_hook_json(self):
        path = self.write("bad.md", BAD)
        buf = io.StringIO()
        old_load = sb_hook.load_config
        sb_hook.load_config = lambda: self.cfg
        try:
            with redirect_stdout(buf):
                sys.stdin = io.StringIO(json.dumps(self.payload(tool_name="Write", tool_input={"file_path": path})))
                sb_hook.main(["sb_hook.py", "post"])
                sys.stdin = io.StringIO(json.dumps({"session_id": "t1"}))
                sb_hook.main(["sb_hook.py", "stop"])
        finally:
            sb_hook.load_config = old_load
            sys.stdin = sys.__stdin__
        outs = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
        self.assertEqual(outs[0]["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertEqual(outs[1]["decision"], "block")


if __name__ == "__main__":
    unittest.main()
