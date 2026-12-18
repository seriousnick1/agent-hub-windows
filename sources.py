"""Read local session events without persisting user text or assistant output."""
import datetime
import json
import os
from pathlib import Path
import sqlite3
import time
from contextlib import closing
from functools import partial

from monitor import digest, enqueue, event, meta, setmeta
from vault import seal, unseal

HOME = Path.home()
MANIFEST = Path(__file__).with_name("installed.json")
FIXTURE = MANIFEST.is_file() and json.loads(MANIFEST.read_text("utf-8-sig"))["test"]
if FIXTURE:
    HOME = MANIFEST.parent/"fixture"


def stamp(value):
    if isinstance(value, (float, int)):
        return value / 1000 if value > 10**11 else value
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def parse(runtime, obj, previous, offset):
    """Return kind, native turn key, timestamp, optional final text for hashing only."""
    t = obj.get("type")
    if runtime == "codex" and t == "event_msg":
        d = obj["payload"]
        kind = {"task_started":"start", "task_complete":"finish", "turn_aborted":"interrupt"}.get(d["type"])
        if kind:
            return kind, d.get("turn_id") or previous, stamp(obj["timestamp"]), d.get("last_agent_message")
    if runtime == "copilot":
        d = obj.get("data") or {}
        if obj.get("agentId"):
            return
        if t == "user.message":
            return "start", d["interactionId"], stamp(obj["timestamp"]), None
        if t == "assistant.message" and d.get("phase") == "final_answer":
            return "finish", d.get("interactionId") or previous, stamp(obj["timestamp"]), d.get("content")
        if t in ("abort", "session.error") and previous:
            return "interrupt" if t == "abort" else "failure", previous, stamp(obj["timestamp"]), None
    if runtime == "kimi" and obj.get("agentId") == "main":
        if t in ("turn.prompt", "turn.ended"):
            kind = "start" if t == "turn.prompt" else {
                "completed":"finish", "interrupted":"interrupt", "cancelled":"interrupt"
            }.get(obj.get("reason"), "failure")
            return kind, obj["turnId"], stamp(obj["time"]), None
    if runtime == "claude" and not obj.get("isSidechain"):
        m = obj.get("message", {})
        if t == "user" and not obj.get("toolUseResult") and not obj.get("isMeta"):
            return "start", obj.get("promptId") or obj["uuid"], stamp(obj["timestamp"]), None
        if t == "assistant" and (m.get("stop_reason") in ("end_turn","max_tokens") or obj.get("isApiErrorMessage")):
            kind = "failure" if obj.get("isApiErrorMessage") else "finish"
            return kind, previous or obj["uuid"], stamp(obj["timestamp"]), m.get("content")
    if runtime.startswith("antigravity"):
        if t == "USER_INPUT" and obj.get("source") == "USER_EXPLICIT":
            return "start", str(obj["step_index"]), stamp(obj["created_at"]), None
        if (t == "PLANNER_RESPONSE" and obj.get("status") == "DONE"
                and not obj.get("tool_calls") and obj.get("content")):
            return "finish", previous or str(offset), stamp(obj["created_at"]), obj["content"]


def mark(f, pos):
    f.seek(max(0, pos-128))
    return digest(f.read(min(128, pos)).hex())


def scan_file(db, since, runtime, path):
    key = digest(runtime, str(path))
    state = db.execute("select pos,marker,turn from cursors where source=?", (key,)).fetchone()
    info = path.stat()
    if not state and info.st_mtime < since:
        return
    with path.open("rb") as f:
        pos, marker, turn = state or (0, "", None)
        if turn is not None:
            turn = unseal(turn, "cursor:"+key)
        if pos and (info.st_size < pos or mark(f, pos) != marker):
            pos, turn = 0, None
        if pos == info.st_size:
            return
        f.seek(pos)
        batch = []
        damaged = False
        while pos < info.st_size:
            line = f.readline()
            if not line.endswith(b"\n"):
                break
            try:
                obj = json.loads(line)
            except (ValueError, UnicodeError):
                damaged = True
                pos = f.tell()
                continue
            if runtime == "codex" and obj.get("type") == "session_meta":
                src = obj["payload"].get("source")
                if isinstance(src, dict) and "subagent" in src:
                    return
            data = parse(runtime, obj, turn, pos)
            if data:
                kind, identifier, ts, proof = data
                turn = str(identifier) if identifier is not None else None
                if ts >= since:
                    batch.append(event(runtime, key, turn, kind, ts, pos, proof))
            pos = f.tell()
        cursor = mark(f, pos)
        with db:
            for item in batch:
                enqueue(db, item)
            if not damaged:
                db.execute("insert or replace into cursors values(?,?,?,?)", (key, pos, cursor, seal(turn, "cursor:"+key) if turn else None))
        if damaged:
            raise ValueError("Invalid source record")


def scan_tree(db, since, runtime, root, pattern):
    if not root.is_dir():
        raise FileNotFoundError(runtime)
    failed = []
    for path in root.glob(pattern):
        try:
            if path.stat().st_mtime >= since and path.resolve().is_relative_to(root.resolve()):
                scan_file(db, since, runtime, path)
        except (OSError, ValueError, TypeError, KeyError) as err:
            failed.append(type(err).__name__)
    if failed:
        raise ValueError(failed[0])


