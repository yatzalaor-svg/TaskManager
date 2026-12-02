"""Stable local installer/launcher. Never execute programs directly from OneDrive."""
import argparse, contextlib, datetime, json, os, socket, sqlite3, subprocess, sys, time, traceback, urllib.request, webbrowser
from pathlib import Path
import updates
import secrets
import re

ROOT=Path(__file__).resolve().parent
DATA=Path(os.environ.get("TASK_MANAGER_DATA",str(Path.home()/"TaskManagerData"))).expanduser().resolve()
def endpoint():
    e=updates.read_json(ROOT/"endpoint.json",{}) or {}
    if type(e.get("port")) is not int or not 1<=e["port"]<=65535 or not isinstance(e.get("token"),str) or not re.fullmatch(r"[0-9a-f]{64}",e["token"]):
        return None
    return e
def url(e): return f"http://127.0.0.1:{e['port']}"
def request(path,data=None,version=None,e=None):
    e=e or endpoint()
    if not e: raise RuntimeError("לא נמצאה כתובת התוכנה")
    headers={"X-TaskManager-Token":e["token"]}
    if data is not None: headers.update({"Content-Type":"application/json","X-TaskManager-Version":version})
    return urllib.request.Request(url(e)+path,data=data,headers=headers)
OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}))
FLAGS=getattr(subprocess,"CREATE_NO_WINDOW",0)
def notify(text):
    if os.environ.get("TASK_MANAGER_NO_UI")=="1":
        print(text,flush=True); return
    if os.name=="nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None,str(text),"Task Manager",0x40|0x40000)
    else: print(text,flush=True)
@contextlib.contextmanager
def locked():
    ROOT.mkdir(parents=True,exist_ok=True)
    with (ROOT/"controller.lock").open("a+b") as f:
        f.seek(0,2)
        if f.tell()==0: f.write(b"0"); f.flush()
        f.seek(0)
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            try: yield
            finally:
                f.seek(0); msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            try: yield
            finally: fcntl.flock(f,fcntl.LOCK_UN)
def port_busy(port):
    try:
        with socket.create_connection(("127.0.0.1",port),timeout=.5): return True
    except OSError: return False
def running():
    e=endpoint()
    if not e: return None
    try:
        with OPENER.open(request("/api/version",e=e),timeout=2) as f: j=json.load(f)
        if j.get("application")=="TaskManager":
            updates.version_tuple(j["version"]); return j["version"]
    except Exception: pass
    return None
def stop(v):
    if v is None: return
    e=endpoint()
    if not e: return
    with OPENER.open(request("/api/shutdown",b"{}",v,e),timeout=8) as f: json.load(f)
    for _ in range(100):
        if running() is None:
            # Prefer to reuse this port for already open tabs.
            if not port_busy(e["port"]): return
        time.sleep(.2)
    raise RuntimeError("השרת הקודם לא נסגר. לא הופעלה גרסה נוספת.")
def current():
    p=updates.read_json(ROOT/"current.json",{}) or {}
    v=p.get("version")
    if v:
        updates.version_tuple(v)
        if not (ROOT/"versions"/v/"server.py").is_file(): raise RuntimeError("גרסה מותקנת אינה זמינה")
    return v
def point(v):
    updates.atomic(ROOT/"current.json",updates.jsonbytes({"version":v}))
def backup():
    db=DATA/"tasks.sqlite3"
    if not db.is_file(): return
    target=DATA/"backups"/("before-software-update-"+datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".sqlite3")
    target.parent.mkdir(parents=True,exist_ok=True)
    try:
        with contextlib.closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=20)) as src, contextlib.closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0]!="ok": raise RuntimeError("Backup failed integrity check")
    except Exception:
        target.unlink(missing_ok=True); raise
def start(v,skip_update=False):
    if not v: raise RuntimeError("לא נמצאה גרסה מותקנת")
    if updates.version_tuple(v)<(6,0,0): raise RuntimeError("יש להשלים התקנה באמצעות המתקין החדש.")
    if running()==v: return
    e=endpoint()
    port=e["port"] if e and not port_busy(e["port"]) else 0
    token=e["token"] if e else secrets.token_hex(32)
    dest=ROOT/"versions"/v
    env=os.environ.copy(); env["TASK_MANAGER_INSTALL_ROOT"]=str(ROOT); env["TASK_MANAGER_DATA"]=str(DATA); env["TASK_MANAGER_ACCESS_TOKEN"]=token
    if skip_update: env["TASK_MANAGER_SKIP_STARTUP_UPDATE"]="1"
    DATA.mkdir(parents=True,exist_ok=True)
    with (DATA/"server.log").open("ab") as log:
        proc=subprocess.Popen([sys.executable,str(dest/"server.py"),"--no-browser","--port",str(port)],cwd=dest,env=env,
                              stdin=subprocess.DEVNULL,stdout=log,stderr=log,creationflags=FLAGS)
    for _ in range(150):
        if proc.poll() is not None: break
        if running()==v:
            # Verify both application version and database-backed state.
            try:
                with OPENER.open(request("/api/state"),timeout=4) as f: state=json.load(f)
                if state.get("version")==v: return
            except Exception: pass
        time.sleep(.2)
    if proc.poll() is None:
        if running()==v:
            try: stop(v)
            except Exception: pass
        # Only terminate the child we started, not an unrelated process.
        if proc.poll() is None: proc.terminate()
        try: proc.wait(timeout=5)
        except subprocess.TimeoutExpired: proc.kill(); proc.wait(timeout=5)
    raise RuntimeError("הגרסה "+v+" לא עברה בדיקת הפעלה. ראה server.log")
