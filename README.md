# 聪明简洁的人话

Claude Code 照《聪明简洁的沟通》写中文，文件和回复都自动再查一遍。

**为什么重要：** 书里的链路（读者 → 一件事 → 标题 → 导言 → 为什么重要 → 点题 → 删）靠记性守不住；交给脚本和 hook，每份文字都过一遍。

英文名 `congming-jianjie-renhua`：仓库名、插件名、skill 名都用它。

## 装：插件（推荐）

在 Claude Code 会话里：

```text
/plugin marketplace add ZhuchengX/congming-jianjie-renhua
/plugin install congming-jianjie-renhua@congming-jianjie-renhua
```

- 新开的会话生效；skill 叫 `/congming-jianjie-renhua:congming-jianjie-renhua`，Claude 也会按描述自动调用。
- 需要 `python3`（3.9 以上）；hook 用到 `fcntl`，只在 macOS 和 Linux 上跑。
- 本机专用的设置写进 `~/.config/congming-jianjie-renhua/config.local.json`：插件每次更新换目录，写在插件目录里会丢。

## 装：不用插件

```bash
git clone https://github.com/ZhuchengX/congming-jianjie-renhua ~/.claude/skills/congming-jianjie-renhua
cd ~/.claude/skills/congming-jianjie-renhua && ./install.sh   # 只有老版本要这一行
```

- **新版 Claude Code 只要克隆这一步：** 目录带 `.claude-plugin/plugin.json`，会被当成 skills 目录插件自动挂上 hook（2.1.335 实测）。
- **老版本才跑 `install.sh`：** 2.1.100 还没有 skills 目录插件。它另需 `jq`，先备份 `~/.claude/settings.json` 再写进四个 hook；重复跑不会装两份，改名前装的旧条目一并换掉。
- **两份都挂也只查一次：** hook 自己去重；只想留一份，跑 `./uninstall.sh` 卸掉 settings.json 里那四条。

## 用

| 做什么 | 怎么做 |
|---|---|
| 写之前看规则 | `SKILL.md`（Claude 会按描述自动调用） |
| 手动查一个文件 | `python3 <安装目录>/check.py 文件`；hook 的提醒里写着完整路径 |
| 输出 JSON | `python3 check.py --json 文件` |
| 跳过一个文件 | 文件开头单独一行写 `<!-- congming-jianjie-renhua: off -->` |
| 只关某几条 | 文件开头单独一行写 `<!-- congming-jianjie-renhua: skip W1 C1 -->`（固定模板的页面用） |
| 项目自己的规则 | 项目里放 `.congming-jianjie-renhua.json`，写 `exclude`、`rule_off`；从文件所在目录往上找 |
| 本机自己的规则 | `~/.config/congming-jianjie-renhua/config.local.json`（或环境变量 `CONGMING_JIANJIE_RENHUA_CONFIG` 指定） |
| 暂停 hook | `export CONGMING_JIANJIE_RENHUA=off` 或 `touch ~/.claude/.congming-jianjie-renhua-off` |
| 不查回复 | 本机配置写 `"reply_check": "off"`；只提示不拦写 `"remind"`；只关提交时的提醒写 `"reply_remind": false`；全文太长也要拦写 `"reply_total_mode": "block"`，不查写 `"off"` |
| 卸下 hook | 插件装法：`/plugin` 里停用或卸载；install.sh 装法：`./uninstall.sh` |
| 跑测试 | `python3 -m unittest discover -s tests` |

## 改名前的旧写法照样认

| 旧写法 | 新写法 |
|---|---|
| `<!-- smart-brevity: off -->`、`smart-brevity: skip W1 C1` | `congming-jianjie-renhua: off`、`congming-jianjie-renhua: skip W1 C1` |
| 项目里的 `.smart-brevity.json` | `.congming-jianjie-renhua.json`（同一目录两个都在时，新的覆盖旧的） |
| `SMART_BREVITY=off`、`SMART_BREVITY_STATE_DIR` | `CONGMING_JIANJIE_RENHUA=off`、`CONGMING_JIANJIE_RENHUA_STATE_DIR`（两个都设时听新的） |
| `~/.claude/.smart-brevity-off` | `~/.claude/.congming-jianjie-renhua-off` |
| 状态目录 `~/.cache/smart-brevity` | `~/.cache/congming-jianjie-renhua`（新目录还没有时照样用旧的） |

## hook 做什么

- **PreToolUse**（Write、Edit、MultiEdit、Bash）：不输出。记下 Bash 的开始时间，给要改的文件拍一张改动前的提醒指纹。
- **PostToolUse**（同上）：写出 .md/.txt/.html 后跑检查，只报这次改动新出现的 ⚠，把一行摘要交回给 Claude。Bash 只认命令执行期间改过的文件。
- **UserPromptSubmit**：每次提交时给模型一句提醒：这轮最后发给人的回复按聪明简洁写；写给 agent 的消息、任务单、提示词不用。上一条回复只因太长没被拦时，后面加半句「上一条回复 N 字，超过 600」。
- **Stop**：本轮结束前还有带新 ⚠ 的文件，或这条回复查出毛病（开头一段超 80 字、一段超 100 字、客套），合成一条拦一次，要求复核文件、把回复重写一遍，或回一句「跳过：原因」；每轮最多拦一次。全文超 600 字也一起列出；只有这一条时不拦，下一次提交时在提醒后面加半句（`reply_total_mode`）。
- **只查给人的回复：** 不挂 SubagentStop，子 agent 不查；`CLAUDE_CODE_SESSION_ATTENDED=0` 或 sdk 入口（`claude -p`）不查；不到 200 字、英文为主、主要是代码的不查。
- **回复已经显示过：** Stop 拦下时，人已经看到第一条回复，会再看到一条改好的。真正让第一条就写好的是提交时那句提醒。
- 出任何错都静默放行，错误记进状态目录的 `errors.log`。

## 目录

| 文件 | 作用 |
|---|---|
| `SKILL.md` | 规则正文：链路、中文字数、用词、场景、什么不改 |
| `references/` | 完整链路、场景模板、字数换算、文件 25 项和回复 4 项检查的阈值和书页 |
| `check.py` | 命令行入口 |
| `lib/units.py` → `lib/parse.py` → `lib/rules.py` | 计数 → 拆块 → 判断 |
| `lib/sbconfig.py` | 合并通用配置、本机配置、项目配置 |
| `lib/reply.py` | 查发给人的回复；从会话记录里取出这条回复 |
| `hooks/sb_hook.py` | hook 入口 |
| `hooks/hooks.json` | 插件装法的 hook 清单 |
| `.claude-plugin/plugin.json`、`.claude-plugin/marketplace.json` | 插件清单和插件市场清单 |
| `config.json` | 阈值、词表、排除路径 |
| `install.sh` / `uninstall.sh` | 不用插件时装、卸 hook |
| `tests/` | 单元测试、hook 管道测试、回复检查测试、插件清单测试 |

## 许可与出处

- **代码：** MIT 许可，见 `LICENSE`。
- **规则：** 来自 Jim VandeHei、Mike Allen、Roy Schwartz《聪明简洁的沟通》（英文原书 *Smart Brevity*，繁体中文版），页码都指这一版。`SKILL.md` 和 `references/` 是对书的转述加页码，不含原书文字；书的版权归原作者和出版方。
- **无关声明：** 本项目与原书作者、出版方和 Axios 无关；书名里的词只用来说明规则的出处。
