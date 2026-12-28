"""公開檔案的快取與壓縮。執行：python3 -m unittest discover tests"""
import gzip, http.client, json, sys, tempfile, threading, unittest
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

    def test_empty_library(self):
        self.assertEqual(self.get("/library/index.json")[1], b"[]")


if __name__ == "__main__":
    unittest.main()
