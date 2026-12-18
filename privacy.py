"""Local source allowlist. Only opt-ins are watched; changes require a restart."""
import json
import os
from pathlib import Path
import time

ROOT = Path(__file__).resolve().parent
PREFS = ROOT / "preferences.json"
APPS = ("codex", "claude", "kimi", "copilot", "opencode", "hermes", "antigravity-cli", "antigravity")


def settings():
    data = json.loads(PREFS.read_text("utf-8-sig"))
    if (not isinstance(data["paused"], bool) or not isinstance(data["enabled"], dict)
            or not set(data["enabled"]).issubset(APPS)
            or not all(isinstance(t, (int, float)) and t >= 0 for t in data["enabled"].values())):
        raise ValueError("Invalid source settings")
    return data


def configure(enabled, paused, first=None):
    if not set(enabled).issubset(APPS):
        raise ValueError("Unknown client")
    old = settings() if PREFS.exists() else {"enabled": {}, "paused": False}
    now = time.time() if first is None else first
    active = {k: (now if old["paused"] else old["enabled"].get(k, now)) for k in enabled}
    temp = PREFS.with_suffix(".tmp")
    temp.write_text(json.dumps({"enabled": active, "paused": paused}, indent=2), encoding="utf8")
    os.replace(temp, PREFS)
    return settings()
