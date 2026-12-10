"""按《聪明简洁的沟通》的链路检查一个文档。

[INPUT]: lib.parse（Block、Doc、parse_file、split_sections、visible_chars）；lib.units；lib.sbconfig.safe_compile；config.json 的阈值、词表、页码
[OUTPUT]: Finding / SectionReport / Report；analyze_doc()、analyze_file()、format_text()、summary_line()、report_dict()；
          warn_sigs()、delta_line()（hook 只报这次改动新出现的 ⚠）
[POS]: lib 的判断层，被 check.py（命令行）与 hooks/sb_hook.py（自动检查）调用；只读不写
[PROTOCOL]: 变更时更新此头部，然后检查 README.md

级别：warn（⚠ 提醒，偏离书里的主干：标题、导言、为什么重要、核心长度、长段、「可能」类词）
      info（· 建议，书里的细则或经验值）。hook 只在出现 warn 时拦一次。

关掉部分检查（整篇照查，只是这几条不报）：
  文件开头 4KB 里单独一行写 congming-jianjie-renhua: skip W1 C1（可放在 HTML 注释里；旧写法照样认）；
  或在配置的 rule_off 里写 {"path": 路径正则, "codes": [...], "why": 原因}。
跳过整个文件：开头 4KB 里单独一行写 congming-jianjie-renhua: off（旧写法照样认）。
"""
import hashlib
import re
from dataclasses import dataclass, replace

from .parse import Block, Doc, parse_file, parse_text, split_sections, visible_chars
from .sbconfig import LEGACY_NAME, NAME, safe_compile
from .units import EN_WORD_RE, HAN_RE, NUM_RE, count_emoji, short, split_sentences
from .units import units as count_units

PROSE = ("para", "bullet", "quote")
READ = ("para", "bullet", "quote", "table", "h2", "h3")
BOUNDARY = ("h2", "h3", "fold", "hr")
KIND_NAME = {"bullet": "列表", "table": "表格", "h2": "小标题", "h3": "小标题", "quote": "引用", "para": "段落"}
CODE_NAME = {"T1": "标题长", "L0": "缺导言", "L1": "导言多句", "L2": "导言长", "W1": "缺为什么重要",
             "C1": "核心长", "P1": "长段", "K1": "可能类"}
QUOTED = re.compile("\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d")
LEAD_NOISE = re.compile(r"^[^\w]+")
TITLE_NOISE = re.compile(
    r"(?i)[_\s]*v\d+(?:\.\d+)*(?![\d.])|\d{4}[-/.\u5e74]\d{1,2}(?:[-/.\u6708]\d{1,2}\u65e5?)?|\u3010[^\u3011]{1,8}\u3011"
)
ENUM_MARK = re.compile(
    "(?:[\uff08(][1-9\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341][)\uff09]|[\u2460-\u2469]|(?<![\\d.])[1-9][\u3001)\uff09](?!\\d))"
)
NORM = re.compile(r"[\W_]+")
MARK_NAMES = "(?:%s|%s)" % (re.escape(NAME), re.escape(LEGACY_NAME))  # 新名字和旧名字的标记都认
SKIP_MARK = re.compile(r"(?m)^\s*(?:<!--\s*|#\s*|//\s*)?" + MARK_NAMES + r":\s*skip\s+([A-Z][0-9A-Z]*(?:[\s,\uff0c\u3001]+[A-Z][0-9A-Z]*)*)")
LEGACY_OFF_MARK = LEGACY_NAME + ": off"  # 旧的整篇跳过标记，照样认
# 按块判新旧的提醒：改了那一块才算新；其余按「这一节有没有」判
BLOCK_CODES = ("T1", "L1", "L2", "P1", "K1")


@dataclass(frozen=True)
class Finding:
    code: str
    level: str  # warn / info
    line: int
    msg: str
    brief: str = ""
    items: tuple = ()  # 每个出问题的块的全文；hook 用它判这条提醒是不是这次改动新出现的


@dataclass(frozen=True)
class SectionReport:
    title: str
    line: int
    stats: tuple  # ((键, 值), ...)
    findings: tuple


@dataclass(frozen=True)
class Report:
    path: str
    fmt: str
    sections: tuple = ()
    skipped: str = ""
    off: tuple = ()  # 按标记或配置关掉的检查代码

    def count(self, level):
        return sum(1 for s in self.sections for f in s.findings if f.level == level)


