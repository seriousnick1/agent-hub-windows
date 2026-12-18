"""Settings and client instruction blocks."""
from pathlib import Path
import json
import os
import re
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from privacy import PREFS, configure, settings


def clients(test):
    home=ROOT/"fixture" if test else Path.home()
    return {"codex":(home/".codex" if test else Path(os.environ.get("CODEX_HOME",home/".codex")))/"AGENTS.md","claude":home/".claude/CLAUDE.md",
            "kimi":home/".kimi-code/AGENTS.md","copilot":home/".copilot/copilot-instructions.md",
            "opencode":home/".config/opencode/AGENTS.md",
            "hermes":home/"hermes/SOUL.md" if test else Path(os.getenv("HERMES_HOME",home/"AppData/Local/hermes"))/"SOUL.md",
            "gemini":home/".gemini/GEMINI.md"}


def rules(prefs, test, previous):
    active=set() if prefs["paused"] else set(prefs["enabled"])
    for client,path in clients(test).items():
        ids={"antigravity","antigravity-cli"} if client=="gemini" else {client}
        if not ids.intersection(active | previous):
            continue
        if not path.parent.is_dir():
            if ids.intersection(active):
                path.parent.mkdir(parents=True,exist_ok=True)
            else:
                continue
        if path.is_symlink() or path.resolve()!=path:
            raise ValueError("Unexpected client symlink")
        before=path.read_bytes() if path.exists() else b""
        text=before.decode("utf8")
        start="<!-- AgentHub:Windows:start -->"
        end="<!-- AgentHub:Windows:end -->"
        if start not in text and end not in text and (client not in active and not (client=="gemini" and active & {"antigravity","antigravity-cli"})):
            continue
        if text.count(start)!=text.count(end):
            raise ValueError("Incomplete managed block")
        text=re.sub(re.escape(start)+r".*?"+re.escape(end)+r"\r?\n?", "",text,flags=re.S)
        if client=="gemini":
            allowed=bool(active & {"antigravity","antigravity-cli"})
        else:
            allowed=client in active
        if allowed:
            if text and not text.endswith("\n"):
                text+="\n"
            cmd=('true; ' if client=="kimi" else '')+f'python -I -S -B -X utf8 "{ROOT.as_posix()}/hub.py" --client {client}'
            text+=f"""{start}
## Agent Hub
В личной рабочей сессии из любой папки применяй правила из {ROOT.as_posix()}/AGENTS.md. В ботах, общих чатах и подагентах без поручения Hub не открывай.
Для продолжения работы вызови `{cmd} read "Проект"`. Перед ответом сохрани новое решение или итог командой `{cmd} save "Проект" "основное" 0 "Итог" "Дальше"`. Название копируй точно. Подставь точный ID задачи, если задан, и её rev из read вместо 0. Проверь OK и ключи. При ошибке сообщи о несохранённом итоге. Не создавай дополнительные файлы. Уважай запрет на запись. Не сохраняй обычные вопросы, личные данные, секреты и переписку.
{end}
"""
        if text.encode()!=before:
            if not text.strip() and not allowed and before.startswith(start.encode()):
                path.unlink()
            else:
                tmp=path.with_name(path.name+".ah-part")
                with tmp.open("xb") as f:
                    f.write(text.encode())
                if (path.read_bytes() if path.exists() else b"")!=before:
                    raise ValueError("Client instructions changed concurrently")
                os.replace(tmp,path)


def apply(action, names):
    info=json.loads((ROOT/"installed.json").read_text("utf-8-sig"))
    test=info["test"]
    previous=set(settings()["enabled"]) if PREFS.exists() else set()
    if action=="install" and not PREFS.exists():
        from sources import sources
        enabled=names.split(",") if names else (["codex"] if test else [])
        if not enabled or not set(enabled).issubset(dict(sources(enabled))):
            raise ValueError("Select installed clients with local history first")
        prefs=configure(enabled,False)
    else:
        prev=settings()
        enabled=names.split(",") if names else list(prev["enabled"])
        prefs=configure(enabled,action in ("pause","remove") or (action in ("select","install") and prev["paused"]))
    rules(prefs,test,previous)


if __name__=="__main__":
    if sys.argv[1]=="detect":
        from sources import sources
        print(",".join(dict(sources())))
    else:
        apply(sys.argv[1],sys.argv[2] if len(sys.argv)>2 else "")
