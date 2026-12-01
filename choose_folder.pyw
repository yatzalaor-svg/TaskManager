import sys
from pathlib import Path
import tkinter as tk
from tkinter import filedialog
root=tk.Tk()
root.withdraw()
root.attributes("-topmost",True)
try:
    path=filedialog.askdirectory(parent=root,title="בחירת תיקיית סנכרון",mustexist=True)
    if path: Path(sys.argv[1]).write_text(path,encoding="utf-8")
finally: root.destroy()