class _Ctx:
    """把配置编译一次，供各项检查共用；建好后不再改。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.t = cfg["thresholds"]
        self.r = cfg["refs"]
        self.en = cfg.get("en_word_factor", 1.3)
        self.why = [w.lower() for w in cfg["why_labels"]]
        self.axioms = sorted((a.lower() for a in cfg["axioms"]), key=len, reverse=True)
        self.more = [m.lower() for m in cfg["more_labels"]]
        self.meta = re.compile(cfg["meta_line"])
        self.words = [(k, v, [re.compile(p) for p in v["patterns"]]) for k, v in sorted(cfg["weak_words"].items())]

    def u(self, text):
        return count_units(text, self.en)


def _n(x):
    return int(round(x))


def _examples(c, pairs):
    return " ".join("L%d「%s」" % (ln, short(t)) for ln, t in pairs[: c.t["max_examples"]])


def _label(block, labels):
    """块是否以点题词开头（段落须紧跟冒号；小标题可单独成行）。返回 (词, 冒号后的文字)。"""
    t = LEAD_NOISE.sub("", block.text).lower()
    for lab in labels:
        if not t.startswith(lab):
            continue
        rest = t[len(lab):].lstrip()
        if rest[:1] in (":", "\uff1a"):
            return lab, rest[1:].strip()
        if not rest or (block.kind in ("h2", "h3") and len(rest) <= 4):
            return lab, ""
    return None, ""


def _norm(text):
    return NORM.sub("", text).lower()


# ---------- 标题 ----------

def _pick_title(c, sec, doc, single):
    for b in sec:
        if b.kind == "h1":
            return b
        if b.kind in READ:
            break
    if doc.fmt == "html" and single and doc.html_title and c.u(doc.html_title) <= c.t.get("html_title_max", 80):
        return Block("h1", doc.html_title, doc.html_title, 1)
    for b in sec:
        if b.kind in ("ui", "fold", "hr"):
            continue
        if b.kind in ("h2", "h3"):
            return b
        if b.kind in ("para", "quote") and c.u(b.mtext) <= 30 and not b.text.endswith(("\u3002", "\uff01", "\uff1f", "!", "?")):
            return b
        return None
    return None


def _check_title(c, title):
    if title is None:
        return [Finding("T0", "info", 1, "没有标题：先写一个说结果的标题，%d 字左右（%s）" % (c.t["title_target"], c.r["title"]), "无标题")], 0
    measure = TITLE_NOISE.sub("", title.mtext)
    n = c.u(measure)
    out = []
    if _n(n) > c.t["title_warn"]:
        out.append(Finding("T1", "warn", title.line, "标题 %d 字 > %d：压到 %d 字左右，只说结果（书：不超过 6 个英文词；%s）"
                           % (_n(n), c.t["title_warn"], c.t["title_target"], c.r["title"]), "标题%d字" % _n(n), (title.text,)))
    vt = c.cfg["vague_title"]
    clean = LEAD_NOISE.sub("", measure).strip().rstrip("\uff1a:\u3002 ")
    hit = next((w for w in vt["starts"] if clean.startswith(w)), None) or next((w for w in vt["ends"] if clean.endswith(w)), None)
    if hit:
        out.append(Finding("T2", "info", title.line, "标题用了「%s」这类空词：直接写结果（%s）" % (hit, c.r["title_vague"]), "标题空词"))
    return out, n


# ---------- 导言 ----------

def _is_meta(c, b):
    """版本、日期、出处这类说明行不算导言。"""
    rest = c.u(TITLE_NOISE.sub("", b.mtext))
    return bool(c.meta.match(b.text)) or rest == 0 or (bool(TITLE_NOISE.search(b.mtext)) and rest <= 6)


def _first_content(c, body):
    for b in body:
        if b.kind in ("fold", "hr"):
            continue
        if b.kind in ("para", "quote") and _is_meta(c, b):
            continue
        return b
    return None


def _check_lede(c, title, body):
    b = _first_content(c, body)
    if b is None or b.kind not in ("para", "quote") or _label(b, c.axioms)[0]:
        what = "点题词" if b is not None and b.kind in ("para", "quote") else KIND_NAME.get(getattr(b, "kind", ""), "空白")
        line = b.line if b is not None else (title.line if title else 1)
        return [Finding("L0", "warn", line, "标题后没有一句导言（先出现的是%s）：补一句读者最该知道的新消息（%s）"
                        % (what, c.r["lede"]), "缺导言")], None, ""
    sents = split_sentences(b.mtext) or [b.mtext]
    first = sents[0]
    n = c.u(first)
    out = []
    if len(sents) > 1:
        out.append(Finding("L1", "warn", b.line, "导言 %d 句：只留 1 句，其余挪到后面（p95）" % len(sents), "导言%d句" % len(sents), (b.text,)))
    if _n(n) > c.t["lede_warn"]:
        out.append(Finding("L2", "warn", b.line, "导言第一句 %d 字 > %d：压到 20–25 字（书：十几个英文词；p66）"
                           % (_n(n), c.t["lede_warn"]), "导言%d字" % _n(n), (b.text,)))
    out += _lede_style(c, title, b, first)
    return out, b, "%d 句 %d 字" % (len(sents), _n(n))


def _lede_style(c, title, b, first):
    out = []
    if first.rstrip().endswith(("\uff1f", "?")):
        out.append(Finding("Q1", "info", b.line, "导言是问句：改成陈述句或数字（%s）" % c.r["lede_question"], "导言问句"))
    lead = LEAD_NOISE.sub("", b.text)
    opener = next((o for o in c.cfg["openers"] if lead.startswith(o)), None)
    if opener:
        out.append(Finding("O1", "info", b.line, "开头客套「%s」：直接说事（%s）" % (opener, c.r["opener"]), "客套开头"))
    tn = _norm(title.text) if title is not None else ""
    if len(tn) >= 4 and _norm(b.text).startswith(tn):
        out.append(Finding("D1", "info", b.line, "导言重复了标题：导言要给新信息（%s）" % c.r["lede_repeat"], "导言重复标题"))
    return out


# ---------- 为什么重要 ----------

def _next_text(body, i):
    for b in body[i + 1:]:
        if b.kind in PROSE:
            return b.mtext
    return ""


def _check_why(c, body, total, line):
    if total < c.t["why_min_total"]:
        return [], "—"
    seen = 0.0
    for i, b in enumerate(body):
        if b.kind not in READ:
            continue
        lab, rest = _label(b, c.why)
        if lab is None and any(w in b.text.lower() for w in c.why):
            lab, rest = "inline", ""
        if lab:
            k = len(split_sentences(rest or _next_text(body, i)))
            if k > c.t["why_max_sentences"]:
                return [Finding("W2", "info", b.line, "「为什么重要」后写了 %d 句：留 1–2 句（p103）" % k, "为什么重要%d句" % k)], "✓"
            return [], "✓"
        seen += c.u(b.mtext)
        if seen > c.t["why_window"]:
            break
    return [Finding("W1", "warn", line, "前 %d 字里没有「为什么重要：」：导言后加粗体点题词，再写 1 句它会改变什么（%s）"
                    % (c.t["why_window"], c.r["why"]), "缺为什么重要")], "✗"


# ---------- 核心长度 ----------

def _check_core(c, body, line):
    n, boundary = 0.0, False
    for b in body:
        if b.kind in BOUNDARY or (b.kind in PROSE and _label(b, c.more)[0]):
            boundary = True
            break
        if b.kind in ("para", "quote", "bullet", "table"):
            n += c.u(b.mtext)
    if _n(n) <= c.t["core_warn"]:
        return [], n
    where = "第一个小标题前" if boundary else "全文没有小标题或折叠层"
    return [Finding("C1", "warn", line, "核心 %d 字 > %d（%s）：第一屏只留标题、导言、为什么重要和几条要点，细节挪到小标题或「了解更多」下（书：200 个英文词；%s）"
                    % (_n(n), c.t["core_warn"], where, c.r["core"]), "核心%d字" % _n(n))], n


# ---------- 段落、句子、用词 ----------

def _check_paras(c, body):
    long_paras, long_sents = [], []
    for b in body:
        if b.kind not in PROSE:
            continue
        sents = split_sentences(b.mtext)
        if len(sents) > c.t["para_sentences_warn"] or c.u(b.mtext) > c.t["para_units_warn"]:
            long_paras.append((b.line, b.text))
        long_sents += [(b.line, s) for s in sents if c.u(s) > c.t["sentence_info"]]
    out = []
    if long_paras:
        out.append(Finding("P1", "warn", long_paras[0][0], "长段 ×%d（超过 %d 句或 %d 字）：每段 2–3 句，三项以上拆成条目（%s）：%s"
                           % (len(long_paras), c.t["para_sentences_warn"], c.t["para_units_warn"], c.r["para"], _examples(c, long_paras)),
                           "长段×%d" % len(long_paras), tuple(t for _, t in long_paras)))
    if long_sents:
        out.append(Finding("S1", "info", long_sents[0][0], "长句 ×%d（超过 %d 字，%s）：拆成两句：%s"
                           % (len(long_sents), c.t["sentence_info"], c.r["sentence"], _examples(c, long_sents)), "长句×%d" % len(long_sents)))
    return out


def _check_words(c, body):
    out = []
    for code, spec, pats in c.words:
        hits, blocks = [], []
        for b in body:
            if b.kind not in ("para", "bullet", "h2", "h3"):
                continue
            text = QUOTED.sub("", b.mtext)  # 行内代码、网址已换成占位符，里面的词不算
            found = [(b.line, text[max(0, m.start() - 4): m.end() + 8]) for p in pats for m in p.finditer(text)]
            if found:
                hits += found
                blocks.append(b.text)
        if hits:
            brief = "%s×%d" % (spec.get("brief") or spec["label"], len(hits))
            out.append(Finding(code, spec["level"], hits[0][0], "%s ×%d：%s（%s）：%s"
                               % (spec["label"], len(hits), spec["fix"], spec["ref"], _examples(c, hits)), brief, tuple(blocks)))
    return out


# ---------- 版面 ----------

def _check_layout(c, body, total, fmt):
    out = []
    line = body[0].line if body else 1
    read = [b for b in body if b.kind in READ]
    bold = sum(b.bold_units for b in read)
    if total >= c.t["no_bold_min_total"] and bold == 0 and fmt != "txt":
        out.append(Finding("B0", "info", line, "全文没有粗体：给点题词、关键数字、名字加粗（%s）" % c.r["bold"], "无粗体"))
    elif total and bold / total > c.t["bold_ratio_info"]:
        out.append(Finding("B1", "info", line, "粗体占 %d%%：只粗关键数字、名字和点题词（%s）" % (_n(100 * bold / total), c.r["bold"]), "粗体过多"))
    emo = sum(count_emoji(b.text) for b in read)
    if emo >= 3 and total and emo * 100.0 / total > c.t["emoji_per_100_info"]:
        out.append(Finding("E1", "info", line, "表情符号 %d 个：少用，一个符号固定代表一类主题（%s）" % (emo, c.r["emoji"]), "表情多"))
    if _n(total) > c.t["total_info"]:
        out.append(Finding("N1", "info", line, "这一节 %d 字 > %d：删，或拆成几篇（书：电子报整篇不超过 1,200 个英文词；%s）"
                           % (_n(total), c.t["total_info"], c.r["total"]), "全文%d字" % _n(total)))
    has_axiom = any(_label(b, c.axioms)[0] for b in read)
    has_heads = any(b.kind in ("h2", "h3") for b in read)
    if total >= c.t["axiom_min_total"] and not has_axiom and not has_heads:
        out.append(Finding("A1", "info", line, "长文没有点题词或小标题：用「为什么重要：」「下一步：」「结论：」「关键数据：」引出后文（%s）"
                           % c.r["axioms"], "无点题词"))
    k = c.t["enum_min_items"]
    enums = [(b.line, b.text) for b in body if b.kind == "para"
             and (b.text.count("\uff1b") + 1 >= k or len(ENUM_MARK.findall(b.text)) >= k)]
    if enums:
        out.append(Finding("R1", "info", enums[0][0], "段内并列 %d 项以上 ×%d：拆成条目（%s）：%s"
                           % (k, len(enums), c.r["enum"], _examples(c, enums)), "段内并列×%d" % len(enums)))
    return out


# ---------- 汇总 ----------

def _section(c, sec, doc, single):
    title = _pick_title(c, sec, doc, single)
    idx = next((i + 1 for i, b in enumerate(sec) if b is title), 0)
    body = [b for b in sec[idx:] if b.kind != "ui"]
    total = sum(c.u(b.mtext) for b in body if b.kind in READ)
    findings, tn = _check_title(c, title)
    stats = [("标题", _n(tn)), ("全文", _n(total))]
    if total >= c.t["min_section_units"]:
        lf, lede, lede_desc = _check_lede(c, title, body)
        line = lede.line if lede is not None else (title.line if title is not None else 1)
        wf, why = _check_why(c, body, total, line)
        cf, core = _check_core(c, body, line)
        findings += lf + wf + cf + _check_paras(c, body) + _check_words(c, body) + _check_layout(c, body, total, doc.fmt)
        stats = [("标题", _n(tn)), ("导言", lede_desc or "缺"), ("为什么重要", why), ("核心", _n(core)), ("全文", _n(total))]
    findings.sort(key=lambda f: (f.level != "warn", f.line, f.code))
    return SectionReport(title.text if title is not None else "", title.line if title is not None else 1, tuple(stats), tuple(findings))


def _skip_reason(c, doc):
    if visible_chars(doc) < c.cfg["min_visible_chars"]:
        return "字太少"
    if _han_share(doc, c.cfg["en_word_factor"]) < c.cfg["min_han_share"]:
        return "非中文为主"
    read = sum(c.u(b.mtext) for b in doc.blocks if b.kind in READ)
    table = sum(c.u(b.mtext) for b in doc.blocks if b.kind == "table")
    if read and table / read > c.cfg["data_ratio_skip"]:
        return "以数据表为主"
    if doc.fmt == "html" and _number_share(doc) >= c.cfg["html_number_skip"]:
        return "数字为主的网页看板"
    return ""


def _han_share(doc, en_factor):
    """汉字占正文的比例；英文词按 en_factor 个字折算，数字不算。"""
    text = " ".join(b.mtext for b in doc.blocks if b.kind in READ)
    han = len(HAN_RE.findall(text))
    return han / max(1.0, han + en_factor * len(EN_WORD_RE.findall(text)))


def _number_share(doc):
    text = " ".join(b.mtext for b in doc.blocks if b.kind in READ)
    nums = len(NUM_RE.findall(text))
    return nums / max(1, nums + len(HAN_RE.findall(text)))


def _doc_sections(c, doc):
    secs = split_sections(doc)
    out = []
    for sec in secs:
        has_h1 = any(b.kind == "h1" for b in sec)
        if not has_h1 and len(secs) > 1 and sum(c.u(b.mtext) for b in sec if b.kind in READ) < c.t["min_section_units"]:
            continue
        out.append(_section(c, sec, doc, len(secs) == 1))
    return out


def _msg_section(c, block):
    """代码框里的消息稿当一篇独立短文检查；行号换回原文件的行号。"""
    sub = parse_text(block.text, "md")
    if visible_chars(sub) < c.cfg["min_visible_chars"]:
        return None
    shift = block.line - 1
    moved = tuple(replace(b, line=b.line + shift) for b in sub.blocks)
    rep = _section(c, moved, Doc("md", moved), True)
    return replace(rep, title="［消息稿］" + rep.title)


def analyze_doc(doc, cfg, path="", off=()):
    c = _Ctx(cfg)
    msgs = [r for r in (_msg_section(c, b) for b in doc.blocks if b.kind == "msg") if r is not None]
    skip = _skip_reason(c, doc)
    if skip and not msgs:
        return Report(path, doc.fmt, (), skip)
    body = [] if skip else _doc_sections(c, doc)
    off = tuple(sorted(set(off)))
    secs = tuple(replace(s, findings=tuple(f for f in s.findings if f.code not in off)) for s in body + msgs)
    return Report(path, doc.fmt, secs, "", off)


def off_codes(path, cfg, head=""):
    """这个文件要关掉的检查：文件里的 skip 标记 + 配置 rule_off 里路径命中的条目。"""
    codes = set()
    for m in SKIP_MARK.finditer(head):
        codes |= set(re.findall(r"[A-Z][0-9A-Z]*", m.group(1)))
    for rule in cfg.get("rule_off") or []:
        if not isinstance(rule, dict):
            continue
        rx = safe_compile(rule.get("path") or "")
        if rx is not None and rule.get("path") and rx.search(path):
            codes |= {str(x) for x in rule.get("codes") or []}
    return codes


def optout_markers(cfg):
    """整篇跳过的标记：配置里的 optout_markers（旧配置的 optout_marker 也收）+ 旧标记。"""
    marks = [m for m in cfg.get("optout_markers") or [] if isinstance(m, str) and m]
    if isinstance(cfg.get("optout_marker"), str) and cfg["optout_marker"]:
        marks.append(cfg["optout_marker"])
    return marks + [LEGACY_OFF_MARK]


def analyze_file(path, cfg):
    with open(path, "rb") as fh:
        head = fh.read(4096).decode("utf-8", "replace")
    for mark in optout_markers(cfg):
        if re.search(r"(?m)^\s*(?:<!--\s*|#\s*|//\s*)?" + re.escape(mark), head):
            return Report(path, "", (), "文件里写了 %s" % mark)
    return analyze_doc(parse_file(path), cfg, path, off_codes(path, cfg, head))


def format_text(rep):
    lines = ["\u2550 %s" % rep.path]
    if rep.skipped:
        return "\n".join(lines + ["  跳过：%s" % rep.skipped])
    for i, s in enumerate(rep.sections, 1):
        stats = " · ".join("%s %s" % kv for kv in s.stats)
        lines.append("  §%d「%s」 %s" % (i, short(s.title, 24), stats))
        lines += ["    %s L%-4d %s %s" % ("\u26a0" if f.level == "warn" else "\u00b7", f.line, f.code, f.msg) for f in s.findings]
    lines.append("  合计：提醒 %d · 建议 %d" % (rep.count("warn"), rep.count("info")))
    if rep.off:
        lines.append("  已关掉：%s" % " ".join(rep.off))
    return "\n".join(lines)


def summary_line(rep):
    """一行摘要，给 hook 用；没有 ⚠ 提醒时返回空串。"""
    if rep.skipped:
        return ""
    secs = [s for s in rep.sections if any(f.level == "warn" for f in s.findings)]
    if not secs:
        return ""
    infos = rep.count("info")
    tail = "（另有建议 %d 条）" % infos if infos else ""
    if len(rep.sections) == 1:
        return "\u26a0 " + " · ".join(f.brief for f in secs[0].findings if f.level == "warn") + tail
    counts = {}
    for s in secs:
        for code in sorted({f.code for f in s.findings if f.level == "warn"}):
            counts[code] = counts.get(code, 0) + 1
    parts = ["%s×%d" % (CODE_NAME.get(k, k), v) for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]
    return "\u26a0 %d 节里 %d 节有提醒：%s%s" % (len(rep.sections), len(secs), " · ".join(parts), tail)


def _h(text):
    return hashlib.sha1(_norm(text).encode("utf-8")).hexdigest()[:16]


def warn_sigs(rep):
    """每条 ⚠ 的每个实例给一个指纹：{指纹: 代码}。

    T1 L1 L2 P1 K1 按出问题那一块的文字算（改了那块才变）；L0 W1 C1 按「哪一节缺了什么」算。
    行号不进指纹：追加内容后行号会整体后移，按行号比会把旧问题当新问题。
    """
    out = {}
    for s in rep.sections:
        sec = _norm(s.title)[:40] or "§"
        for f in s.findings:
            if f.level != "warn":
                continue
            if f.code in BLOCK_CODES and f.items:
                for t in f.items:
                    out["%s|%s" % (f.code, _h(t))] = f.code
            else:
                out["%s|%s" % (f.code, sec)] = f.code
    return out


def delta_line(rep, base):
    """只说这次新出现的 ⚠；base 是改动前的指纹集合，None 表示没有改动前的记录（全算新的）。

    返回 (摘要，当前指纹列表)；没有新 ⚠ 时摘要为空串。
    """
    cur = warn_sigs(rep)
    if base is None:
        return summary_line(rep), sorted(cur)
    new = [code for sig, code in cur.items() if sig not in base]
    if not new:
        return "", sorted(cur)
    counts = {}
    for code in new:
        counts[code] = counts.get(code, 0) + 1
    parts = ["%s×%d" % (CODE_NAME.get(k, k), v) for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    old = len(cur) - len(new)
    tail = "（改动前就有的 %d 处不算）" % old if old else ""
    return "\u26a0 这次新出现：" + " · ".join(parts) + tail, sorted(cur)


def report_dict(rep):
    return {
        "path": rep.path, "fmt": rep.fmt, "skipped": rep.skipped, "off": list(rep.off),
        "warn": rep.count("warn"), "info": rep.count("info"),
        "sections": [{"title": s.title, "line": s.line, "stats": dict(s.stats),
                      "findings": [f.__dict__ for f in s.findings]} for s in rep.sections],
    }
