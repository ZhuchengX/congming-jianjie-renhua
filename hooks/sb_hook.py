#!/usr/bin/env python3
"""Claude Code 全局 hook：写完给人读的文字文件、或要把回复发给人时，按《聪明简洁的沟通》检查，并在本轮结束前提醒复核。

[INPUT]: stdin 的 hook JSON；lib.sbconfig、lib.rules、lib.reply；状态文件 <状态目录>/<session_id>.json；改动前快照 <状态目录>/snap/；
         Stop 时读会话记录（transcript_path）的末尾
[OUTPUT]: pre → 不输出；post → PostToolUse 的 additionalContext（最多 10 行）；
          prompt → UserPromptSubmit 的 additionalContext（一句提醒）；
          stop → {"decision":"block","reason":…}（文件复核和回复检查合成一条，每轮最多一次）或 {"systemMessage":…}（reply_check=remind）
[POS]: hooks 的唯一入口；插件装法由 hooks/hooks.json 挂上，install.sh 装法写进 settings.json；
       都挂到 PreToolUse 与 PostToolUse（Write|Edit|MultiEdit|Bash）、UserPromptSubmit 和 Stop；不挂 SubagentStop（子 agent 不查回复）
[PROTOCOL]: 变更时更新此头部，然后检查 README.md

用法：python3 sb_hook.py pre|post|prompt|stop  < hook-json
任何异常都静默退出 0，错误记进 <状态目录>/errors.log，不打断正常工作。
关闭：环境变量 CONGMING_JIANJIE_RENHUA=off，或建空文件 ~/.claude/.congming-jianjie-renhua-off（旧名的环境变量和文件照样认）。
状态目录：默认 ~/.cache/congming-jianjie-renhua（只有旧目录 ~/.cache/smart-brevity 时照样用旧的）；
          环境变量 CONGMING_JIANJIE_RENHUA_STATE_DIR 可改（旧名照样认）。
同一事件挂了两份（settings.json 一份、插件一份）时，第二份直接退出：Claude Code 不替这两处去重。

回复检查（stop、prompt）：只在有人在看的会话里做（CLAUDE_CODE_SESSION_ATTENDED=0 或 sdk 入口不做，见 lib/reply.py）；
  只有 H3（全文太长）时默认不拦，在状态里记 reply_carry，下一次 prompt 带半句提醒后清掉（reply_total_mode）；
  这条回复先取 payload 的 last_assistant_message，没有就读会话记录末尾；stop_hook_active 为真时不查（每轮最多拦一次）；
  每次检查记一行到 <状态目录>/reply.log（只记字数、代码、来源，不记回复原文）。

文件检查三件事怎么做：
  只认本会话写的文件：pre 记下这次 Bash 的开始时间，post 只认这之后改过的文件；
      没装 pre（旧安装）时，只认命令里写明的输出目标（> 文件、tee、cp/mv 的目标、-o）。
  只报这次改动新出现的 ⚠：pre 给要改的文件拍一张「改动前」的提醒指纹，post 和它比；
      每批（两次 Stop 之间）的基线取这一批第一次改动前的样子，Stop 后重置。
  该跳过的不查：config.json / 本地配置 / 项目配置的 exclude；rule_off 关掉部分检查。
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import sys
import time
import traceback

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SKILL_DIR)

from lib.sbconfig import (BAD_PATTERNS, DISPLAY, LEGACY_NAME, NAME, compile_list, config_for, env,  # noqa: E402
                          load_config)

WINDOW = 1800  # 没有开始时间时，只认 30 分钟内改过的输出目标
SLACK = 0.2  # 开始时间往前放宽的秒数（时钟与文件系统的误差）
MAX_DIRS, MAX_ENTRIES, MAX_TOKENS, MAX_OUT_PATHS = 20, 500, 400, 300
MAX_POST_LINES, MAX_STOP_FILES, MAX_PRE_FILES = 10, 8, 5
KEEP_DAYS = 7
DUP_KEEP, DUP_SHORT = 600, 10  # 去重窗口：带 tool_use_id 的调用认 10 分钟，没有的（如 Stop）只认 10 秒
DUP_FIELDS = ("session_id", "hook_event_name", "tool_name", "tool_input", "tool_use_id", "agent_id",
              "stop_hook_active", "transcript_path", "last_assistant_message")
# pre、post 用和 1.0.0 一样的去重字段：旧版挂在 settings.json、新版是插件时照样只查一次。
# prompt、stop 多一个字段：两份 1.1.0 之间照样去重；1.0.0 的 Stop 不会把回复检查吞掉
# （两份 Stop 共用状态文件，谁先跑谁清掉待复核的文件，文件复核不会出两遍）。
DUP_EXTRA = {"prompt": ("prompt",), "stop": ("prompt",)}
MODES = ("pre", "post", "prompt", "stop")
REPLY_OFF = ("off", "0", "false", "no", "none")
REMIND = ("[%s] 这轮最后发给人的那条回复：先说结果，一句导言，「为什么重要」一句，其余短条目；"
          "写给 agent 的消息、任务单、提示词不用。")
CARRY_NOTE = "上一条回复 %d 字，超过 %d：这轮只留他要的，其余放进文件。"
CARRY_KEEP = 86400  # 带到下一轮的提醒，一天没用到就丢
OFF_FILES = ("~/.claude/." + NAME + "-off", "~/.claude/." + LEGACY_NAME + "-off")  # 后一个是旧名，照样认
BASH_KEEP = 86400  # 没等到 post 的开始时间记录，一天后清掉
OUTPUT_DIRS = {"out", "output", "outputs", "dist", "build", "site", "_site", "public", "html", "docs"}
SCRIPT_EXT = (".py", ".sh", ".js", ".mjs", ".cjs", ".ts", ".command", ".rb", ".pl")
WRITE_SIGNAL = re.compile(
    r"(>|\btee\b|\bcp\b|\bmv\b|\brsync\b|\bpython3?\b|\bnode\b|\bdeno\b|\bbun\b|\bnpx\b|\bruby\b|\bperl\b"
    r"|\bpandoc\b|\bsoffice\b|\blibreoffice\b|\bsed\s+-i|\bcat\s*<<|\bagy\b|\bmake\b|\bsh\s|\bbash\s|\bzsh\s"
    r"|\.command\b|\bunzip\b|\btar\b|\bcurl\b[^|;&]*\s-[a-zA-Z]*[oO]\b|\bwget\b)"
)
NOISE = re.compile(r"\d?>&\d|\d?>\s*/dev/null|&>\s*/dev/null")
CD_RE = re.compile(r"(?:^|[;&|]\s*|&&\s*)cd\s+(\"([^\"]+)\"|'([^']+)'|(\S+))")
ABS_PATH = re.compile(r"(/[^\s\"'<>|;`]+?\.(?:md|markdown|txt|html?))(?![\w.])", re.I)
SEGMENT = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")
REDIRECT = re.compile(r"(?<![\d&])>>?\s*(\"[^\"]+\"|'[^']+'|[^\s;&|<>]+)")
TEE = re.compile(r"\btee\s+(?:-[a-z]+\s+)*(\"[^\"]+\"|'[^']+'|[^\s;&|<>]+)")
OUT_FLAG = re.compile(r"(?:\s-o\s*|\s--out(?:put)?[=\s]\s*)(\"[^\"]+\"|'[^']+'|[^\s;&|<>]+)")


def _home_rel(path):
    """家目录下的路径写成 ~/…，给提醒里的命令用；带空格时加引号。"""
    home = os.path.expanduser("~")
    if path.startswith(home + os.sep):
        path = "~" + path[len(home):]
    return '"%s"' % path if " " in path else path


CHECK_CMD = "python3 " + _home_rel(os.path.join(SKILL_DIR, "check.py"))
RULES_PATH = _home_rel(os.path.join(SKILL_DIR, "SKILL.md"))


def state_dir():
    given = env("STATE_DIR")
    if given:
        return os.path.expanduser(given)
    new = os.path.expanduser("~/.cache/" + NAME)
    legacy = os.path.expanduser("~/.cache/" + LEGACY_NAME)  # 旧状态目录：新目录还没有时照样用
    return legacy if not os.path.isdir(new) and os.path.isdir(legacy) else new


def is_off():
    flag = (env() or "").strip().lower()
    return flag in ("off", "0", "false", "no") or any(os.path.exists(os.path.expanduser(p)) for p in OFF_FILES)


def _log(err, trace=True):
    try:
        os.makedirs(state_dir(), exist_ok=True)
        path = os.path.join(state_dir(), "errors.log")
        if os.path.exists(path) and os.path.getsize(path) > 200000:
            os.remove(path)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s %r\n%s" % (time.strftime("%Y-%m-%d %H:%M:%S"), err, traceback.format_exc() + "\n" if trace else ""))
    except OSError:
        pass


def _log_reply(rec):
    """回复检查记一行（不记原文），方便事后看拦了多少、payload 里有没有回复原文、环境变量读没读到。"""
    try:
        os.makedirs(state_dir(), exist_ok=True)
        path = os.path.join(state_dir(), "reply.log")
        if os.path.exists(path) and os.path.getsize(path) > 500000:
            os.replace(path, path + ".1")
        rec = dict(rec, t=time.strftime("%Y-%m-%d %H:%M:%S"))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _log_bad_patterns():
    while BAD_PATTERNS:
        pat, err = BAD_PATTERNS.pop(0)
        _log("配置里的正则或文件写坏了，已跳过：%s（%s）" % (pat, err), trace=False)


@contextlib.contextmanager
def locked_state(session_id):
    d = state_dir()
    os.makedirs(d, exist_ok=True)
    sid = re.sub(r"[^\w.-]", "_", session_id or "nosession")[:100]
    path = os.path.join(d, sid + ".json")
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            state = {}
        if not isinstance(state.get("files"), dict):
            state["files"] = {}
        if not isinstance(state.get("bash"), dict):
            state["bash"] = {}
        if not isinstance(state.get("seen"), dict):
            state["seen"] = {}
        yield state
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
        os.replace(tmp, path)


def call_key(payload):
    """把一次工具调用的 pre 和 post 配成对：有 tool_use_id 用它，没有就用调用内容的哈希。"""
    tid = payload.get("tool_use_id")
    if isinstance(tid, str) and tid:
        return tid
    raw = json.dumps([payload.get("session_id"), payload.get("tool_name"), payload.get("tool_input")],
                     ensure_ascii=False, sort_keys=True, default=str)
    return "h" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def already_ran(mode, payload):
    """同一事件的同一份输入已经处理过（另一份挂法先跑了）时返回 True；否则记下并返回 False。"""
    now = time.time()
    fields = DUP_FIELDS + DUP_EXTRA.get(mode, ())
    raw = json.dumps([mode] + [payload.get(k) for k in fields], ensure_ascii=False, sort_keys=True, default=str)
    key = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
    keep = DUP_KEEP if payload.get("tool_use_id") else DUP_SHORT
    with locked_state(payload.get("session_id")) as state:
        seen = state["seen"]
        for k, rec in list(seen.items()):
            if not (isinstance(rec, list) and len(rec) == 2 and now - rec[0] <= rec[1]):
                del seen[k]
        if key in seen:
            return True
        seen[key] = [now, keep]
    return False


# ---------- 改动前快照（跨会话共用，按路径存） ----------

def _snap_path(path):
    return os.path.join(state_dir(), "snap", hashlib.sha1(path.encode("utf-8")).hexdigest()[:24] + ".json")


def load_snap(path):
    try:
        with open(_snap_path(path), encoding="utf-8") as fh:
            snap = json.load(fh)
        return snap if snap.get("path") == path else None
    except (OSError, ValueError, AttributeError):
        return None


def save_snap(path, mtime, size, sigs):
    sp = _snap_path(path)
    os.makedirs(os.path.dirname(sp), exist_ok=True)
    tmp = "%s.%d.tmp" % (sp, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"path": path, "mtime": mtime, "size": size, "sigs": list(sigs), "ts": time.time()}, fh, ensure_ascii=False)
    os.replace(tmp, sp)


def _file_sigs(path, cfg):
    from lib.rules import analyze_file, warn_sigs  # 只在要算的时候才加载
    return sorted(warn_sigs(analyze_file(path, cfg)))


def ensure_snap(path, cfg):
    """改动前：文件存在就记下它的提醒指纹（和快照一致就不重算）；不存在就记「新文件」。"""
    try:
        st = os.stat(path)
    except OSError:
        save_snap(path, None, 0, [])
        return
    snap = load_snap(path)
    if snap and snap.get("mtime") == st.st_mtime and snap.get("size") == st.st_size:
        return
    save_snap(path, st.st_mtime, st.st_size, _file_sigs(path, cfg))


# ---------- 找候选文件 ----------

def _walk_strings(obj, depth=0):
    if depth > 6:
        return
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for val in obj.values():
            yield from _walk_strings(val, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for val in obj:
            yield from _walk_strings(val, depth + 1)


def _tokens(cmd):
    try:
        toks = shlex.split(cmd, posix=True)
    except ValueError:
        toks = re.split(r"\s+", cmd)
    out = []
    for tok in toks[:MAX_TOKENS]:
        tok = tok.lstrip("<>&|;(").rstrip(";&|)")
        if "=" in tok and not tok.startswith("/"):
            tok = tok.split("=", 1)[1]
        if tok and not tok.startswith("-"):
            out.append(os.path.expanduser(tok))
    return out


def _cd_dirs(cmd, cwd):
    out = []
    for m in CD_RE.finditer(cmd):
        d = os.path.expanduser(m.group(2) or m.group(3) or m.group(4))
        d = d if os.path.isabs(d) else os.path.join(cwd, d)
        if os.path.isdir(d):
            out.append(os.path.normpath(d))
    return out


def _resolve(tok, bases):
    tok = os.path.expanduser(tok.strip("\"'"))
    for p in ([tok] if os.path.isabs(tok) else [os.path.join(b, tok) for b in bases]):
        if os.path.exists(p):
            return os.path.normpath(p)
    return os.path.normpath(tok if os.path.isabs(tok) else os.path.join(bases[-1], tok))


def named_text_files(cmd, cwd, text_ext):
    """命令里点名的、已存在的文字文件（pre 用来拍改动前快照）。"""
    bases = [cwd] + _cd_dirs(cmd, cwd)
    out = []
    for tok in _tokens(cmd):
        if not tok.lower().endswith(text_ext):
            continue
        p = _resolve(tok, bases)
        if os.path.isfile(p) and p not in out:
            out.append(p)
    return out


def write_targets(cmd, cwd, text_ext):
    """命令里写明的输出目标：> 文件、>> 文件、tee 文件、cp/mv/rsync 的最后一个参数、-o 文件。"""
    bases = [cwd] + _cd_dirs(cmd, cwd)
    raw = []
    clean = NOISE.sub(" ", cmd)
    raw += REDIRECT.findall(clean) + TEE.findall(clean) + OUT_FLAG.findall(" " + clean)
    for seg in SEGMENT.split(clean):
        toks = _tokens(seg)
        if len(toks) >= 3 and os.path.basename(toks[0]) in ("cp", "mv", "rsync", "install"):
            raw.append(toks[-1])
    out = set()
    for tok in raw:
        p = _resolve(tok, bases)
        if p.lower().endswith(text_ext):
            out.add(p)
        elif os.path.isdir(p):
            for src in _tokens(clean):
                cand = os.path.join(p, os.path.basename(src))
                if cand.lower().endswith(text_ext) and os.path.isfile(cand):
                    out.add(os.path.normpath(cand))
    return out


def _recent_in(d, lower, text_ext, depth=0):
    found = set()
    try:
        with os.scandir(d) as it:
            for i, entry in enumerate(it):
                if i >= MAX_ENTRIES:
                    break
                try:
                    if entry.is_file() and entry.name.lower().endswith(text_ext):
                        if entry.stat().st_mtime >= lower:
                            found.add(os.path.normpath(entry.path))
                    elif depth == 0 and entry.is_dir() and entry.name.lower() in OUTPUT_DIRS:
                        found |= _recent_in(entry.path, lower, text_ext, 1)
                except OSError:
                    continue
    except OSError:
        pass
    return found


def _bash_scan(cmd, cwd, lower, text_ext):
    """命令里像在写文件时，在相关目录里找 lower 之后改过的文字文件。"""
    bases = [cwd] + _cd_dirs(cmd, cwd)
    paths, dirs = set(), list(bases)
    for tok in _tokens(cmd):
        for p in ([tok] if os.path.isabs(tok) else [os.path.join(b, tok) for b in bases]):
            if os.path.isfile(p):
                low = p.lower()
                if low.endswith(text_ext):
                    paths.add(os.path.normpath(p))
                elif low.endswith(SCRIPT_EXT):
                    dirs.append(os.path.dirname(p))
                break
            if os.path.isdir(p):
                dirs.append(p)
                break
    seen = []
    for d in dirs:
        d = os.path.normpath(d)
        if d not in seen:
            seen.append(d)
    for d in seen[:MAX_DIRS]:
        paths |= _recent_in(d, lower, text_ext)
    return {p for p in paths if _mtime(p) >= lower}


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return -1.0


def collect(payload, now, text_ext, start=None):
    """返回 (明确写过的文件, Bash 扫到的文件)。

    start 是这次 Bash 的开始时间（pre 记的）：有它时只认这之后改过的文件，别的会话、定时任务早先改的不算；
    没有它时（旧安装没有 pre）只认命令里写明的输出目标。
    """
    tool = payload.get("tool_name") or ""
    tin = payload.get("tool_input") or {}
    tres = payload.get("tool_response")
    explicit, scanned = set(), set()
    if tool in ("Write", "Edit", "MultiEdit"):
        for p in (tin.get("file_path"), tres.get("filePath") if isinstance(tres, dict) else None):
            if isinstance(p, str) and p:
                explicit.add(os.path.normpath(os.path.expanduser(p)))
    elif tool == "Bash":
        cwd = payload.get("cwd") or os.getcwd()
        cmd = (tin.get("command") or "") if isinstance(tin, dict) else ""
        if start is None:
            scanned |= {p for p in write_targets(cmd, cwd, text_ext) if os.path.isfile(p) and now - _mtime(p) <= WINDOW}
            return explicit, scanned
        lower = start - SLACK
        hits = [m.group(1) for s in _walk_strings(tres) for m in ABS_PATH.finditer(s)][:MAX_OUT_PATHS]
        scanned |= {os.path.normpath(p) for p in hits if os.path.isfile(p) and _mtime(p) >= lower}
        if WRITE_SIGNAL.search(NOISE.sub(" ", cmd)):
            scanned |= _bash_scan(cmd, cwd, lower, text_ext)
    return explicit, scanned


def eligible(path, cfg, excludes=None):
    if not path.lower().endswith(tuple(cfg["text_extensions"])):
        return False
    if excludes is None:
        excludes = compile_list(cfg["exclude"])
    if any(x.search(path) for x in excludes):
        return False
    try:
        size = os.path.getsize(path)
    except OSError:
        return False
    return 0 < size <= cfg["max_file_bytes"]


# ---------- pre / post / stop ----------

def do_pre(payload, cfg):
    """工具执行前：记下 Bash 的开始时间；给要改的文件拍改动前快照。不输出任何东西。"""
    tool = payload.get("tool_name") or ""
    tin = payload.get("tool_input") or {}
    if not isinstance(tin, dict):
        return
    text_ext = tuple(cfg["text_extensions"])
    if tool in ("Write", "Edit", "MultiEdit"):
        targets = [os.path.normpath(os.path.expanduser(tin["file_path"]))] if isinstance(tin.get("file_path"), str) else []
    elif tool == "Bash":
        now = time.time()
        with locked_state(payload.get("session_id")) as state:
            state["bash"][call_key(payload)] = now
        cwd = payload.get("cwd") or os.getcwd()
        targets = named_text_files(tin.get("command") or "", cwd, text_ext)[:MAX_PRE_FILES]
    else:
        return
    for p in targets:
        fcfg = config_for(p, cfg)
        if not p.lower().endswith(text_ext) or any(x.search(p) for x in compile_list(fcfg["exclude"])):
            continue
        try:
            if os.path.exists(p) and os.path.getsize(p) > fcfg["max_file_bytes"]:
                continue
            ensure_snap(p, fcfg)
        except Exception as err:  # noqa: BLE001  一个文件出错不影响其他文件
            _log(err)


def do_post(payload, cfg):
    from lib.rules import analyze_file, delta_line

    now = time.time()
    text_ext = tuple(cfg["text_extensions"])
    start = None
    if payload.get("tool_name") == "Bash":
        with locked_state(payload.get("session_id")) as state:
            start = state["bash"].pop(call_key(payload), None)
    explicit, scanned = collect(payload, now, text_ext, start)
    cands = []
    for p in sorted(explicit | scanned):
        fcfg = config_for(p, cfg)
        if eligible(p, fcfg):
            cands.append((p, fcfg))
    if not cands:
        return ""
    agent = bool(payload.get("agent_id") or payload.get("agent_type"))
    lines = []
    with locked_state(payload.get("session_id")) as state:
        files = state["files"]
        for p, fcfg in cands:
            try:
                st = os.stat(p)
            except OSError:
                continue
            old = files.get(p) or {}
            if p not in explicit and old.get("mtime") == st.st_mtime:
                continue
            if isinstance(old.get("base"), list):
                base = set(old["base"])
            else:
                snap = load_snap(p)
                base = set(snap.get("sigs") or []) if snap else set()
            try:
                line, cur = delta_line(analyze_file(p, fcfg), base)
                save_snap(p, st.st_mtime, st.st_size, cur)
            except Exception as err:  # noqa: BLE001  单个文件出错不影响其他文件
                _log(err)
                continue
            is_agent = agent or old.get("agent", False)
            quiet = is_agent and fcfg.get("agent_files") == "skip"
            files[p] = {"mtime": st.st_mtime, "pending": bool(line) and not quiet, "agent": is_agent,
                        "explicit": p in explicit or old.get("explicit", False), "summary": line, "ts": now,
                        "base": sorted(base)}
            if line and not quiet:
                lines.append("%s：%s" % (p, line))
    if not lines:
        return ""
    head = "[%s] 按《聪明简洁的沟通》查了刚写的文件（只报这次改动新出现的）：" % DISPLAY
    body = lines[: MAX_POST_LINES - 2]
    if len(lines) > len(body):
        body.append("另 %d 个文件也有提醒" % (len(lines) - len(body)))
    tail = "逐条细节：%s <文件>；规则：%s" % (CHECK_CMD, RULES_PATH)
    return "\n".join([head] + body + [tail])


FILE_TAIL = "复核只改文件：不重发消息，不重跑推送、上传或同步。改完直接给最终回复；本提醒每批只出现一次。"


def _file_lines(pending):
    lines = ["本轮写了 %d 个给人读的文字文件，改动里新出现了 ⚠ 提醒（改动前就有的不算）。结束前按《聪明简洁的沟通》复核（规则：%s）："
             % (len(pending), RULES_PATH)]
    for i, (path, rec) in enumerate(pending[:MAX_STOP_FILES], 1):
        who = ("（子 agent 写）" if rec.get("agent") else "") + ("" if rec.get("explicit", True) else "（Bash 扫到）")
        lines.append("%d. %s%s — %s" % (i, path, who, rec.get("summary", "")))
    if len(pending) > MAX_STOP_FILES:
        lines.append("另 %d 个文件同样要过一遍。" % (len(pending) - MAX_STOP_FILES))
    lines += [
        "每个文件过 6 步：读者是谁 → 要他记住哪一件事 → 标题 12 字内、说结果 → 第一句是新消息 → 「为什么重要：」1 句 → 其余用点题词和短条目；最后查正确、连贯、人性。",
        "逐条细节：%s <文件>" % CHECK_CMD,
        "不改：用户亲手写的原文（只可调排版）、签署版法律文本、原始记录与引文、标明不可改的条文原句；项目已有固定模板时按模板"
        "（可在文件开头写 %s: skip 代码 关掉某几条）。中间稿、数据表、代码说明：回一句「跳过：原因」。" % NAME,
        "标「Bash 扫到」的文件若不是本会话写的，回「跳过：非本会话所写」，不改。",
    ]
    return lines


REPLY_TAIL = ("只把这条回复按聪明简洁重写一遍再发：先说结果、一句导言、「为什么重要」一句、其余短条目；"
              "不重跑工具、不重发消息、不再调用收尾或总结类工具。"
              "如果这条本来是写给 agent 的，或用户要的就是完整讲解，回一句「跳过：原因」。")


def build_reason(pending, reply=None):
    """拦下时的话：只有文件、只有回复、两样都有（合成一条，分两节）。reply 是回复检查的提醒列表。"""
    if pending and not reply:
        return "\n".join(["[%s] " % DISPLAY + _file_lines(pending)[0]] + _file_lines(pending)[1:] + [FILE_TAIL])
    rlines = ["- " + m for m in reply]
    if not pending:
        return "\n".join(["[%s] 这条回复发给人之前，按《聪明简洁的沟通》查出（规则：%s）：" % (DISPLAY, RULES_PATH)]
                         + rlines + [REPLY_TAIL + "本提醒每轮只出现一次。"])
    fl = _file_lines(pending)
    return "\n".join(
        ["[%s] 结束前做两件事（本提醒每轮只出现一次）。" % DISPLAY, "一、文件复核：" + fl[0]] + fl[1:]
        + ["二、这条回复（按《聪明简洁的沟通》查出）："] + rlines
        + ["顺序：先改文件（只改文件：不重发消息，不重跑推送、上传或同步），再把这条回复按聪明简洁重写一遍发出："
           "先说结果、一句导言、「为什么重要」一句、其余短条目；不再调用收尾或总结类工具。"
           "文件或回复不该改的，各回一句「跳过：原因」（回复本来是写给 agent 的，或用户要的就是完整讲解）。"])


def reply_mode(cfg):
    """reply_check：block（默认）| remind | off。写 false、0、no 也算 off；认不出的值按 block。"""
    val = cfg.get("reply_check", "block")
    if val is False or str(val).strip().lower() in REPLY_OFF:
        return "off"
    return "remind" if str(val).strip().lower() == "remind" else "block"


def _is_agent(payload):
    return bool(payload.get("agent_id") or payload.get("agent_type")) or payload.get("hook_event_name") == "SubagentStop"


def get_reply(payload, cfg):
    """这条回复：先用 payload 的 last_assistant_message，没有就读会话记录末尾。返回 (文字, 这一轮从哪来, 文字来源)。"""
    from lib.reply import entries_reversed, final_reply, read_tail

    text = payload.get("last_assistant_message")
    src = "payload" if isinstance(text, str) and text.strip() else ""
    if not src:
        text = ""
    origin = ""
    path = payload.get("transcript_path")
    if isinstance(path, str) and path and os.path.isfile(os.path.expanduser(path)):
        try:
            lines = read_tail(os.path.expanduser(path), int(cfg.get("reply_tail_bytes", 4000000)))
            from_log, origin = final_reply(entries_reversed(lines))
        except (OSError, ValueError) as err:
            _log(err)
            from_log = ""
        if not src and from_log.strip():
            text, src = from_log, "transcript"
    return text, origin, src or "none"


def reply_cfg(payload, cfg):
    """回复检查用的配置：通用配置叠上会话工作目录往上找到的项目配置。"""
    return config_for(os.path.join(payload.get("cwd") or os.getcwd(), ".reply"), cfg)


def check_reply(payload, cfg):
    """回复检查：返回 dict（finds [(代码, 一句话)]、mode 拦/提示/关、total_mode、units 全文字数、max 全文上限）。
    stop_hook_active、子 agent、没人看的会话、跳过名单里的来处都不查（finds 为空）。"""
    from lib.reply import decide, findings_from, human_session, measure_reply, total_mode

    rcfg = reply_cfg(payload, cfg)
    res = {"finds": [], "mode": reply_mode(rcfg), "total_mode": total_mode(rcfg), "units": 0,
           "max": rcfg.get("reply_total_max", 600)}
    sid = str(payload.get("session_id") or "")[:8]
    if res["mode"] == "off" or payload.get("stop_hook_active") or _is_agent(payload):
        return res
    if not human_session():
        _log_reply({"sid": sid, "action": "skip", "why": "env", "attended": os.environ.get("CLAUDE_CODE_SESSION_ATTENDED"),
                    "entrypoint": os.environ.get("CLAUDE_CODE_ENTRYPOINT")})
        return res
    text, origin, src = get_reply(payload, rcfg)
    rec = {"sid": sid, "src": src, "origin": origin or "?"}
    if origin and origin in (rcfg.get("reply_skip_origins") or []):
        _log_reply(dict(rec, action="skip", why="origin"))
        return res
    m = measure_reply(text, rcfg)
    skip, finds = findings_from(m, rcfg)
    res.update(finds=finds, units=int(round(m["total"])))
    action, _ = decide(finds, res["total_mode"])
    if res["mode"] == "remind" and action != "pass":
        action = "remind"
    rec.update(units=res["units"], codes=[c for c, _ in finds])
    _log_reply(dict(rec, action=("skip" if skip else action), why=skip or ""))
    return res


def take_carry(session_id, now=None):
    """取出上一轮带过来的提醒并清掉；超过一天的直接丢。"""
    now = time.time() if now is None else now
    with locked_state(session_id) as state:
        carry = state.pop("reply_carry", None)
    if not isinstance(carry, dict) or now - float(carry.get("ts") or 0) > CARRY_KEEP:
        return None
    return carry


def do_prompt(payload, cfg):
    """每次提交时提醒一句：这轮最后发给人的回复按聪明简洁写。"""
    from lib.reply import human_session, is_agent_prompt

    cfg = reply_cfg(payload, cfg)
    if reply_mode(cfg) == "off" or _is_agent(payload) or not human_session():
        return ""
    if is_agent_prompt(payload.get("prompt"), cfg):
        return ""
    carry = take_carry(payload.get("session_id"))
    note = CARRY_NOTE % (int(carry.get("chars") or 0), int(carry.get("max") or 0)) if carry else ""
    if cfg.get("reply_remind", True):
        return (REMIND % DISPLAY) + (" " + note if note else "")
    return "[%s] %s" % (DISPLAY, note) if note else ""


def stop_output(payload, cfg=None):
    """Stop 的输出（dict）：要拦就有 decision/reason；reply_check=remind 时回复的提示放 systemMessage；不用说话时返回 {}。"""
    now = time.time()
    with locked_state(payload.get("session_id")) as state:
        files = state["files"]
        pending = sorted((p, dict(r)) for p, r in files.items() if r.get("pending") and os.path.exists(p))
        for rec in files.values():
            rec["pending"] = False
            rec.pop("base", None)  # 下一批从现在的样子重新算起
        state["bash"] = {k: v for k, v in state["bash"].items() if isinstance(v, (int, float)) and now - v < BASH_KEEP}
    if payload.get("stop_hook_active"):
        return {}
    if cfg is None:
        cfg = load_config()
    from lib.reply import decide

    res = {"finds": [], "mode": "off", "total_mode": "carry"}
    try:
        res = check_reply(payload, cfg)
    except Exception as err:  # noqa: BLE001  回复检查出错不影响文件复核
        _log(err)
    action, finds = decide(res["finds"], res["total_mode"])
    reply = [msg for _, msg in finds]
    out = {}
    if reply and res["mode"] == "remind":
        out["systemMessage"] = "[%s] 这条回复：%s（只提示，不拦）" % (DISPLAY, "；".join(reply))
        reply = []
    elif action == "carry":  # 只有全文太长：不拦，下一次提交时提醒
        with locked_state(payload.get("session_id")) as state:
            state["reply_carry"] = {"chars": res["units"], "max": res["max"], "ts": now}
        reply = []
    if pending or reply:
        out.update(decision="block", reason=build_reason(pending, reply))
    return out


def do_stop(payload, cfg=None):
    """要拦时返回拦下的话，否则空串。"""
    return stop_output(payload, cfg).get("reason", "")


def prune():
    cutoff = time.time() - KEEP_DAYS * 86400
    for d in (state_dir(), os.path.join(state_dir(), "snap")):
        try:
            for entry in os.scandir(d):
                if entry.name.endswith((".json", ".lock", ".tmp")) and entry.is_file() and entry.stat().st_mtime < cutoff:
                    os.remove(entry.path)
        except OSError:
            pass


def main(argv):
    mode = argv[1] if len(argv) > 1 else ""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict) or is_off():
            return 0
        if mode in MODES and already_ran(mode, payload):
            return 0
        if mode == "pre":
            do_pre(payload, load_config())
        elif mode == "post":
            text = do_post(payload, load_config())
            if text:
                out = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}
                print(json.dumps(out, ensure_ascii=False))
        elif mode == "prompt":
            text = do_prompt(payload, load_config())
            if text:
                out = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}
                print(json.dumps(out, ensure_ascii=False))
        elif mode == "stop":
            out = stop_output(payload, load_config())
            prune()
            if out:
                print(json.dumps(out, ensure_ascii=False))
        _log_bad_patterns()
    except Exception as err:  # noqa: BLE001  hook 必须静默，不能打断工作
        _log(err)
        if env("DEBUG"):
            traceback.print_exc()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
