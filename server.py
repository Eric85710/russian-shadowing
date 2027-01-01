#!/usr/bin/env python3
"""跟讀網頁與 API。不持有 Claude token；產文與刪除只寫成請求檔，交給 worker.py。"""
import datetime, gzip, hashlib, json, os, re, threading, time
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import userdb
from common import (CLOCK, DATA, GENRES, LANGS, LEVELS, LIB, MAX_PER_DAY, ROOT, STORY_ID, VOICES,
                    cost, enqueue, pending, read_json, used_on, write_json)

OPEN_ACCESS = os.environ.get("OPEN_ACCESS") == "1"  # 不用登入，任何訪客都能產文、刪除、改排程
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
WORD_TEXT = {"word": 80, "base": 80, "zh": 60, "form": 80, "ipa": 60, "text": 600, "text_zh": 400}   # 生字的文字欄位和長度上限
BATCH = re.compile(r"[0-9a-f]{24}")
WINDOW, PER_IP, PER_NAME = 600, 5, 20   # 十分鐘內可以錯幾次；帳號那層擋得住換 IP 或偽造來源的人
STATIC = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
          "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
STORY_FILES = {"meta.json": "application/json", "audio.mp3": "audio/mpeg",
               "subtitles.srt": "text/plain", "story.md": "text/markdown"}
