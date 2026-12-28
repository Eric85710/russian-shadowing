#!/usr/bin/env python3
"""每天備份一次帳號資料庫、故事清單和故事檔案。在自己的容器裡執行，沒有網路。

  backups/daily/日期/   users.db 和 index.json，保留最近 14 天
  backups/library/      每篇故事的檔案；在網頁刪掉的故事這裡仍會保留

  python3 backup.py           常駐，每小時檢查今天備份了沒
  python3 backup.py --now     立刻備份一次（會更新今天那份）
  python3 backup.py --check   健康檢查：最近 26 小時內有沒有備份成功
"""
import contextlib, datetime, os, re, shutil, sqlite3, sys, time
from pathlib import Path

from common import LIB, ROOT, STORY_ID

USERS = Path(os.environ.get("RU_USERDB", ROOT / "userdata" / "users.db"))
OUT = Path(os.environ.get("RU_BACKUPS", ROOT / "backups"))
KEEP = 14
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def copy_users(target):
    """用 SQLite 的備份功能；直接複製檔案會漏掉還在 WAL 裡的資料。"""
    with contextlib.closing(sqlite3.connect(f"{USERS.resolve().as_uri()}?mode=rw", uri=True, timeout=30)) as src, \
            contextlib.closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")   # 單一檔案，方便搬走
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("備份出來的帳號資料庫不完整")


def copy_stories():
    """只複製新的或改過的檔案。"""
    for story in sorted(LIB.iterdir()) if LIB.is_dir() else []:
        if not STORY_ID.match(story.name) or not story.is_dir():
            continue
        folder = OUT / "library" / story.name
        folder.mkdir(parents=True, exist_ok=True)
        for f in story.iterdir():
            new, old = f.stat(), folder / f.name
            if old.exists() and (old.stat().st_size, int(old.stat().st_mtime)) == (new.st_size, int(new.st_mtime)):
                continue
            tmp = folder / f".{f.name}.tmp"
            shutil.copy2(f, tmp)
            tmp.replace(old)


def run(today=None):
    day = today or datetime.date.today().isoformat()
    daily = OUT / "daily"
    tmp, target = daily / ".new", daily / day
    shutil.rmtree(tmp, ignore_errors=True)   # 上次做到一半留下的
    tmp.mkdir(parents=True)
    if (LIB / "index.json").is_file():   # 先存清單再複製故事，清單裡的每篇才都有檔案
        shutil.copyfile(LIB / "index.json", tmp / "index.json")
    copy_stories()
    if USERS.is_file():
        copy_users(tmp / "users.db")
    if target.exists():
        shutil.rmtree(target)
    tmp.rename(target)   # 全部成功才算今天備份過
    os.utime(target)
    for old in sorted(d for d in daily.iterdir() if DAY.fullmatch(d.name))[:-KEEP]:
        shutil.rmtree(old)
    print(f"已備份：{day}", flush=True)


def healthy():
    return any(DAY.fullmatch(d.name) and time.time() - d.stat().st_mtime < 26 * 3600
               for d in (OUT / "daily").glob("*"))


def step():
    if not (OUT / "daily" / datetime.date.today().isoformat()).exists():
        try:
            run()
        except Exception as e:   # 一小時後再試；一直失敗時健康檢查會變成 unhealthy
            print("備份失敗：", e, flush=True)


if __name__ == "__main__":
    os.umask(0o077)   # 備份裡有密碼雜湊，只有自己能讀
    if sys.argv[1:] == ["--check"]:
        sys.exit(0 if healthy() else "最近 26 小時沒有成功的備份")
    if sys.argv[1:] == ["--now"]:
        sys.exit(run())
    while True:
        step()
        time.sleep(3600)
