"""Local handoffs. Python 3.10+, no network or third-party packages."""
import argparse
import datetime
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
STORE = ROOT / "local" / "entries"
sys.path.insert(0, str(ROOT))
from vault import seal, unseal


def purpose(entry):
    return "entry:" + entry.relative_to(STORE).as_posix()



def field(value, limit=120):
    if not value.strip() or value != value.strip() or not value.isprintable() or len(value) > limit:
        raise ValueError(f"Нужно от 1 до {limit} символов в одну строку без крайних пробелов")
    if re.search(r"(?i)(?:[a-z]:[\\/]|\\\\|/users/|/home/|-----begin .*private key|ghp_|sk-proj-)", value):
        raise ValueError("Уберите абсолютный путь или секрет")
    return value


def check_path(path):
    # A concurrent mkdir can change resolve() mid-walk. Inspect each component.
    current = ROOT
    for part in path.relative_to(ROOT).parts:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Перенаправление пути запрещено")


def folder(parent, key):
    field(key)
    fingerprint = hashlib.sha256(key.encode()).hexdigest()[:32]
    path = parent / fingerprint
    check_path(path)
    return path


def children(path):
    try:
        return list(path.iterdir())
    except FileNotFoundError:
        return []


def latest(path, project, task=None):
    revisions = (p for p in children(path) if re.fullmatch(r"[0-9]{8}\.bin", p.name))
    entry = max(revisions, default=None)
    if entry is None:
        return 0, ""
    check_path(entry)
    text = unseal(entry.read_bytes(), purpose(entry))
    lines = text.splitlines()
    if (len(lines) != 5 or lines[0] != "# " + project or not lines[1].startswith("## ")
            or folder(path.parent, lines[1][3:]) != path
            or (task is not None and lines[1] != "## " + task)
            or not lines[2].startswith("Дата: ") or not lines[3].startswith("Итог: ")
            or not lines[4].startswith("Дальше: ")):
        raise ValueError("Повреждена запись или неверный проект. Проверьте вручную")
    return int(entry.stem), text


def save(path, args):
    result = field(args.result, 900)
    step = field(args.step, 450)
    body = f"Итог: {result}\nДальше: {step}\n"
    path.mkdir(parents=True, exist_ok=True)
    check_path(path)
    rev, old = latest(path, args.project, args.task)
    if old.endswith("\n" + body):
        return rev, old
    if rev != args.rev or rev >= 99999999:
        raise ValueError("Конфликт версий. Перечитайте задачу и согласуйте расхождение")
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    text = f"# {args.project}\n## {args.task}\nДата: {now}\n{body}"
    # Publish a fully flushed file only if nobody has claimed this revision.
    dest = path / f"{rev+1:08d}.bin"
    with tempfile.NamedTemporaryFile(dir=path, delete=False) as tmp:
        tmp.write(seal(text, purpose(dest)))
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        try:
            os.link(tmp.name, dest)
        except FileExistsError:
            current = latest(path, args.project, args.task)
            if current[1].endswith("\n" + body):
                return current
            raise ValueError("Конфликт записи. Перечитайте задачу")
    finally:
        Path(tmp.name).unlink()
    if unseal(dest.read_bytes(), purpose(dest)) != text:
        raise ValueError("Проверка записи не прошла")
    return rev + 1, text


def main():
    if (ROOT/"local"/"migrated.flag").exists():
        sys.exit("Локальная база перенесена. Используйте AgentHub/hub.py из профиля Windows.")
    parser = argparse.ArgumentParser()
    parser.add_argument("--client")
    commands = parser.add_subparsers(dest="action", required=True)
    read = commands.add_parser("read")
    read.add_argument("project")
    read.add_argument("task", nargs="?")
    write = commands.add_parser("save")
    write.add_argument("project")
    write.add_argument("task")
    write.add_argument("rev", type=int)
    write.add_argument("result")
    write.add_argument("step")
    a = parser.parse_args()
    if (ROOT / "installed.json").exists():
        from privacy import settings
        prefs = settings()
        allowed = a.client in prefs["enabled"]
        if a.client=="gemini":
            allowed = bool(set(prefs["enabled"]) & {"antigravity","antigravity-cli"})
        if prefs["paused"] or (a.client and not allowed):
            raise ValueError("Agent Hub отключён")
    if (ROOT / "local").exists() and not (ROOT / "local").is_dir():
        raise ValueError("Недоступен локальный каталог Hub")
    if not (ROOT / "AGENTS.md").is_file() or not (ROOT / "INBOX.md").is_file():
        raise ValueError("Нет доступа к Agent Hub")
    project = folder(STORE, a.project)
    if a.action == "save":
        version, text = save(folder(project, a.task), a)
        print(f"OK rev={version}\n{text}", end="")
    else:
        paths = [folder(project, a.task)] if a.task else sorted(children(project))
        found = False
        for path in paths:
            check_path(path)
            version, text = latest(path, a.project, a.task)
            if version:
                print(f"rev={version}\n{text}", end="")
                found = True
        if not found:
            print("rev=0 Нет записей с таким точным ключом")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(f"ERROR: {exc}")