def activate(raw,automatic=False):
    v=updates.inspect_release(raw); old=current(); live=running()
    if live=="unknown": raise RuntimeError("הכתובת תפוסה בידי תוכנה לא מזוהה")
    if old and updates.version_tuple(v)<updates.version_tuple(old): raise ValueError("לא ניתן להתקין גרסה ישנה יותר")
    if live and updates.version_tuple(v)<updates.version_tuple(live): raise ValueError("לא ניתן להחליף שרת בגרסה ישנה יותר")
    if automatic and (not old or live!=old): raise RuntimeError("עדכון אוטומטי יבוצע רק כשהגרסה המקומית פועלת")
    updates.stage(ROOT,raw)
    if old==v and live==v:
        return v
    # Restrict automatic replacement to packages explicitly marked schema-compatible.
    # A data backup is mandatory; never silently restore it over live data.
    if live: stop(live)
    try:
        backup()
        # Installation already contains a verified release. Do not contact GitHub during setup.
        start(v,skip_update=True)
        point(v)
    except Exception:
        try:
            if running()==v: stop(v)
            if old and old!=v and updates.version_tuple(old)>=(6,0,0): start(old,skip_update=True)
        except Exception: traceback.print_exc()
        raise
    return v
def open_ui():
    e=endpoint()
    if os.environ.get("TASK_MANAGER_NO_UI")!="1" and e: webbrowser.open(url(e)+"/#access="+e["token"])
def run(args):
    with locked():
        if args.install:
            raw=Path(args.install).read_bytes()
            v=activate(raw)
            updates.set_status(ROOT,"הותקנה גרסה "+v+" בהצלחה.","success")
            if os.environ.get("TASK_MANAGER_INSTALLER_HOST")!="1":
                open_ui()
                notify("גרסה "+v+" הותקנה בהצלחה.")
        elif args.check:
            c=updates.config(ROOT)
            if not args.manual and not c.get("automatic"):
                updates.set_status(ROOT,"בדיקת עדכונים אוטומטית כבויה","idle"); return
            v=current()
            if not v or running()!=v: raise RuntimeError("לא ניתן לבדוק עדכונים: השרת אינו זמין")
            updates.set_status(ROOT,"בודק ומוריד עדכונים מ-GitHub…","checking")
            item=updates.newest(ROOT,v)
            if not item:
                updates.set_status(ROOT,"מותקנת הגרסה העדכנית ביותר.","current"); return
            new,raw=item
            import hashlib
            digest=hashlib.sha256(raw).hexdigest()
            failed=updates.read_json(ROOT/"failed-update.json",{}) or {}
            if not args.manual and failed.get("sha256")==digest:
                updates.set_status(ROOT,"עדכון זה נכשל בעבר. ניתן לנסות שוב ידנית.","error"); return
            updates.set_status(ROOT,"מתקין גרסה "+new+"…","installing")
            try: activate(raw,automatic=True)
            except Exception:
                updates.atomic(ROOT/"failed-update.json",updates.jsonbytes({"version":new,"sha256":digest}))
                raise
            (ROOT/"failed-update.json").unlink(missing_ok=True)
            updates.set_status(ROOT,"הותקנה גרסה "+new+" בהצלחה.","success")
        elif args.stop:
            v=running()
            if v: stop(v)
        else:
            v=current()
            if not v: raise RuntimeError("יש להפעיל תחילה את מתקין התוכנה")
            start(v)
            if not args.background: open_ui()
if __name__=="__main__":
    p=argparse.ArgumentParser()
    g=p.add_mutually_exclusive_group()
    g.add_argument("--install"); g.add_argument("--check",action="store_true"); g.add_argument("--stop",action="store_true")
    p.add_argument("--manual",action="store_true"); p.add_argument("--background",action="store_true")
    a=p.parse_args()
    ROOT.mkdir(parents=True,exist_ok=True)
    with (ROOT/"controller.log").open("a",encoding="utf-8",buffering=1) as log:
        sys.stdout=sys.stderr=log
        try: run(a)
        except Exception as e:
            traceback.print_exc()
            if a.check:
                try:
                    import ssl
                    cause=getattr(e,"reason",e)
                    msg=("אימות תעודת האבטחה של החיבור ל-GitHub נכשל. העדכון לא הותקן. פרטים ביומן controller.log." if isinstance(cause,ssl.SSLCertVerificationError) else "בדיקת העדכונים נכשלה: "+str(e))
                    updates.set_status(ROOT,msg,"error")
                except Exception: pass
            if not a.check and not a.background and os.environ.get("TASK_MANAGER_INSTALLER_HOST")!="1": notify("הפעולה נכשלה:\n"+str(e)+"\n\n"+str(ROOT/"controller.log"))
            sys.exit(1)
