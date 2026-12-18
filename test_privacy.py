"""Synthetic client homes only. No installation, model, credentials or user history."""
import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import manage
import privacy
import vault


def offline(name, args):
    if name.startswith("socket."):
        raise RuntimeError("Python networking is disabled for this test")


sys.addaudithook(offline)


class Privacy(unittest.TestCase):
    def test_instruction_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "ROOT", Path(tmp).resolve()):
            original = "Мои правила. Leave this line in place.\r\n".encode("utf-8")
            homes = manage.clients(True)
            self.assertEqual(len(homes), 7)
            for path in homes.values():
                self.assertTrue(path.is_relative_to(Path(tmp).resolve()))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(original)
            ids = set(privacy.APPS)
            enabled = {"enabled": dict.fromkeys(ids, 0), "paused": False}
            manage.rules(enabled, True, set())
            manage.rules(enabled, True, ids)
            for path in homes.values():
                data = path.read_bytes()
                self.assertTrue(data.startswith(original))
                self.assertEqual(data.count(b"<!-- AgentHub:Windows:start -->"), 1)
                self.assertEqual(data.count(b"<!-- AgentHub:Windows:end -->"), 1)
                path.write_bytes(data + b"# New note\n")
            manage.rules(dict(enabled, paused=True), True, ids)
            for path in homes.values():
                self.assertEqual(path.read_bytes(), original + b"# New note\n")

    def test_malformed_block_preserved(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "ROOT", Path(tmp).resolve()):
            p = manage.clients(True)["codex"]
            p.parent.mkdir(parents=True)
            data = b"existing\n<!-- AgentHub:Windows:start -->\nunfinished"
            p.write_bytes(data)
            with self.assertRaises(ValueError):
                manage.rules({"enabled": {"codex": 0}, "paused": False}, True, set())
            self.assertEqual(data, p.read_bytes())

    def test_dpapi_integrity(self):
        text = "Private sample 491"
        data = vault.seal(text, "fixture")
        self.assertNotIn(text.encode(), data)
        self.assertEqual(vault.unseal(data, "fixture"), text)
        for blob, key in [(data, "wrong-context"), (data[:-1]+bytes([data[-1]^1]), "fixture")]:
            with self.assertRaises(OSError):
                vault.unseal(blob, key)

    def test_no_direct_network_imports_in_runtime(self):
        blocked = {"socket", "requests", "urllib", "http", "ftplib", "smtplib", "httpx", "aiohttp"}
        for path in ROOT.glob("*.py"):
            if path.name.startswith("test_"):
                continue
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Import):
                    names = [entry.name for entry in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                self.assertFalse({x.split(".")[0] for x in names} & blocked, path.name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
