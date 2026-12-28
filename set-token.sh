#!/bin/sh
# 把 claude setup-token 產生的 token 寫進 .env，輸入時不顯示；.env 的其他設定保留
cd "$(dirname "$0")" || exit 1
umask 077
echo "貼上 token，然後按 Enter 兩次（畫面不會顯示）："
trap 'stty echo' EXIT INT TERM
stty -echo
t=""
while IFS= read -r line && [ -n "$line" ]; do t="$t$line"; done
stty echo
t=$(printf %s "$t" | tr -d '[:space:]')
case "$t" in
  sk-ant-oat*) ;;
  *) echo "看起來不是 setup-token（應以 sk-ant-oat 開頭），沒有寫入。"; exit 1 ;;
esac
[ -f .env ] || cp .env.example .env
{ grep -v '^CLAUDE_CODE_OAUTH_TOKEN=' .env; printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$t"; } > .env.tmp && mv .env.tmp .env
chmod 600 .env
echo "已寫入 .env（token 長度 ${#t}）"
