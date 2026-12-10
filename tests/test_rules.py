"""检查规则的单元测试：python3 -m unittest discover -s tests"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 隔离：不读本机真实的用户级配置，也不受 shell 里的开关影响
for _k in [k for k in os.environ if k.startswith(("CONGMING_JIANJIE_RENHUA", "SMART_BREVITY"))]:  # 后者是旧名
    del os.environ[_k]
os.environ["CONGMING_JIANJIE_RENHUA_CONFIG"] = os.path.join(tempfile.mkdtemp(), "no-user-config.json")
sys.path.insert(0, ROOT)

from lib.parse import parse_text  # noqa: E402
from lib.rules import analyze_doc, analyze_file, delta_line, format_text, summary_line, warn_sigs  # noqa: E402
from lib.sbconfig import load_config, merge  # noqa: E402
from lib.units import split_sentences, units  # noqa: E402

CFG = load_config(ROOT)

GOOD = """# 例会改到周四晚 8 点

下周起例会从周二挪到周四晚 8 点，时长 30 分钟。

**为什么重要：** 周二晚有三门课撞期，挪后大家能到齐。

**下一步：**
- 周三前在群里回「收到」
- 有冲突私聊会议负责人
"""

LONG_PARA = ("这次调整可能会影响到一部分同学的安排，我们也考虑过很多其他的方案，比如把例会挪到周末或者改成线上异步的形式，"
             "但是综合各方面的情况来看，或许周四晚上是目前最合适的时间。大家如果有什么问题的话可以随时联系我们。"
             "我们会在下周一之前把最终的时间表发到群里。另外，会议纪要还是由原来的同学负责整理。")

BAD = """# 关于下周例会安排进行调整以及其他相关事项的通知

各位好，经过和几位负责人的讨论。考虑到最近大家课程比较多，我们决定对下周例会的安排进行一些调整。

%s

