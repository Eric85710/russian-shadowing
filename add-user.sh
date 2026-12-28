#!/bin/sh
# 建立帳號或改密碼，密碼在終端機輸入、畫面不顯示
#   ./add-user.sh 名稱 --admin   第一個管理員
#   ./add-user.sh 名稱           一般成員（也可以在網頁產生邀請碼讓家人自己註冊）
#   ./add-user.sh --passwd 名稱  忘記密碼時重設
cd "$(dirname "$0")" || exit 1
[ -n "$1" ] || { sed -n '2,5p' "$0"; exit 1; }
if [ "$1" = "--passwd" ]; then exec docker compose exec web python userdb.py passwd "$2"; fi
exec docker compose exec web python userdb.py add "$@"
