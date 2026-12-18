"""Directory notifications on Windows. The five minute audit covers lost notifications."""
import ctypes as c
from ctypes import wintypes as w
import queue
import struct
import threading
import time

kernel = c.WinDLL("kernel32", use_last_error=True)
open_dir = kernel.CreateFileW
open_dir.argtypes = [w.LPCWSTR,w.DWORD,w.DWORD,c.c_void_p,w.DWORD,w.DWORD,w.HANDLE]
open_dir.restype = w.HANDLE
watch = kernel.ReadDirectoryChangesW
watch.argtypes = [w.HANDLE,c.c_void_p,w.DWORD,w.BOOL,w.DWORD,c.POINTER(w.DWORD),c.c_void_p,c.c_void_p]
watch.restype = w.BOOL
kernel.CloseHandle.argtypes = [w.HANDLE]


def listen(name, adapter, events, stop, ready):
    options = adapter.keywords
    db = options.get("path")
    root = db.parent if db else options["root"]
    accepted = {db.name, db.name+"-wal", db.name+"-journal"} if db else None
    while not stop.is_set():
        handle = open_dir(str(root), 1, 7, None, 3, 0x02000000, None)
        ready.set()
        if handle != w.HANDLE(-1).value:
            try:
                buf = c.create_string_buffer(65536)
                count = w.DWORD()
                events.put((name, "ready"))
                while not stop.is_set():
                    if not watch(handle, buf, len(buf), not db, 1|2|8|16, c.byref(count), None, None):
                        break
                    if not count.value:
                        events.put((name, "overflow"))
                        continue
                    pos = 0
                    while pos < count.value:
                        step, action, size = struct.unpack_from("<III", buf, pos)
                        filename = buf[pos+12:pos+12+size].decode("utf-16-le", "replace")
                        if ((db and filename in accepted) or
                                (not db and (filename.endswith(".jsonl") or action in (1,5)))):
                            events.put((name, "change"))
                            break
                        if not step:
                            break
                        pos += step
            finally:
                kernel.CloseHandle(handle)
        events.put((name, "error"))
        stop.wait(30)


def batches(sources, audit=300, pulse=30):
    events = queue.SimpleQueue()
    stop = threading.Event()
    ready = []
    failures = set()
    threads = {}
    for name, run in sources.items():
        signal = threading.Event()
        ready.append(signal)
        thread = threading.Thread(target=listen, args=(name, run, events, stop, signal), daemon=True)
        thread.start()
        threads[name] = thread
    for signal in ready:
        signal.wait(2)
    due = time.monotonic() + audit
    yield set(sources), "startup", set()
    try:
        while True:
            if any(not t.is_alive() for t in threads.values()):
                raise RuntimeError("Directory listener exited")
            if time.monotonic() >= due:
                due = time.monotonic() + audit
                yield set(sources), "audit", failures
                continue
            try:
                item = events.get(timeout=min(pulse,max(0,due-time.monotonic())))
            except queue.Empty:
                yield set(), "heartbeat", failures
                continue
            changed = set()
            time.sleep(.35)
            for _ in range(4096):
                name, kind = item
                if kind == "error":
                    failures.add(name)
                elif kind == "ready":
                    failures.discard(name)
                changed.add(name)
                try:
                    item = events.get_nowait()
                except queue.Empty:
                    break
            yield changed, "event", failures
    finally:
        stop.set()
