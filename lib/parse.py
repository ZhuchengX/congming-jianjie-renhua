"""把 .md / .markdown / .txt / .html / .htm 拆成可检查的块。

[INPUT]: lib.units 的 units() 与 PLACEHOLDER；标准库 html.parser
[OUTPUT]: Block / Doc 数据类；parse_text(text, fmt)、parse_file(path)、split_sections(doc)
[POS]: lib 的解析层：只拆块、记行号与粗体字数，不做判断；rules.py 读它的输出
[PROTOCOL]: 变更时更新此头部，然后检查 README.md

块的种类（kind）：
  h1 h2 h3  标题（h4–h6 记作 h3）
  para      段落（Markdown 一行一块；英文软换行合并成一块）
  bullet    列表项
  table     表格的一行
  quote     引用
  ui        按钮、导航、目录等界面文字（不计入正文）
  fold      <details> 折叠层的起点（折叠里的内容整块不计）
  hr        分隔线
  msg       代码框里的中文消息稿（无语言标记、汉字多、不超过 40 行）；rules.py 把它当一篇独立短文检查

HTML 的网页标题只取第一个 <title>；<svg>/<math> 里的 <title> 是图形的悬停提示，不算。
"""
import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser

from .units import PLACEHOLDER, units

HTML_EXT = (".html", ".htm")


@dataclass(frozen=True)
class Block:
    kind: str
    text: str  # 读者看到的文字
    mtext: str  # 计数用文字：行内代码、网址换成占位符
    line: int  # 源文件行号，从 1 起
    bold_units: float = 0.0

    @property
    def units(self):
        return units(self.mtext)


@dataclass(frozen=True)
class Doc:
    fmt: str  # md / txt / html
    blocks: tuple
    html_title: str = ""


# ---------- Markdown ----------

_FENCE = re.compile(r"^\s*(```|~~~)\s*([\w+-]*)")
_PROSE_FENCE_LANG = ("", "text", "txt", "markdown", "md", "plain", "plaintext")
_TREE = re.compile("[\u2500-\u257f]")
_HAN = re.compile("[\u4e00-\u9fff]")
MSG_MAX_LINES = 40
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)([-*+]|\d+[.)、])\s+(.*)$")
_TABLE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_HR = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_DETAILS_OPEN = re.compile(r"<details\b", re.I)
_DETAILS_CLOSE = re.compile(r"</details\s*>", re.I)

_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_REFLINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_FOOT = re.compile(r"\[\^[^\]]*\]")
_CODE = re.compile(r"(`+)(.+?)\1")
_STRIKE = re.compile(r"~~.+?~~")
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_HTML_BOLD = re.compile(r"<(b|strong)\b[^>]*>(.*?)</\1\s*>", re.I)
_EM = re.compile(r"(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])")
_TAG = re.compile(r"<[^>]+>")
_URL = re.compile(r"https?://[^\s)>\]」』，。]+")
_WS = re.compile(r"\s+")


def _clean(t):
    t = _BOLD.sub(r"\2", t)
    t = _EM.sub(r"\1", t)
    t = _TAG.sub("", t)
    t = html.unescape(t)
    return _WS.sub(" ", t).strip()


def md_inline(s):
    """返回 (显示文字, 计数文字, 粗体字数)。"""
    s = _IMG.sub("", s)
    s = _STRIKE.sub("", s)
    s = _FOOT.sub("", s)
    disp = _CODE.sub(lambda m: m.group(2), s)
    meas = _CODE.sub(PLACEHOLDER, s)
    disp = _REFLINK.sub(r"\1", _LINK.sub(r"\1", disp))
    meas = _URL.sub(PLACEHOLDER, _REFLINK.sub(r"\1", _LINK.sub(r"\1", meas)))
    bold = sum(units(_clean(m.group(2))) for m in _BOLD.finditer(meas))
    bold += sum(units(_clean(m.group(2))) for m in _HTML_BOLD.finditer(meas))
    return _clean(disp), _clean(meas), bold


def _soft_wrap(prev, cur):
    return bool(re.search(r"[A-Za-z,;:]$", prev) and re.match(r"[a-z(]", cur))


def _strip_front_matter(lines):
    if lines and lines[0].strip() == "---":
        for j in range(1, min(len(lines), 300)):
            if lines[j].strip() in ("---", "..."):
                return j + 1
    return 0


def _strip_comment(line, in_comment):
    """去掉 HTML 注释；返回 (剩下的文字, 是否仍在注释里)。"""
    out = ""
    rest = line
    while True:
        if in_comment:
            if "-->" not in rest:
                return out, True
            rest = rest.split("-->", 1)[1]
            in_comment = False
        if "<!--" not in rest:
            return out + rest, False
        before, rest = rest.split("<!--", 1)
        out += before
        in_comment = True


