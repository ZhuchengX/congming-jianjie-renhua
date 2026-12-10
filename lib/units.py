"""字数单位与断句。

[INPUT]: 只用标准库 re
[OUTPUT]: units() 数字数；split_sentences() 断句；count_emoji() 数表情符号；short() 取引用片段；PLACEHOLDER
[POS]: lib 的最底层，被 parse.py 与 rules.py 调用
[PROTOCOL]: 变更时更新此头部，然后检查 README.md

计数口径（与 references/units-and-gaps.md 一致）：
  汉字记 1，数字串记 1，PLACEHOLDER（行内代码、网址的占位）记 1，标点不计；
  英文词记 en_factor 个汉字（默认 1.3：按本书中译本 11 章的章首字数估算，见 references/units-and-gaps.md）。
"""
import re

PLACEHOLDER = "▪"
DEFAULT_EN_FACTOR = 1.3

HAN_RE = re.compile("[㐀-䶿一-鿿豈-﫿]")
EN_WORD_RE = re.compile(r"[A-Za-z]+(?:['\-][A-Za-z]+)*")
NUM_RE = re.compile(r"\d+(?:[.,:/]\d+)*%?")
EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U0001F000-\U0001F2FF☀-➿⬀-⯿⌀-⏿]"
)
SENT_END = "。！？!?"
CLOSERS = "」』”’）)\\]"
# 一个句子：到 。！？!? 为止，句末可带右引号或右括号
ZH_SENT_RE = re.compile("[^" + SENT_END + "]+(?:[" + SENT_END + "]+[" + CLOSERS + "]*|$)")
EN_SPLIT_RE = re.compile(r"(?<=[a-z0-9)][.])\s+(?=[A-Z\"])")
WS_RE = re.compile(r"\s+")


def units(text, en_factor=DEFAULT_EN_FACTOR):
    """返回字数（float）。"""
    if not text:
        return 0.0
    return (
        len(HAN_RE.findall(text))
        + en_factor * len(EN_WORD_RE.findall(text))
        + len(NUM_RE.findall(text))
        + text.count(PLACEHOLDER)
    )


def split_sentences(text):
    """按 。！？!? 断句，英文再按「小写. 大写」断句。分号、逗号不断句。"""
    out = []
    for m in ZH_SENT_RE.finditer(text or ""):
        piece = m.group(0).strip()
        if not piece:
            continue
        out.extend(s.strip() for s in EN_SPLIT_RE.split(piece) if s.strip())
    return out


def count_emoji(text):
    return len(EMOJI_RE.findall(text or ""))


def short(text, n=14):
    """取前 n 个字符做引用片段。"""
    text = WS_RE.sub(" ", (text or "").replace(PLACEHOLDER, "…")).strip()
    return text if len(text) <= n else text[:n] + "…"
