#!/usr/bin/env python3
"""按《聪明简洁的沟通》检查给人读的文字文件。

用法：
  python3 check.py 文件 [文件 …]     逐个检查，打印 ⚠ 提醒和 · 建议
  python3 check.py --json 文件        输出 JSON
  python3 check.py -                  从标准输入读 Markdown
退出码：有 ⚠ 提醒为 1，全部通过为 0，文件读不了为 2。

[INPUT]: lib.sbconfig（load_config、config_for 叠上项目配置 .congming-jianjie-renhua.json、compile_list）；lib.parse.parse_text；lib.rules
[OUTPUT]: 终端文字或 JSON
[POS]: skill 的命令行入口；SKILL.md「写完必做」调用它；hooks/sb_hook.py 用同一套 lib
[PROTOCOL]: 变更时更新此头部，然后检查 README.md
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lib.parse import parse_text  # noqa: E402
from lib.rules import analyze_doc, analyze_file, format_text, report_dict  # noqa: E402
from lib.sbconfig import compile_list, config_for, load_config  # noqa: E402


def _usage():
    return __doc__.split("[INPUT]")[0].strip()


def main(argv):
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    if not args or args[0] in ("-h", "--help"):
        print(_usage())
        return 0
    cfg = load_config()
    reports, code = [], 0
    for arg in args:
        try:
            if arg == "-":
                rep = analyze_doc(parse_text(sys.stdin.read(), "md"), cfg, "<stdin>")
            else:
                path = os.path.abspath(arg)
                fcfg = config_for(path, cfg)
                rep = analyze_file(path, fcfg)
                hit = next((x.pattern for x in compile_list(fcfg["exclude"]) if x.search(path)), None)
                if hit and not as_json:
                    print("注：hook 不会自动查 %s（命中排除规则 %s）" % (arg, hit), file=sys.stderr)
        except OSError as err:
            print("读不了 %s：%s" % (arg, err), file=sys.stderr)
            code = 2
            continue
        reports.append(rep)
        if rep.count("warn") and code == 0:
            code = 1
    if as_json:
        print(json.dumps([report_dict(r) for r in reports], ensure_ascii=False, indent=1))
    else:
        print("\n\n".join(format_text(r) for r in reports))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
