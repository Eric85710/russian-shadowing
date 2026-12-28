"""公開檔案的快取與壓縮。執行：python3 -m unittest discover tests"""
import gzip, http.client, json, socket, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server, userdb

STORY = "/library/2026-01-01-aaaaaaaa/"


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.lib = Path(tmp.name) / "library"
        self.story = self.lib / "2026-01-01-aaaaaaaa"
        self.story.mkdir(parents=True)
        (self.story / "audio.mp3").write_bytes(b"sound" * 1000)
        (self.story / "meta.json").write_text(json.dumps({"title": "Дом" * 500}, ensure_ascii=False), "utf-8")
        for target, name, value in ((server, "LIB", self.lib), (userdb, "PATH", Path(tmp.name) / "users.db"),
                                    (server.Handler, "log_message", lambda *a: None)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, args=(.05,), daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def get(self, path, method="GET", **headers):
        con = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        con.request(method, path, headers={k.replace("_", "-"): v for k, v in headers.items()})
        r = con.getresponse()
        body = r.read()
        con.close()
        return r.status, body, r.headers

    def test_unchanged_files_are_not_sent_again(self):
        for path in ("/", "/app.js", "/library/index.json", STORY + "audio.mp3", STORY + "meta.json"):
            for encoding in ("identity", "gzip"):
                status, _, h = self.get(path, Accept_Encoding=encoding)
                self.assertEqual(status, 200, path)
                for known in (h["ETag"], "W/" + h["ETag"], '"other", ' + h["ETag"]):
                    again, empty, h2 = self.get(path, Accept_Encoding=encoding, If_None_Match=known)
                    self.assertEqual((again, empty, h2["ETag"]), (304, b"", h["ETag"]), path)
                    self.assertEqual(h2["Cache-Control"], "no-cache")

    def test_changed_file_is_sent(self):
        old = self.get(STORY + "audio.mp3")[2]["ETag"]
        (self.story / "audio.mp3").write_bytes(b"other" * 1000)   # 大小一樣，內容不同
        status, body, _ = self.get(STORY + "audio.mp3", If_None_Match=old)
        self.assertEqual((status, body), (200, b"other" * 1000))

    def test_text_is_compressed_when_accepted(self):
        for path in ("/", "/app.js", "/style.css", STORY + "meta.json"):
            plain, packed = self.get(path), self.get(path, Accept_Encoding="gzip, deflate, br")
            self.assertIsNone(plain[2]["Content-Encoding"])
            self.assertEqual(packed[2]["Content-Encoding"], "gzip")
            self.assertEqual(gzip.decompress(packed[1]), plain[1])
            self.assertLess(len(packed[1]), len(plain[1]) / 2)
            self.assertNotEqual(packed[2]["ETag"], plain[2]["ETag"])
            self.assertEqual(plain[2]["Vary"], "Accept-Encoding")

    def test_not_compressed(self):
        for path, encoding in ((STORY + "audio.mp3", "gzip"), ("/app.js", "gzip;q=0"), ("/app.js", "br"),
                               ("/api/status", "gzip"), ("/api/me", "gzip")):
            self.assertIsNone(self.get(path, Accept_Encoding=encoding)[2]["Content-Encoding"], path)

    def test_head_has_no_body(self):
        status, body, h = self.get("/app.js", "HEAD", Accept_Encoding="gzip")
        self.assertEqual((status, body), (200, b""))
        self.assertGreater(int(h["Content-Length"]), 0)

    def test_browsers_accept_the_etag(self):
        """瀏覽器只理會 HTTP/1.1 回應的 ETag；沒讀完內容的請求不能讓連線繼續用。"""
        con = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        self.addCleanup(con.close)
        for method, path, body in (("GET", "/app.js", None), ("POST", "/api/login", b"x" * 5000)):
            con.request(method, path, body)
            r = con.getresponse()
            r.read()
            self.assertEqual((r.version, r.headers["Connection"], con.sock), (11, "close", None))

    def test_hsts_only_over_https(self):
        for path in ("/", "/api/me", "/nothing"):
            self.assertIsNone(self.get(path)[2]["Strict-Transport-Security"])
            self.assertEqual(self.get(path, X_Forwarded_Proto="https")[2]["Strict-Transport-Security"], "max-age=15552000")

    def test_health(self):
        logged = []
        with mock.patch.object(server.Handler, "log_message", lambda *a: logged.append(a)):
            self.assertEqual(self.get("/healthz")[:2], (200, b"ok"))
            self.assertEqual(logged, [])
            self.get("/api/me")
            self.assertEqual(len(logged), 1)

    def test_malformed_request_gets_an_answer(self):
        with socket.create_connection(self.httpd.server_address, timeout=10) as s:
            s.sendall(b"GET / x HTTP/1.1\r\n\r\n")
            self.assertIn(b"400", s.recv(1000))

    def test_usage_reads_lengths_from_the_index(self):
        index = [{"id": f"2026-01-01-{i:08x}", "level": "A0", "seconds": 10.4} for i in range(3)]   # 沒有檔案也算得出來
        (self.story / "meta.json").write_text(json.dumps({"sentences": [{"end": 5}]}))
        index.append({"id": self.story.name, "level": "B1"})   # 還沒補上長度的舊故事
        (self.lib / "index.json").write_text(json.dumps(index))
        cookie = "rs=" + userdb.start_session(userdb.create_user("dad", "long-enough", "admin"))
        usage = json.loads(self.get("/api/usage", Cookie=cookie)[1])
        self.assertEqual((usage["seconds"], usage["levels"]), (36, {"A0": 3, "B1": 1}))

    def test_empty_library(self):
        self.assertEqual(self.get("/library/index.json")[1], b"[]")


if __name__ == "__main__":
    unittest.main()