def _is_message(lang, body):
    """代码框是不是一段要发给人的中文消息稿。"""
    text = "".join(body)
    dense = len(_WS.sub("", text))
    return (lang.lower() in _PROSE_FENCE_LANG and 0 < len(body) <= MSG_MAX_LINES and dense
            and len(_HAN.findall(text)) / dense >= 0.3 and not _TREE.search(text))


def _parse_md(text):
    lines = text.split("\n")
    blocks = []
    fence = None  # (起始行号, 语言, [行])
    in_comment = False
    details = 0
    prev_blank = True
    for i in range(_strip_front_matter(lines), len(lines)):
        ln = i + 1
        raw = lines[i]
        if fence is not None:
            if _FENCE.match(raw):
                start, lang, body = fence
                if not details and _is_message(lang, body):
                    msg = "\n".join(body)
                    blocks.append(Block("msg", msg, msg, start + 1))
                fence = None
            else:
                fence[2].append(raw)
            continue
        m = _FENCE.match(raw)
        if m:
            fence, prev_blank = (ln, m.group(2), []), True
            continue
        line, in_comment = _strip_comment(raw, in_comment)
        opens = len(_DETAILS_OPEN.findall(line))
        closes = len(_DETAILS_CLOSE.findall(line))
        if opens or closes:
            if opens and details == 0:
                blocks.append(Block("fold", "", "", ln))
            details = max(0, details + opens - closes)
            prev_blank = True
            continue
        if details or not line.strip():
            prev_blank = prev_blank or not line.strip()
            continue
        last = blocks[-1] if blocks else None
        action, block, prev_blank = _md_line(last, line, ln, prev_blank)
        if action == "add":
            blocks.append(block)
        elif action == "merge":
            blocks[-1] = block
    return blocks


def _md_line(last, line, ln, prev_blank):
    """判断一行属于哪种块；返回 (动作 add/merge/skip, 块, 之后是否算空行)。"""
    m = _HEADING.match(line)
    if m:
        level = len(m.group(1))
        kind = "h1" if level == 1 else ("h2" if level == 2 else "h3")
        disp, meas, bold = md_inline(m.group(2))
        return "add", Block(kind, disp, meas, ln, bold), True
    if _HR.match(line):
        return "add", Block("hr", "", "", ln), True
    if _TABLE.match(line):
        if _TABLE_SEP.match(line):
            return "skip", None, False
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        disp, meas, bold = md_inline(" | ".join(cells))
        return "add", Block("table", disp, meas, ln, bold), False
    m = _BULLET.match(line)
    if m:
        disp, meas, bold = md_inline(m.group(3))
        return ("add" if disp else "skip"), Block("bullet", disp, meas, ln, bold), False
    m = _QUOTE.match(line)
    if m:
        inner = m.group(1)
        mb = _BULLET.match(inner)
        disp, meas, bold = md_inline(mb.group(3) if mb else inner)
        if not disp:
            return "skip", None, True
        return "add", Block("quote", disp, meas, ln, bold), False
    disp, meas, bold = md_inline(line)
    if not disp:
        return "skip", None, prev_blank
    indented = line.startswith(("  ", "\t"))
    joinable = last is not None and not prev_blank
    if joinable and last.kind == "bullet" and indented:
        return "merge", _join(last, disp, meas, bold), False
    if joinable and last.kind == "para" and _soft_wrap(last.text, disp):
        return "merge", _join(last, disp, meas, bold), False
    return "add", Block("para", disp, meas, ln, bold), False


def _join(last, disp, meas, bold):
    return Block(last.kind, last.text + " " + disp, last.mtext + " " + meas, last.line, last.bold_units + bold)


# ---------- HTML ----------

