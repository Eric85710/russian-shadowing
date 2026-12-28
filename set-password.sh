#!/bin/sh
# 設定網頁上「產生故事」用的密碼（瀏覽與播放不需要密碼）
cd "$(dirname "$0")" || exit 1
umask 077
trap 'stty echo' EXIT INT TERM
printf '新密碼（至少 10 個字元，畫面不顯示）: '; stty -echo; IFS= read -r a; echo
printf '再輸入一次: '; IFS= read -r b; echo; stty echo
[ "$a" = "$b" ] || { echo "兩次不一樣，沒有寫入。"; exit 1; }
[ ${#a} -ge 10 ] || { echo "太短，沒有寫入。"; exit 1; }
case "$a" in *"'"*) echo "密碼不能含單引號，沒有寫入。"; exit 1;; esac
printf "ADMIN_PASSWORD='%s'\n" "$a" > admin.env
docker compose up -d web && echo "密碼已啟用。"
