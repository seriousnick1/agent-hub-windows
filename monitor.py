"""Local event receipts. Never store prompts, replies, credentials or paths."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from vault import seal, unseal
from privacy import settings

DATA = ROOT / "local" / "monitor"
KINDS = {"start", "finish", "interrupt", "failure"}


def digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def connect(root=DATA):
    root.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(root / "events.sqlite", timeout=30)
    db.execute("pragma synchronous=FULL")
    db.executescript("""
        create table if not exists meta(k text primary key, v text);
        create table if not exists cursors(source text primary key, pos integer, marker text, turn text);
        create table if not exists pending(id text primary key, data text not null);
        create table if not exists receipts(id text primary key, data text not null, saved real not null);
        create table if not exists errors(source text primary key, reason text, updated real);
    """)
    with db:
        db.execute("insert or ignore into meta values('since',?)", (str(time.time()),))
    return db


def meta(db, key):
    row = db.execute("select v from meta where k=?", (key,)).fetchone()
    return row[0] if row else None


def setmeta(db, key, value):
    db.execute("insert or replace into meta values(?,?)", (key, str(value)))


def event(runtime, session, turn, kind, when, ref, proof=None):
    if not session or turn is None or str(turn) == "" or kind not in KINDS:
        raise ValueError("invalid event")
    key = digest(runtime, str(session), str(turn))
    data = dict(runtime=runtime, source=str(session) if runtime not in ("opencode", "hermes") and len(str(session))==64 else digest(runtime, str(session)), turn=key, kind=kind, at=float(when), ref=digest(runtime, str(session), str(ref)))
    if proof:
        data["fingerprint"] = digest(proof)
    return digest(key, kind), json.dumps(data, sort_keys=True)


def enqueue(db, item):
    eid, data = item
    if not db.execute("select 1 from receipts where id=?", (eid,)).fetchone():
        db.execute("insert or ignore into pending values(?,?)", (eid, seal(data, "event:"+eid)))


def deliver(db, fault=None):
    # Source cursor + pending commit precede delivery. A crash before commit rolls back both writes.
    total = 0
    while True:
        with db:
            db.execute("begin immediate")
            rows = db.execute("select id,data from pending order by rowid limit 256").fetchall()
            if not rows:
                return total
            for eid, data in rows:
                db.execute("insert or ignore into receipts values(?,?,?)", (eid, data, time.time()))
                actual = db.execute("select data from receipts where id=?", (eid,)).fetchone()
                if actual != (data,) or not unseal(data, "event:"+eid):
                    raise ValueError("receipt mismatch")
                if fault:
                    fault()
                db.execute("delete from pending where id=?", (eid,))
            total += len(rows)


def status(db):
    result = {}
    for table in ("receipts", "pending", "errors"):
        result[table] = db.execute("select count(*) from " + table).fetchone()[0]
    # Technical counts only. Avoid decrypting the whole history on every status check.
    result["sources"] = json.loads(meta(db, "sources") or "[]")
    result["listeners_failed"] = json.loads(meta(db, "listeners_failed") or "[]")
    for name in ("event","audit","startup"):
        result[name+"_batches"] = int(meta(db, name+"_batches") or 0)
    result["last_scan"] = float(meta(db, "last_scan") or 0)
    result["paused"] = settings()["paused"] if (ROOT / "preferences.json").exists() else False
    result["issues"] = db.execute("select source,reason from errors limit 10").fetchall()
    result["pid"] = int(meta(db, "pid") or 0)
    result["age_sec"] = round(time.time()-float(meta(db, "heartbeat") or 0), 2)
    result["since"] = float(meta(db, "since"))
    return result


@contextlib.contextmanager
def singleton(root, name):
    root.mkdir(parents=True, exist_ok=True)
    with (root / name).open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def cycle(db, sources, since, enabled=None):
    deliver(db)
    seen = []
    for name, run in sources:
        seen.append(name)
        try:
            run(db, since if enabled is None else max(since, enabled[name]))
            with db:
                db.execute("delete from errors where source=?", (name,))
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, OverflowError) as exc:
            with db:
                db.execute("insert or replace into errors values(?,?,?)", (name, type(exc).__name__, time.time()))
    deliver(db)
    with db:
        known = set(enabled) if enabled is not None else set(json.loads(meta(db, "sources") or "[]")) | set(seen)
        for missing in (known - set(seen) if enabled is None else set()):
            db.execute("insert or replace into errors values(?,?,?)", (missing, "Unavailable", time.time()))
        setmeta(db, "sources", json.dumps(sorted(known)))
        setmeta(db, "pid", os.getpid())
        setmeta(db, "heartbeat", time.time())


def worker(root, sources, once=False):
    from watch_events import batches
    with singleton(root, "worker.lock"), contextlib.closing(connect(root)) as db:
        prefs = settings()
        if prefs["paused"]:
            return
        enabled = prefs["enabled"]
        selected = dict(sources(enabled))
        since = float(meta(db, "since"))
        with db:
            db.execute("delete from errors")
        for changed, reason, failures in batches(selected):
            if settings() != prefs:
                return
            if reason != "heartbeat":
                if reason in ("startup", "audit"):
                    newly = dict(sources(enabled))
                    if set(newly) != set(selected):
                        return
                cycle(db, ((key, selected[key]) for key in changed), since, enabled)
            with db:
                if reason != "heartbeat":
                    key = reason+"_batches"
                    setmeta(db, key, int(meta(db, key) or 0)+1)
                    setmeta(db, "last_scan", time.time())
                for missing in set(enabled)-set(selected):
                    db.execute("insert or replace into errors values(?,?,?)", (missing, "Unavailable", time.time()))
                setmeta(db, "listeners_failed", json.dumps(sorted(failures)))
                setmeta(db, "heartbeat", time.time())
            if once:
                return


def supervise(root, command, delay=3):
    import subprocess
    with singleton(root, "supervisor.lock"):
        while not settings()["paused"]:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            try:
                while child.poll() is None:
                    try:
                        child.wait(timeout=30)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if (root / "events.sqlite").exists():
                        with contextlib.closing(sqlite3.connect(root / "events.sqlite", timeout=5)) as db:
                            try:
                                pid = int(meta(db, "pid") or 0)
                                heartbeat = float(meta(db, "heartbeat") or 0)
                            except sqlite3.Error:
                                continue
                        if pid == child.pid and time.time() - heartbeat > 180:
                            child.kill()
                            child.wait()
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait()
            time.sleep(delay)


def main():
    if (ROOT/"local"/"migrated.flag").exists():
        sys.exit("Use the profile installation of Agent Hub.")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["response", "status", "recent", "check", "worker", "supervise", "once"])
    parser.add_argument("id", nargs="?")
    args = parser.parse_args()
    if args.action in ("supervise", "worker", "once") and settings()["paused"]:
        return
    if args.action == "supervise":
        try:
            supervise(DATA, [sys.executable, "-I", "-S", "-B", str(ROOT / "monitor.py"), "worker"])
        except PermissionError:
            with contextlib.closing(connect()) as db:
                if status(db)["age_sec"] > 45:
                    raise
    elif args.action in ("worker", "once"):
        from sources import sources
        worker(DATA, sources, args.action == "once")
    else:
        if not (DATA / "events.sqlite").is_file():
            sys.exit("Not installed")
        with contextlib.closing(connect()) as db:
            if args.action == "response":
                from sources import response
                if not args.id or len(args.id)<16 or not all(c in "0123456789abcdef" for c in args.id):
                    sys.exit("Specify a receipt id (at least 16 hex digits)")
                rows = db.execute("select id,data from receipts where id like ?", (args.id+"%",)).fetchall()
                if len(rows) != 1:
                    sys.exit("Receipt missing or ambiguous")
                try:
                    eid, encrypted = rows[0]
                    item = json.loads(unseal(encrypted, "event:"+eid))
                    prefs = settings()
                    if prefs["paused"] or item["runtime"] not in prefs["enabled"]:
                        sys.exit("Source disabled")
                    answer = response(item)
                except LookupError as exc:
                    sys.exit(str(exc))
                if not answer:
                    sys.exit("No final text available")
                print(json.dumps(answer, ensure_ascii=False))
                return
            if args.action == "recent":
                for eid, data in db.execute("select id,data from receipts order by saved desc limit 20"):
                    print(eid[:16], unseal(data,"event:"+eid))
                return
            report = status(db)
            try:
                with singleton(DATA, "worker.lock"):
                    report["running"] = False
            except (BlockingIOError, PermissionError):
                report["running"] = True
            print(json.dumps(report, indent=2))
            if args.action == "check":
                if (not report["running"] or not report["sources"] or report["age_sec"] > 90 or report["listeners_failed"] or report["errors"] or report["pending"]
                        or db.execute("pragma quick_check").fetchone() != ("ok",)):
                    sys.exit(1)


if __name__ == "__main__":
    main()
