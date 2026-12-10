"""给人的回复：发出去之前按《聪明简洁的沟通》查几条能机械判断的毛病；另读会话记录取出这条回复。

[INPUT]: lib.parse.parse_text；lib.units；config.json 的 reply_* 键；会话记录（transcript，JSONL）的末尾
[OUTPUT]: measure_reply(text, cfg) 量；findings_from(量的结果, cfg) 和 reply_findings(text, cfg) → (跳过原因, [(代码, 一句话)])；
          total_mode(cfg)、decide(提醒, 模式) → (block / carry / pass, 要列的提醒)：H3 单独命中时带到下一轮；
          human_session() 看是不是有人在看的会话；is_agent_prompt(prompt, cfg)；
          read_tail(path, max_bytes)、entries_reversed(lines)、final_reply(行的倒序迭代器) → (回复文字, 这一轮从哪来)
[POS]: lib 的回复检查层，被 hooks/sb_hook.py 的 prompt、stop 两种模式调用；不读写状态
[PROTOCOL]: 变更时更新此头部，然后检查 README.md

查哪几条（阈值都在 config.json）；H3 单独命中时默认不拦，记下来在下一次提交时提醒（reply_total_mode = carry）：
  H1 开头第一段太长（第一个段落、列表项或引用）
  H2 有一段正文太长（只算段落；列表、表格、代码、引用不算）
  H3 全文太长（不计代码块、表格）
  H4 开场客套、结尾客套（词表在 config.json 的 reply_openers、reply_closers）
不查：短回复（不到 reply_min_chars 字）、英文为主的、主要是代码的。字数口径同 references/units-and-gaps.md。

「这条回复」指本轮最后一条助手消息：会话记录里最后一行 user（含工具结果）之后、助手写的 text 块；
不算工具调用、思考和工具结果，也不算这一轮前面夹在工具调用之间的旁白。
「这一轮从哪来」看开启这一轮的那行 user 的 turnOrigin（human、peer、scheduled、task_notification 等）；
旧版会话记录没有这个字段时算 human；中途排队进来的人的消息（queued_command）也算 human。
"""
import json
import os
import re

from .parse import parse_text
from .units import EN_WORD_RE, HAN_RE, units

H_CODES = {"H1": "开头长", "H2": "长段", "H3": "太长", "H4": "客套"}
VISIBLE = ("h1", "h2", "h3", "para", "bullet", "quote")
LEADS = ("para", "bullet", "quote")
FENCE_RE = re.compile(r"(?ms)^[ \t]*(```|~~~)[^\n]*\n.*?(?:^[ \t]*\1[ \t]*$|\Z)")
LEAD_NOISE = re.compile(r"^[\s>*_#`\-–—•·:：,，.。!！]+")
WS = re.compile(r"\s+")
KEEP_RE = re.compile(r'"type"\s*:\s*"(?:user|assistant|attachment)"')
STOP_FEEDBACK = "Stop hook feedback"


def _n(x):
    return int(round(x))


def human_session(environ=None):
    """有人在看的会话才查：CLAUDE_CODE_SESSION_ATTENDED=0 不查；没有这个变量而入口以 sdk 开头（claude -p、SDK）不查。"""
    e = os.environ if environ is None else environ
    att = e.get("CLAUDE_CODE_SESSION_ATTENDED")
    if att == "0":
        return False
    if not att and (e.get("CLAUDE_CODE_ENTRYPOINT") or "").startswith("sdk"):
        return False
    return True


def _rx_list(patterns, flags=re.I):
    out = []
    for p in patterns or []:
        try:
            out.append(re.compile(p, flags))
        except (re.error, TypeError):
            continue
    return out


def is_agent_prompt(prompt, cfg):
    """这次提交是不是别的会话、后台任务、定时任务发来的（按 reply_agent_prompt_markers）。"""
    head = (prompt or "")[:400]
    return any(rx.search(head) for rx in _rx_list(cfg.get("reply_agent_prompt_markers"), 0))


