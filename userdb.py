#!/usr/bin/env python3
"""使用者資料庫（SQLite）。只有網頁容器讀寫；跑 AI 的 worker 容器看不到這個檔案。

命令列管理（密碼在終端機輸入，不會顯示）：
  python3 userdb.py add 名稱 [--admin]
  python3 userdb.py passwd 名稱
  python3 userdb.py invite    產生一次性邀請碼（第一個用它註冊的人是管理員）
  python3 userdb.py list
"""
import hashlib, hmac, json, os, re, secrets, sqlite3, sys, threading, time
from pathlib import Path

PATH = Path(os.environ.get("RU_USERDB", Path(__file__).resolve().parent / "userdata" / "users.db"))
NAME = re.compile(r"^[\w\u4e00-\u9fff-]{2,20}$")
MIN_PASSWORD, MAX_PASSWORD = 8, 128
SESSION_DAYS, INVITE_DAYS, BATCH_DAYS = 30, 7, 90
MAX_WORDS = 3000   # 每人的生字上限
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, salt BLOB NOT NULL, pw BLOB NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','member')), prefs TEXT NOT NULL DEFAULT '{}', created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  token BLOB PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS invites(code BLOB PRIMARY KEY, expires INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS progress(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL, lang TEXT NOT NULL,
  sentences INTEGER NOT NULL, PRIMARY KEY(user_id, day, lang)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS listens(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, story TEXT NOT NULL, times INTEGER NOT NULL,
  PRIMARY KEY(user_id, story)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS shares(
  story TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS batches(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, id TEXT NOT NULL, created INTEGER NOT NULL,
  PRIMARY KEY(user_id, id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS words(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, lang TEXT NOT NULL, key TEXT NOT NULL,
  box INTEGER NOT NULL, due INTEGER NOT NULL, created INTEGER NOT NULL, info TEXT NOT NULL,
  PRIMARY KEY(user_id, lang, key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS retired(id INTEGER PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS users_retire AFTER DELETE ON users BEGIN
  INSERT OR IGNORE INTO retired VALUES(old.id);
END;
"""
# 舊版的 progress 沒有語言，當時只有俄文。整段在同一個交易裡，中途失敗就維持原樣
SPLIT_LANGS = """
ALTER TABLE progress RENAME TO progress_old;
CREATE TABLE progress(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL, lang TEXT NOT NULL,
  sentences INTEGER NOT NULL, PRIMARY KEY(user_id, day, lang)) WITHOUT ROWID;
INSERT INTO progress SELECT user_id, day, 'ru', sentences FROM progress_old;
DROP TABLE progress_old
"""
local = threading.local()
ready, setup = set(), threading.Lock()   # 建表每個檔案只做一次
hashing = threading.BoundedSemaphore(4)   # scrypt 每次約用 16 MB，限制同時數量


class Problem(ValueError):
    """可以直接顯示給使用者的錯誤。"""


def upgrade(con):
    """con 要用 isolation_level=None，交易才由這裡控制。"""
    con.execute("BEGIN IMMEDIATE")   # 先鎖住再檢查，兩個程式同時啟動也只轉一次
    try:
        if "lang" not in [c[1] for c in con.execute("PRAGMA table_info(progress)")]:
            for statement in SPLIT_LANGS.split(";"):
                con.execute(statement)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def db():
    """每個執行緒一條連線；WAL 讓讀取不被寫入擋住。"""
    if getattr(local, "path", None) != PATH:
        with setup:
            if PATH not in ready:
                PATH.parent.mkdir(parents=True, exist_ok=True)
                first = sqlite3.connect(PATH, timeout=5, isolation_level=None)
                first.execute("PRAGMA journal_mode=WAL")   # 寫進檔案，之後的連線都沿用
                first.executescript(SCHEMA)
                upgrade(first)
                first.close()
                os.chmod(PATH, 0o600)
                ready.add(PATH)
        con = sqlite3.connect(PATH, timeout=5, isolation_level=None)
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA foreign_keys=ON")
        local.con, local.path = con, PATH
    return local.con


def digest(text):
    """邀請碼和登入權杖只存雜湊，資料庫外流也不能直接使用。"""
    return hashlib.sha256(text.encode()).digest()


def scrypt(password, salt):
    with hashing:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def check_password(password):
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise Problem(f"密碼要 {MIN_PASSWORD} 到 {MAX_PASSWORD} 個字")


def has_users():
    return db().execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def create_user(name, password, role="member"):
    if not NAME.fullmatch(name):
        raise Problem("名稱要 2 到 20 個字，只能用中英文、數字、底線和連字號")
    check_password(password)
    salt = secrets.token_bytes(16)
    try:
        # 編號不重複使用：瀏覽器用編號分開存各人的紀錄，新成員不能接到前一位的
        return db().execute("INSERT INTO users(id, name, salt, pw, role, created) VALUES((SELECT MAX(id) + 1 FROM "
                            "(SELECT id FROM users UNION ALL SELECT id FROM retired)),?,?,?,?,?)",
                            (name, salt, scrypt(password, salt), role, int(time.time()))).lastrowid
    except sqlite3.IntegrityError:
        raise Problem("這個名稱已經有人用了")


def register(name, password, invite):
    """用邀請碼註冊；邀請碼只能用一次。"""
    con = db()
    con.execute("BEGIN IMMEDIATE")
    try:
        if not con.execute("DELETE FROM invites WHERE code=? AND expires>?", (digest(invite.strip()), time.time())).rowcount:
            raise Problem("邀請碼不對或已經過期")
        # 還沒有管理員時，第一個註冊的人就是管理員（邀請碼只有伺服器主人拿得到）
        admin = con.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone()
        uid = create_user(name, password, "member" if admin else "admin")
        con.execute("COMMIT")
        return uid
    except BaseException:
        con.execute("ROLLBACK")   # 名稱重複等情況，邀請碼保留
        raise


def create_invite():
    code = secrets.token_urlsafe(9)
    db().execute("DELETE FROM invites WHERE expires<=?", (time.time(),))
    db().execute("INSERT INTO invites VALUES(?,?)", (digest(code), int(time.time()) + INVITE_DAYS * 86400))
    return code


def verify(name, password):
    row = db().execute("SELECT id, salt, pw FROM users WHERE name=?", (name,)).fetchone()
    uid, salt, pw = row or (None, b"\0" * 16, b"")   # 查無此人也做一次雜湊，回應時間一樣
    ok = hmac.compare_digest(scrypt(password[:MAX_PASSWORD], salt), pw)
    return uid if ok else None


def set_password(uid, password):
    check_password(password)
    salt = secrets.token_bytes(16)
    db().execute("UPDATE users SET salt=?, pw=? WHERE id=?", (salt, scrypt(password, salt), uid))
    db().execute("DELETE FROM sessions WHERE user_id=?", (uid,))   # 其他裝置一併登出


def start_session(uid):
    token = secrets.token_urlsafe(32)
    db().execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
    db().execute("DELETE FROM batches WHERE created<=?", (time.time() - BATCH_DAYS * 86400,))
    db().execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), uid, int(time.time()) + SESSION_DAYS * 86400))
    return token


def session_user(token):
    row = token and db().execute(
        "SELECT u.id, u.name, u.role FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires>?",
        (digest(token), time.time())).fetchone()
    return dict(zip(("id", "name", "role"), row)) if row else None


def end_session(token):
    db().execute("DELETE FROM sessions WHERE token=?", (digest(token),))


def list_users():
    return [dict(zip(("id", "name", "role"), r)) for r in db().execute("SELECT id, name, role FROM users ORDER BY id")]


def delete_user(uid):
    db().execute("DELETE FROM users WHERE id=? AND role<>'admin'", (uid,))


def load_state(uid):
    con = db()
    prefs = con.execute("SELECT prefs FROM users WHERE id=?", (uid,)).fetchone()[0]
    history = {}   # {日期: {語言: 句數}}，最近 60 個有練習的日子
    for day, lang, n in con.execute("SELECT day, lang, sentences FROM progress WHERE user_id=?1 AND day IN (SELECT DISTINCT day "
                                    "FROM progress WHERE user_id=?1 ORDER BY day DESC LIMIT 60) ORDER BY day DESC", (uid,)):
        history.setdefault(day, {})[lang] = n
    return {"prefs": json.loads(prefs),
            "history": history,
            "done": dict(con.execute("SELECT story, times FROM listens WHERE user_id=?", (uid,)))}


def save_prefs(uid, prefs):
    text = json.dumps(prefs, ensure_ascii=False)
    if len(text) <= 2000:   # 太長就不存；截斷會變成讀不回來的 JSON
        db().execute("UPDATE users SET prefs=? WHERE id=?", (text, uid))


def add_sentences(uid, day, count, lang="ru"):
    db().execute("INSERT INTO progress VALUES(?,?,?,?) ON CONFLICT DO UPDATE SET sentences=sentences+excluded.sentences",
                 (uid, day, lang, count))


def add_listen(uid, story, times=1):
    db().execute("INSERT INTO listens VALUES(?,?,?) ON CONFLICT DO UPDATE SET times=times+excluded.times",
                 (uid, story, times))


def record(uid, day, count, story=None, batch=None, lang="ru"):
    """記一批跟讀紀錄。瀏覽器沒收到回應時會用同一個 batch 重送，同一批只算一次。"""
    con = db()
    con.execute("BEGIN IMMEDIATE")
    try:
        if not batch or con.execute("INSERT OR IGNORE INTO batches VALUES(?,?,?)", (uid, batch, int(time.time()))).rowcount:
            if count:
                add_sentences(uid, day, count, lang)
            if story:
                add_listen(uid, story)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def list_words(uid):
    """生字本，新收藏的在前。info 是單字、意思、原句等顯示用的資料。"""
    rows = db().execute("SELECT lang, key, box, due, created, info FROM words WHERE user_id=? ORDER BY created DESC, key", (uid,))
    return [{**json.loads(r[5]), **dict(zip(("lang", "key", "box", "due", "created"), r))} for r in rows]


def save_word(uid, lang, key, box, due, info):
    """收藏或更新複習進度；重送也只會有一筆。"""
    con = db()
    con.execute("BEGIN IMMEDIATE")
    try:
        text = json.dumps(info, ensure_ascii=False)
        if not con.execute("UPDATE words SET box=?, due=?, info=? WHERE user_id=? AND lang=? AND key=?",
                           (box, due, text, uid, lang, key)).rowcount:
            if con.execute("SELECT COUNT(*) FROM words WHERE user_id=?", (uid,)).fetchone()[0] >= MAX_WORDS:
                raise Problem(f"生字本最多 {MAX_WORDS} 個字，請先移除一些")
            con.execute("INSERT INTO words VALUES(?,?,?,?,?,?,?)", (uid, lang, key, box, due, int(time.time()), text))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def delete_word(uid, lang, key):
    db().execute("DELETE FROM words WHERE user_id=? AND lang=? AND key=?", (uid, lang, key))


def add_share(uid, story):
    """同一篇只記一次，保留第一位分享者。"""
    db().execute("INSERT OR IGNORE INTO shares VALUES(?,?,?)", (story, uid, int(time.time())))


def list_shares():
    rows = db().execute("SELECT s.story, s.user_id, u.name, s.created FROM shares s JOIN users u ON u.id=s.user_id "
                        "ORDER BY s.created DESC")
    return [dict(zip(("story", "user_id", "by", "created"), r)) for r in rows]


def remove_share(story, uid, admin=False):
    db().execute("DELETE FROM shares WHERE story=? AND (user_id=? OR ?)", (story, uid, admin))


def main(argv):
    import getpass
    if argv[:1] == ["list"]:
        for u in list_users():
            print(u["name"], u["role"])
        return
    if argv[:1] == ["invite"]:
        print(create_invite())
        return
    if len(argv) < 2 or argv[0] not in ("add", "passwd"):
        sys.exit(__doc__)
    first = getpass.getpass("密碼（至少 8 個字，畫面不顯示）: ")
    if first != getpass.getpass("再輸入一次: "):
        sys.exit("兩次不一樣，沒有寫入。")
    try:
        if argv[0] == "add":
            create_user(argv[1], first, "admin" if "--admin" in argv else "member")
        else:
            row = db().execute("SELECT id FROM users WHERE name=?", (argv[1],)).fetchone()
            if not row:
                sys.exit("沒有這個使用者")
            set_password(row[0], first)
    except Problem as e:
        sys.exit(str(e))
    print("完成。")


if __name__ == "__main__":
    main(sys.argv[1:])
