"""读配置：config.json（通用，进仓库）+ config.local.json（本机专用，不进仓库）+ 用户级配置 + 项目里的项目配置。

[INPUT]: skill 根目录下的 config.json 与 config.local.json；用户级 ~/.config/congming-jianjie-renhua/config.local.json；
         被检查文件所在目录及其上级目录里的 .congming-jianjie-renhua.json（旧名 .smart-brevity.json 照样认）
[OUTPUT]: load_config() 返回合并后的 dict；config_for(path, cfg) 叠上项目配置；safe_compile()；BAD_PATTERNS；SKILL_DIR；
          名字常量（NAME、DISPLAY、LEGACY_*）与 env()、user_config_path()
[POS]: lib 的配置入口，被 check.py、lib/rules.py 与 hooks/sb_hook.py 调用
[PROTOCOL]: 变更时更新此头部，然后检查 README.md

合并规则：列表追加，字典逐键合并，其余值覆盖；以下划线开头的键是注释，忽略。
叠加顺序：config.json → skill 目录的 config.local.json → 用户级配置（插件装法每次更新换目录，本机设置放这里才不丢）。
本地配置不存在或写坏时跳过它。
项目配置：从文件所在目录往上找，由外到内依次叠加；同一目录新旧两个文件都在时先旧后新；某一层写了 "root": true 就不再往上找。
正则写坏了只跳过那一条（记进 BAD_PATTERNS，hook 写进 errors.log），不让整套检查失效。
"""
import json
import os
import re
import sys

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NAME = "congming-jianjie-renhua"  # 插件名、skill 名、标记和文件名里用的名字
DISPLAY = "聪明简洁的人话"
ENV = "CONGMING_JIANJIE_RENHUA"
# 旧名（改名前的写法）：标记、环境变量、项目配置、关闭文件、状态目录都照样认，别处已有的文件不用改
LEGACY_NAME = "smart-brevity"
LEGACY_ENV = "SMART_BREVITY"
PROJECT_FILE = "." + NAME + ".json"
LEGACY_PROJECT_FILE = "." + LEGACY_NAME + ".json"
PROJECT_FILES = (LEGACY_PROJECT_FILE, PROJECT_FILE)  # 同一目录先旧后新，新的覆盖旧的
MAX_UP = 40

BAD_PATTERNS = []  # [(正则, 错误)]，同一次运行里只记一次
_RX_CACHE = {}
_PROJ_CACHE = {}


def merge(base, extra):
    out = dict(base)
    for key, val in extra.items():
        if key.startswith("_"):
            continue
        old = out.get(key)
        if isinstance(val, list) and isinstance(old, list):
            out[key] = old + val
        elif isinstance(val, dict) and isinstance(old, dict):
            out[key] = merge(old, val)
        else:
            out[key] = val
    return out


def _read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def env(key=""):
    """读环境变量：先新名字 CONGMING_JIANJIE_RENHUA[_KEY]，没有再读旧名字（照样认）。空串当没设。"""
    for prefix in (ENV, LEGACY_ENV):
        val = os.environ.get(prefix + ("_" + key if key else ""))
        if val:
            return val
    return None


def user_config_path():
    """用户级配置：环境变量 CONGMING_JIANJIE_RENHUA_CONFIG 指定，否则 ~/.config/congming-jianjie-renhua/config.local.json。"""
    path = env("CONFIG")
    if path:
        return os.path.expanduser(path)
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, NAME, "config.local.json")


def load_config(skill_dir=SKILL_DIR):
    cfg = _read_json(os.path.join(skill_dir, "config.json"))
    seen = set()
    for local in (os.path.join(skill_dir, "config.local.json"), user_config_path()):
        real = os.path.realpath(local)
        if real in seen or not os.path.exists(local):
            continue
        seen.add(real)
        try:
            cfg = merge(cfg, _read_json(local))
        except (OSError, ValueError, AttributeError) as err:
            print("[%s] %s 读不了，已忽略：%s" % (DISPLAY, local, err), file=sys.stderr)
    return cfg


def safe_compile(pattern):
    """编译正则；写坏了返回 None 并记一笔，不抛错。"""
    if pattern in _RX_CACHE:
        return _RX_CACHE[pattern]
    try:
        rx = re.compile(pattern)
    except (re.error, TypeError) as err:
        rx = None
        BAD_PATTERNS.append((pattern, str(err)))
    _RX_CACHE[pattern] = rx
    return rx


def compile_list(patterns):
    return [rx for rx in (safe_compile(p) for p in patterns or []) if rx is not None]


def _project_files(path):
    """由外到内列出管到这个文件的项目配置；同一目录新旧两个都在时先旧后新。"""
    found = []
    d = os.path.dirname(os.path.abspath(path))
    for _ in range(MAX_UP):
        here = [c for c in (os.path.join(d, n) for n in PROJECT_FILES) if os.path.isfile(c)]
        found.extend(reversed(here))  # 最后整个倒过来，所以这里先放新的
        stop = False
        for cand in here:
            try:
                stop = stop or _read_json(cand).get("root") is True
            except (OSError, ValueError, AttributeError):
                pass
        if stop:
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return found[::-1]


def config_for(path, cfg):
    """叠上项目配置后的配置；没有项目配置时原样返回 cfg。"""
    files = _project_files(path)
    if not files:
        return cfg
    key = (id(cfg),) + tuple((f, os.path.getmtime(f)) for f in files)
    if key in _PROJ_CACHE:
        return _PROJ_CACHE[key]
    out = cfg
    for f in files:
        try:
            data = _read_json(f)
        except (OSError, ValueError) as err:
            BAD_PATTERNS.append((f, "项目配置读不了：%s" % err))
            continue
        if isinstance(data, dict):
            out = merge(out, {k: v for k, v in data.items() if k != "root"})
    _PROJ_CACHE[key] = out
    return out
