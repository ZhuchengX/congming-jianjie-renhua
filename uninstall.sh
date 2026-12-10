#!/usr/bin/env bash
# 从 Claude Code 全局设置里删掉「聪明简洁的人话」的 hook（命令里带 sb_hook.py 的条目，改名前装的也删）；skill 文件本身不删。
set -euo pipefail

SETTINGS="${CLAUDE_SETTINGS:-$HOME/.claude/settings.json}"
MARK="sb_hook.py"

command -v jq >/dev/null || { echo "需要 jq：brew install jq" >&2; exit 1; }
[ -f "$SETTINGS" ] || { echo "没有 ${SETTINGS}，不用卸"; exit 0; }

BACKUP="$SETTINGS.bak_$(date +%Y%m%d%H%M%S)_congming-jianjie-renhua-uninstall"
cp "$SETTINGS" "$BACKUP"

TMP="$(mktemp)"
jq --arg mark "$MARK" '
  def strip: map(
      if any(.hooks[]?; (.command // "") | contains($mark))
      then (.hooks |= map(select((.command // "") | contains($mark) | not))) | select(.hooks | length > 0)
      else . end);
  if .hooks then
    .hooks |= with_entries(.value |= strip)
  else . end
' "$SETTINGS" > "$TMP"
mv "$TMP" "$SETTINGS"

echo "已卸下 hook：${SETTINGS}（备份 ${BACKUP}）"
