#!/usr/bin/env bash
# 不用插件时的装法：把「聪明简洁的人话」的四个 hook（PreToolUse、PostToolUse、UserPromptSubmit、Stop）挂进 Claude Code 全局设置。
# 可重复跑：先删掉命令里带 sb_hook.py 的旧条目（改名前装的也一并删），再加新的。
# 用法：./install.sh            装到 ~/.claude/settings.json
#       CLAUDE_SETTINGS=路径 ./install.sh   装到别的设置文件
# 用插件装法（/plugin install）的人不用跑它；两种都装了也只查一次（hook 自己去重），想只留插件就跑 ./uninstall.sh。
set -euo pipefail

SETTINGS="${CLAUDE_SETTINGS:-$HOME/.claude/settings.json}"
SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MARK="sb_hook.py"

command -v jq >/dev/null || { echo "需要 jq：brew install jq" >&2; exit 1; }
command -v python3 >/dev/null || { echo "需要 python3" >&2; exit 1; }

case "$SKILL_DIR" in
  "$HOME"/*) HOOK="python3 \"\$HOME${SKILL_DIR#"$HOME"}/hooks/sb_hook.py\"" ;;
  *) HOOK="python3 \"$SKILL_DIR/hooks/sb_hook.py\"" ;;
esac

mkdir -p "$(dirname "$SETTINGS")"
[ -f "$SETTINGS" ] || echo '{}' > "$SETTINGS"
jq -e . "$SETTINGS" >/dev/null || { echo "$SETTINGS 不是合法 JSON，先修好再装" >&2; exit 1; }

BACKUP="$SETTINGS.bak_$(date +%Y%m%d%H%M%S)_congming-jianjie-renhua"
cp "$SETTINGS" "$BACKUP"

TMP="$(mktemp)"
jq --arg pre "$HOOK pre" --arg post "$HOOK post" --arg prompt "$HOOK prompt" --arg stop "$HOOK stop" --arg mark "$MARK" '
  def strip: map(
      if any(.hooks[]?; (.command // "") | contains($mark))
      then (.hooks |= map(select((.command // "") | contains($mark) | not))) | select(.hooks | length > 0)
      else . end);
  .hooks = (.hooks // {})
  | .hooks.PreToolUse = (((.hooks.PreToolUse // []) | strip)
      + [{"matcher": "Write|Edit|MultiEdit|Bash", "hooks": [{"type": "command", "command": $pre, "timeout": 10}]}])
  | .hooks.PostToolUse = (((.hooks.PostToolUse // []) | strip)
      + [{"matcher": "Write|Edit|MultiEdit|Bash", "hooks": [{"type": "command", "command": $post, "timeout": 15}]}])
  | .hooks.UserPromptSubmit = (((.hooks.UserPromptSubmit // []) | strip)
      + [{"hooks": [{"type": "command", "command": $prompt, "timeout": 5}]}])
  | .hooks.Stop = (((.hooks.Stop // []) | strip)
      + [{"hooks": [{"type": "command", "command": $stop, "timeout": 15}]}])
' "$SETTINGS" > "$TMP"
mv "$TMP" "$SETTINGS"

jq -e --arg mark "$MARK" '.hooks.PreToolUse[] | select(.matcher == "Write|Edit|MultiEdit|Bash") | .hooks[] | select(.command | contains($mark))' "$SETTINGS" >/dev/null
jq -e --arg mark "$MARK" '.hooks.PostToolUse[] | select(.matcher == "Write|Edit|MultiEdit|Bash") | .hooks[] | select(.command | contains($mark))' "$SETTINGS" >/dev/null
jq -e --arg mark "$MARK" '.hooks.UserPromptSubmit[] | .hooks[] | select(.command | contains($mark))' "$SETTINGS" >/dev/null
jq -e --arg mark "$MARK" '.hooks.Stop[] | .hooks[] | select(.command | contains($mark))' "$SETTINGS" >/dev/null

echo "已装好：${SETTINGS}（备份 ${BACKUP}）"
echo "新开的会话生效；关闭用 export CONGMING_JIANJIE_RENHUA=off 或 touch ~/.claude/.congming-jianjie-renhua-off"
case "$SKILL_DIR" in
  */.claude/skills/*)
    if [ -f "$SKILL_DIR/.claude-plugin/plugin.json" ]; then
      echo "注：这个目录在 skills 目录里、又带 .claude-plugin/plugin.json，新版 Claude Code 会把它当插件自动挂上同样的 hook。"
      echo "    两份都在时每件事只查一次（hook 自己去重）；只想留一份，跑 ./uninstall.sh 卸掉 settings.json 里这四条。"
    fi ;;
esac
