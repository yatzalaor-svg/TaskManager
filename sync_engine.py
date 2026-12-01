"""Folder-based offline sync. Immutable version records; SQLite stays local."""
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid
import secrets

FORMAT = 1
DEFAULT_CATEGORIES = ["פרויקטים פתוחים","משימות לביצוע","טלפונים לביצוע","הוצאות קבלות"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_config(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_versions(id TEXT PRIMARY KEY,entity TEXT NOT NULL,parents TEXT NOT NULL,body TEXT NOT NULL,device TEXT NOT NULL,at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_heads(entity TEXT NOT NULL,id TEXT NOT NULL,PRIMARY KEY(entity,id));
CREATE TABLE IF NOT EXISTS sync_shadow(entity TEXT PRIMARY KEY,body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_outbox(id TEXT PRIMARY KEY,body TEXT NOT NULL,sent INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sync_files(id TEXT PRIMARY KEY,digest TEXT NOT NULL);
"""
def dump(x): return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"))
def get(c,k,default=None):
    r=c.execute("SELECT value FROM sync_config WHERE key=?",(k,)).fetchone()
    return json.loads(r[0]) if r else default
def put(c,k,v): c.execute("INSERT OR REPLACE INTO sync_config VALUES (?,?)",(k,dump(v)))
def init(c):
    c.executescript(SCHEMA)
    with c:
        if not get(c,"device"): put(c,"device",uuid.uuid4().hex)
def uid(c,table):
    # IDs are exact JS integers and globally random, including when offline.
    while True:
        x=secrets.randbits(52)+2**52
        if not c.execute(f"SELECT 1 FROM {table} WHERE id=?",(x,)).fetchone() and not c.execute("SELECT 1 FROM sync_versions WHERE entity=?",(("task:" if table=="tasks" else "category:")+str(x),)).fetchone(): return x
def records(c):
    out={}
    for r in c.execute("SELECT * FROM categories"): out["category:"+str(r["id"])]=dict(r)
    tasks={r["id"]:{"task":dict(r),"daily":[],"meta":None,"future":None} for r in c.execute("SELECT * FROM tasks")}
    for r in c.execute("SELECT * FROM daily ORDER BY day,task_id"): tasks[r["task_id"]]["daily"].append(dict(r))
    for table,key in [("completion_meta","meta"),("completion_future","future")]:
        for r in c.execute("SELECT * FROM "+table): tasks[r["task_id"]][key]=dict(r)
    out.update({"task:"+str(i):v for i,v in tasks.items()})
    for k in ("near_hours","sound_high","sound_normal","sound_low"):
        r=c.execute("SELECT value FROM settings WHERE key=?",(k,)).fetchone()
        if k=="near_hours": out["setting:"+k]=r[0] if r else "24"
        elif r:
            s=c.execute("SELECT * FROM sounds WHERE id=?",(r[0],)).fetchone()
            if s: out["setting:"+k]={"id":s["id"],"name":s["name"],"data":base64.b64encode(s["data"]).decode("ascii")}
    return out
def heads(c,e):
    return list(c.execute("SELECT v.* FROM sync_heads h JOIN sync_versions v ON v.id=h.id WHERE h.entity=? ORDER BY v.id",(e,)))
def winner(h):
    # Never silently resurrect a physically deleted record.
    def rank(r):
        b=json.loads(r["body"])
        return (3 if b is None else 2 if isinstance(b,dict) and b.get("task",{}).get("completed_at") else 1 if isinstance(b,dict) and b.get("task",{}).get("deleted_at") else 0,r["id"])
    return max(h,key=rank) if h else None
def conflicts(c):
    out=[]
    for r in c.execute("SELECT entity FROM sync_heads GROUP BY entity HAVING COUNT(*)>1").fetchall():
        h=heads(c,r[0])
        if len({v["body"] for v in h})<=1: continue
        opts=[]
        for v in h:
            b=json.loads(v["body"]); e=v["entity"]
            if b is None: title="מחיקה לצמיתות"
            elif e.startswith("task:"):
                t=b["task"]
                title=t["title"]+" | "+t["planned"]+" | "+("הושלמה "+t["completed_at"] if t["completed_at"] else "הוסרה" if t["deleted_at"] else "פעילה")
                title+=" | "+t["priority"]+" | "+t["notes"]
                title+=" | יומן: "+", ".join(d["day"]+" "+d["status"] for d in b["daily"])
                title+=" | סיום: "+str(t["deadline"] or "—")+" | תזכורת: "+str(t.get("reminder_at") or "—")
                title+=" | סדר: "+str(t["pos"])+" | קטגוריה: "+str(t["category_id"])
            elif e.startswith("category:"): title=b["name"]+" | סדר: "+str(b["pos"])+(" | הוסרה" if b["deleted"] else "")
            else: title=b.get("name","") if isinstance(b,dict) else str(b)
            opts.append(dict(id=v["id"],title=title,device=v["device"][:8],at=v["at"],selected=v["id"]==winner(h)["id"]))
        out.append(dict(entity=r[0],options=opts))
    return out
def add_version(c,v):
    existing=c.execute("SELECT * FROM sync_versions WHERE id=?",(v["id"],)).fetchone()
    if existing:
        if existing["entity"]!=v["entity"] or existing["body"]!=dump(v["body"]) or existing["parents"]!=dump(v["parents"]) or existing["device"]!=v["device"] or existing["at"]!=v["at"]: raise ValueError("מזהה סנכרון כפול עם תוכן שונה")
        return True
    for p in v["parents"]:
        r=c.execute("SELECT entity FROM sync_versions WHERE id=?",(p,)).fetchone()
        if not r: return False
        if r[0]!=v["entity"]: raise ValueError("שרשרת סנכרון לא תקינה")
    c.execute("INSERT INTO sync_versions VALUES (?,?,?,?,?,?)",(v["id"],v["entity"],dump(v["parents"]),dump(v["body"]),v["device"],v["at"]))
    c.executemany("DELETE FROM sync_heads WHERE entity=? AND id=?",[(v["entity"],p) for p in v["parents"]])
    c.execute("INSERT INTO sync_heads VALUES (?,?)",(v["entity"],v["id"]))
    return True
def new_version(c,e,b,parents):
    v=dict(id=uuid.uuid4().hex,entity=e,body=b,parents=sorted(parents),device=get(c,"device"),at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
    assert add_version(c,v)
    return v
def queue(c,vs):
    if not vs: return
    i=uuid.uuid4().hex
    packet=dict(format=FORMAT,workspace=get(c,"workspace"),id=i,versions=vs)
    c.execute("INSERT INTO sync_outbox(id,body) VALUES (?,?)",(i,dump(packet)))
def set_shadow(c,rec):
    c.execute("DELETE FROM sync_shadow")
    c.executemany("INSERT INTO sync_shadow VALUES (?,?)",[(k,dump(v)) for k,v in rec.items()])
def capture(c):
    cur=records(c); old={r[0]:r[1] for r in c.execute("SELECT * FROM sync_shadow")}
    versions=[]
    for e in sorted(set(cur)|set(old)):
        b=cur.get(e)
        if dump(b)==old.get(e,"null"): continue
        h=heads(c,e)
        # When a conflict is open, editing the visible version does not discard alternatives.
        parents=[r["id"] for r in h if r["body"]==winner(h)["body"]] if h else []
        versions.append(new_version(c,e,b,parents))
    queue(c,versions)
    if versions: set_shadow(c,cur)
    return len(versions)
def insert(c,table,r):
    cols=list(r)
    # Validate against actual schema before using names in SQL.
    allowed={x[1] for x in c.execute("PRAGMA table_info("+table+")")}
    if not set(cols)<=allowed: raise ValueError("שדות סנכרון לא מוכרים")
    c.execute("INSERT INTO "+table+"("+",".join(cols)+") VALUES ("+",".join("?" for _ in cols)+")", [r[k] for k in cols])
def materialize(c):
    """Apply complete selected task bundles atomically; no mixed completion history."""
    selected={}
    for (e,) in c.execute("SELECT DISTINCT entity FROM sync_heads").fetchall():
        selected[e]=json.loads(winner(heads(c,e))["body"])
    # Only replace changed records, preserving local-only settings and reminder delivery.
    cur=records(c)
    cats={int(e.split(":")[1]):v for e,v in selected.items() if e.startswith("category:")}
    ts={int(e.split(":")[1]):v for e,v in selected.items() if e.startswith("task:")}
    # A category removed concurrently with a new task must stay accessible.
    for v in ts.values():
        if v is None: continue
        t=v["task"]; k=t["category_id"]
        if cats.get(k) is None:
            old=c.execute("SELECT * FROM sync_versions WHERE entity=? AND body!='null' ORDER BY id DESC LIMIT 1",("category:"+str(k),)).fetchone()
            if not old: raise ValueError("קטגוריה של משימה טרם התקבלה")
            cats[k]=json.loads(old["body"])
        if not t["completed_at"] and not t["deleted_at"] and cats[k]["deleted"]:
            cats[k]=dict(cats[k],deleted=0)
    # Category snapshots can be replaced without violating foreign keys.
    for i,v in cats.items():
        if v is None: continue
        if v["id"]!=i: raise ValueError("מזהה קטגוריה לא תקין")
        if cur.get("category:"+str(i))==v: continue
        c.execute("INSERT INTO categories(id,name,pos,deleted) VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,pos=excluded.pos,deleted=excluded.deleted",(i,v["name"],v["pos"],v["deleted"]))
    for i,v in ts.items():
        if cur.get("task:"+str(i))==v: continue
        for table in ("completion_meta","completion_future","daily"): c.execute("DELETE FROM "+table+" WHERE task_id=?",(i,))
        c.execute("DELETE FROM tasks WHERE id=?",(i,))
        if v is None: continue
        if v["task"]["id"]!=i: raise ValueError("מזהה משימה לא תקין")
        insert(c,"tasks",v["task"])
        for r in v["daily"]: 
            if r["task_id"]!=i: raise ValueError("מזהה יומן לא תקין")
            insert(c,"daily",r)
        for table,k in [("completion_meta","meta"),("completion_future","future")]:
            if v[k]:
                if v[k]["task_id"]!=i: raise ValueError("מזהה השלמה לא תקין")
                insert(c,table,v[k])
    for i,v in cats.items():
        if v is None and not c.execute("SELECT 1 FROM tasks WHERE category_id=?",(i,)).fetchone(): c.execute("DELETE FROM categories WHERE id=?",(i,))
    for e,v in selected.items():
        if not e.startswith("setting:"): continue
        k=e.split(":",1)[1]
        if k=="near_hours":
            if v is None: v="24"
            if not 0<=int(v)<=8760: raise ValueError("ערך התרעה לא תקין")
            c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(k,str(v)))
        elif k in ("sound_high","sound_normal","sound_low"):
            if v is None: c.execute("DELETE FROM settings WHERE key=?",(k,))
            else:
                raw=base64.b64decode(v["data"],validate=True)
                if len(raw)>5*1024*1024 or hashlib.sha256(raw).hexdigest()!=v["id"]: raise ValueError("צליל לא תקין")
                c.execute("INSERT OR IGNORE INTO sounds VALUES (?,?,?)",(v["id"],v["name"],raw))
                c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(k,v["id"]))
        else: raise ValueError("הגדרה לא מוכרת")
    changed=cur!=records(c)
    if changed:
        # Old full-database Undo snapshots could overwrite imported changes.
        c.execute("DELETE FROM undo_log")
        put(c,"revision",get(c,"revision",0)+1)
    set_shadow(c,records(c))
    return changed
def write_immutable(path,body):
    raw=body.encode("utf-8")
    if path.exists():
        if path.read_bytes()!=raw: raise ValueError("קובץ סנכרון קיים עם תוכן שונה")
        return
    temp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    try:
        with temp.open("xb") as f: f.write(raw); f.flush(); os.fsync(f.fileno())
        # Single writer per UUID; never modify an already published file.
        if path.exists():
            if path.read_bytes()!=raw: raise ValueError("התנגשות קובץ סנכרון")
        else: os.replace(temp,path)
    finally:
        if temp.exists(): temp.unlink()
def folder(c):
    p=Path(get(c,"path",""))
    if not p.is_dir(): raise ValueError("תיקיית הסנכרון אינה זמינה")
    return p
def manifests(p): return sorted(p.glob("tm-workspace-*.json"))
def manifest(p):
    ms=manifests(p)
    if len(ms)!=1: raise ValueError("נדרשת תיקיית סנכרון עם סביבת עבודה אחת בלבד. אין ליצור סביבה חדשה במחשב נוסף.")
    d=json.loads(ms[0].read_text(encoding="utf-8"))
    if d["format"]!=FORMAT or ms[0].name!="tm-workspace-"+d["workspace"]+".json": raise ValueError("קובץ סביבת עבודה לא תקין")
    return d
def configure(c,p,data_dir):
    path=Path(p.get("path","")).expanduser()
    if not path.is_absolute() or not path.is_dir(): raise ValueError("יש להזין נתיב מלא לתיקייה קיימת")
    path=path.resolve(); data_dir=data_dir.resolve()
    if path==data_dir or path in data_dir.parents or data_dir in path.parents: raise ValueError("יש לבחור תיקיית סנכרון נפרדת מתיקיית מסד הנתונים")
    interval=p.get("interval")
    if interval not in (5,15,30,60,120,360,0): raise ValueError("תדירות לא תקינה")
    mode=p.get("mode","auto")
    if mode=="auto":
        if manifests(path): mode="join"
        elif list(path.glob("tm-event-*.json")): raise ValueError("קובצי הסנכרון עדיין לא הגיעו בשלמותם. המתן לסיום סנכרון התיקייה ונסה שוב.")
        elif p.get("allow_create") is True: mode="create"
        else: raise ValueError("תיקייה ריקה: יש לאשר יצירת סביבת סנכרון לאחר וידוא שסנכרון הענן הושלם.")
    workspace=get(c,"workspace")
    if workspace:
        d=manifest(path)
        if d["workspace"]!=workspace: raise ValueError("תיקייה זו אינה סביבת הסנכרון המקורית")
    elif mode=="create":
        if manifests(path) or list(path.glob("tm-event-*.json")): raise ValueError("בתיקייה כבר קיימים נתוני סנכרון. נסה שוב לאחר השלמת הסנכרון.")
        workspace=uuid.uuid4().hex
        put(c,"workspace",workspace)
        put(c,"manifest_pending",True)
        capture(c)
    elif mode=="join":
        d=manifest(path); workspace=d["workspace"]
        if c.execute("SELECT 1 FROM tasks LIMIT 1").fetchone(): raise ValueError("במחשב זה קיימות משימות. אין להצטרף לפני גיבוי והכנת מסד ריק.")
        existing=[r[0] for r in c.execute("SELECT name FROM categories ORDER BY id")]
        if existing not in ([],DEFAULT_CATEGORIES): raise ValueError("במחשב זה קיימות קטגוריות מותאמות. יש להכין מסד ריק לאחר גיבוי.")
        c.execute("DELETE FROM undo_log"); c.execute("DELETE FROM categories")
        c.execute("DELETE FROM settings WHERE key IN ('sound_high','sound_normal','sound_low')")
        put(c,"workspace",workspace)
        set_shadow(c,records(c))
        # Ignore default near-hours until seed has arrived. Block editing until successful first join.
        put(c,"joining",True)
    else: raise ValueError("מצב סנכרון לא תקין")
    put(c,"path",str(path)); put(c,"interval",interval); put(c,"startup",bool(p.get("startup",True))); put(c,"enabled",True)
def export_plan(c):
    rows=[dict(r) for r in c.execute("SELECT * FROM sync_outbox WHERE sent=0 ORDER BY rowid")]
    workspace=get(c,"workspace")
    pending=get(c,"manifest_pending",False)
    if pending and not rows: raise ValueError("לא נמצאו נתוני פתיחה")
    return dict(workspace=workspace,pending=pending,rows=rows)
def publish(p,plan):
    if not p.is_dir(): raise ValueError("תיקיית הסנכרון אינה זמינה")
    workspace=plan["workspace"]
    rows=plan["rows"]
    if plan["pending"]:
        ms=manifests(p)
        if ms and (len(ms)!=1 or ms[0].name!="tm-workspace-"+workspace+".json"):
            raise ValueError("נמצאה סביבת סנכרון אחרת בתיקייה")
        for r in rows: write_immutable(p/("tm-event-"+r["id"]+".json"),r["body"])
        marker=dict(format=FORMAT,workspace=workspace,seed=rows[0]["id"])
        write_immutable(p/("tm-workspace-"+workspace+".json"),dump(marker))
    d=manifest(p)
    if d["workspace"]!=workspace: raise ValueError("סביבת הסנכרון אינה תואמת")
    for r in rows: write_immutable(p/("tm-event-"+r["id"]+".json"),r["body"])
    return d
def mark_published(c,plan):
    if plan["pending"]: put(c,"manifest_pending",False)
    c.executemany("UPDATE sync_outbox SET sent=1 WHERE id=?",[(r["id"],) for r in plan["rows"]])
def read_packets(p,marker,known):
    packets=[]
    for f in sorted(p.glob("tm-event-*.json")):
        i=f.stem.removeprefix("tm-event-")
        if i in known: continue
        raw=f.read_bytes(); packet=json.loads(raw)
        if packet["workspace"]!=marker["workspace"] or packet["format"]!=FORMAT or packet["id"]!=i: raise ValueError("קובץ סנכרון אינו שייך לסביבה")
        packets.append((i,hashlib.sha256(raw).hexdigest(),packet["versions"]))
    if marker["seed"] not in known and not any(i==marker["seed"] for i,_,_ in packets):
        raise ValueError("נתוני הפתיחה טרם הגיעו לתיקייה; יש להמתין לסנכרון הקבצים")
    return packets
def ingest_packets(c,packets):
    todo=[v for _,_,vs in packets for v in vs]
    while todo:
        rest=[v for v in todo if not add_version(c,v)]
        if len(rest)==len(todo): raise ValueError("ממתין לקבצי סנכרון קודמים שטרם הגיעו")
        todo=rest
    c.executemany("INSERT INTO sync_files VALUES (?,?)",[(i,d) for i,d,_ in packets])
    changed=materialize(c) if packets or get(c,"joining") else False
    put(c,"joining",False)
    return changed
def status(c):
    return dict(enabled=get(c,"enabled",False),workspace=bool(get(c,"workspace")),joining=get(c,"joining",False),path=get(c,"path",""),interval=get(c,"interval",60),startup=get(c,"startup",True),last=get(c,"last"),error=get(c,"error",""),revision=get(c,"revision",0),conflicts=conflicts(c),pending=c.execute("SELECT COUNT(*) FROM sync_outbox WHERE sent=0").fetchone()[0])
def resolve(c,e,choice,expected):
    h=heads(c,e)
    if sorted(expected)!=sorted(r["id"] for r in h): raise ValueError("ההתנגשות השתנתה; יש לרענן")
    if len({r["body"] for r in h})<2: raise ValueError("אין התנגשות פתוחה")
    v=next((r for r in h if r["id"]==choice),None)
    if v is None: raise ValueError("גרסה לא קיימת")
    capture(c)
    h=heads(c,e)
    if sorted(expected)!=sorted(r["id"] for r in h): raise ValueError("המשימה השתנתה מקומית; סנכרן שוב לפני הכרעה")
    queue(c,[new_version(c,e,json.loads(v["body"]),[r["id"] for r in h])])
    materialize(c)
