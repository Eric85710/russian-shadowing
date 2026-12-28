"""不連任何 AI：用假的指令列工具和本機假 API 檢查各 provider。
執行：python3 -m unittest discover tests   （需要 Linux 或 macOS）"""
import json, os, stat, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pipeline, providers

STORY = {"title": "Тест", "title_zh": "測試", "sentences": [{"ru": "Дом.", "zh": "房子。"}]}
TEXT = json.dumps(STORY, ensure_ascii=False)

FAKE = {
    "claude": '''sys.stdin.read()
assert "ANTHROPIC_API_KEY" not in os.environ and "OPENAI_API_KEY" not in os.environ
print(json.dumps({"result": TEXT, "usage": {"input_tokens": 3, "output_tokens": 4}}))''',
    "codex": '''a = sys.argv
assert a[1:3] == ["exec", "-"] and a[a.index("--sandbox") + 1] == "read-only"
assert 'web_search="live"' in a and "Topic" in sys.stdin.read()
assert "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ
open(a[a.index("--output-last-message") + 1], "w").write("好的：" + TEXT)''',
    "agy": '''assert sys.argv[1] == "-p" and "Topic" in sys.argv[2] and "--sandbox" in sys.argv
print(json.dumps({"status": "SUCCESS", "response": "```json\\n" + TEXT + "\\n```", "usage": {"output_tokens": 5}}))''',
}


class Api(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/chat/completions" and body["model"] == "local-model"
        out = json.dumps({"choices": [{"message": {"content": "<think>{}</think>" + TEXT}}],
                          "usage": {"prompt_tokens": 1, "completion_tokens": 2}}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(out)

    def log_message(self, *a):
        pass


class Providers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = dict(os.environ)
        for name, code in FAKE.items():
            f = Path(cls.tmp.name) / name
            f.write_text(f"#!{sys.executable}\nimport json, os, sys\nTEXT = {TEXT!r}\n{code}\n", "utf-8")
            f.chmod(f.stat().st_mode | stat.S_IXUSR)
        cls.api = HTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=cls.api.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.api.shutdown(); cls.tmp.cleanup()

    def use(self, provider, **extra):
        os.environ.clear(); os.environ.update(self.env)
        os.environ.update(AI_PROVIDER=provider, HOME=self.tmp.name, PYTHONIOENCODING="utf-8",
                          CLAUDE_BIN=f"{self.tmp.name}/claude", CODEX_BIN=f"{self.tmp.name}/codex",
                          AGY_BIN=f"{self.tmp.name}/agy", CLAUDE_CODE_OAUTH_TOKEN="x", ANTHROPIC_API_KEY="x",
                          OPENAI_API_KEY="x", **extra)

    def check(self, genre="story"):
        story = pipeline.generate("A0", "food", genre)
        self.assertEqual(story["title"], "Тест")

    def test_claude(self):
        self.use("claude"); self.check()
        self.assertEqual(providers.last_usage["output"], 4)

    def test_codex_with_search(self):
        self.use("codex"); self.check("news")

    def test_antigravity(self):
        self.use("antigravity"); self.check()

    def test_openai_compatible(self):
        self.use("openai", LLM_MODEL="local-model", OPENAI_BASE_URL=f"http://127.0.0.1:{self.api.server_port}/v1")
        self.check()
        self.assertEqual(providers.last_usage["output"], 2)

    def test_no_search_provider_refuses_news(self):
        self.use("openai", LLM_MODEL="local-model")
        with self.assertRaises(SystemExit):
            pipeline.generate("B2", "x", "news")

    def test_alignment_handles_split_and_latin_words(self):
        marks = [(0.1, 0.4, "Компа"), (0.5, 0.4, "ния"), (0.9, 0.8, "Энвидия"), (1.8, 0.4, "ждёт")]
        spans = pipeline.align("Компа́ния NVIDIA — ждёт", marks, 10)
        self.assertEqual(spans, [[10.1, 10.9], [10.9, 11.8], None, [11.8, 12.2]])


if __name__ == "__main__":
    unittest.main()