%s
""" % (LONG_PARA, LONG_PARA)


def codes(rep, level=None):
    return sorted({f.code for s in rep.sections for f in s.findings if level is None or f.level == level})


class UnitsTest(unittest.TestCase):
    def test_units_mixed(self):
        self.assertAlmostEqual(units("你好 world 2026"), 2 + 1.3 + 1)

    def test_units_punctuation_free(self):
        self.assertEqual(units("，。！？「」"), 0)

    def test_sentences(self):
        self.assertEqual(len(split_sentences("一。二！三？")), 3)
        self.assertEqual(len(split_sentences("Hello world. Next one.")), 2)
        self.assertEqual(len(split_sentences("他说「好。」然后走了。")), 2)


class RulesTest(unittest.TestCase):
    def test_good_doc_has_no_warn(self):
        rep = analyze_doc(parse_text(GOOD), CFG, "good.md")
        self.assertEqual(codes(rep, "warn"), [])
        self.assertEqual(summary_line(rep), "")

    def test_bad_doc_warns(self):
        rep = analyze_doc(parse_text(BAD), CFG, "bad.md")
        warns = codes(rep, "warn")
        for code in ("T1", "L1", "W1", "P1", "K1", "C1"):
            self.assertIn(code, warns)
        infos = codes(rep, "info")
        self.assertIn("T2", infos)
        self.assertIn("O1", infos)
        self.assertIn("K2", infos)
        self.assertTrue(summary_line(rep).startswith("⚠"))
        self.assertIn("L1", format_text(rep))

    def test_why_found_inline_label(self):
        doc = "# 标题\n\n导言一句话说新消息。\n\n**为什么重要：** 一句。\n\n" + ("正文内容很多。" * 60)
        rep = analyze_doc(parse_text(doc), CFG)
        self.assertNotIn("W1", codes(rep))

    def test_lede_missing_when_list_first(self):
        doc = "# 标题\n\n- 第一条内容写在这里\n- 第二条内容写在这里\n\n" + ("正文内容。" * 60)
        rep = analyze_doc(parse_text(doc), CFG)
        self.assertIn("L0", codes(rep, "warn"))

    def test_details_folded_out(self):
        doc = "# 例会改到周四\n\n例会从周二改到周四晚 8 点。\n\n**为什么重要：** 人能到齐。\n\n<details>\n<summary>详情</summary>\n\n" + \
              ("很长的背景材料。" * 200) + "\n\n</details>\n"
        rep = analyze_doc(parse_text(doc), CFG)
        self.assertEqual(codes(rep, "warn"), [])

    def test_quoted_words_ignored(self):
        doc = "# 删模糊词\n\n写作时删掉「可能」「或许」这类词。\n\n**为什么重要：** 读者要确定的信息。\n"
        rep = analyze_doc(parse_text(doc), CFG)
        self.assertNotIn("K1", codes(rep))

    def test_message_fence_checked_separately(self):
        doc = "# 草稿\n\n下面是群发稿。\n\n```\n【通知】关于本周例会时间调整以及其他各项相关安排的最新消息\n" \
              "例会改到周四。大家注意时间。谢谢配合。\n本周例会改到周四晚八点，地点不变，请大家提前十分钟进会议室。\n有冲突的同学请在周三中午前私聊会议负责人。\n```\n"
        rep = analyze_doc(parse_text(doc), CFG)
        titles = [s.title for s in rep.sections]
        self.assertTrue(any(t.startswith("［消息稿］") for t in titles))
        msg = [s for s in rep.sections if s.title.startswith("［消息稿］")][0]
        self.assertGreaterEqual(msg.line, 6)
        self.assertIn("T1", [f.code for f in msg.findings])

    def test_code_fence_with_language_ignored(self):
        doc = GOOD + "\n```python\nprint('可能 或许 也许 大概 似乎')\n```\n"
        rep = analyze_doc(parse_text(doc), CFG)
        self.assertEqual(codes(rep, "warn"), [])

    def test_html_ui_and_small_ignored(self):
        html = ("<html><head><title>页面</title><style>p{}</style></head><body>"
                "<nav><a>目录</a><a>第一章很长很长很长很长的导航文字</a></nav>"
                "<h1>例会改到周四<small>第 1 章 很长的副标题文字不计入</small></h1>"
                "<p>例会从周二改到周四晚 8 点。</p><p><b>为什么重要：</b>人能到齐。</p>"
                "<ul><li>周三前在群里回复收到两个字</li><li>有冲突的同学私聊会议负责人说明情况</li><li>会议纪要照旧由轮值同学整理发群</li><li>请假照旧提前一天在飞书里说明</li></ul>"
                "<button>开始阅读</button><script>var x = '可能';</script></body></html>")
        rep = analyze_doc(parse_text(html, "html"), CFG)
        self.assertEqual(rep.sections[0].title, "例会改到周四")
        self.assertEqual(codes(rep, "warn"), [])

    def test_html_multi_h1_sections(self):
        html = "<h1>第一章</h1><p>%s</p><h1>第二章</h1><p>%s</p>" % ("内容。" * 80, "内容。" * 80)
        rep = analyze_doc(parse_text(html, "html"), CFG)
        self.assertEqual(len(rep.sections), 2)

    def test_meta_line_not_lede(self):
        doc = "# 社团手册\n\nv3 试行 · 2030-01-01\n\n全体成员按这一版执行。\n\n**为什么重要：** 旧版作废。\n\n- 每周例会照开，要取消提前两天说\n- 内部事务都在群公告里登记\n- 每月最后一天前交活动记录和经费单\n"
        rep = analyze_doc(parse_text(doc), CFG)
        lede = dict(rep.sections[0].stats)["导言"]
        self.assertTrue(lede.startswith("1 句"))

    def test_skip_short_and_tables(self):
        self.assertEqual(analyze_doc(parse_text("# 短\n\n很短。"), CFG).skipped, "字太少")
        table = "# 表\n\n| a | b |\n|---|---|\n" + "".join("| 第%d行的内容比较长 | 数据%d |\n" % (i, i) for i in range(40))
        self.assertEqual(analyze_doc(parse_text(table), CFG).skipped, "以数据表为主")

    def test_english_and_log_skipped(self):
        readme = "# Quick start\n\nInstall the package, then run the server.\n\n" + "This tool reads your notes and builds a page for each course. " * 6
        self.assertEqual(analyze_doc(parse_text(readme), CFG).skipped, "非中文为主")
        log = "\n".join("[12-01 10:%02d] epoch 1 step %d loss 0.%04d saved checkpoint runs/exp1" % (i, i, i) for i in range(30))
        self.assertEqual(analyze_doc(parse_text(log, "txt"), CFG).skipped, "非中文为主")

    def test_chinese_with_terms_checked(self):
        doc = "# 模型训练改用 LoRA\n\n下周起实验统一用 LoRA 微调 Llama，显存省一半。\n\n**为什么重要：** 两张卡就能跑完，不用排队等大机器。\n\n- baseline 照旧跑全参数\n- 结果写进 results 表，周五对比\n"
        self.assertEqual(analyze_doc(parse_text(doc), CFG).skipped, "")

    def test_optout_marker(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
            fh.write("<!-- smart-brevity: off -->\n" + BAD)
        try:
            self.assertTrue(analyze_file(fh.name, CFG).skipped.startswith("文件里写了"))
        finally:
            os.remove(fh.name)

    def test_svg_title_not_page_title(self):
        """<svg> 里的 <title> 是悬停提示，不能拼进网页标题（图表多的页面曾被报成「标题几千字」）。"""
        tips = "".join("<g><title>第%d张卡片的悬停提示文字比较长</title><rect/></g>" % i for i in range(40))
        html = ("<html><head><title>社团看板</title></head><body><svg>%s</svg>"
                "<p>本周四个小组都有新进展。</p><p><b>为什么重要：</b>周末的义卖能按时开张。</p>"
                "<ul><li>宣传组贴好了两张新海报，标语改成先写时间</li><li>采购组订齐了饮料和纸杯，等社长确认</li>"
                "<li>后勤组排好了值班表，周六一早到场</li><li>财务组对完了账，零钱备好</li></ul></body></html>") % tips
        doc = parse_text(html, "html")
        self.assertEqual(doc.html_title, "社团看板")
        rep = analyze_doc(doc, CFG)
        self.assertEqual(rep.sections[0].title, "社团看板")
        self.assertNotIn("T1", codes(rep))

    def test_huge_html_title_not_used(self):
        html = "<html><head><title>%s</title></head><body><p>%s</p></body></html>" % ("很长的标题" * 40, "正文内容。" * 30)
        rep = analyze_doc(parse_text(html, "html"), CFG)
        self.assertNotIn("T1", codes(rep))
        self.assertIn("T0", codes(rep))

    def test_skip_marker_turns_off_some_rules(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
            fh.write("<!-- smart-brevity: skip W1 C1 -->\n" + BAD)
        try:
            rep = analyze_file(fh.name, CFG)
            self.assertEqual(rep.skipped, "")
            self.assertNotIn("W1", codes(rep))
            self.assertNotIn("C1", codes(rep))
            self.assertIn("P1", codes(rep))
            self.assertEqual(rep.off, ("C1", "W1"))
            self.assertIn("已关掉：C1 W1", format_text(rep))
        finally:
            os.remove(fh.name)

    def test_rule_off_by_path_and_bad_regex(self):
        cfg = merge(CFG, {"rule_off": [{"path": "(bad", "codes": ["P1"]}, {"path": "/gen/", "codes": ["K1"]}, "not-a-dict"]})
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "gen"))
            path = os.path.join(d, "gen", "page.md")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(BAD)
            rep = analyze_file(path, cfg)
        self.assertNotIn("K1", codes(rep))
        self.assertIn("P1", codes(rep))

    def test_words_in_inline_code_ignored(self):
        doc = "# 删模糊词\n\n写作时删掉 `可能` 和 `或许` 这类词。\n\n**为什么重要：** 读者要确定的信息。\n"
        self.assertNotIn("K1", codes(analyze_doc(parse_text(doc), CFG)))

    def test_warn_sigs_survive_line_shift(self):
        """追加内容让行号整体后移，旧问题的指纹不变；只有新写的长段算新。"""
        before = analyze_doc(parse_text(BAD), CFG)
        shifted = analyze_doc(parse_text("<!-- 注释 -->\n\n" + BAD.replace("\n\n", "\n\n\n") + "\n- 补一条\n"), CFG)
        self.assertEqual(set(warn_sigs(before)), set(warn_sigs(shifted)))
        line, _ = delta_line(shifted, set(warn_sigs(before)))
        self.assertEqual(line, "")
        grown = analyze_doc(parse_text(BAD + "\n" + LONG_PARA.replace("调整", "改动") + "\n"), CFG)
        line, _ = delta_line(grown, set(warn_sigs(before)))
        self.assertTrue(line.startswith("⚠ 这次新出现"))
        self.assertIn("长段×1", line)
        self.assertEqual(delta_line(grown, None)[0], summary_line(grown))

    def test_merge_appends_lists(self):
        merged = merge({"exclude": ["a"], "thresholds": {"x": 1, "y": 2}}, {"exclude": ["b"], "thresholds": {"y": 3}, "_note": 1})
        self.assertEqual(merged["exclude"], ["a", "b"])
        self.assertEqual(merged["thresholds"], {"x": 1, "y": 3})
        self.assertNotIn("_note", merged)


if __name__ == "__main__":
    unittest.main()
