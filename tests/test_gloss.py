"""逐字中文：檢查 AI 的標註、補舊故事（不連 AI）。執行：python3 -m unittest discover tests"""
import contextlib, copy, io, json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pipeline, providers

LIVE = {"ru": "Я живу́ — в Москве́.", "zh": "我住在莫斯科。"}   # 破折號不是單字，但畫面上佔一格
GOOD = {"n": 1, "words": [["Я", "我", "я", "代名詞"], ["живу", "住", "жить", "動詞"], ["в", "在", "в", "前置詞"],
                          ["Москве", "莫斯科", "Москва́", "名詞"]],
        "parts": [["我", [1]], ["住", [2]], ["在", [3]], ["莫斯科", [4]], ["。", []]]}


def reply(*answers):
    return json.dumps({"sentences": answers}, ensure_ascii=False)


class Check(unittest.TestCase):
    def bad(self, **change):
        with self.assertRaises(ValueError):
            pipeline.check_gloss(LIVE, {**GOOD, **change})

    def test_positions_follow_the_words_on_screen(self):
        gloss, parts = pipeline.check_gloss(LIVE, GOOD)
        self.assertEqual([g and g[0] for g in gloss], ["我", "住", None, "在", "莫斯科"])
        self.assertEqual(parts, [["我", [0]], ["住", [1]], ["在", [3]], ["莫斯科", [4]], ["。", []]])

    def test_missing_punctuation_is_put_back(self):
        _, parts = pipeline.check_gloss(LIVE, {**GOOD, "parts": GOOD["parts"][:-1]})
        self.assertEqual("".join(p[0] for p in parts), LIVE["zh"])

    def test_bad_answers_are_refused(self):
        self.bad(words=GOOD["words"][:-1])                              # 少一個字
        self.bad(words=[GOOD["words"][1], GOOD["words"][0], *GOOD["words"][2:]])   # 順序錯
        self.bad(words=[["Я", "", "я", ""], *GOOD["words"][1:]])        # 沒有中文
        self.bad(words=None)
        self.bad(parts=GOOD["parts"][1:])                               # 中文少一段
        self.bad(parts=GOOD["parts"][:3])
        self.bad(parts=[["我", [0]], *GOOD["parts"][1:]])               # 編號超出範圍
        self.bad(parts=[["我", [5]], *GOOD["parts"][1:]])
        self.bad(parts=[["我", [True]], *GOOD["parts"][1:]])
        self.bad(parts=[["我", 1], *GOOD["parts"][1:]])
        for answer in (None, [], "x", {}):
            with self.assertRaises(ValueError):
                pipeline.check_gloss(LIVE, answer)


class Annotate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lib = Path(tmp.name)
        self.prompts, self.replies = [], []
        for target, name, value in ((pipeline, "LIB", self.lib), (providers, "ask", self.ask)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.out = io.StringIO()
        quiet = contextlib.redirect_stdout(self.out)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def ask(self, prompt, search):
        self.assertFalse(search)
        self.prompts.append(prompt)
        providers.last_usage.clear()
        providers.last_usage.update(output=5)
        answer = self.replies.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def story(self, sid, *sentences):
        (self.lib / sid).mkdir()
        pipeline.write_json(self.lib / sid / "meta.json", {"id": sid, "sentences": copy.deepcopy(sentences)})
        pipeline.write_json(self.lib / "index.json", [*pipeline.load_index(), {"id": sid, "title": sid}])

    def saved(self, sid):
        return json.loads((self.lib / sid / "meta.json").read_text("utf-8"))["sentences"]

    def test_only_failed_sentences_are_retried_and_usage_adds_up(self):
        sentences = [dict(LIVE), dict(LIVE)]
        self.replies = [reply(GOOD, {**GOOD, "n": 2, "words": []}), reply({**GOOD, "n": 2})]
        self.assertEqual(pipeline.annotate(sentences), 0)
        self.assertEqual(self.prompts[1].count("Москве́."), self.prompts[0].count("Москве́.") - 1)
        self.assertEqual(pipeline.last_usage, {"output": 10})

    def test_unreadable_reply_leaves_the_sentence_as_it_was(self):
        sentences = [dict(LIVE)]
        self.replies = ["抱歉", reply("x", {"n": []})]
        self.assertEqual(pipeline.annotate(sentences), 1)
        self.assertEqual(sentences, [LIVE])

    def test_long_articles_are_split(self):
        self.replies = [reply(*({**GOOD, "n": n} for n in range(a, b))) for a, b in ((1, 13), (13, 21))]
        self.assertEqual(pipeline.annotate([dict(LIVE) for _ in range(20)]), 0)
        self.assertEqual(len(self.prompts), 2)

    def test_story_survives_ai_failure(self):
        self.replies = [SystemExit("額度用完")]
        pipeline.try_annotate([dict(LIVE)])
        self.assertIn("額度用完", self.out.getvalue())

    def test_fill_keeps_timing_skips_done_and_stops_at_limit(self):
        for sid in ("a", "b"):
            self.story(sid, {**LIVE, "start": 0, "words": [[0, 1]]})
        self.replies = [reply(GOOD)]
        pipeline.fill_gloss(limit=1)
        s = self.saved("a")[0]
        self.assertEqual((s["words"], s["gloss"][0][0]), ([[0, 1]], "我"))
        self.assertNotIn("gloss", self.saved("b")[0])
        self.replies = [reply(GOOD)]
        pipeline.fill_gloss()   # a 已經標好，只問 b
        self.assertIn("gloss", self.saved("b")[0])
        pipeline.fill_gloss()
        self.assertEqual(len(self.prompts), 2)

    def test_fill_saves_progress_when_ai_stops(self):
        self.story("a", *[LIVE] * 13)
        self.replies = [reply(*({**GOOD, "n": n} for n in range(1, 13))), SystemExit("額度用完")]
        with self.assertRaises(SystemExit):
            pipeline.fill_gloss()
        self.assertEqual(["gloss" in s for s in self.saved("a")], [True] * 12 + [False])

    def test_story_deleted_while_waiting_is_not_recreated(self):
        self.story("a", LIVE)
        f = self.lib / "a" / "meta.json"

        def ask(prompt, search):
            f.unlink()
            return reply(GOOD)
        with mock.patch.object(providers, "ask", ask):
            pipeline.fill_gloss(["a"])
        self.assertFalse(f.exists())

    def test_unknown_story_is_reported(self):
        with self.assertRaisesRegex(SystemExit, "找不到故事：zzz"):
            pipeline.fill_gloss(["zzz"])


if __name__ == "__main__":
    unittest.main()
