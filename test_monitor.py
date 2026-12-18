"""Offline acceptance checks, using isolated synthetic journals and temporary stores."""
import concurrent.futures
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import monitor as m
import sources as adapters
import hub


def no_network(event, args):
    if event.startswith("socket."):
        raise RuntimeError("offline test")


sys.addaudithook(no_network)


def line(i, kind="task_complete", vendor="local"):
    return (json.dumps(dict(timestamp="2026-01-01T00:00:00Z", type="event_msg",
                            payload=dict(type=kind, turn_id=str(i), model_provider=vendor,
                                         last_agent_message=f"NEVER-COPY-ME-{i}"))) + "\n").encode()


def counts(db):
    return [db.execute("select count(*) from " + t).fetchone()[0] for t in ("pending","receipts")]


def test(root):
    db = m.connect(root)
    journal = root / "outside" / "session.jsonl"
    journal.parent.mkdir()
    raw = b"".join(line(i, "task_started") + line(i, vendor="A" if i%2 else "B") for i in range(1000))
    journal.write_bytes(raw + line(1000)[:12])
    scan = lambda: adapters.scan_file(db, 0, "codex", journal)
    scan()
    assert counts(db) == [2000,0]
    db.close()

    # Real unclean exit inside SQLite transaction: the first pending record must survive.
    result = subprocess.run([sys.executable, "-I", "-S", "-B", __file__, "crash", str(root)], timeout=25)
    assert result.returncode == 73, result.returncode
    db = m.connect(root)
    assert counts(db) == [2000,0]
    assert m.deliver(db) == 2000
    expected = {m.digest(m.digest("codex", m.digest("codex", str(journal)), str(i)), kind)
                for i in range(1000) for kind in ("start","finish")}
    assert {row[0] for row in db.execute("select id from receipts")} == expected
    print("PASS 1000 starts + 1000 completions, exact ID sets, 2 simulated vendors, crash mid-transaction exit 73")
    with journal.open("ab") as f:
        f.write(line(1000)[12:] + line(12)*100)
    scan()
    assert m.deliver(db)==1
    print("PASS partial record recovered, 100 duplicates suppressed, no lost tail")
    journal.write_bytes(line(1001))
    scan()
    assert m.deliver(db)==1
    assert b"NEVER-COPY-ME" not in (root/"events.sqlite").read_bytes()
    print("PASS truncation and replay, no raw answer in db")
    journal.write_bytes(b"bad json\n" + line(1002))
    jobs = [("broken",lambda db,since: scan()), ("healthy",lambda db,since: None)]
    m.cycle(db, jobs, 0)
    assert m.status(db)["errors"]==1 and counts(db)==[0,2003]
    journal.write_bytes(line(1002))
    m.cycle(db, jobs, 0)
    assert m.status(db)["errors"]==0 and counts(db)==[0,2003]
    assert db.execute("pragma integrity_check").fetchone()==("ok",)
    db.close()
    print("PASS corrupt source detected, replay after repair, integrity_check ok")

    barrier = threading.Barrier(100)
    hub.ROOT=root
    hub.STORE=root/"local"/"entries"
    def concurrent_write(i):
        import argparse
        args=argparse.Namespace(project="Same", task=str(i), rev=0, result=f"control {i}", step="verify")
        path=hub.folder(hub.folder(hub.STORE,args.project),args.task)
        barrier.wait(timeout=45)
        rev, value=hub.save(path,args)
        assert rev==1 and hub.latest(path,args.project,args.task)==(1,value)
        conn=sqlite3.connect(root/"events.sqlite",timeout=30)
        with conn:
            m.enqueue(conn,m.event("test","session",i,"finish",i,i))
        conn.close()
        return i
    with concurrent.futures.ThreadPoolExecutor(100) as pool:
        assert set(pool.map(concurrent_write,range(100)))==set(range(100))
    db=m.connect(root)
    assert counts(db)==[100,2003]
    assert m.deliver(db)==100
    assert counts(db)==[0,2103]
    assert len(list(hub.STORE.rglob("*.bin")))==100
    assert db.execute("pragma integrity_check").fetchone()==("ok",)
    db.close()
    print("PASS 100 simultaneous threads, 100 distinct tasks, 100 verified DPAPI files, 100 delivered events")


if __name__=="__main__":
    if not __debug__:
        sys.exit("Run without -O")
    if len(sys.argv)>1 and sys.argv[1]=="crash":
        m.deliver(m.connect(Path(sys.argv[2])),lambda: os._exit(73))
        sys.exit(1)
    with tempfile.TemporaryDirectory() as folder:
        test(Path(folder).resolve())
