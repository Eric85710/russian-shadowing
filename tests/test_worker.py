"""排程額度與故事清單（不連 AI、不合成語音）。執行：python3 -m unittest discover tests"""
import asyncio, contextlib, datetime, io, os, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import common, pipeline, providers, worker


def story(word):
    return {"title": word, "sentences": [{"ru": word, "zh": "x"}]}


async def silent(sentences, voice, rate, td, out, progress=None):
    return [{**s, "start": 0, "end": 1} for s in sentences]


class Worker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lib, data = Path(tmp.name) / "library", Path(tmp.name) / "data"
        self.requests = data / "requests"
        self.requests.mkdir(parents=True)
        for target, name, value in ((pipeline, "LIB", self.lib), (worker, "LIB", self.lib), (worker, "DATA", data),
                                    (worker, "STATE", data / "state.json"), (worker, "REQUESTS", self.requests),
                                    (common, "REQUESTS", self.requests), (worker, "MAX_PER_DAY", 10),
                                    (worker, "ALIVE", Path(tmp.name) / "alive"), (pipeline, "render", silent),
                                    (providers, "ask", mock.Mock(side_effect=SystemExit("測試不連 AI")))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def titles(self):
        return [e["title"] for e in pipeline.load_index()]

    def scheduled(self, used, level="A0", day=None):
        now = datetime.datetime(2026, 1, 2, 12, 30)
        state = {"today": {"date": day or "2026-01-02", "count": used}}
        common.write_json(worker.DATA / "schedule.json", {"enabled": True, "time": "12:00", "level": level})
        with mock.patch.object(worker.datetime, "datetime", mock.Mock(now=lambda: now)):
            worker.schedule(state)
            worker.schedule(state)   # 同一天只排一次
        return len(common.pending("generate"))

    def test_schedule_runs_within_quota(self):
        self.assertEqual(self.scheduled(9), 1)

    def test_schedule_skips_when_quota_is_used_up(self):
        self.assertEqual(self.scheduled(10), 0)

    def test_schedule_counts_long_articles_as_three(self):
        self.assertEqual(self.scheduled(8, "B1"), 0)

    def test_schedule_ignores_yesterdays_usage(self):
        self.assertEqual(self.scheduled(10, day="2026-01-01"), 1)

    def test_story_added_while_rendering_is_kept(self):
        async def slow(*args):
            pipeline.render = silent
            await pipeline.build(story("кот"), "v", "r")   # 另一個容器先完成
            return await silent(*args)
        pipeline.render = slow
        self.assertTrue(asyncio.run(pipeline.build(story("дом"), "v", "r")))
        self.assertEqual(self.titles(), ["дом", "кот"])

    def test_same_story_added_while_rendering_is_not_doubled(self):
        async def slow(*args):
            pipeline.render = silent
            await pipeline.build(story("дом"), "v", "r")
            return await silent(*args)
        pipeline.render = slow
        self.assertIsNone(asyncio.run(pipeline.build(story("дом"), "v", "r")))
        self.assertEqual(self.titles(), ["дом"])

    @unittest.skipUnless(pipeline.fcntl, "檔案鎖只在 Linux／macOS 使用")
    def test_index_update_waits_for_lock(self):
        t = threading.Thread(target=lambda: asyncio.run(pipeline.build(story("дом"), "v", "r")))
        with pipeline.library_lock():
            t.start()
            time.sleep(.3)
            self.assertEqual(self.titles(), [])
        t.join(10)
        self.assertEqual(self.titles(), ["дом"])

    def test_length_is_stored_and_filled_in_once(self):
        asyncio.run(pipeline.build(story("дом"), "v", "r"))
        index = pipeline.load_index()
        self.assertEqual(index[0].pop("seconds"), 1)
        index.append({"id": "2026-01-01-aaaaaaaa", "title": "檔案不見了"})
        common.write_json(self.lib / "index.json", index)
        pipeline.fill_seconds()
        self.assertEqual([e.get("seconds") for e in pipeline.load_index()], [1, None])
        with mock.patch.object(pipeline, "write_json", side_effect=AssertionError("不該再寫")):
            pipeline.fill_seconds()

    def test_retime_updates_length(self):
        asyncio.run(pipeline.build(story("дом"), "v", "r"))

        async def longer(sentences, voice, rate, td, out, progress=None):
            out.write_bytes(b"x")
            return [{**s, "start": 0, "end": 7.25} for s in sentences]
        pipeline.render = longer
        asyncio.run(pipeline.retime())
        self.assertEqual(pipeline.load_index()[0]["seconds"], 7.2)

    def test_health(self):
        self.assertFalse(worker.healthy())
        worker.step()
        self.assertTrue(worker.healthy())
        old = time.time() - 300
        os.utime(worker.ALIVE, (old, old))
        self.assertFalse(worker.healthy())
        for started, ok in ((time.time() - 600, True), (time.time() - 7200, False)):   # 產文中；卡住了
            common.write_json(worker.STATE, {"job": {"status": "running", "started": started}})
            self.assertEqual(worker.healthy(), ok)

    def test_generate_reports_story_and_delete_removes_it(self):
        common.enqueue({"type": "generate", "level": "A0", "voice": "female", "topic": "x"})
        with mock.patch.object(pipeline, "generate", lambda *a: story("дом")):
            worker.step()
        job = common.read_json(worker.STATE, {})["job"]
        self.assertEqual((job["status"], job["title"]), ("done", "дом"))
        self.assertEqual(job["story_id"], pipeline.load_index()[0]["id"])
        common.enqueue({"type": "delete", "id": job["story_id"]})
        worker.step()
        self.assertEqual(self.titles(), [])
        self.assertEqual(len(list((self.lib / ".trash").iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
