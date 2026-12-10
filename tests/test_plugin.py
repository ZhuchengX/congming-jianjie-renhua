"""插件清单、改名后旧写法照样认、两份挂法去重的测试：python3 -m unittest discover -s tests"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 隔离：不读本机真实的用户级配置，也不受 shell 里的开关影响
for _k in [k for k in os.environ if k.startswith(("CONGMING_JIANJIE_RENHUA", "SMART_BREVITY"))]:  # 后者是旧名
    del os.environ[_k]
os.environ["CONGMING_JIANJIE_RENHUA_CONFIG"] = os.path.join(tempfile.mkdtemp(), "no-user-config.json")
sys.path.insert(0, os.path.join(ROOT, "hooks"))
sys.path.insert(0, ROOT)

import sb_hook  # noqa: E402
from lib import sbconfig  # noqa: E402
from lib.rules import analyze_file  # noqa: E402

HOOK = os.path.join(ROOT, "hooks", "sb_hook.py")
BAD = "# 关于下周例会安排进行调整以及其他相关事项的通知\n\n各位好，经过讨论。我们决定调整例会。\n\n" + \
      ("这次调整可能会影响到一部分同学的安排，我们也考虑过很多其他的方案。" * 12) + "\n"
KEBAB = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# 2.1.100 的 claude plugin validate 遇到不认识的键直接报错（实测 displayName、顶层 description 都被拒），只用这些键
PLUGIN_KEYS = {"name", "version", "description", "author", "homepage", "repository", "license", "keywords"}
MARKET_KEYS = {"name", "owner", "metadata", "plugins"}


def read_json(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return json.load(fh)


def frontmatter_name(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    return re.search(r"(?m)^name:\s*(\S+)\s*$", m.group(1)).group(1) if m else None


class ManifestTest(unittest.TestCase):
    """插件清单格式：照 code.claude.com/docs/en/plugins-reference 与 plugin-marketplaces 的写法。"""

    def test_plugin_json(self):
        d = read_json(".claude-plugin", "plugin.json")
        self.assertLessEqual(set(d), PLUGIN_KEYS)
        self.assertEqual(d["name"], sbconfig.NAME)
        self.assertRegex(d["name"], KEBAB)
        self.assertFalse(re.match(r"(?i)(claude|anthropic|anthropics|cc-plugin)-", d["name"]))
        self.assertTrue(d.get("version") and d.get("description"))
        self.assertTrue(d["author"]["name"])
        self.assertEqual(d["license"], "MIT")

    def test_only_manifests_in_claude_plugin_dir(self):
        self.assertEqual(sorted(os.listdir(os.path.join(ROOT, ".claude-plugin"))), ["marketplace.json", "plugin.json"])

    def test_marketplace_json(self):
        d = read_json(".claude-plugin", "marketplace.json")
        self.assertLessEqual(set(d), MARKET_KEYS)
        self.assertRegex(d["name"], r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
        self.assertNotIn("..", d["name"])
        self.assertTrue(d["owner"]["name"])
        self.assertTrue(d["metadata"]["description"])
        self.assertEqual(len(d["plugins"]), 1)
        entry = d["plugins"][0]
        self.assertEqual(entry["name"], read_json(".claude-plugin", "plugin.json")["name"])
        self.assertTrue(entry["source"] in (".", "./") or entry["source"].startswith("./"))
        self.assertNotIn("..", entry["source"])
        self.assertNotIn("version", entry)  # 版本只写在 plugin.json，免得两处不一致

    def test_root_skill_is_the_plugin_skill(self):
        self.assertEqual(frontmatter_name(os.path.join(ROOT, "SKILL.md")), sbconfig.NAME)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "skills")))  # 根上的 SKILL.md 当插件唯一的 skill

    def test_hooks_json_matches_install_sh(self):
        d = read_json("hooks", "hooks.json")
        self.assertIn("hooks", d)  # 要有外层 "hooks" 键
        self.assertEqual(sorted(d["hooks"]), ["PostToolUse", "PreToolUse", "Stop", "UserPromptSubmit"])
        with open(os.path.join(ROOT, "install.sh"), encoding="utf-8") as fh:
            install = fh.read()
        for event, mode in (("PreToolUse", "pre"), ("PostToolUse", "post"), ("UserPromptSubmit", "prompt"), ("Stop", "stop")):
            groups = d["hooks"][event]
            self.assertEqual(len(groups), 1)
            if event in ("PreToolUse", "PostToolUse"):
                self.assertEqual(groups[0]["matcher"], "Write|Edit|MultiEdit|Bash")
                self.assertIn('"matcher": "%s"' % groups[0]["matcher"], install)
            else:
                self.assertNotIn("matcher", groups[0])
            (h,) = groups[0]["hooks"]
            self.assertEqual(h["type"], "command")
            self.assertEqual(h["command"], 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/sb_hook.py" %s' % mode)
            self.assertIn('"command": $%s, "timeout": %d' % (mode, h["timeout"]), install)
        self.assertTrue(os.path.isfile(HOOK))

    def test_license(self):
        with open(os.path.join(ROOT, "LICENSE"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("MIT License"))
        self.assertIn("Copyright (c) 2026 ZhuchengX", text)

    def test_old_name_only_in_compat_spots(self):
        """旧名只许出现在兼容代码和「旧写法照样认」的说明里：同一行要有 旧 / LEGACY / legacy，或在标题带「旧」的 Markdown 小节里。"""
        old = re.compile(r"smart-brevity|smart_brevity|SMART_BREVITY")
        bad = []
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in (".git", "__pycache__", "tests")]
            for name in files:
                path = os.path.join(base, name)
                try:
                    with open(path, encoding="utf-8") as fh:
                        lines = fh.read().splitlines()
                except (UnicodeDecodeError, OSError):
                    continue
                heading = ""
                for i, line in enumerate(lines, 1):
                    if name.endswith(".md") and line.startswith("#"):
                        heading = line
                    if old.search(line) and not re.search(r"旧|LEGACY|legacy", line + heading):
                        bad.append("%s:%d" % (os.path.relpath(path, ROOT), i))
        self.assertEqual(bad, [])

    @unittest.skipUnless(os.environ.get("RENHUA_TEST_CLAUDE_CLI") == "1" and shutil.which("claude"),
                         "要实测 claude plugin validate 时设 RENHUA_TEST_CLAUDE_CLI=1")
    def test_claude_plugin_validate(self):
        tmp = tempfile.mkdtemp()
        env = dict(os.environ, HOME=tmp, CLAUDE_CONFIG_DIR=os.path.join(tmp, "cfg"))  # 不碰真实配置
        try:
            for target in (ROOT, os.path.join(ROOT, ".claude-plugin", "plugin.json")):
                res = subprocess.run(["claude", "plugin", "validate", target], env=env, cwd=tmp,
                                     capture_output=True, text=True, timeout=120)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Sandbox(unittest.TestCase):
    """临时 HOME、状态目录、工作目录；跑子进程时也用它们。"""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.state = tempfile.mkdtemp()
        # 系统临时目录在默认排除名单里，子进程按真实配置跑，所以工作目录放在仓库的 tests/ 下
        self.work = tempfile.mkdtemp(prefix="_work_", dir=os.path.dirname(os.path.abspath(__file__)))
        if any(re.search(x, self.work + "/a.md") for x in sbconfig.load_config()["exclude"]):
            shutil.rmtree(self.work, ignore_errors=True)
            self.skipTest("仓库放在默认排除的目录里（如 /tmp），这组测试跳过")
        self.saved = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME")}
        os.environ["CONGMING_JIANJIE_RENHUA_STATE_DIR"] = self.state

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for k in [k for k in os.environ if k.startswith(("CONGMING_JIANJIE_RENHUA", "SMART_BREVITY"))]:
            if k != "CONGMING_JIANJIE_RENHUA_CONFIG":
                del os.environ[k]
        for d in (self.home, self.state, self.work):
            shutil.rmtree(d, ignore_errors=True)

    def env(self, **kw):
        e = dict(os.environ, HOME=self.home, CONGMING_JIANJIE_RENHUA_STATE_DIR=self.state)
        e.update(kw)
        return e

    def write(self, name, text):
        path = os.path.join(self.work, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def run_hook(self, mode, payload, env=None, cmd=None):
        res = subprocess.run(cmd or [sys.executable, HOOK, mode], input=json.dumps(payload, ensure_ascii=False),
                             capture_output=True, text=True, env=env or self.env(), timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.strip()


class PluginHookPipeTest(Sandbox):
    """照 hooks.json 里的命令原样跑（CLAUDE_PLUGIN_ROOT 指向本仓库），模拟插件装法。"""

    def commands(self):
        d = read_json("hooks", "hooks.json")["hooks"]
        return {ev: d[ev][0]["hooks"][0]["command"] for ev in d}

    def sh(self, command, payload):
        return self.run_hook("", payload, env=self.env(CLAUDE_PLUGIN_ROOT=ROOT), cmd=["sh", "-c", command])

    def test_plugin_commands_run(self):
        cmds = self.commands()
        path = os.path.join(self.work, "bad.md")
        call = {"session_id": "p1", "tool_name": "Write", "tool_input": {"file_path": path}, "tool_use_id": "w1", "cwd": self.work}
        self.assertEqual(self.sh(cmds["PreToolUse"], dict(call, hook_event_name="PreToolUse")), "")  # 写之前
        self.write("bad.md", BAD)
        out = json.loads(self.sh(cmds["PostToolUse"], dict(call, hook_event_name="PostToolUse")))
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(text.startswith("[聪明简洁的人话]"))
        self.assertIn(path, text)
        stop = json.loads(self.sh(cmds["Stop"], {"session_id": "p1", "hook_event_name": "Stop", "stop_hook_active": False}))
        self.assertEqual(stop["decision"], "block")
        self.assertIn("congming-jianjie-renhua: skip", stop["reason"])


class DedupTest(Sandbox):
    """settings.json 和插件各挂一份时，同一事件只处理一次（Claude Code 不替这两处去重）。"""

    def post_payload(self, path, tid="w1"):
        return {"session_id": "d1", "hook_event_name": "PostToolUse", "tool_name": "Write",
                "tool_input": {"file_path": path}, "tool_use_id": tid, "cwd": self.work}

    def test_same_post_twice_reports_once(self):
        path = self.write("bad.md", BAD)
        self.assertNotEqual(self.run_hook("post", self.post_payload(path)), "")
        self.assertEqual(self.run_hook("post", self.post_payload(path)), "")
        self.assertNotEqual(self.run_hook("post", self.post_payload(path, tid="w2")), "")  # 新的一次调用照查

    def test_same_stop_twice_blocks_once(self):
        path = self.write("bad.md", BAD)
        self.run_hook("post", self.post_payload(path))
        stop = {"session_id": "d1", "hook_event_name": "Stop", "stop_hook_active": False}
        self.assertIn('"decision": "block"', self.run_hook("stop", stop))
        self.assertEqual(self.run_hook("stop", stop), "")

    def test_two_copies_at_once_only_one_reports(self):
        """两份挂法几乎同时启动：只有一份输出。"""
        path = self.write("bad.md", BAD)
        raw = json.dumps(self.post_payload(path), ensure_ascii=False)
        procs = [subprocess.Popen([sys.executable, HOOK, "post"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=self.env()) for _ in range(2)]
        outs = [p.communicate(raw, timeout=30)[0].strip() for p in procs]
        self.assertEqual(sum(1 for o in outs if o), 1, outs)

    def test_window_without_tool_use_id_is_short(self):
        now = time.time()
        p = {"session_id": "d2", "hook_event_name": "Stop"}
        self.assertFalse(sb_hook.already_ran("stop", p))
        self.assertTrue(sb_hook.already_ran("stop", p))
        with sb_hook.locked_state("d2") as state:  # 拨回 11 秒前：超出 10 秒窗口，算新的一次
            for rec in state["seen"].values():
                rec[0] = now - sb_hook.DUP_SHORT - 1
        self.assertFalse(sb_hook.already_ran("stop", p))


class LegacyNamesTest(Sandbox):
    """改名前的写法照样认：标记、环境变量、关闭文件、项目配置、状态目录、旧配置键。"""

    def test_markers_old_and_new(self):
        for head in ("<!-- smart-brevity: off -->", "<!-- congming-jianjie-renhua: off -->", "# congming-jianjie-renhua: off"):
            path = self.write("m.md", head + "\n" + BAD)
            self.assertTrue(analyze_file(path, sbconfig.load_config()).skipped.startswith("文件里写了"), head)
        for head in ("<!-- smart-brevity: skip W1 C1 -->", "<!-- congming-jianjie-renhua: skip W1 C1 -->"):
            path = self.write("s.md", head + "\n" + BAD)
            self.assertEqual(analyze_file(path, sbconfig.load_config()).off, ("C1", "W1"), head)

    def test_legacy_optout_marker_key(self):
        cfg = dict(sbconfig.load_config(), optout_markers=[], optout_marker="自定义跳过")
        path = self.write("c.md", "<!-- 自定义跳过 -->\n" + BAD)
        self.assertTrue(analyze_file(path, cfg).skipped)

    def test_off_switch_env_old_and_new(self):
        path = self.write("bad.md", BAD)
        p = {"session_id": "e1", "tool_name": "Write", "tool_input": {"file_path": path}, "tool_use_id": "x"}
        for i, (key, val) in enumerate((("SMART_BREVITY", "off"), ("CONGMING_JIANJIE_RENHUA", "off"))):
            self.assertEqual(self.run_hook("post", dict(p, tool_use_id="x%d" % i), env=self.env(**{key: val})), "")
        both = self.env(CONGMING_JIANJIE_RENHUA="on", SMART_BREVITY="off")  # 两个都设时听新的
        self.assertNotEqual(self.run_hook("post", dict(p, tool_use_id="y"), env=both), "")

    def test_off_files_old_and_new(self):
        os.environ["HOME"] = self.home
        os.makedirs(os.path.join(self.home, ".claude"))
        self.assertFalse(sb_hook.is_off())
        for name in (".smart-brevity-off", ".congming-jianjie-renhua-off"):
            f = os.path.join(self.home, ".claude", name)
            open(f, "w").close()
            self.assertTrue(sb_hook.is_off(), name)
            os.remove(f)

    def test_state_dir(self):
        os.environ["HOME"] = self.home
        del os.environ["CONGMING_JIANJIE_RENHUA_STATE_DIR"]
        new = os.path.join(self.home, ".cache", "congming-jianjie-renhua")
        old = os.path.join(self.home, ".cache", "smart-brevity")
        self.assertEqual(sb_hook.state_dir(), new)
        os.makedirs(old)
        self.assertEqual(sb_hook.state_dir(), old)  # 只有旧目录时照样用旧的
        os.makedirs(new)
        self.assertEqual(sb_hook.state_dir(), new)
        os.environ["SMART_BREVITY_STATE_DIR"] = "/x/old"
        self.assertEqual(sb_hook.state_dir(), "/x/old")
        os.environ["CONGMING_JIANJIE_RENHUA_STATE_DIR"] = "/x/new"
        self.assertEqual(sb_hook.state_dir(), "/x/new")

    def test_project_config_old_and_new_in_one_dir(self):
        proj = os.path.join(self.work, "proj")
        os.makedirs(proj)
        with open(os.path.join(proj, ".smart-brevity.json"), "w", encoding="utf-8") as fh:
            json.dump({"exclude": ["/old-only/"], "min_visible_chars": 10}, fh)
        with open(os.path.join(proj, ".congming-jianjie-renhua.json"), "w", encoding="utf-8") as fh:
            json.dump({"exclude": ["/new-only/"], "min_visible_chars": 20}, fh)
        merged = sbconfig.config_for(os.path.join(proj, "a.md"), sbconfig.load_config())
        self.assertIn("/old-only/", merged["exclude"])
        self.assertIn("/new-only/", merged["exclude"])
        self.assertEqual(merged["min_visible_chars"], 20)  # 新的覆盖旧的

    def test_user_config(self):
        cfg_file = os.path.join(self.home, "my.json")
        with open(cfg_file, "w", encoding="utf-8") as fh:
            json.dump({"exclude": ["/only-on-my-machine/"]}, fh)
        os.environ["CONGMING_JIANJIE_RENHUA_CONFIG"] = cfg_file
        try:
            self.assertIn("/only-on-my-machine/", sbconfig.load_config()["exclude"])
        finally:
            os.environ["CONGMING_JIANJIE_RENHUA_CONFIG"] = os.path.join(self.state, "none.json")
        os.environ["HOME"] = self.home
        os.environ.pop("XDG_CONFIG_HOME", None)
        saved = os.environ.pop("CONGMING_JIANJIE_RENHUA_CONFIG")
        try:
            self.assertEqual(sbconfig.user_config_path(),
                             os.path.join(self.home, ".config", "congming-jianjie-renhua", "config.local.json"))
        finally:
            os.environ["CONGMING_JIANJIE_RENHUA_CONFIG"] = saved

    @unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "需要 jq")
    def test_install_replaces_old_name_entries(self):
        settings = os.path.join(self.work, "settings.json")
        old = 'python3 "$HOME/.claude/skills/smart-brevity/hooks/sb_hook.py"'  # 改名前 install.sh 写的旧条目
        with open(settings, "w", encoding="utf-8") as fh:
            json.dump({"hooks": {
                "PreToolUse": [{"matcher": "Write|Edit|MultiEdit|Bash", "hooks": [{"type": "command", "command": old + " pre"}]}],
                "PostToolUse": [{"matcher": "Write|Edit|MultiEdit|Bash", "hooks": [{"type": "command", "command": old + " post"}]}],
                "Stop": [{"hooks": [{"type": "command", "command": old + " stop"}]}]}}, fh)
        subprocess.run(["bash", os.path.join(ROOT, "install.sh")], env=self.env(CLAUDE_SETTINGS=settings),
                       capture_output=True, check=True, timeout=30)
        with open(settings, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("smart-brevity", text)  # 旧条目已换掉
        self.assertEqual(text.count("sb_hook.py"), 4)

    @unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "需要 jq")
    def test_install_in_skills_dir_notes_plugin(self):
        skill = os.path.join(self.home, ".claude", "skills", sbconfig.NAME)
        os.makedirs(os.path.join(skill, ".claude-plugin"))
        shutil.copy(os.path.join(ROOT, "install.sh"), skill)
        shutil.copy(os.path.join(ROOT, ".claude-plugin", "plugin.json"), os.path.join(skill, ".claude-plugin"))
        settings = os.path.join(self.work, "settings.json")
        res = subprocess.run(["bash", os.path.join(skill, "install.sh")], env=self.env(CLAUDE_SETTINGS=settings),
                             capture_output=True, text=True, check=True, timeout=30)
        self.assertIn("当插件自动挂上同样的 hook", res.stdout)
        with open(settings, encoding="utf-8") as fh:
            self.assertIn('"$HOME/.claude/skills/%s/hooks/sb_hook.py' % sbconfig.NAME, fh.read())


if __name__ == "__main__":
    unittest.main()