# ---------- 查一条回复 ----------

def _code_chars(text):
    return sum(len(WS.sub("", m.group(0))) for m in FENCE_RE.finditer(text))


def _strip_lead(text):
    return LEAD_NOISE.sub("", text or "")


def measure_reply(text, cfg):
    """量一条回复：返回 dict（skip 跳过原因；total 全文字数；lead 开头一段字数；
    paras [(第几段, 字数, 是不是开头那一块)]；pleas [客套片段]）。长度阈值不在这里用：标定和检查共用这一份量法。"""
    text = text or ""
    m = {"skip": "", "total": 0.0, "lead": 0.0, "paras": [], "pleas": []}
    if not text.strip():
        m["skip"] = "空"
        return m
    en = cfg.get("en_word_factor", 1.3)
    doc = parse_text(text, "md")
    vis = [b for b in doc.blocks if b.kind in VISIBLE]
    m["total"] = total = sum(units(b.mtext, en) for b in vis)
    if total < cfg.get("reply_min_chars", 200):
        m["skip"] = "短"
        return m
    joined = " ".join(b.mtext for b in vis)
    han = len(HAN_RE.findall(joined))
    if han / max(1.0, han + en * len(EN_WORD_RE.findall(joined))) < cfg.get("min_han_share", 0.5):
        m["skip"] = "英文为主"
        return m
    code = _code_chars(text)
    prose = sum(len(WS.sub("", b.text)) for b in vis)
    if code and code / float(code + prose) >= cfg.get("reply_code_share", 0.5):
        m["skip"] = "代码为主"
        return m
    lead = next((b for b in doc.blocks if b.kind in LEADS), None)
    m["lead"] = units(lead.mtext, en) if lead is not None else 0.0
    k = 0
    for b in doc.blocks:
        if b.kind == "para":
            k += 1
            m["paras"].append((k, units(b.mtext, en), b is lead))
    m["pleas"] = _pleasantries(vis, cfg)
    return m


def reply_findings(text, cfg):
    """返回 (跳过原因, [(代码, 一句话)])；跳过原因非空时不查。"""
    return findings_from(measure_reply(text, cfg), cfg)


def findings_from(m, cfg):
    """按阈值把 measure_reply 的结果变成提醒。"""
    if m["skip"]:
        return m["skip"], []
    lead_max, para_max, total_max = cfg.get("reply_lead_max", 80), cfg.get("reply_para_max", 150), cfg.get("reply_total_max", 600)
    out = []
    lead_hit = _n(m["lead"]) > lead_max
    if lead_hit:
        out.append(("H1", "开头 %d 字 > %d：开头先用一句话说结果" % (_n(m["lead"]), lead_max)))
    for k, n, is_lead in m["paras"]:
        if _n(n) > para_max and not (lead_hit and is_lead):
            out.append(("H2", "第 %d 段 %d 字 > %d：拆成短条目" % (k, _n(n), para_max)))
            break  # 只报第一段，免得提醒比回复还长
    if _n(m["total"]) > total_max:
        out.append(("H3", "全文 %d 字 > %d：太长，只留他要的，其余放进文件、给路径" % (_n(m["total"]), total_max)))
    if m["pleas"]:
        out.append(("H4", "%s：删掉开场白、客套结尾" % "、".join(m["pleas"])))
    return "", out


TOTAL_MODES = ("carry", "block", "off")


def total_mode(cfg):
    """reply_total_mode：carry（默认，H3 单独命中时带到下一轮）| block（和别的条一样拦）| off（不查 H3）。"""
    val = cfg.get("reply_total_mode", "carry")
    if val is False:
        return "off"
    val = str(val).strip().lower()
    return val if val in TOTAL_MODES else "carry"


