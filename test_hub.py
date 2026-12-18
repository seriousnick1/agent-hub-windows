"""Offline checks. All writes are in a temporary directory, never in the working Hub."""
import concurrent.futures
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault

# Test with no site packages, no provider credentials and with sockets forbidden.
DRIVER = """
import runpy, sys
def offline(event, args):
    if event.startswith('socket.'):
        raise RuntimeError('Network forbidden')
sys.addaudithook(offline)
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name='__main__')
"""


class Handoffs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cwd = self.root / "старая папка"
        self.cwd.mkdir()
        self.app = self.root / "hub.py"
        shutil.copyfile(Path(__file__).with_name("hub.py"), self.app)
        shutil.copyfile(Path(__file__).with_name("vault.py"), self.root/"vault.py")
        for file in ("AGENTS.md", "INBOX.md"):
            (self.root / file).touch()

    def call(self, *args):
        env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP") if k in os.environ}
        return subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", DRIVER,
                               str(self.app), *map(str, args)], cwd=self.cwd, env=env,
                              capture_output=True, encoding="utf8", timeout=40)

    def ok(self, *args):
        r = self.call(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_exact_identity(self):
        names = ["ЛотосO", "ЛотосО", "Лотос0", "лотосO"]
        for n, name in enumerate(names):
            self.ok("save", name, "A", 0, f"итог {n}", "бумага")
        for n, name in enumerate(names):
            self.assertIn(f"итог {n}", self.ok("read", name))
        self.assertIn("rev=0", self.ok("read", "Лотос"))
        self.assertIn("rev=0", self.ok("read", names[0], "a"))
        self.assertEqual(list(self.cwd.iterdir()), [])

    def test_replay_conflict_history(self):
        args = ("save", "Проект", "задача", 0, "один", "два")
        self.assertEqual(self.ok(*args), self.ok(*args))
        self.assertNotEqual(self.call(*args[:4], "чужая правка", "два").returncode, 0)
        self.assertIn("OK rev=2", self.ok(*args[:3], 1, "два", "три"))
        self.assertNotIn("один", self.ok("read", "Проект"))
        saved = next(self.root.rglob("00000001.bin"))
        self.assertNotIn("один".encode(), saved.read_bytes())
        self.assertIn("один", vault.unseal(saved.read_bytes(), "entry:"+saved.relative_to(self.root/"local"/"entries").as_posix()))
        next(self.root.rglob("00000002.bin")).write_text("обрыв", encoding="utf8")
        self.assertNotEqual(self.call("read", "Проект").returncode, 0)
        self.assertNotEqual(self.call(*args).returncode, 0)

    def test_parallel_replay(self):
        def replay(_):
            return self.ok("save", "Один", "A", 0, "принято", "проверить")
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            replies = list(pool.map(replay, range(16)))
        self.assertEqual(len(set(replies)), 1)
        self.assertEqual(len(list(self.root.rglob("00000001.bin"))), 1)

    def test_parallel(self):
        def record(n):
            return self.call("save", "Общий", str(n % 12), 0, str(n), "проверить")
        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            replies = list(pool.map(record, range(48)))
        self.assertEqual(sum(r.returncode == 0 for r in replies), 12)
        for r in replies:
            if r.returncode:
                self.assertIn("Конфликт", r.stderr)
        for n, r in enumerate(replies):
            if r.returncode == 0:
                self.assertEqual(self.ok("read", "Общий", n % 12), r.stdout[3:])
        self.assertEqual(self.ok("read", "Общий").count("rev=1"), 12)

    def test_no_access_and_invalid(self):
        for value in ["", " a", "a\nb", "C:/Users/foo", "sk-proj-example"]:
            self.assertNotEqual(self.call("save", "A", "B", 0, value, "C").returncode, 0)
        (self.root / "local").write_text("blocked", encoding="utf8")
        self.assertNotEqual(self.call("save", "A", "B", 0, "ok", "C").returncode, 0)
        self.assertNotEqual(self.call("read", "A").returncode, 0)
        (self.root / "AGENTS.md").unlink()
        self.assertNotEqual(self.call("read", "A").returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
