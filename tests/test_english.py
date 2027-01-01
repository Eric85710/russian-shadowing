"""學英文：產文、標註、去重、API（不連 AI、不合成語音）。執行：python3 -m unittest discover tests"""
import asyncio, contextlib, io, json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import common, pipeline, providers, server, worker

STORY = {"title": "My Cat", "title_zh": "我的貓", "sentences": [{"en": "I don’t have 2 cats.", "zh": "我沒有兩隻貓。"}]}
GLOSS = {"sentences": [{"n": 1, "words": [["I", "我", "I", "代名詞", "/aɪ/"], ["don't", "沒有", "do not", "助動詞", "doʊnt"], ["have", "有", "have", "動詞", "看不懂"],
                                          ["2", "兩", "two", "數詞", "tu"], ["cats", "貓", "cat", "名詞，複數", "kæts"]],
                        "parts": [["我", [1]], ["沒有", [2, 3]], ["兩隻", [4]], ["貓", [5]], ["。", []]]}]}


class English(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lib, self.data = Path(tmp.name) / "library", Path(tmp.name) / "data"
        self.prompts, self.voices = [], []
        for target, name, value in ((pipeline, "LIB", self.lib), (worker, "LIB", self.lib), (worker, "DATA", self.data),
                                    (worker, "STATE", self.data / "state.json"), (common, "REQUESTS", self.data / "requests"),
                                    (worker, "REQUESTS", self.data / "requests"), (worker, "ALIVE", Path(tmp.name) / "alive"),
                                    (server, "LIB", self.lib), (server, "DATA", self.data),
                                    (pipeline, "render", self.render), (providers, "ask", self.ask)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.data.mkdir()
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def ask(self, prompt, search):
        self.prompts.append(prompt)
        return json.dumps(GLOSS if "You annotate" in prompt else STORY, ensure_ascii=False)

    async def render(self, sentences, voice, rate, td, out, progress=None):
        self.voices.append(voice)
        return [{**s, "start": 0, "end": 1} for s in sentences]

    def post(self, route, body):
        """不開連線，直接呼叫處理函式，回傳狀態碼。"""
        h = mock.Mock(user=lambda: None)
        h.error = lambda status, message: h.send(status)
        getattr(server.Handler, route)(h, body)
        return h.send.call_args.args[0]

    def test_request_becomes_an_english_story(self):
        self.assertEqual(self.post("generate", {"lang": "en", "level": "A0", "voice": "male", "topic": "cats"}), 202)
        worker.step()
        self.assertEqual(common.read_json(worker.STATE, {})["job"]["status"], "done")
        entry = pipeline.load_index()[0]
        meta = json.loads((self.lib / entry["id"] / "meta.json").read_text("utf-8"))
        s = meta["sentences"][0]
        self.assertEqual((entry["lang"], meta["lang"], s["ru"]), ("en", "en", STORY["sentences"][0]["en"]))
        self.assertEqual(s["gloss"][1], ["沒有", "do not", "助動詞", "doʊnt"])
        self.assertEqual([g[3] for g in s["gloss"]], ["aɪ", "doʊnt", "", "tu", "kæts"])   # 看不懂的音標不留
        self.assertEqual(self.voices, [common.VOICES["en"]["male"]])
        self.assertEqual(common.read_json(worker.DATA / "usage.json", [])[0]["lang"], "en")
        for prompt in self.prompts:
            self.assertIn("English", prompt)
            self.assertNotRegex(prompt, "Russian|U\\+0301|Cyrillic")

    def test_only_titles_in_the_same_language_are_avoided(self):
        self.lib.mkdir()
        pipeline.write_json(self.lib / "index.json", [{"id": "a", "title": "Дом"}, {"id": "b", "title": "My Dog", "lang": "en"}])
        for lang, yes, no in (("en", "My Dog", "Дом"), ("ru", "Дом", "My Dog")):
            for level in ("A0", "B1"):
                pipeline.generate(level, "x", "story", lang)
                self.assertIn(yes, self.prompts[-1])
                self.assertNotIn(no, self.prompts[-1])

    def test_old_english_stories_get_pronunciation_once(self):
        old = {"ru": STORY["sentences"][0]["en"], "zh": STORY["sentences"][0]["zh"], "start": 0, "parts": [],
               "gloss": [["我", "I", "代名詞"]] * 5}
        ru = {"ru": "дом", "zh": "家", "gloss": [["家", "дом", "名詞"]], "parts": []}
        for sid, lang, s in (("a", "en", old), ("b", "ru", ru)):
            (self.lib / sid).mkdir(parents=True)
            pipeline.write_json(self.lib / sid / "meta.json", {"id": sid, "lang": lang, "sentences": [s]})
        pipeline.write_json(self.lib / "index.json", [{"id": "a", "title": "a", "lang": "en"}, {"id": "b", "title": "b"}])
        pipeline.fill_gloss()
        pipeline.fill_gloss()
        self.assertEqual(len(self.prompts), 1)   # 俄文不用補；有一個字沒音標也不會一直重問
        s = json.loads((self.lib / "a" / "meta.json").read_text("utf-8"))["sentences"][0]
        self.assertEqual((s["gloss"][4][3], s["start"]), ("kæts", 0))

    def test_different_english_stories_are_not_duplicates(self):
        for text, new in (("One cat.", True), ("Two dogs.", True), ("one cat", False)):
            story = pipeline.unify({"title": "x", "sentences": [{"en": text, "zh": "x"}]})
            self.assertEqual(bool(asyncio.run(pipeline.build(story, "v", "r"))), new)

    def test_language_of_imported_stories(self):
        self.assertEqual(pipeline.unify({"sentences": [{"ru": "дом"}]})["lang"], "ru")
        self.assertEqual(pipeline.unify({"sentences": [{"en": "home"}]}), {"lang": "en", "sentences": [{"ru": "home"}]})
        with self.assertRaises(ValueError):
            pipeline.unify({"lang": "fr", "sentences": []})

    def test_digits_are_only_refused_in_russian(self):
        story = {"title": "x", "sentences": [{"ru": "2 x", "zh": "x"}]}
        pipeline.validate({**story, "lang": "en"})
        with self.assertRaises(ValueError):
            pipeline.validate(story)

    def test_api_checks_language_and_defaults_to_russian(self):
        for lang in ("fr", "", None, ["en"]):
            self.assertEqual(self.post("generate", {"lang": lang, "level": "A0"}), 400)
            self.assertEqual(self.post("schedule", {"lang": lang, "enabled": True, "time": "07:00", "level": "A0"}), 400)
        self.assertEqual(self.post("generate", {"level": "A0"}), 202)
        self.assertEqual(common.pending("generate")[0]["lang"], "ru")
        self.assertEqual(self.post("schedule", {"lang": "en", "enabled": True, "time": "07:00", "level": "A0"}), 200)
        self.assertEqual(common.read_json(self.data / "schedule.json", {})["lang"], "en")


if __name__ == "__main__":
    unittest.main()
