#!/usr/bin/env python3
"""跟讀網頁與 API。不持有 Claude token；產文與刪除只寫成請求檔，交給 worker.py。"""
import datetime, hashlib, hmac, json, os, threading, time
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from common import (CLOCK, DATA, GENRES, LEVELS, LIB, MAX_PER_DAY, ROOT, STORY_ID, VOICES,
                    cost, enqueue, pending, read_json, write_json)

PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
OPEN_ACCESS = os.environ.get("OPEN_ACCESS") == "1"  # 不用密碼，任何訪客都能管理
SESSION_DAYS = 30
STATIC = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
          "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
STORY_FILES = {"meta.json": "application/json", "audio.mp3": "audio/mpeg",
               "subtitles.srt": "text/plain", "story.md": "text/markdown"}
CSP = ("default-src 'self'; media-src 'self' blob:; img-src 'self' data:; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
failures, lock = {}, threading.Lock()


def sign(expiry):
    return hmac.new(PASSWORD.encode(), str(expiry).encode(), hashlib.sha256).hexdigest()


def session_ok(value):
    expiry, _, mac = value.partition(".")
    return bool(PASSWORD) and expiry.isdigit() and int(expiry) > time.time() \
        and hmac.compare_digest(mac.encode(), sign(int(expiry)).encode())


def used_today():
    today = read_json(DATA / "state.json", {}).get("today", {})
    return today.get("count", 0) if today.get("date") == datetime.date.today().isoformat() else 0


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version, timeout = "ru-shadow", "", 30

    def send(self, status, body=b"", ctype="application/json", headers=()):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        text = ctype.startswith("text/") or ctype == "application/json"
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if text else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def error(self, status, message):
        self.send(status, {"error": message})

    def unlocked(self):
        if OPEN_ACCESS:
            return True
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get("rs")
        except CookieError:
            return False
        return bool(c) and session_ok(c.value)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in STATIC:
            name, ctype = STATIC[path]
            return self.send(200, (ROOT / "web" / name).read_bytes(), ctype)
        if path == "/api/status":
            return self.status()
        if path == "/api/usage":
            return self.usage()
        if path == "/library/index.json":
            return self.send(200, read_json(LIB / "index.json", []))
        parts = path.split("/")
        if len(parts) == 4 and parts[1] == "library" and STORY_ID.match(parts[2]) \
                and parts[3] in STORY_FILES:
            f = LIB / parts[2] / parts[3]
            if f.is_file():
                return self.send(200, f.read_bytes(), STORY_FILES[parts[3]])
        self.error(HTTPStatus.NOT_FOUND, "找不到這個頁面")

    do_HEAD = do_GET

    def status(self):
        unlocked = self.unlocked()
        job = read_json(DATA / "state.json", {}).get("job")
        if pending("generate"):
            job = {"status": "queued"}
        if job and not unlocked:
            job = {k: job[k] for k in ("status", "stage", "done", "total", "started") if k in job}
        self.send(200, {"now": time.time(), "ai": read_json(DATA / "provider.json", {"name": "claude", "search": True}), "configured": OPEN_ACCESS or bool(PASSWORD), "open": OPEN_ACCESS, "unlocked": unlocked, "job": job,
                        "schedule": read_json(DATA / "schedule.json",
                                              {"enabled": False, "time": "07:17", "level": "A0"}),
                        "left": max(0, MAX_PER_DAY - used_today())})

    def usage(self):
        if not self.unlocked():
            return self.error(401, "請先輸入密碼")
        levels, seconds = {}, 0
        for e in read_json(LIB / "index.json", []):
            levels[e.get("level", "")] = levels.get(e.get("level", ""), 0) + 1
            if STORY_ID.match(e.get("id", "")):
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
            if not 0 <= size <= 2048:
                return self.error(413, "內容太長")
            body = json.loads(self.rfile.read(size) or b"{}")
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return self.error(400, "格式錯誤")
        if self.path == "/api/login":
            return self.login(body)
        if self.path == "/api/logout":
            return self.send(200, {}, headers=[("Set-Cookie", "rs=; Path=/; Max-Age=0")])
        if not self.unlocked():
            return self.error(401, "請先輸入密碼")
        route = {"/api/generate": self.generate, "/api/schedule": self.schedule,
                 "/api/delete": self.delete}.get(self.path)
        if not route:
            return self.error(404, "找不到這個功能")
        with lock:
            route(body)

    def login(self, body):
        if not PASSWORD:
            return self.error(403, "伺服器還沒設定密碼")
        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        with lock:
            recent = [t for t in failures.get(ip, []) if t > time.time() - 600]
            if len(recent) >= 5:
                return self.error(429, "錯太多次，請十分鐘後再試")
            given = str(body.get("password", ""))
            if not hmac.compare_digest(given.encode(), PASSWORD.encode()):
                failures[ip] = recent + [time.time()]
                return self.error(401, "密碼不對")
            failures.pop(ip, None)
        expiry = int(time.time()) + SESSION_DAYS * 86400
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        self.send(200, {}, headers=[("Set-Cookie",
                  f"rs={expiry}.{sign(expiry)}; Path=/; HttpOnly; SameSite=Strict; "
                  f"Max-Age={SESSION_DAYS * 86400}{secure}")])

    def generate(self, body):
        level, voice = body.get("level"), body.get("voice", "female")
        genre = body.get("genre", "story")
        if level not in LEVELS or voice not in VOICES or genre not in GENRES:
            return self.error(400, "類型、等級或聲音不正確")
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
        enqueue({"type": "generate", "genre": genre, "level": level, "voice": voice, "topic": topic})
        self.send(202, {})

    def schedule(self, body):
        enabled, clock, level = body.get("enabled"), str(body.get("time", "")), body.get("level")
        if not isinstance(enabled, bool) or not CLOCK.match(clock) or level not in LEVELS:
            return self.error(400, "排程設定不正確")
        write_json(DATA / "schedule.json", {"enabled": enabled, "time": clock, "level": level})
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