CSP = ("default-src 'self'; media-src 'self' blob:; img-src 'self' data:; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
failures, lock = {}, threading.Lock()


def used_today():
    return used_on(read_json(DATA / "state.json", {}), datetime.date.today().isoformat())


def accepts_gzip(header):
    for item in header.lower().split(","):
        name, _, q = item.partition(";")
        if name.strip() == "gzip":
            return not re.fullmatch(r"\s*q\s*=\s*0(\.0*)?\s*", q)
    return False


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version, timeout = "ru-shadow", "", 30
    protocol_version = "HTTP/1.1"   # 瀏覽器不理會 HTTP/1.0 回應的 ETag

    def send(self, status, body=b"", ctype="application/json", headers=()):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        if status != 304:   # 304 沒有內容，瀏覽器沿用它存的那份
            text = ctype.startswith("text/") or ctype == "application/json"
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if text else ""))
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")   # 有些錯誤不會讀完請求內容，不能沿用連線
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.https():   # 之後半年瀏覽器一律直接用 HTTPS 連這個網域
            self.send_header("Strict-Transport-Security", "max-age=15552000")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_file(self, body, ctype):
        """公開的檔案：內容沒變就回 304，文字先壓縮。API 回應可能含私密資料，不走這裡也不壓縮。"""
        tag, headers = hashlib.sha256(body).hexdigest()[:32], []
        if ctype != "audio/mpeg":
            headers.append(("Vary", "Accept-Encoding"))
            if len(body) > 500 and accepts_gzip(self.headers.get("Accept-Encoding", "")):
                body, tag = gzip.compress(body, 6, mtime=0), tag + "-gz"
                headers.append(("Content-Encoding", "gzip"))
        headers.append(("ETag", f'"{tag}"'))
        # 中間的代理可能把 ETag 改成弱驗證（W/ 開頭），一樣算相符
        known = [t.strip().removeprefix("W/") for t in self.headers.get("If-None-Match", "").split(",")]
        if f'"{tag}"' in known or "*" in known:
            return self.send(304, headers=[h for h in headers if h[0] != "Content-Encoding"])
        self.send(200, body, ctype, headers)

    def error(self, status, message):
        self.send(status, {"error": message})

    def https(self):
        return self.headers.get("X-Forwarded-Proto") == "https"

    def log_request(self, code="-", size="-"):
        if getattr(self, "path", "") != "/healthz" or code != 200:   # 健康檢查每 30 秒一次，正常時不記
            super().log_request(code, size)

    def token(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get("rs")
        except CookieError:
            return ""
        return c.value if c else ""

    def user(self):
        return userdb.session_user(self.token())

    def unlocked(self):
        """能不能產文。"""
        return OPEN_ACCESS or self.user() is not None

    def is_admin(self):
        """能不能刪除、改排程。"""
        return OPEN_ACCESS or (self.user() or {}).get("role") == "admin"

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in STATIC:
            name, ctype = STATIC[path]
            return self.send_file((ROOT / "web" / name).read_bytes(), ctype)
        if path == "/healthz":
            userdb.has_users()   # 資料庫壞了就不會回 200
            return self.send(200, b"ok", "text/plain")
        if path == "/api/me":
            user = self.user()
            return self.send(200, {"user": user, "accounts": userdb.has_users()})
        if path == "/api/state":
            user = self.user()
            return self.send(200, userdb.load_state(user["id"])) if user else self.error(401, "請先登入")
        if path == "/api/words":
            user = self.user()
            return self.send(200, userdb.list_words(user["id"])) if user else self.error(401, "請先登入")
        if path == "/api/users":
            if (self.user() or {}).get("role") != "admin":
                return self.error(403, "只有管理員能看")
            return self.send(200, userdb.list_users())
        if path == "/api/shares":
            user = self.user()
            return self.shares(user) if user else self.error(401, "請先登入")
        if path == "/api/status":
            return self.status()
        if path == "/api/usage":
            return self.usage()
        if path == "/library/index.json":
            f = LIB / "index.json"
            return self.send_file(f.read_bytes() if f.is_file() else b"[]", "application/json")
        parts = path.split("/")
        if len(parts) == 4 and parts[1] == "library" and STORY_ID.match(parts[2]) \
                and parts[3] in STORY_FILES:
            f = LIB / parts[2] / parts[3]
            if f.is_file():
                return self.send_file(f.read_bytes(), STORY_FILES[parts[3]])
        self.error(HTTPStatus.NOT_FOUND, "找不到這個頁面")

    do_HEAD = do_GET

    def status(self):
        unlocked = self.unlocked()
        job = read_json(DATA / "state.json", {}).get("job")
        if pending("generate"):
            job = {"status": "queued"}
        if job and not unlocked:
            job = {k: job[k] for k in ("status", "stage", "done", "total", "started") if k in job}
        self.send(200, {"now": time.time(), "ai": read_json(DATA / "provider.json", {"name": "claude", "search": True}), "configured": OPEN_ACCESS or userdb.has_users(), "open": OPEN_ACCESS, "unlocked": unlocked, "admin": self.is_admin(), "job": job,
                        "schedule": read_json(DATA / "schedule.json",
                                              {"enabled": False, "time": "07:17", "level": "A0"}),
                        "left": max(0, MAX_PER_DAY - used_today())})

    def usage(self):
        if not self.unlocked():
            return self.error(401, "請先登入")
        levels, seconds = {}, 0
        for e in read_json(LIB / "index.json", []):
            levels[e.get("level", "")] = levels.get(e.get("level", ""), 0) + 1
            if "seconds" in e:
                seconds += e["seconds"]
            elif STORY_ID.match(e.get("id", "")):   # 背景服務還沒補上長度的舊故事
                sentences = read_json(LIB / e["id"] / "meta.json", {}).get("sentences") or [{}]
                seconds += sentences[-1].get("end", 0)
        self.send(200, {"used": used_today(), "limit": MAX_PER_DAY, "levels": levels,
                        "seconds": round(seconds), "log": read_json(DATA / "usage.json", [])})

    def do_POST(self):
        # 只收 JSON：跨站表單無法送出這個 Content-Type
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.error(415, "請用 JSON")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= {"/api/import": 32768, "/api/words": 8192}.get(self.path, 2048):
                return self.error(413, "內容太長")
            body = json.loads(self.rfile.read(size) or b"{}")
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return self.error(400, "格式錯誤")
        public = {"/api/login": self.login, "/api/register": self.register, "/api/logout": self.logout}
        if self.path in public:
            return public[self.path](body)
        mine = {"/api/password": self.password, "/api/progress": self.progress, "/api/prefs": self.prefs,
                "/api/words": self.save_word, "/api/words/delete": self.delete_word, "/api/share": self.share, "/api/unshare": self.unshare, "/api/import": self.import_guest, "/api/invite": self.invite, "/api/users/delete": self.delete_user}
        if self.path in mine:
            user = self.user()
            return mine[self.path](body, user) if user else self.error(401, "請先登入")
        route = {"/api/generate": self.generate, "/api/schedule": self.schedule,
                 "/api/delete": self.delete}.get(self.path)
        if not route:
            return self.error(404, "找不到這個功能")
        if not self.unlocked():
            return self.error(401, "請先登入")
        if route != self.generate and not self.is_admin():
            return self.error(403, "只有管理員能做這件事")
        with lock:
            route(body)

    # ---------- 帳號 ----------
    def client(self):
        return self.headers.get("X-Real-IP") or self.client_address[0]

    def attempt(self, name=None):
        """驗證前先記一次失敗，同時送出再多次也不會超過上限；成功後用 forgive 扣回。
        已達上限時回傳 None。"""
        limits = {("ip", self.client()): PER_IP}
        if name is not None:
            limits["name", name[:20].lower()] = PER_NAME
        now = time.time()
        with lock:
            for key in list(failures):
                failures[key] = [t for t in failures[key] if t > now - WINDOW]
                if not failures[key]:
                    del failures[key]
            if any(len(failures.get(key, ())) >= most for key, most in limits.items()):
                return None
            for key in limits:
                failures.setdefault(key, []).append(now)
        return now, tuple(limits)

    def forgive(self, attempt):
        now, keys = attempt
        with lock:
            for key in keys:
                if now in failures.get(key, ()):
                    failures[key].remove(now)

    def signed_in(self, uid):
        secure = "; Secure" if self.https() else ""
        self.send(200, {}, headers=[("Set-Cookie", f"rs={userdb.start_session(uid)}; Path=/; HttpOnly; "
                                     f"SameSite=Strict; Max-Age={userdb.SESSION_DAYS * 86400}{secure}")])

    def login(self, body):
        name = str(body.get("name", ""))
        attempt = self.attempt(name)
        if not attempt:
            return self.error(429, "錯太多次，請十分鐘後再試")
        uid = userdb.verify(name, str(body.get("password", "")))
        if uid is None:
            return self.error(401, "名稱或密碼不對")
        self.forgive(attempt)
        self.signed_in(uid)

    def register(self, body):
        attempt = self.attempt()
        if not attempt:
            return self.error(429, "錯太多次，請十分鐘後再試")
        try:
            uid = userdb.register(str(body.get("name", "")), str(body.get("password", "")), str(body.get("invite", "")))
        except userdb.Problem as e:
            return self.error(400, str(e))
        self.forgive(attempt)
        self.signed_in(uid)

    def logout(self, body):
        userdb.end_session(self.token())
        self.send(200, {}, headers=[("Set-Cookie", "rs=; Path=/; Max-Age=0")])

    def password(self, body, user):
        attempt = self.attempt(user["name"])
        if not attempt:
            return self.error(429, "錯太多次，請十分鐘後再試")
        if userdb.verify(user["name"], str(body.get("old", ""))) is None:
            return self.error(401, "目前的密碼不對")
        self.forgive(attempt)
        try:
            userdb.set_password(user["id"], str(body.get("new", "")))
        except userdb.Problem as e:
            return self.error(400, str(e))
        self.signed_in(user["id"])

    def progress(self, body, user):
        day, count, story = str(body.get("day", "")), body.get("sentences", 0), str(body.get("story", ""))
        lang = body.get("lang", "ru")   # 更新前存在裝置上、還沒送出的紀錄沒有語言
        if lang not in LANGS or not DAY.fullmatch(day) or type(count) is not int or not 0 < count <= 1000:
            count = 0
        batch = str(body.get("batch", ""))
        userdb.record(user["id"], day, count, story if STORY_ID.match(story) else None,
                      batch if BATCH.fullmatch(batch) else None, lang)
        self.send(200, {})

    def prefs(self, body, user):
        userdb.save_prefs(user["id"], body)
        self.send(200, {})

    def save_word(self, body, user):
        lang, key, box, due, line = (body.get(k) for k in ("lang", "key", "box", "due", "line"))
        story = str(body.get("story", ""))
        if lang not in LANGS or not isinstance(key, str) or not 0 < len(key) <= 80 or not STORY_ID.match(story) \
                or any(type(n) is not int or not 0 <= n <= most for n, most in ((box, 6), (due, 2**40), (line, 999))):
            return self.error(400, "生字資料不正確")
        info = {k: str(body.get(k) or "")[:most] for k, most in WORD_TEXT.items()}
        try:
            userdb.save_word(user["id"], lang, key, box, due, {**info, "story": story, "line": line})
        except userdb.Problem as e:
            return self.error(400, str(e))
        self.send(200, {})

    def delete_word(self, body, user):
        userdb.delete_word(user["id"], str(body.get("lang", "")), str(body.get("key", "")))
        self.send(200, {})

    def import_guest(self, body, user):
        """第一次登入時，把這台裝置上訪客的紀錄搬進帳號。帳號已有紀錄就不動。"""
        now = userdb.load_state(user["id"])
        history, done = body.get("history"), body.get("done")
        if not now["history"] and not now["done"]:
            for day, n in list(history.items())[:60] if isinstance(history, dict) else []:
                for lang, count in (n if isinstance(n, dict) else {"ru": n}).items():
                    if DAY.fullmatch(day) and lang in LANGS and type(count) is int and 0 < count <= 100000:
                        userdb.add_sentences(user["id"], day, count, lang)
            for sid, n in list(done.items())[:500] if isinstance(done, dict) else []:
                if STORY_ID.match(sid) and type(n) is int and 0 < n <= 100000:
                    userdb.add_listen(user["id"], sid, n)
        self.send(200, {})

    def invite(self, body, user):
        if user["role"] != "admin":
            return self.error(403, "只有管理員能邀請")
        self.send(200, {"code": userdb.create_invite(), "days": userdb.INVITE_DAYS})

    def delete_user(self, body, user):
        if user["role"] != "admin":
            return self.error(403, "只有管理員能移除帳號")
        if type(body.get("id")) is int:
            userdb.delete_user(body["id"])
        self.send(200, {})

    # ---------- 分享 ----------
    def shares(self, user):
        stories = {e.get("id"): e for e in read_json(LIB / "index.json", [])}
        self.send(200, [{"story": r["story"], "title": stories[r["story"]].get("title", ""),
                         "lang": stories[r["story"]].get("lang", "ru"),
                         "level": stories[r["story"]].get("level", ""), "by": r["by"], "created": r["created"],
                         "removable": r["user_id"] == user["id"] or user["role"] == "admin"}
                        for r in userdb.list_shares() if r["story"] in stories])   # 已刪除的故事不列

    def share(self, body, user):
        story = str(body.get("story", ""))
        if not STORY_ID.match(story) or not (LIB / story / "meta.json").is_file():
            return self.error(404, "找不到這篇文章")
        userdb.add_share(user["id"], story)
        self.send(200, {})

    def unshare(self, body, user):
        userdb.remove_share(str(body.get("story", "")), user["id"], user["role"] == "admin")
        self.send(200, {})

    # ---------- 故事 ----------
    def generate(self, body):
        level, voice = body.get("level"), body.get("voice", "female")
        genre, lang = body.get("genre", "story"), body.get("lang", "ru")
        if lang not in LANGS or level not in LEVELS or voice not in VOICES[lang] or genre not in GENRES:
            return self.error(400, "語言、類型、等級或聲音不正確")
        if genre != "story" and not read_json(DATA / "provider.json", {}).get("search", True):
            return self.error(400, "目前的 AI 不支援上網搜尋，只能產分級故事")
        default = {"story": "daily life", "news": "the most important news this week",
                   "tech": "a current technology topic"}[genre]
        topic = " ".join(str(body.get("topic", "")).split())[:80] or default
        job = read_json(DATA / "state.json", {}).get("job") or {}
        if pending("generate") or job.get("status") == "running":
            return self.error(409, "正在產生上一篇，請稍等")
        if used_today() + cost(genre, level) > MAX_PER_DAY:
            return self.error(429, "今天的額度不夠了（長文算 3 篇），明天再來")
        enqueue({"type": "generate", "lang": lang, "genre": genre, "level": level, "voice": voice, "topic": topic,
                 "by": (self.user() or {}).get("name", "")})
        self.send(202, {})

    def schedule(self, body):
        enabled, clock, level = body.get("enabled"), str(body.get("time", "")), body.get("level")
        lang = body.get("lang", "ru")
        if not isinstance(enabled, bool) or not CLOCK.match(clock) or level not in LEVELS or lang not in LANGS:
            return self.error(400, "排程設定不正確")
        write_json(DATA / "schedule.json", {"enabled": enabled, "time": clock, "level": level, "lang": lang})
        self.send(200, {})

    def delete(self, body):
        sid = str(body.get("id", ""))
        if not STORY_ID.match(sid):
            return self.error(400, "故事編號不正確")
        enqueue({"type": "delete", "id": sid})
        self.send(202, {})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    ThreadingHTTPServer(("0.0.0.0" if os.environ.get("IN_DOCKER") else "127.0.0.1", port),
                        Handler).serve_forever()