def scan_database(db, since, runtime, path):
    start = max(since, float(meta(db, runtime + "_ts") or 0) - 60)
    # Replay an overlap; additionally rescan from installation at least hourly.
    now = time.time()
    full = now - float(meta(db, runtime + "_full") or 0) >= 3600
    if full:
        start = since
    if runtime == "hermes":
        sql = """select m.session_id,m.id,m.timestamp,m.role,m.finish_reason,
              (select max(u.id) from messages u where u.session_id=m.session_id
               and u.role='user' and u.id<=m.id)
              from messages m join sessions s on s.id=m.session_id
              where m.timestamp>=? and s.source in ('local','gui','oneshot','cli')
              and s.parent_session_id is null and (m.role='user' or
                (m.role='assistant' and m.finish_reason in ('stop','interrupted','incomplete')))
              order by m.id"""
    else:
        sql = """select m.session_id,m.id,m.time_created/1000.0,m.type,json_extract(m.data,'$.outcome'),
              (select u.id from session_message u where u.session_id=m.session_id
               and u.type='user' and u.seq<=m.seq order by u.seq desc limit 1)
              from session_message m join session_v2 s on s.id=m.session_id
              where m.time_created>=? and s.parent_id is null and m.type in ('user','idle')
              order by m.time_created"""
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=2)) as source:
        rows = source.execute(sql, (start if runtime == "hermes" else start*1000,)).fetchall()
    with db:
        for sid, mid, ts, role, reason, user in rows:
            kind = "start" if role == "user" else {
                "stop":"finish", "succeeded":"finish", "interrupted":"interrupt",
                "cancelled":"interrupt"}.get(reason,"failure")
            enqueue(db, event(runtime, sid, user or mid, kind, ts, mid))
        setmeta(db, runtime + "_ts", now)
        if full:
            setmeta(db, runtime + "_full", now)


def sources(enabled=None):
    trees = [
        ("codex", (HOME/".codex" if FIXTURE else Path(os.environ.get("CODEX_HOME", HOME/".codex")))/"sessions", "*/*/*/*.jsonl"),
        ("copilot", HOME/".copilot/session-state", "*/events.jsonl"),
        ("claude", HOME/".claude/projects", "*/*.jsonl"),
        ("kimi", HOME/".kimi-code/sessions", "*/*/agents/main/wire.jsonl"),
        ("antigravity-cli", HOME/".gemini/antigravity-cli/brain", "*/.system_generated/logs/transcript.jsonl"),
        ("antigravity", HOME/".gemini/antigravity/brain", "*/.system_generated/logs/transcript.jsonl")]
    for name, root, pattern in trees:
        if (enabled is None or name in enabled) and root.exists():
            yield name, partial(scan_tree, runtime=name, root=root, pattern=pattern)
    for name, path in [("hermes", (HOME/".hermes" if FIXTURE else Path(os.environ.get("HERMES_HOME", HOME/".hermes")))/"state.db"),
                       ("opencode", HOME/".local/share/opencode/opencode.db")]:
        if (enabled is None or name in enabled) and path.exists():
            yield name, partial(scan_database, runtime=name, path=path)
def response(receipt):
    """Resolve a local receipt on demand. No model and no copied transcript."""
    runtime = receipt["runtime"]
    adapter = dict(sources([runtime])).get(runtime)
    if not adapter or receipt["kind"] != "finish":
        raise LookupError("Not a readable completion")
    params = adapter.keywords
    if "path" in params:
        with closing(sqlite3.connect(params["path"].as_uri()+"?mode=ro", uri=True)) as db:
            if runtime == "hermes":
                for sid, mid in db.execute("select session_id,id from messages where timestamp=? and role='assistant'", (receipt["at"],)):
                    if digest(runtime, sid, str(mid)) == receipt["ref"]:
                        return db.execute("select content from messages where id=?", (mid,)).fetchone()[0]
            else:
                for sid, mid, seq in db.execute("select session_id,id,seq from session_message where type='idle' and time_created=?", (round(receipt["at"]*1000),)):
                    if digest(runtime, sid, str(mid)) == receipt["ref"]:
                        parts = db.execute("""select json_extract(p.data,'$.text') from session_part p
                            where p.type='text' and p.session_id=? and p.message_id=(
                            select id from session_message where session_id=? and type='assistant'
                            and seq<? order by seq desc limit 1) order by p.ordinal""", (sid, sid, seq))
                        return "".join(text for text, in parts if text)
    else:
        root = params["root"]
        for path in root.glob(params["pattern"]):
            if path.stat().st_mtime < receipt["at"]-120 or not path.resolve().is_relative_to(root.resolve()):
                continue
            key = digest(runtime, str(path))
            if receipt.get("source") and receipt["source"] != key:
                continue
            with path.open("rb") as f:
                offset = 0
                parts = []
                for line in f:
                    if runtime == "kimi":
                        j = json.loads(line)
                        e = j.get("event") or {}
                        if j.get("type") == "turn.prompt" or e.get("type") == "step.begin":
                            parts = []
                        if e.get("type") == "content.part" and e["part"].get("type") == "text":
                            parts.append(e["part"]["text"])
                    if digest(runtime, key, str(offset)) == receipt["ref"]:
                        data = parse(runtime, json.loads(line), None, offset)
                        if not data or data[0] != "finish" or data[2] != receipt["at"]:
                            break
                        content = data[3]
                        if runtime == "kimi":
                            return "".join(parts)
                        if not content or digest(content) != receipt.get("fingerprint"):
                            break
                        if runtime == "claude" and isinstance(content, list):
                            return "\n".join(x["text"] for x in content if x.get("type") == "text")
                        return content
                    offset += len(line)
    raise LookupError("Source removed, changed or unavailable")
