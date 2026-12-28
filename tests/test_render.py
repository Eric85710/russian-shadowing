"""同時合成語音（假的語音服務和 ffmpeg）。執行：python3 -m unittest discover tests"""
import asyncio, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pipeline

SENTENCES = [{"ru": f"слово{'о' * i}", "zh": str(i)} for i in range(8)]


class Render(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.td, self.active, self.most, self.reports = Path(tmp.name), 0, 0, []
        self.broken = None
        for name, value in (("synth", self.synth), ("ffmpeg", lambda *a: None),
                            ("duration", lambda wav: int(wav.stem) + 1)):   # 第 i 句長 i+1 秒
            patch = mock.patch.object(pipeline, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    async def synth(self, text, voice, rate, out):
        i = int(out.stem)
        self.active += 1
        self.most = max(self.most, self.active)
        try:
            await asyncio.sleep(.02 * (3 - i % 3))   # 後面的句子常常先完成
            if i == self.broken:
                raise OSError("語音服務斷線")
            return [(0, .5, text)]
        finally:
            self.active -= 1

    def render(self):
        return asyncio.run(pipeline.render(SENTENCES, "v", "r", self.td, self.td / "out.mp3",
                                           lambda *a: self.reports.append(a)))

    def test_order_and_times_are_kept(self):
        sents = self.render()
        self.assertEqual([s["ru"] for s in sents], [s["ru"] for s in SENTENCES])
        at = 0
        for i, s in enumerate(sents):
            self.assertEqual((s["start"], s["end"], s["words"]), (at, at + i + 1, [[at, at + .5]]))
            at += i + 1
        self.assertEqual((self.td / "list.txt").read_text().split("\n"), [f"file '{i}.wav'" for i in range(8)])

    def test_several_at_once_but_limited(self):
        self.render()
        self.assertEqual(self.most, pipeline.AT_ONCE)

    def test_progress_only_goes_up(self):
        self.render()
        self.assertEqual(self.reports, [("voice", i, 8) for i in range(8)] + [("merge", 8, 8)])

    def test_failure_stops_everything_and_keeps_message(self):
        self.broken = 1
        with self.assertRaisesRegex(OSError, "語音服務斷線"):
            self.render()
        self.assertEqual(self.active, 0)
        self.assertNotIn(("merge", 8, 8), self.reports)


if __name__ == "__main__":
    unittest.main()
