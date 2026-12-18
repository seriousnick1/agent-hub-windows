"""Agent Hub control panel. Runs on demand, no window is created at login."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, messagebox

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
from sources import sources
available=set(dict(sources()))
os.chdir(tempfile.gettempdir())
info=json.loads((ROOT/"installed.json").read_text("utf-8-sig"))
labels={"codex":"Codex", "claude":"Claude Code", "copilot":"GitHub Copilot CLI",
        "hermes":"Hermes", "kimi":"Kimi Code", "opencode":"OpenCode",
        "gemini":"Antigravity и Gemini"}
window=tk.Tk()
window.title("Agent Hub · Управление")
window.resizable(False,False)
main=ttk.Frame(window,padding=24)
main.grid()
ttk.Label(main,text="Agent Hub",font=("Segoe UI",18,"bold")).grid(row=0,column=0,sticky="w")
state=ttk.Label(main,font=("Segoe UI",11))
state.grid(row=0,column=1,sticky="e")
ttk.Separator(main).grid(row=1,columnspan=2,sticky="ew",pady=14)
ttk.Label(main,text="Какие приложения отслеживать",font=("Segoe UI",11,"bold")).grid(row=2,columnspan=2,sticky="w")
flags={}
checks=[]
for i,(k,title) in enumerate(labels.items()):
    flags[k]=tk.BooleanVar()
    box=ttk.Checkbutton(main,text=title,variable=flags[k])
    box.grid(row=3+i//2,column=i%2,sticky="w",pady=5)
    checks.append(box)
ttk.Label(main,wraplength=460,justify="left",text="Монитор читает локальные журналы выбранных приложений. В реестре остаются отметки событий. Ответы доступны из исходной истории. Пауза не удаляет сохранённые записи.").grid(row=7,columnspan=2,sticky="w",pady=12)
buttons=ttk.Frame(main)
buttons.grid(row=8,columnspan=2,sticky="ew")
def refresh():
    global paused
    data=json.loads((ROOT/"preferences.json").read_text("utf8"))
    paused=data["paused"]
    for k,var in flags.items():
        var.set(k in data["enabled"] if k!="gemini" else any(s.startswith("antigravity") for s in data["enabled"]))
    for key,box in zip(flags,checks):
        present=bool(available & {"antigravity-cli","antigravity"}) if key=="gemini" else key in available
        box.configure(state="normal" if present or flags[key].get() else "disabled")
    if paused:
        state.configure(text="На паузе")
    else:
        p=subprocess.run([info["python"],"-I","-S","-B",str(ROOT/"monitor.py"),"check"],
                         capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        state.configure(text="Работает" if not p.returncode else "Нужна проверка")
    pause.configure(text="Возобновить" if paused else "Приостановить")


def apply(action):
    selected=[]
    for k,var in flags.items():
        if var.get():
            selected.extend(sorted(available & {"antigravity-cli","antigravity"}) if k=="gemini" else [k])
    if action=="select" and not selected:
        action="pause"
    if action=="remove" and not messagebox.askyesno("Удалить Agent Hub?",
        "Будут удалены программа, автозапуск, её правила в клиентах, реестр и все локальные зашифрованные итоги. Папки проектов, исходный репозиторий и история клиентов останутся. Отменить удаление нельзя.",default="no"):
        return
    args=[info["pwsh"],"-NoProfile","-NonInteractive","-File",str(ROOT/"install-monitor.ps1"),"-Action",action]
    if info["test"]:
        args.append("-TestInstance")
    if action=="select":
        args += ["-Clients",",".join(selected)]
    if action=="remove":
        args.append("-ConfirmRemoval")
    for item in controls:
        item.configure(state="disabled")
    state.configure(text="Применяю…")
    def work():
        p=subprocess.run(args,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        def finish():
            if p.returncode:
                messagebox.showerror("Agent Hub",p.stderr.decode("utf8","replace")[-600:])
            elif action=="remove":
                window.destroy()
                return
            for item in controls:
                item.configure(state="normal")
            refresh()
        window.after(0,finish)
    threading.Thread(target=work,daemon=False).start()


save=ttk.Button(buttons,text="Применить выбор",command=lambda:apply("select"))
pause=ttk.Button(buttons,command=lambda:apply("resume" if paused else "pause"))
remove=ttk.Button(buttons,text="Удалить Agent Hub…",command=lambda:apply("remove"))
save.pack(side="left",padx=(0,8))
pause.pack(side="left")
remove.pack(side="right",padx=(15,0))
controls=checks+[save,pause,remove]
refresh()
if "--smoke" in sys.argv:
    window.withdraw()
    window.update_idletasks()
    print(len(checks),state.cget("text"),pause.cget("text"))
    window.destroy()
else:
    window.mainloop()