_SKIP = {"script", "style", "noscript", "template", "svg", "math", "pre", "head", "iframe", "object"}
_VOID = {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed", "source", "track", "wbr"}
_UI = {"button", "nav", "select", "option", "summary", "label", "input", "textarea", "menu"}
_UI_WORDS = {"nav", "navbar", "toc", "menu", "btn", "mbtn", "button", "crumb", "crumbs", "breadcrumb",
             "toolbar", "pager", "next", "prev", "tabbar", "tablist", "tabs"}
_PARA = {"p", "div", "section", "article", "main", "header", "footer", "aside", "figure", "figcaption",
         "caption", "form", "dl", "ul", "ol", "center", "address", "body", "html", "fieldset", "legend"}
_FOREIGN = {"svg", "math"}
_HEAD = {"h1": "h1", "h2": "h2", "h3": "h3", "h4": "h3", "h5": "h3", "h6": "h3"}


def _attrs_ui(attrs):
    d = dict(attrs)
    words = set(re.split(r"[\s_-]+", (d.get("class") or "").lower()))
    return d.get("role") in ("button", "navigation", "tab", "menu") or bool(words & _UI_WORDS)


class _HTMLBlocks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self.title = ""
        self._in_title = False
        self._skip = 0
        self._details = 0
        self._stack = []  # [(tag, kind)]
        self._buf = []  # [(text, is_bold)]
        self._buf_line = 0
        self._bold = 0
        self._small_h1 = 0
        self._foreign = 0  # 在 <svg>/<math> 里：其中的 <title> 是悬停提示，不是网页标题
        self._title_done = False

    def _kind(self):
        return self._stack[-1][1] if self._stack else "para"

    def _kind_for(self, tag, attrs):
        parent = self._kind()
        if tag in _HEAD:
            return _HEAD[tag]
        if parent == "ui" or tag in _UI or _attrs_ui(attrs):
            return "ui"
        if tag in ("li", "dt", "dd"):
            return "bullet"
        if tag in ("table", "thead", "tbody", "tfoot", "tr"):
            return "table"
        if tag == "blockquote":
            return "quote"
        if tag in _PARA:
            return "para"
        return None

    def _flush(self):
        if not self._buf:
            return
        kind = self._kind()
        text = "".join(t for t, _ in self._buf)
        bold = units("".join(t for t, b in self._buf if b))
        self._buf = []
        first = True
        for piece in text.split("\n"):
            piece = _WS.sub(" ", piece).strip().strip("|").strip()
            if not piece:
                continue
            meas = _URL.sub(PLACEHOLDER, piece)
            self.blocks.append(Block(kind, piece, meas, self._buf_line, bold if first else 0.0))
            first = False

    def _add(self, text, bold=False):
        if not self._buf and not text.strip():
            return
        if not self._buf:
            self._buf_line = self.getpos()[0]
        self._buf.append((text, bold))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _FOREIGN:
            self._foreign += 1
        if tag == "title":
            self._in_title = not self._foreign and not self._title_done
            return
        if tag in _SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "details":
            self._flush()
            if self._details == 0:
                self.blocks.append(Block("fold", "", "", self.getpos()[0]))
            self._details += 1
            return
        if self._details:
            return
        self._start_visible(tag, attrs)

    def _start_visible(self, tag, attrs):
        if tag == "br":
            if self._buf:
                self._buf.append(("\n", False))
            return
        if tag in ("b", "strong"):
            self._bold += 1
            return
        if tag == "small" and self._kind() == "h1":
            self._small_h1 += 1
            return
        if tag in ("td", "th"):
            if self._buf:
                self._buf.append((" | ", False))
            return
        if tag == "hr":
            self._flush()
            self.blocks.append(Block("hr", "", "", self.getpos()[0]))
            return
        kind = self._kind_for(tag, attrs)
        if kind is None or tag in _VOID:
            return
        self._flush()
        self._stack.append((tag, kind))

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if not self._skip and not self._details and tag in ("br", "hr"):
            self._start_visible(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _FOREIGN:
            self._foreign = max(0, self._foreign - 1)
        if tag == "title":
            if self._in_title and self.title.strip():
                self._title_done = True
            self._in_title = False
            return
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag == "details":
            self._details = max(0, self._details - 1)
            return
        if self._details:
            return
        if tag in ("b", "strong"):
            self._bold = max(0, self._bold - 1)
            return
        if tag == "small" and self._small_h1:
            self._small_h1 -= 1
            return
        for k in range(len(self._stack) - 1, -1, -1):
            if self._stack[k][0] == tag:
                self._flush()
                del self._stack[k:]
                return

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._skip or self._details or self._small_h1:
            return
        self._add(data, self._bold > 0)

    def close(self):
        super().close()
        self._flush()


def _parse_html(text):
    p = _HTMLBlocks()
    p.feed(text)
    p.close()
    return p.blocks, _WS.sub(" ", html.unescape(p.title)).strip()


# ---------- 入口 ----------

def fmt_of(path):
    low = path.lower()
    if low.endswith(HTML_EXT):
        return "html"
    if low.endswith(".txt"):
        return "txt"
    return "md"


def parse_text(text, fmt="md"):
    if fmt == "html":
        blocks, title = _parse_html(text)
        return Doc("html", tuple(blocks), title)
    return Doc(fmt, tuple(_parse_md(text)))


def parse_file(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    return parse_text(text, fmt_of(path))


def split_sections(doc):
    """按 h1 切成几节；只有一个或没有 h1 时整篇是一节。"""
    sections, cur = [], []
    for b in doc.blocks:
        if b.kind == "h1" and cur:
            sections.append(tuple(cur))
            cur = []
        cur.append(b)
    if cur:
        sections.append(tuple(cur))
    return sections


def visible_chars(doc):
    return sum(len(b.text) for b in doc.blocks if b.kind not in ("ui", "fold", "hr"))