def decide(finds, mode):
    """按 H3 的模式定这条回复怎么办：返回 (block / carry / pass, 要列出来的提醒)。

    H1、H2、H4 有一条就 block，H3 也命中时一起列；只有 H3 时 carry 模式带到下一轮、block 模式照样拦。
    """
    if mode == "off":
        finds = [f for f in finds if f[0] != "H3"]
    if not finds:
        return "pass", []
    if mode == "carry" and all(f[0] == "H3" for f in finds):
        return "carry", finds
    return "block", finds


def _pleasantries(vis, cfg):
    if not vis:
        return []
    hits = []
    first = _strip_lead(vis[0].text)
    for rx in _rx_list(cfg.get("reply_openers")):
        m = rx.match(first)
        if m:
            hits.append("开头「%s」" % m.group(0).strip(" ，,。.!！"))
            break
    last = vis[-1].text.strip()
    tail = last[-60:]
    for rx in _rx_list(cfg.get("reply_closers")):
        m = rx.search(tail)
        if m:
            hits.append("结尾「%s」" % m.group(0).strip(" ，,。.!！"))
            break
    return hits


# ---------- 从会话记录里取这条回复 ----------

def read_tail(path, max_bytes):
    """读会话记录的最后 max_bytes 字节，按行切开；第一行若被截断就丢掉。"""
    size = os.path.getsize(path)
    start = max(0, size - max_bytes)
    with open(path, "rb") as fh:
        fh.seek(start)
        data = fh.read()
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]
    return [ln.decode("utf-8", "replace") for ln in lines if ln.strip()]


def entries_reversed(lines):
    """倒着读会话记录，只留 user、assistant、attachment 三种行（先按字面筛一遍，再解析 JSON）。"""
    for raw in reversed(lines):
        if not KEEP_RE.search(raw):
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") in ("user", "assistant", "attachment"):
            yield d


def _content(d):
    return (d.get("message") or {}).get("content")


def texts_of(d):
    """一行 assistant 里的 text 块。"""
    c = _content(d)
    if isinstance(c, str):
        return [c]
    if isinstance(c, list):
        return [x.get("text") or "" for x in c if isinstance(x, dict) and x.get("type") == "text"]
    return []


def is_tool_result(d):
    c = _content(d)
    return isinstance(c, list) and bool(c) and all(isinstance(x, dict) and x.get("type") == "tool_result" for x in c)


def _user_text_head(d):
    c = _content(d)
    if isinstance(c, str):
        return c[:200]
    if isinstance(c, list):
        return " ".join((x.get("text") or "")[:200] for x in c if isinstance(x, dict) and x.get("type") == "text")[:200]
    return ""


def origin_of(d):
    """这一行能不能说明本轮从哪来：能就返回 turnOrigin（缺省 human），不能就返回 None，接着往前找。"""
    if d.get("type") == "attachment":
        att = d.get("attachment") or {}
        if att.get("type") != "queued_command":
            return None
        kind = (att.get("origin") or {}).get("kind")
        if kind:
            return kind
        return "human" if att.get("humanTurn") else None
    if d.get("type") != "user" or is_tool_result(d):
        return None
    if _user_text_head(d).lstrip().startswith(STOP_FEEDBACK):
        return None
    origin = d.get("turnOrigin")
    if isinstance(origin, str) and origin:
        return origin
    if d.get("isMeta"):
        return None
    return "human"


def final_reply(rev):
    """rev：会话记录行的倒序迭代器（entries_reversed 的输出）。返回 (这条回复, 这一轮从哪来)；找不到来处时第二项为空串。"""
    parts = []
    in_text = True
    queued = ""  # 这条回复写出来之前、人中途排队进来的消息：回复也是给他的
    for d in rev:
        if d.get("isSidechain"):
            continue
        if in_text:
            if d.get("type") == "assistant":
                parts[:0] = [t for t in texts_of(d) if t.strip()]
                continue
            if d.get("type") != "user":
                if parts and origin_of(d) == "human":
                    queued = "human"
                continue
            in_text = False
        origin = origin_of(d)
        if origin:
            return "\n\n".join(parts), queued or origin
    return "\n\n".join(parts), queued
