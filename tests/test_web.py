"""用 Node.js 執行網頁程式的測試（web.test.mjs）；沒裝 Node.js 就略過。"""
import shutil, subprocess, unittest
from pathlib import Path


class Web(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "沒有 Node.js")
    def test_app_js(self):
        r = subprocess.run([shutil.which("node"), "--test", str(Path(__file__).with_name("web.test.mjs"))],
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
