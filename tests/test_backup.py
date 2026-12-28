"""每日備份。執行：python3 -m unittest discover tests"""
import contextlib, io, os, sqlite3, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backup

A, B = "2026-01-01-aaaaaaaa", "2026-01-01-bbbbbbbb"


class Backup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.lib, self.out, self.users = root / "library", root / "backups", root / "users.db"
        for name, value in (("LIB", self.lib), ("OUT", self.out), ("USERS", self.users)):
            patch = mock.patch.object(backup, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.log = io.StringIO()
        quiet = contextlib.redirect_stdout(self.log)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        for sid in (A, B, ".trash", "tmpabc"):
            (self.lib / sid).mkdir(parents=True)
            (self.lib / sid / "audio.mp3").write_bytes(b"sound")
        (self.lib / "index.json").write_text("[1]")
        self.con = sqlite3.connect(self.users)   # 開著不關，資料還在 WAL 裡
        self.addCleanup(self.con.close)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("CREATE TABLE users(name)")
        self.add_user("dad")

    def add_user(self, name):
        self.con.execute("INSERT INTO users VALUES(?)", (name,))
        self.con.commit()

    def names(self, day):
        with contextlib.closing(sqlite3.connect(self.out / "daily" / day / "users.db")) as con:
            return [r[0] for r in con.execute("SELECT name FROM users")]

    def days(self):
        return sorted(d.name for d in (self.out / "daily").iterdir())

    def test_everything_is_copied(self):
        backup.run("2026-01-01")
        self.assertEqual(self.names("2026-01-01"), ["dad"])
        self.assertEqual(sorted(f.name for f in (self.out / "daily/2026-01-01").iterdir()), ["index.json", "users.db"])
        self.assertEqual(sorted(d.name for d in (self.out / "library").iterdir()), [A, B])   # 回收資料夾和暫存檔不備份
        self.assertEqual((self.out / "library" / A / "audio.mp3").read_bytes(), b"sound")

    def test_changed_files_are_updated_and_deleted_stories_kept(self):
        backup.run("2026-01-01")
        (self.lib / A / "audio.mp3").write_bytes(b"new sound")
        (self.lib / B).rename(self.lib / ".trash" / B)
        with mock.patch.object(backup.shutil, "copy2", wraps=backup.shutil.copy2) as copy:
            backup.run("2026-01-02")
            self.assertEqual(copy.call_count, 1)
            backup.run("2026-01-02")   # 沒變就不再複製
            self.assertEqual(copy.call_count, 1)
        self.assertEqual((self.out / "library" / A / "audio.mp3").read_bytes(), b"new sound")
        self.assertTrue((self.out / "library" / B / "audio.mp3").exists())

    def test_only_recent_days_are_kept(self):
        (self.out / "daily" / "notes").mkdir(parents=True)   # 不是備份的東西不能刪
        for i in range(1, 18):
            backup.run(f"2026-01-{i:02}")
        self.assertEqual(self.days(), [f"2026-01-{i:02}" for i in range(4, 18)] + ["notes"])

    def test_once_a_day_unless_asked(self):
        backup.step()
        self.add_user("kid")
        backup.step()
        day = self.days()[0]
        self.assertEqual(self.names(day), ["dad"])
        backup.run()
        self.assertEqual(self.names(day), ["dad", "kid"])

    def test_failure_is_reported_and_retried(self):
        with mock.patch.object(backup, "copy_users", side_effect=OSError("硬碟滿了")):
            backup.step()
        self.assertIn("硬碟滿了", self.log.getvalue())
        self.assertFalse(backup.healthy())
        backup.step()
        self.assertTrue(backup.healthy())

    def test_failed_rerun_keeps_todays_backup(self):
        backup.run("2026-01-01")
        with mock.patch.object(backup, "copy_users", side_effect=OSError("x")), self.assertRaises(OSError):
            backup.run("2026-01-01")
        self.assertEqual(self.names("2026-01-01"), ["dad"])

    def test_old_backup_is_unhealthy(self):
        backup.run("2026-01-01")
        old = time.time() - 27 * 3600
        os.utime(self.out / "daily/2026-01-01", (old, old))
        self.assertFalse(backup.healthy())

    def test_works_before_anything_exists(self):
        with mock.patch.object(backup, "USERS", self.users.with_name("none.db")), \
                mock.patch.object(backup, "LIB", self.lib / "none"):
            backup.run("2026-01-01")
            self.assertFalse(backup.USERS.exists())   # 不能順手建出空的資料庫
        self.assertTrue(backup.healthy())


if __name__ == "__main__":
    unittest.main()
