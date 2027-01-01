"""帳號與權限：啟動一個真的伺服器（不連任何 AI）。執行：python3 -m unittest discover tests"""
import collections, http.client, json, os, sqlite3, sys, tempfile, threading, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server, userdb


class Accounts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        userdb.PATH = Path(self.tmp.name) / "users.db"
        server.OPEN_ACCESS = False
        server.failures.clear()
        server.Handler.log_message = lambda *a: None
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        userdb.create_user("爸爸", "admin-pass-1", "admin")

    def call(self, path, body=None, cookie="", ip="10.0.0.1"):
        con = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        headers = {"Cookie": cookie, "X-Real-IP": ip, "Content-Type": "application/json"}
        con.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        r = con.getresponse()
        data, new = json.loads(r.read() or b"{}"), r.headers.get("Set-Cookie", "").split(";")[0]
        con.close()
        return r.status, data, new

    def login(self, name="爸爸", password="admin-pass-1"):
        status, _, cookie = self.call("/api/login", {"name": name, "password": password})
        self.assertEqual(status, 200)
        return cookie

    def member(self):
        code = self.call("/api/invite", {}, self.login())[1]["code"]
        status, _, cookie = self.call("/api/register", {"name": "kid", "password": "kid-pass-1", "invite": code})
        self.assertEqual(status, 200)
        return cookie, code

    def test_visitor_cannot_change_anything(self):
        for path in ("generate", "delete", "schedule", "invite", "progress", "prefs", "users/delete"):
            self.assertEqual(self.call("/api/" + path, {})[0], 401, path)
        self.assertEqual(self.call("/api/users")[0], 403)
        self.assertEqual(self.call("/api/state")[0], 401)

    def test_first_registration_becomes_admin(self):
        userdb.PATH = Path(self.tmp.name) / "empty.db"
        for name, role in (("first", "admin"), ("second", "member")):
            body = {"name": name, "password": "long-enough", "invite": userdb.create_invite()}
            cookie = self.call("/api/register", body)[2]
            self.assertEqual(self.call("/api/me", cookie=cookie)[1]["user"]["role"], role)

    def test_register_needs_unused_invite(self):
        new = {"name": "x2", "password": "long-enough"}
        self.assertEqual(self.call("/api/register", {**new, "invite": "guess"})[0], 400)
        _, code = self.member()
        self.assertEqual(self.call("/api/register", {**new, "invite": code})[0], 400)

    def test_failed_register_keeps_invite(self):
        code = userdb.create_invite()
        self.assertEqual(self.call("/api/register", {"name": "爸爸", "password": "long-enough", "invite": code})[0], 400)
        self.assertEqual(self.call("/api/register", {"name": "mom", "password": "short", "invite": code})[0], 400)
        self.assertEqual(self.call("/api/register", {"name": "mom", "password": "long-enough", "invite": code})[0], 200)

    def test_bad_names(self):
        for name in ("a", "ab\n", "<b>", "x" * 21):
            with self.assertRaises(userdb.Problem):
                userdb.create_user(name, "long-enough")

    def test_member_limits(self):
        kid, _ = self.member()
        self.assertEqual(self.call("/api/status", cookie=kid)[1]["admin"], False)
        for path in ("delete", "schedule", "invite", "users/delete"):
            self.assertEqual(self.call("/api/" + path, {"id": 1}, kid)[0], 403, path)
        self.assertEqual(self.call("/api/users", cookie=kid)[0], 403)

    def test_progress_is_per_user(self):
        kid, _ = self.member()
        dad = self.login()
        self.call("/api/progress", {"day": "2026-01-02", "sentences": 3}, kid)
        self.call("/api/progress", {"day": "2026-01-02", "sentences": 2}, kid)
        self.call("/api/prefs", {"accent": "green"}, kid)
        self.call("/api/prefs", {"big": "x" * 1990}, kid)   # 太長：不存，原本的保留
        state = self.call("/api/state", cookie=kid)[1]
        self.assertEqual((state["history"], state["prefs"]), ({"2026-01-02": {"ru": 5}}, {"accent": "green"}))
        self.assertEqual(self.call("/api/state", cookie=dad)[1]["history"], {})

    def test_import_only_into_empty_account(self):
        kid, _ = self.member()
        self.call("/api/import", {"history": {"2026-01-01": 4, "bad": 1}, "done": {}}, kid)
        self.call("/api/import", {"history": {"2026-01-03": 9}, "done": {}}, kid)
        self.assertEqual(self.call("/api/state", cookie=kid)[1]["history"], {"2026-01-01": {"ru": 4}})

    def test_password_change_and_logout_end_sessions(self):
        first, second = self.login(), self.login()
        status, _, new = self.call("/api/password", {"old": "admin-pass-1", "new": "admin-pass-2"}, first)
        self.assertEqual(status, 200)
        self.assertIsNone(self.call("/api/me", cookie=second)[1]["user"])
        self.call("/api/logout", {}, new)
        self.assertIsNone(self.call("/api/me", cookie=new)[1]["user"])

    def test_removed_member_is_signed_out(self):
        kid, _ = self.member()
        uid = self.call("/api/me", cookie=kid)[1]["user"]["id"]
        self.call("/api/users/delete", {"id": uid}, self.login())
        self.assertIsNone(self.call("/api/me", cookie=kid)[1]["user"])

    def test_shares(self):
        lib = Path(self.tmp.name) / "lib"
        (lib / "2026-01-01-aaaaaaaa").mkdir(parents=True)
        (lib / "2026-01-01-aaaaaaaa" / "meta.json").write_text("{}")
        (lib / "index.json").write_text(json.dumps([{"id": "2026-01-01-aaaaaaaa", "title": "Дом", "level": "A0"}]))
        old, server.LIB = server.LIB, lib
        self.addCleanup(setattr, server, "LIB", old)
        kid, _ = self.member()
        dad, story = self.login(), {"story": "2026-01-01-aaaaaaaa"}
        self.assertEqual(self.call("/api/share", story)[0], 401)
        self.assertEqual(self.call("/api/shares")[0], 401)
        self.assertEqual(self.call("/api/share", {"story": "2026-01-01-bbbbbbbb"}, kid)[0], 404)
        self.assertEqual(self.call("/api/share", story, dad)[0], 200)
        self.call("/api/unshare", story, kid)   # 別人分享的，成員移不掉
        rows = self.call("/api/shares", cookie=kid)[1]
        self.assertEqual([(r["title"], r["by"], r["removable"]) for r in rows], [("Дом", "爸爸", False)])
        self.call("/api/unshare", story, dad)
        self.assertEqual(self.call("/api/shares", cookie=dad)[1], [])

    def test_lockout(self):
        for _ in range(5):
            self.assertEqual(self.call("/api/login", {"name": "爸爸", "password": "nope"})[0], 401)
        self.assertEqual(self.call("/api/login", {"name": "爸爸", "password": "admin-pass-1"})[0], 429)
        self.assertEqual(self.call("/api/login", {"name": "爸爸", "password": "admin-pass-1"}, ip="10.0.0.2")[0], 200)

    def bad_login(self, name="爸爸", ip="10.0.0.1"):
        return self.call("/api/login", {"name": name, "password": "nope"}, ip=ip)[0]

    def test_lockout_holds_for_simultaneous_logins(self):
        results, real = [], userdb.verify
        gate = threading.Barrier(5)   # 放行的 5 個都停在驗證裡，其他的必須已經被擋下

        def slow(*args):
            gate.wait(10)
            return real(*args)
        userdb.verify = slow
        self.addCleanup(setattr, userdb, "verify", real)
        threads = [threading.Thread(target=lambda: results.append(self.bad_login())) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(collections.Counter(results), {401: 5, 429: 15})

    def test_lockout_per_account_when_ip_changes(self):
        got = [self.bad_login(ip=f"10.1.0.{i}") for i in range(25)]
        self.assertEqual(got, [401] * 20 + [429] * 5)
        self.assertEqual(self.bad_login("someone", ip="10.1.0.99"), 401)   # 不影響其他帳號

    def test_successful_logins_do_not_count(self):
        for _ in range(4):
            self.bad_login()
        for _ in range(8):
            self.login()
        self.assertEqual(self.bad_login(), 401)
        self.assertEqual(self.bad_login(), 429)

    def test_progress_is_split_by_language(self):
        kid, _ = self.member()
        for lang, n in (("en", 2), ("ru", 1), ("en", 3), ("fr", 9), (["en"], 9)):   # 不認得的語言不記
            self.assertEqual(self.call("/api/progress", {"day": "2026-01-02", "sentences": n, "lang": lang}, kid)[0], 200)
        self.assertEqual(self.call("/api/state", cookie=kid)[1]["history"], {"2026-01-02": {"ru": 1, "en": 5}})
        uid = userdb.create_user("mom", "long-enough")
        for i in range(70):
            for lang in ("ru", "en"):
                userdb.add_sentences(uid, f"2026-{i // 28 + 1:02}-{i % 28 + 1:02}", 1, lang)
        self.assertEqual(len(userdb.load_state(uid)["history"]), 60)   # 算天數，不是算筆數

    def test_guest_history_with_languages_is_imported(self):
        kid, _ = self.member()
        self.call("/api/import", {"history": {"2026-01-01": {"ru": 4, "en": 2, "xx": 1, "fr": "a"}, "2026-01-02": 3}}, kid)
        self.assertEqual(self.call("/api/state", cookie=kid)[1]["history"], {"2026-01-02": {"ru": 3}, "2026-01-01": {"ru": 4, "en": 2}})

    def test_old_database_is_upgraded_once(self):
        path = Path(self.tmp.name) / "old.db"
        con = sqlite3.connect(path)
        con.executescript(userdb.SCHEMA.replace("day TEXT NOT NULL, lang TEXT NOT NULL,", "day TEXT NOT NULL,").replace("PRIMARY KEY(user_id, day, lang)", "PRIMARY KEY(user_id, day)")
                          + "INSERT INTO users VALUES(1,'dad',x'00',x'00','admin','{}',0); INSERT INTO progress VALUES(1,'2026-01-01',7),(1,'2026-01-02',5);")
        con.close()
        userdb.PATH = path
        want = {"2026-01-02": {"ru": 5}, "2026-01-01": {"ru": 7}}
        for _ in range(2):
            self.assertEqual(userdb.load_state(1)["history"], want)
            userdb.ready.discard(path)   # 當成重新啟動
            userdb.local.path = None
        userdb.add_sentences(1, "2026-01-02", 1, "en")
        userdb.delete_user(1)   # 管理員不能刪，紀錄還在
        self.assertEqual(userdb.load_state(1)["history"]["2026-01-02"], {"ru": 5, "en": 1})
        self.assertEqual(userdb.db().execute("SELECT name FROM sqlite_master WHERE name='progress_old'").fetchall(), [])

    def test_resent_progress_counts_once(self):
        kid, _ = self.member()
        dad, story = self.login(), "2026-01-01-aaaaaaaa"
        one, two = {"batch": "a" * 24, "day": "2026-01-02", "sentences": 3}, {"batch": "b" * 24, "story": story}
        for body in (one, one, two, two, {**one, "batch": "c" * 24}):
            self.assertEqual(self.call("/api/progress", body, kid)[0], 200)
        self.call("/api/progress", one, dad)   # 別人用到相同編號也各算各的
        state = self.call("/api/state", cookie=kid)[1]
        self.assertEqual((state["history"], state["done"]), ({"2026-01-02": {"ru": 6}}, {story: 1}))
        self.assertEqual(self.call("/api/state", cookie=dad)[1]["history"], {"2026-01-02": {"ru": 3}})

    def test_user_ids_are_never_reused(self):
        first = userdb.create_user("kid", "long-enough")
        userdb.delete_user(first)
        self.assertGreater(userdb.create_user("kid2", "long-enough"), first)

    def test_existing_database_is_upgraded(self):
        path = Path(self.tmp.name) / "old.db"
        con = sqlite3.connect(path)
        con.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            salt BLOB NOT NULL, pw BLOB NOT NULL, role TEXT NOT NULL, prefs TEXT NOT NULL DEFAULT '{}',
            created INTEGER NOT NULL);
            INSERT INTO users VALUES(1,'dad',x'00',x'00','admin','{}',0),(2,'kid',x'00',x'00','member','{}',0);""")
        con.close()
        userdb.PATH = path
        userdb.delete_user(2)
        self.assertEqual(userdb.create_user("kid2", "long-enough"), 3)
        userdb.record(1, "2026-01-02", 2, batch="a" * 24)
        self.assertEqual(userdb.load_state(1)["history"], {"2026-01-02": {"ru": 2}})

    def test_nothing_secret_stored_in_plain_text(self):
        cookie = self.login()
        code = userdb.create_invite()
        userdb.db().execute("PRAGMA wal_checkpoint(TRUNCATE)")
        raw = userdb.PATH.read_bytes()
        for secret in ("admin-pass-1", cookie[3:], code):
            self.assertNotIn(secret.encode(), raw)


if __name__ == "__main__":
    unittest.main()
