"""生字本的 API 與資料庫。執行：python3 -m unittest discover tests"""
import http.client, json, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server, userdb

CAT = {"lang": "ru", "key": "кот", "word": "кота", "base": "кот", "zh": "貓", "form": "名詞", "ipa": "", "story": "2026-01-01-aaaaaaaa",
       "line": 2, "text": "Я ви́жу кота.", "text_zh": "我看見貓。", "box": 0, "due": 0}


class Words(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        for target, name, value in ((userdb, "PATH", Path(tmp.name) / "users.db"), (server.Handler, "log_message", lambda *a: None)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, args=(.05,), daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.ids = [userdb.create_user(n, "long-enough") for n in ("kid", "mom")]
        self.kid, self.mom = ("rs=" + userdb.start_session(i) for i in self.ids)

    def call(self, path, body=None, cookie=""):
        con = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        con.request("GET" if body is None else "POST", "/api/" + path, None if body is None else json.dumps(body, ensure_ascii=False).encode(),
                    {"Cookie": cookie, "Content-Type": "application/json"})
        r = con.getresponse()
        data = json.loads(r.read())
        con.close()
        return r.status, data

    def test_save_review_and_delete(self):
        self.assertEqual(self.call("words", CAT, self.kid)[0], 200)
        self.assertEqual(self.call("words", {**CAT, "box": 1, "due": 99}, self.kid)[0], 200)   # 複習後更新，不會變兩筆
        rows = self.call("words", cookie=self.kid)[1]
        self.assertEqual(len(rows), 1)
        self.assertEqual({k: rows[0][k] for k in CAT}, {**CAT, "box": 1, "due": 99})
        self.assertEqual(self.call("words", cookie=self.mom)[1], [])   # 各人分開
        self.call("words/delete", {"lang": "ru", "key": "кот"}, self.mom)
        self.assertEqual(len(userdb.list_words(self.ids[0])), 1)
        self.call("words/delete", {"lang": "ru", "key": "кот"}, self.kid)
        self.assertEqual(userdb.list_words(self.ids[0]), [])

    def test_login_is_required(self):
        for path, body in (("words", None), ("words", CAT), ("words/delete", CAT)):
            self.assertEqual(self.call(path, body)[0], 401)

    def test_bad_data_is_refused(self):
        for change in ({"lang": "fr"}, {"key": ""}, {"key": "x" * 81}, {"key": 5}, {"story": "../x"}, {"box": 7}, {"box": True},
                       {"due": -1}, {"due": 1.5}, {"line": None}):
            self.assertEqual(self.call("words", {**CAT, **change}, self.kid)[0], 400, change)

    def test_long_sentence_fits(self):
        self.assertEqual(self.call("words", {**CAT, "text": "я" * 700, "text_zh": "中" * 500}, self.kid)[0], 200)
        self.assertEqual(len(userdb.list_words(self.ids[0])[0]["text"]), 600)

    def test_limit_still_allows_review(self):
        with mock.patch.object(userdb, "MAX_WORDS", 1):
            self.call("words", CAT, self.kid)
            self.assertEqual(self.call("words", {**CAT, "key": "дом"}, self.kid)[0], 400)
            self.assertEqual(self.call("words", {**CAT, "box": 2}, self.kid)[0], 200)

    def test_words_go_away_with_the_account(self):
        self.call("words", CAT, self.kid)
        userdb.delete_user(self.ids[0])
        self.assertEqual(userdb.db().execute("SELECT COUNT(*) FROM words").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
