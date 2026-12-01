"""Windows launcher: no console; check running version before opening browser."""
import os
import sys
import json
import socket
import time
import traceback
import urllib.request
import webbrowser
import subprocess
from pathlib import Path
import server

VERSION=server.VERSION
BASE_URL="http://127.0.0.1:8765"
URL=BASE_URL+"/?v="+VERSION
OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}))

def message(text, title="ניהול משימות"):
    if os.name=="nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None,text,title,0x40|0x40000)
    else:
        try:
            import tkinter.messagebox
            tkinter.messagebox.showinfo(title,text)
        except Exception:
            print(text, file=sys.stderr)

def occupied():
    try:
        with socket.create_connection(("127.0.0.1",8765),timeout=.4): return True
    except OSError: return False

def version():
    try:
        with OPENER.open(BASE_URL+"/api/version",timeout=1) as r:
            info=json.load(r)
        return info.get("version") if info.get("application")=="TaskManager" else None
    except (OSError,ValueError,TypeError,AttributeError): return None

def detect():
    # Give another simultaneous launch time to finish initialization.
    for i in range(8):
        if not occupied(): return "free"
        v=version()
        if v: return v
        if i<7: time.sleep(.25)
    return "unknown"

def open_browser():
    if not webbrowser.open(URL):
        if os.name=="nt": os.startfile(URL)
        else: message("פתח את הכתובת "+URL)

def wrong_version():
    message("כתובת 127.0.0.1:8765 תפוסה על ידי שרת ישן או תוכנה אחרת.\n"
            "לא נפתח דף ישן ולא הופעל מסד הנתונים פעם נוספת.\n\n"
            "סגור את חלון ההפעלה השחור של הגרסה הקודמת ואת הכרטיסיות הישנות. "
            "אם אין חלון כזה, בדוק במנהל המשימות אם שרת ישן עדיין פועל.\n"
            "לאחר מכן לחץ שוב על Start Task Manager.vbs.")

def request_stop(v):
    req=urllib.request.Request(BASE_URL+"/api/shutdown",data=b"{}",headers={"Content-Type":"application/json","X-TaskManager-Version":v},method="POST")
    with OPENER.open(req,timeout=5) as r: json.load(r)
    for _ in range(50):
        if not occupied(): return
        time.sleep(.2)
    raise RuntimeError("השרת הקודם לא נסגר")

def repoint_startup():
    if os.name=="nt":
        script=server.BASE/"Enable Start at Login.vbs"
        subprocess.run(["wscript.exe",str(script),"--repoint-only"],check=True,timeout=15,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))

def run():
    state=detect()
    if "--update" in sys.argv:
        if state not in ("free",VERSION):
            if state not in ("5.3.0","5.2.0","5.1.1","5.1.0","5.0.1","5.0.0","4.0.0","3.1.0","3.0.0","2.0.0"):
                wrong_version(); return
            request_stop(state)
            state=detect()
            if state!="free":
                wrong_version(); return
        repoint_startup()
        if state==VERSION:
            open_browser(); return
    if "--stop" in sys.argv:
        if state=="free":
            message("התוכנה כבר סגורה."); return
        if state!=VERSION:
            wrong_version(); return
        req=urllib.request.Request(BASE_URL+"/api/shutdown",data=b"{}",headers={"Content-Type":"application/json","X-TaskManager-Version":VERSION},method="POST")
        with OPENER.open(req,timeout=5) as r: json.load(r)
        for _ in range(30):
            if not occupied(): break
            time.sleep(.2)
        if occupied(): message("נשלחה בקשת סגירה. אם השרת עדיין פעיל, נסה שוב.")
        else: message("התוכנה נסגרה. הנתונים נשמרו.")
        return
    background="--background" in sys.argv
    if state==VERSION:
        if not background: open_browser()
        return
    if state!="free":
        wrong_version(); return
    sys.argv=[str(server.BASE/"server.py")]+(["--no-browser"] if background else [])
    try: server.main()
    except RuntimeError:
        if detect()==VERSION:
            if not background: open_browser()
        else: raise

if __name__=="__main__":
    try:
        server.DATA.mkdir(parents=True,exist_ok=True)
        log=server.DATA/"launcher.log"
        with log.open("a",encoding="utf-8",buffering=1) as f:
            sys.stdout=sys.stderr=f
            print("\nLauncher",VERSION,server.stamp(),flush=True)
            try: run()
            except Exception:
                traceback.print_exc()
                message("ההפעלה נכשלה. הפרטים נשמרו בקובץ:\n"+str(log))
    except Exception as e:
        message("לא ניתן להפעיל את התוכנה: "+str(e))
