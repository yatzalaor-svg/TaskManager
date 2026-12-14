#!/usr/bin/env python3
"""Local task manager. Python 3.10+, standard library only."""
import argparse
import base64
import hashlib
import hmac
import re
import secrets
import uuid
import sys
import wave
import io
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs
import webbrowser
import urllib.request

VERSION = "6.4.13"
import sync_engine as sync
import updates
import subprocess
SYNC_WAKE = threading.Event()
SYNC_RUN = threading.Lock()
STOP_EVENT = threading.Event()
UPDATE_LOCK = threading.Lock()
UPDATE_PROCESS = None

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("TASK_MANAGER_DATA", str(Path.home() / "TaskManagerData"))).expanduser().resolve()
DB = DATA / "tasks.sqlite3"
LOCK = threading.RLock()
REMINDER_STATUS = "מנגנון תזכורות שולחני מתחיל"
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, name TEXT NOT NULL, pos INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0, diary INTEGER NOT NULL DEFAULT 0 CHECK(diary IN (0,1)));
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, category_id INTEGER NOT NULL REFERENCES categories(id), title TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '', priority TEXT NOT NULL CHECK(priority IN ('normal','high','low','waiting')), planned TEXT NOT NULL, deadline TEXT, pos INTEGER NOT NULL, created TEXT NOT NULL, completed_at TEXT, deleted_at TEXT, start_time TEXT, end_time TEXT);
CREATE TABLE IF NOT EXISTS daily(day TEXT NOT NULL, task_id INTEGER NOT NULL REFERENCES tasks(id), title TEXT NOT NULL, category_name TEXT NOT NULL, category_id INTEGER NOT NULL, priority TEXT NOT NULL, deadline TEXT, status TEXT NOT NULL CHECK(status IN ('pending','treated','partial','completed','rescheduled','cancelled')), event_at TEXT, pos INTEGER NOT NULL, category_pos INTEGER NOT NULL, hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)), PRIMARY KEY(day, task_id));
CREATE TABLE IF NOT EXISTS completion_meta(task_id INTEGER PRIMARY KEY REFERENCES tasks(id), day TEXT NOT NULL, old_status TEXT, old_event TEXT);
CREATE TABLE IF NOT EXISTS completion_future(task_id INTEGER PRIMARY KEY REFERENCES tasks(id), payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS undo_log(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, action TEXT NOT NULL, task_id INTEGER, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sounds(id TEXT PRIMARY KEY, name TEXT NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS reminder_delivered(token TEXT PRIMARY KEY);
CREATE INDEX IF NOT EXISTS task_day ON tasks(planned,category_id,pos);
CREATE INDEX IF NOT EXISTS daily_day ON daily(day,category_pos,pos);
CREATE INDEX IF NOT EXISTS daily_task_day ON daily(task_id,day);
"""
def safe_log(*parts, flush=False):
    """Logging must not break task or sync operations on legacy consoles."""
    stream = sys.stdout
    if stream is None:
        return
    try:
        message = " ".join(str(part) for part in parts)
        encoding = getattr(stream, "encoding", None) or "utf-8"
        message = message.encode(encoding, errors="backslashreplace").decode(encoding)
        print(message, file=stream, flush=flush)
    except (OSError, ValueError, UnicodeError):
        pass

def now(): return dt.datetime.now().replace(microsecond=0)
def today(): return dt.date.today().isoformat()
def stamp(): return now().isoformat()
def dayval(value):
    if not isinstance(value,str): raise ValueError("יש להזין תאריך תקין")
    d=dt.date.fromisoformat(value)
    if d.isoformat()!=value: raise ValueError("תאריך לא תקין")
    return value
def deadlineval(value):
    if value in ("",None): return None
    if not isinstance(value,str): raise ValueError("מועד סיום לא תקין")
    if len(value)==10: return dayval(value)+"T23:59"
    d=dt.datetime.fromisoformat(value)
    if d.tzinfo or d.isoformat(timespec="minutes")!=value: raise ValueError("מועד סיום לא תקין")
    return value
def textval(value, limit=300):
    if not isinstance(value,str) or not value.strip() or len(value.strip())>limit: raise ValueError("יש להזין טקסט תקין")
    return value.strip()
def connect():
    c=sqlite3.connect(DB,timeout=15)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=15000")
    return c
def migrate_priority():
    """Expand the SQLite CHECK constraint without losing linked records."""
    with contextlib.closing(connect()) as c:
        row=c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone()
        if not row or "'waiting'" in row[0]: return
        old_sql=row[0]
        old_check="CHECK(priority IN ('normal','high','low'))"
        if old_check not in old_sql:
            raise RuntimeError("מבנה העדיפות במסד הנתונים אינו מוכר")
        backup(DATA/"backups"/"before-v5.8.0-priority.sqlite3")
        # SQLite table rebuild: foreign keys must be disabled outside the transaction.
        c.execute("PRAGMA foreign_keys=OFF")
        try:
            with c:
                c.execute("BEGIN IMMEDIATE")
                cols=[r[1] for r in c.execute("PRAGMA table_info(tasks)")]
                create=old_sql.replace(old_check,"CHECK(priority IN ('normal','high','low','waiting'))")
                create=create.replace("CREATE TABLE tasks", "CREATE TABLE tasks_new",1)
                if create==old_sql or not create.startswith("CREATE TABLE tasks_new"):
                    raise RuntimeError("מבנה הטבלה אינו מוכר")
                indexes=[r[0] for r in c.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='tasks' AND sql IS NOT NULL")]
                c.execute(create)
                names=",".join('"'+k.replace('"','""')+'"' for k in cols)
                c.execute(f"INSERT INTO tasks_new({names}) SELECT {names} FROM tasks")
                c.execute("DROP TABLE tasks")
                c.execute("ALTER TABLE tasks_new RENAME TO tasks")
                for sql in indexes: c.execute(sql)
                if c.execute("PRAGMA foreign_key_check").fetchone():
                    raise RuntimeError("בדיקת קשרי הנתונים נכשלה")
        finally:
            c.execute("PRAGMA foreign_keys=ON")

def migrate_treatment_status():
    """Keep legacy treated as continuation; add partial without rewriting sync history."""
    with contextlib.closing(connect()) as c:
        row=c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='daily'").fetchone()
        if not row or "'partial'" in row[0]: return
        old=row[0]
        constraint="CHECK(status IN ('pending','treated','completed','rescheduled','cancelled'))"
        if constraint not in old or not old.startswith("CREATE TABLE daily"):
            raise RuntimeError("מבנה יומן הטיפול אינו מוכר")
        backup(DATA/"backups"/"before-v5.9.0-treatment.sqlite3")
        c.execute("PRAGMA foreign_keys=OFF")
        try:
            with c:
                c.execute("BEGIN IMMEDIATE")
                cols=[r[1] for r in c.execute("PRAGMA table_info(daily)")]
                names=",".join('"'+k.replace('"','""')+'"' for k in cols)
                indexes=[r[0] for r in c.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='daily' AND sql IS NOT NULL")]
                create=old.replace("CREATE TABLE daily","CREATE TABLE daily_new",1).replace(constraint,"CHECK(status IN ('pending','treated','partial','completed','rescheduled','cancelled'))")
                c.execute(create)
                c.execute(f"INSERT INTO daily_new({names}) SELECT {names} FROM daily")
                c.execute("DROP TABLE daily")
                c.execute("ALTER TABLE daily_new RENAME TO daily")
                for sql in indexes: c.execute(sql)
                if c.execute("PRAGMA foreign_key_check").fetchone(): raise RuntimeError("בדיקת קשרי הנתונים נכשלה")
        finally:
            c.execute("PRAGMA foreign_keys=ON")

def init():
    DATA.mkdir(parents=True,exist_ok=True)
    if DB.exists():
        with contextlib.closing(connect()) as probe:
            old_cols={r[1] for r in probe.execute("PRAGMA table_info(tasks)")}
            old_future=probe.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='completion_future'").fetchone()
            old_sync=probe.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_config'").fetchone()
        if old_cols and "start_time" not in old_cols:
            backup(DATA/"backups"/("before-v6.0.0-diary-"+now().strftime("%Y%m%d-%H%M%S")+".sqlite3"))
        if old_cols and "future_state" not in old_cols:
            backup(DATA/"backups"/("before-v6.1.0-continuation-"+now().strftime("%Y%m%d-%H%M%S")+".sqlite3"))
        if old_cols and not old_sync:
            backup(DATA/"backups"/("before-v5.3.0-"+now().strftime("%Y%m%d-%H%M%S")+".sqlite3"))
        if old_cols and not old_future:
            backup(DATA/"backups"/("before-v5.1.1-"+now().strftime("%Y%m%d-%H%M%S")+".sqlite3"))
        if old_cols and "reminder_at" not in old_cols:
            backup(DATA/"backups"/("before-v2-"+now().strftime("%Y%m%d-%H%M%S")+".sqlite3"))
    if DB.exists():
        migrate_priority()
        migrate_treatment_status()
    with contextlib.closing(connect()) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        with c:
            if "diary" not in {r[1] for r in c.execute("PRAGMA table_info(categories)")}:
                c.execute("ALTER TABLE categories ADD COLUMN diary INTEGER NOT NULL DEFAULT 0 CHECK(diary IN (0,1))")
            if "hidden" not in {r[1] for r in c.execute("PRAGMA table_info(daily)")}:
                c.execute("ALTER TABLE daily ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1))")
            for col in ("start_time","end_time","future_state","continuation_of"):
                if col not in {r[1] for r in c.execute("PRAGMA table_info(tasks)")}:
                    c.execute(f"ALTER TABLE tasks ADD COLUMN {col} "+("INTEGER" if col=="continuation_of" else "TEXT"))
        with c:
            cols={r[1] for r in c.execute("PRAGMA table_info(tasks)")}
            for col in ("reminder_at","reminder_token"):
                if col not in cols: c.execute(f"ALTER TABLE tasks ADD COLUMN {col} TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS task_continuation ON tasks(continuation_of)")
            c.execute("CREATE INDEX IF NOT EXISTS task_schedule ON tasks(category_id,planned,start_time) WHERE start_time IS NOT NULL")
            if not c.execute("SELECT 1 FROM settings WHERE key='last_day'").fetchone():
                c.executemany("INSERT INTO settings VALUES (?,?)",[("last_day",today()),("near_hours","24")])
                c.executemany("INSERT INTO categories(name,pos) VALUES (?,?)",[(n,i) for i,n in enumerate(["פרויקטים פתוחים","משימות לביצוע","טלפונים לביצוע"])])
            normalize_completed_history(c)
        sync.init(c)
def active_sql(): return "completed_at IS NULL AND deleted_at IS NULL"
def task(c,i):
    r=c.execute("SELECT * FROM tasks WHERE id=? AND "+active_sql(),(i,)).fetchone()
    if not r: raise ValueError("המשימה אינה פעילה")
    return r
def category(c,i):
    r=c.execute("SELECT * FROM categories WHERE id=? AND deleted=0",(i,)).fetchone()
    if not r: raise ValueError("הקטגוריה אינה קיימת")
    return r
def diary_category(c,i):
    r=c.execute("SELECT diary FROM categories WHERE id=?",(i,)).fetchone()
    return bool(r and r["diary"])
class ScheduleConflict(ValueError):
    def __init__(self,message,options=(),placement=None):
        super().__init__(message)
        self.options=list(options)
        self.placement=placement
class SchedulePast(ValueError): pass

def schedule_times(c,cat,day,start,end,exclude=None,*,push=None,confirm_past=None,position=None,layout=None):
    """Plan a diary insertion before applying any updates.
    Manual and automatic scheduling use identical half-open time intervals."""
    if not diary_category(c,cat):
        return day,None,None
    a,b=sync.diary_interval(day,start,end)
    if b>=(dt.date.max.toordinal()+1)*1440: raise ValueError("תאריך הסיום מחוץ לטווח הנתמך.")
    if confirm_past is False and day+"T"+start < action_stamp(c)[:16]:
        raise SchedulePast("זמן זה כבר חלף, האם להוסיף בכל זאת?")
    if push not in (None,"down","up","move_down","move_up","place_down","place_up"):
        raise ValueError("כיוון הזזה לא תקין")
    if push not in ("place_down","place_up") and layout is None:
        first_day=dt.date.fromordinal(max(dt.date.min.toordinal(),dt.date.fromisoformat(day).toordinal()-1)).isoformat()
        last_day=dt.date.fromordinal(min(dt.date.max.toordinal(),b//1440)).isoformat()
        nearby=c.execute("""SELECT planned,start_time,end_time FROM tasks
            WHERE category_id=? AND deleted_at IS NULL AND id!=? AND planned BETWEEN ? AND ?""",
            (cat,exclude or 0,first_day,last_day)).fetchall()
        if not any(u<b and v>a for u,v in (sync.diary_interval(r["planned"],r["start_time"],r["end_time"]) for r in nearby)):
            return day,start,end
    group=c.execute("""SELECT id,title,planned,start_time,end_time,completed_at FROM tasks
        WHERE category_id=? AND deleted_at IS NULL AND id!=?
        ORDER BY planned,start_time,id""",(cat,exclude or 0)).fetchall()
    slots=[(*sync.diary_interval(r["planned"],r["start_time"],r["end_time"]),r) for r in group]
    base=dt.date.fromisoformat(day).toordinal()*1440
    # Display slots on the selected date, including a carry-in from yesterday.
    local=[i for i,(u,v,r) in enumerate(slots) if u<max(base+1440,b) and v>base]
    first=local[0] if local else next((i for i,(u,v,r) in enumerate(slots) if u>=base),len(slots))
    last=local[-1]+1 if local else first
    def valid(x,y):
        return dt.date.min.toordinal()*1440<=x<y<(dt.date.max.toordinal()+1)*1440 and y-x<1440
    def slot_info(x,y):
        d,st,en,ed=sync.diary_slot(x,y)
        return {"day":d,"start":st,"end":en,"end_day":ed}
    def change_info(x,y,r):
        return {**slot_info(x,y),"id":str(r["id"])}
    overlap=[(x,y,r) for x,y,r in slots if x<b and y>a]
    if not overlap and push not in ("place_down","place_up"):
        if layout is not None:
            raise ValueError("תכנון היומן השתנה מאז התצוגה המקדימה. לחץ על שמירה כדי לבדוק את השעות מחדש.")
        return day,start,end
    duration=b-a
    def fits(x,y):
        return valid(x,y) and all(y<=u or x>=v for u,v,r in slots)
    # A selected insertion boundary is anchored at the preceding slot's end
    # (or the first slot's start when inserting at the top).
    fingerprint=hashlib.sha256(json.dumps(
        [cat,day,exclude,a,b,[(r["id"],u,v,bool(r["completed_at"])) for u,v,r in slots]],
        separators=(",",":")).encode()).hexdigest()
    def place(direction,i):
        if type(i) is not int or not first<=i<=last or not local:
            return None
        anchor=slots[i-1][1] if i>first else slots[first][0]
        x,y=(anchor,anchor+duration) if direction=="place_down" else (anchor-duration,anchor)
        if not valid(x,y):
            return None
        changes=[]
        cursor=y if direction=="place_down" else x
        affected=slots[i:] if direction=="place_down" else reversed(slots[:i])
        for u,v,r in affected:
            if direction=="place_down":
                if u>=cursor: break
                nu,nv=cursor,cursor+v-u
                cursor=nv
            else:
                if v<=cursor: break
                nu,nv=cursor-(v-u),cursor
                cursor=nu
            if r["completed_at"] or not valid(nu,nv):
                return None
            changes.append((nu,nv,r))
        return x,y,changes
    def placement():
        candidates={}
        outside={}
        for direction in ("place_down","place_up"):
            candidates[direction]=[]
            for i in range(first,last+1):
                result=place(direction,i)
                if result:
                    x,y,changes=result
                    candidates[direction].append({"position":i-first,**slot_info(x,y),"shifted":len(changes),
                        "changes":[change_info(u,v,r) for u,v,r in changes]})
                    for u,v,r in changes:
                        if r["planned"]!=day and all(r["id"]!=slots[j][2]["id"] for j in local):
                            outside[r["id"]]=r
        direct={}
        for direction,(x,y,changes) in choices.items():
            direct[direction]={**slot_info(x,y),"shifted":len(changes),
                               "changes":[change_info(u,v,r) for u,v,r in changes]}
            for u,v,r in changes:
                if all(r["id"]!=slots[j][2]["id"] for j in local):
                    outside[r["id"]]=r
        def row(u,v,r):
            return {"id":str(r["id"]),"title":r["title"],**slot_info(u,v),"completed":bool(r["completed_at"])}
        return {"layout":fingerprint,"day":day,"rows":[row(u,v,r) for u,v,r in slots[first:last]],
                "outside_rows":[row(*sync.diary_interval(r["planned"],r["start_time"],r["end_time"]),r) for r in sorted(outside.values(),key=lambda r:(r["planned"],r["start_time"]))],
                "candidates":candidates,"direct":direct}
    def plan(direction):
        if direction in ("place_down","place_up"):
            return place(direction,first+position) if layout==fingerprint and type(position) is int else None
        if not overlap:
            return None
        if direction=="move_up":
            y=min(x for x,_,_ in overlap)
            x=y-duration
            return (x,y,[]) if fits(x,y) else None
        if direction=="move_down":
            x=max(y for _,y,_ in overlap)
            y=x+duration
            return (x,y,[]) if fits(x,y) else None
        cursor=b if direction=="down" else a
        changes=[]
        for u,v,r in (slots if direction=="down" else reversed(slots)):
            if direction=="down":
                if v<=a: continue
                if u>=cursor: break
                x,y=cursor,cursor+v-u
                cursor=y
            else:
                if u>=b: continue
                if v<=cursor: break
                x,y=cursor-(v-u),cursor
                cursor=x
            if r["completed_at"] or not valid(x,y):
                return None
            changes.append((x,y,r))
        return (a,b,changes)
    # On the open side, prefer moving the new appointment alone, if it fits.
    # On a genuinely obstructed side, keep the requested slot and push others.
    choices={}
    for direction in ("down","up"):
        alone="move_"+direction
        open_side=(all(x>=a for x,y,r in overlap) if direction=="up"
                   else all(y<=b for x,y,r in overlap))
        candidate=plan(alone) if open_side else None
        if candidate is not None:
            choices[alone]=candidate
        else:
            candidate=plan(direction)
            if candidate is not None: choices[direction]=candidate
            else:
                # A completed appointment or day boundary may forbid a push,
                # but the new slot alone can still be placed on that side.
                candidate=plan(alone)
                if candidate is not None: choices[alone]=candidate
    if push is None:
        placements=placement()
        available=choices or any(placements["candidates"].values())
        raise ScheduleConflict("שעות המשימה חופפות למשימה אחרת בקטגוריית היומן." if available else
            "שעות המשימה חופפות ואין מקום להזזה בכיוון זה. יש לשנות את השעות.",choices,placements)
    # Explicit push commands from compatible clients retain their meaning;
    # a move-only command never moves any existing appointment.
    result=plan(push) if layout is None or layout==fingerprint else None
    if result is None:
        raise ScheduleConflict("השיבוץ אינו זמין עוד או שאין מקום להזזה בכיוון זה. יש לבחור מיקום אחר או לשנות את השעות.",choices,placement())
    x,y,changes=result
    new_day,new_start,new_end,_=sync.diary_slot(x,y)
    if confirm_past is False and new_day+"T"+new_start < action_stamp(c)[:16]:
        raise SchedulePast("זמן זה כבר חלף, האם להוסיף בכל זאת?")
    for u,v,r in changes:
        dest,st,en,_=sync.diary_slot(u,v)
        if dest!=r["planned"]:
            c.execute("DELETE FROM daily WHERE task_id=? AND day<>? AND status='pending' AND event_at IS NULL",(r["id"],dest))
        c.execute("UPDATE tasks SET planned=?,start_time=?,end_time=? WHERE id=?",(dest,st,en,r["id"]))
        if dest<=operating_day(c):
            snapshot(c,dest)
    return new_day,new_start,new_end
def snapshot(c,day):
    c.execute("""INSERT OR IGNORE INTO daily(day,task_id,title,category_name,category_id,priority,deadline,status,pos,category_pos)
      SELECT ?,t.id,t.title,k.name,k.id,t.priority,t.deadline,'pending',t.pos,k.pos FROM tasks t JOIN categories k ON k.id=t.category_id
      WHERE t.planned=? AND t.completed_at IS NULL AND t.deleted_at IS NULL""",(day,day))
def refresh(c,day):
    snapshot(c,day)
    # If a task is moved away and then returned today, recover its earlier treatment if any.
    c.execute("""UPDATE daily SET status=CASE WHEN event_at IS NOT NULL THEN 'treated' ELSE 'pending' END
      WHERE day=? AND status='rescheduled' AND task_id IN (SELECT id FROM tasks WHERE planned=? AND completed_at IS NULL AND deleted_at IS NULL)""",(day,day))
    c.execute("""UPDATE daily SET (title,category_name,category_id,priority,deadline,pos,category_pos)=
      (SELECT t.title,k.name,k.id,t.priority,t.deadline,t.pos,k.pos FROM tasks t JOIN categories k ON k.id=t.category_id WHERE t.id=daily.task_id)
      WHERE day=? AND status IN ('pending','treated','partial') AND task_id IN (SELECT id FROM tasks WHERE planned=? AND completed_at IS NULL AND deleted_at IS NULL)""",(day,day))
def prune_waiting_history(c):
    # The current day snapshot is needed for treatment and completion; only
    # unattended waiting records from earlier days are excluded.
    c.execute("""DELETE FROM daily WHERE priority='waiting' AND status='pending'
        AND event_at IS NULL AND EXISTS (SELECT 1 FROM tasks t
        WHERE t.id=daily.task_id AND daily.day<t.planned AND NOT EXISTS (SELECT 1 FROM categories k WHERE k.id IN (t.category_id,daily.category_id) AND k.diary=1))""")

def next_pos(c,cat,day):
    return c.execute("SELECT COALESCE(MAX(pos),-1)+1 FROM tasks WHERE category_id=? AND planned=? AND "+active_sql(),(cat,day)).fetchone()[0]
def extended_day(c):
    r=c.execute("SELECT value FROM settings WHERE key='extended_day'").fetchone()
    return r[0] if r else None
def operating_day(c):
    return extended_day(c) or today()
def action_stamp(c):
    return (extended_day(c) or today())+"T"+now().strftime("%H:%M:%S")
def rollover_options(c):
    """Default to Sunday–Thursday; explicit plans on other days are valid."""
    saved=dict(c.execute("SELECT key,value FROM settings WHERE key IN ('rollover_friday','rollover_saturday')"))
    return {4: saved.get("rollover_friday")=="1", 5: saved.get("rollover_saturday")=="1"}

def next_rollover_day(day, options):
    d=dt.date.fromisoformat(day)+dt.timedelta(days=1)
    while not options.get(d.weekday(),True):
        d+=dt.timedelta(days=1)
    return d.isoformat()

def rollover(c):
    if sync.get(c,"joining"): return
    if extended_day(c):
        refresh(c,extended_day(c))
        return
    current=today()
    last=c.execute("SELECT value FROM settings WHERE key='last_day'").fetchone()[0]
    if last>current:
        raise ValueError("שעון המחשב הוחזר לאחור. יש לתקן את התאריך לפני שינוי הנתונים.")
    # Undo snapshots never cross an automatic day transition.
    if last<current:
        c.execute("DELETE FROM undo_log")
        # Drop obsolete local view markers, but retain valid historical
        # markers: an earlier day can be extended again.
        c.execute("""DELETE FROM settings WHERE key>='treatment_view:' AND key<'treatment_view;'
          AND NOT EXISTS (SELECT 1 FROM daily WHERE day=substr(settings.key,16,10)
             AND task_id=CAST(substr(settings.key,27) AS INTEGER))""")
    earliest=c.execute("SELECT MIN(planned) FROM tasks WHERE "+active_sql()+" AND (category_id IN (SELECT id FROM categories WHERE diary=0) OR NOT EXISTS (SELECT 1 FROM daily d WHERE d.task_id=tasks.id AND d.day=tasks.planned))").fetchone()[0]
    if earliest and earliest<last: last=earliest
    # Visit every calendar day: explicitly scheduled weekend tasks still
    # need snapshots and rollover, even when carryover *into* that day is off.
    options=rollover_options(c)
    while last<current:
        snapshot(c,last)
        nxt=next_rollover_day(last,options)
        rows=c.execute("SELECT id,category_id FROM tasks WHERE planned<=? AND category_id IN (SELECT id FROM categories WHERE diary=0) AND "+active_sql()+" ORDER BY category_id,pos,id",(last,)).fetchall()
        for r in rows:
            c.execute("UPDATE tasks SET planned=?,pos=? WHERE id=?",(nxt,next_pos(c,r["category_id"],nxt),r["id"]))
        last=(dt.date.fromisoformat(last)+dt.timedelta(days=1)).isoformat()
    c.execute("UPDATE settings SET value=? WHERE key='last_day'",(current,))
    refresh(c,current)
    prune_waiting_history(c)
def sync_capture(c,automatic=True):
    if sync.get(c,"workspace") and not sync.get(c,"joining"): sync.capture(c,automatic)
def rows(c,sql,args=()): return [dict(r) for r in c.execute(sql,args)]
def continuation_id(i):
    return 2**52+int(hashlib.sha256(("TaskManager-continuation-v1:"+str(i)).encode()).hexdigest()[:13],16)

def add_continuation_info(c, records, id_key):
    # Only completed cycles with a scheduled continuation need a lookup.
    ids={r[id_key] for r in records if r.get("future_state")=="reopened" and (r.get("status","completed")=="completed")}
    parents={continuation_id(i):i for i in ids}
    keys=list(parents)
    links={}
    for offset in range(0,len(keys),500):
        part=keys[offset:offset+500]
        for child in c.execute("SELECT id,planned,completed_at,deleted_at FROM tasks WHERE id IN ("+",".join("?" for _ in part)+")",part):
            links[parents[child["id"]]]=child
    active_day=operating_day(c) if links else None
    for r in records:
        child=links.get(r[id_key])
        if child and r.get("future_state")=="reopened" and r.get("status","completed")=="completed":
            r["continuation_day"]=child["planned"]
            r["continuation_id"]=child["id"]
            r["continuation_cancellable"]=not child["completed_at"] and not child["deleted_at"] and child["planned"]>=active_day
    return records

def journal_rows(c,day):
    # Preserve historical status and metadata, while displaying the canonical
    # task title by ID (including after sync, undo, or restoration).
    result=rows(c,"""SELECT d.*,t.title AS current_title,t.start_time,t.end_time,k.diary AS diary,t.future_state FROM daily d
        JOIN tasks t ON t.id=d.task_id JOIN categories k ON k.id=t.category_id WHERE d.day=? AND d.hidden=0
        ORDER BY d.category_pos,CASE WHEN t.start_time IS NOT NULL THEN t.start_time END,d.pos,d.task_id""",(day,))
    for r in result: r["title"]=r.pop("current_title")
    return add_continuation_info(c,result,"task_id")

def task_history(c,i):
    t=c.execute("SELECT id,title,continuation_of FROM tasks WHERE id=?",(i,)).fetchone()
    if not t: raise ValueError("המשימה אינה קיימת")
    root=t["continuation_of"] or i
    history=rows(c,"""SELECT d.day,d.status,d.event_at,t.future_state,t.id AS task_id FROM tasks t JOIN daily d ON d.task_id=t.id
        WHERE d.hidden=0 AND (t.id=? OR t.continuation_of=?) ORDER BY d.day DESC,d.event_at DESC,t.id DESC""",(root,root))
    return {"title":t["title"],"history":add_continuation_info(c,history,"task_id")}

def upcoming_tasks(c,category_id=None):
    """Read-only list of active tasks planned after the operating day."""
    sql="""SELECT t.id,t.title,t.notes,t.priority,t.planned,t.created,t.start_time,t.end_time,
                  k.id AS category_id,k.name AS category_name,k.diary
           FROM tasks t JOIN categories k ON k.id=t.category_id
           WHERE t.planned>? AND t.completed_at IS NULL AND t.deleted_at IS NULL
             AND k.deleted=0"""
    args=[operating_day(c)]
    if category_id is not None:
        sql+=" AND t.category_id=?"
        args.append(category_id)
    sql+=" ORDER BY t.planned,k.pos,k.id,CASE WHEN k.diary=1 THEN t.start_time END,t.pos,t.id"
    return rows(c,sql,args)

# Presentation context, not a journal status. The extended day is a local
# mode; preserve the distinction between a local carry-over and an explicit
# early action without introducing a new sync field or altering historic rows.
def treatment_view_key(day,i):
    return "treatment_view:"+day+":"+str(i)

def remember_treatment_view(c,day,i,mode):
    key=treatment_view_key(day,i)
    if mode is None:
        c.execute("DELETE FROM settings WHERE key=?",(key,))
        return
    r=c.execute("SELECT t.planned,d.status,d.event_at FROM tasks t JOIN daily d ON d.task_id=t.id WHERE t.id=? AND d.day=?",(i,day)).fetchone()
    if r:
        c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(key,json.dumps([mode,*r],ensure_ascii=False)))

def treatment_view_modes(c,day):
    prefix="treatment_view:"+day+":"
    result={}
    for key,value in c.execute("SELECT key,value FROM settings WHERE key>=? AND key<?",(prefix,prefix[:-1]+";")):
        try:
            mode,planned,status,event=json.loads(value)
            result[int(key[len(prefix):])]=(mode,planned,status,event)
        except (ValueError,TypeError):
            continue
    # An upgrade can take place mid-session: recover explicit transfers
    # still in the legacy undo log without modifying historical data.
    seen=set()
    for r in c.execute("""SELECT action,task_id FROM undo_log WHERE day=? AND task_id IS NOT NULL
        ORDER BY id DESC""",(day,)):
        i=r["task_id"]
        if i in seen: continue
        seen.add(i)
        if i not in result and r["action"] in ("treated_next","treated_schedule"):
            result[i]=("legacy_move",None,"treated",None)
    return result

def read_state(c,day):
    day=dayval(day)
    td=operating_day(c)
    pin=extended_day(c)
    cats=rows(c,"SELECT * FROM categories WHERE deleted=0 ORDER BY pos,id")
    modes=treatment_view_modes(c,td) if pin or day>td else {}
    def mode_for(t):
        marker=modes.get(t["id"])
        if marker:
            mode,planned,status,event=marker
            if mode=="legacy_move" and t["status"]=="treated":
                return "move"
            if (status,event)==(t["status"],t.get("action_event")):
                if mode in ("early","early_existing") and day>td and planned!=t["planned"]:
                    return "move"
                return mode
        return None
    if pin and day==td:
        tasks=rows(c,"""SELECT t.*,k.diary,COALESCE(d.status,'pending') status,d.pos AS historical_pos,d.event_at AS action_event
            FROM tasks t JOIN categories k ON k.id=t.category_id LEFT JOIN daily d ON d.day=? AND d.task_id=t.id
            WHERE t.completed_at IS NULL AND t.deleted_at IS NULL AND
              (t.planned=? OR (k.diary=0 AND d.status IN ('pending','treated','partial')
                   AND (d.status='pending' OR t.planned<=?)))
            ORDER BY CASE WHEN k.diary=1 THEN t.start_time END,COALESCE(d.pos,t.pos),t.id""",
            (day,day,today()))
        tasks=[t for t in tasks if not (t["planned"]!=day and mode_for(t) in ("move","early","early_existing"))]
        for t in tasks:
            t.pop("action_event",None)
            t["registered_for_action"]=True
            t.pop("historical_pos",None)
    elif day>td:
        tasks=rows(c,"""SELECT t.*,k.diary,COALESCE(d.status,'pending') status,d.day AS action_day,
                 d.event_at AS action_event,COALESCE(own.status,'pending') AS planned_status,own.day AS planned_journal_day
          FROM tasks t JOIN categories k ON k.id=t.category_id
          LEFT JOIN daily d ON d.day=? AND d.task_id=t.id AND d.hidden=0
          LEFT JOIN daily own ON own.day=t.planned AND own.task_id=t.id AND own.hidden=0
          WHERE t.planned=? AND t.completed_at IS NULL AND t.deleted_at IS NULL
          ORDER BY CASE WHEN k.diary=1 THEN t.start_time END,t.pos,t.id""",(td,day))
        for t in tasks:
            mode=mode_for(t)
            # A pinned-day action must never bleed into a different day's
            # row. Only explicitly early treatment may be shown there.
            if mode in ("move","stay") or (pin and mode not in ("early","early_existing") and (t["planned_journal_day"] or t["status"]=="treated")):
                t["status"]=t["planned_status"]
                t["action_day"]=None
            t.pop("planned_status")
            t.pop("planned_journal_day")
            t.pop("action_event")
    else:
        tasks=rows(c,"""SELECT t.*,k.diary,COALESCE(d.status,'pending') status FROM tasks t JOIN categories k ON k.id=t.category_id LEFT JOIN daily d ON d.day=t.planned AND d.task_id=t.id
          WHERE t.planned=? AND t.completed_at IS NULL AND t.deleted_at IS NULL
          ORDER BY CASE WHEN k.diary=1 THEN t.start_time END,t.pos,t.id""",(day,))
    daily=journal_rows(c,day)
    archive=rows(c,"""SELECT t.*,COALESCE(d.category_name,k.name) category_name FROM tasks t JOIN categories k ON k.id=t.category_id
      LEFT JOIN daily d ON d.task_id=t.id AND d.day=substr(t.completed_at,1,10) AND d.status='completed' WHERE t.completed_at IS NOT NULL ORDER BY t.completed_at DESC,t.id DESC""")
    add_continuation_info(c,archive,"id")
    options=rollover_options(c)
    days=rows(c,"""SELECT day, COUNT(*) total,SUM(status='treated') treated,SUM(status='partial') partial,SUM(status='completed') completed,
      SUM(status='pending') pending FROM daily WHERE hidden=0 GROUP BY day ORDER BY day DESC""")
    return dict(version=VERSION, sync=sync.status(c), reminder_status=REMINDER_STATUS, undo_available=bool(c.execute("SELECT 1 FROM undo_log LIMIT 1").fetchone()), sound_names={k: (c.execute("SELECT name FROM sounds WHERE id=(SELECT value FROM settings WHERE key=?)",("sound_"+k,)).fetchone() or ["צליל ברירת מחדל"])[0] for k in ("high","normal","low")}, today=td,calendar_today=today(),extended_day=pin,action_daily=journal_rows(c,pin) if pin and pin!=day else daily,server_now=stamp(),work_now=action_stamp(c),rollover_friday=options[4],rollover_saturday=options[5],day=day,categories=cats,tasks=tasks,daily=daily,archive=archive,days=days,near_hours=int(c.execute("SELECT value FROM settings WHERE key='near_hours'").fetchone()[0]))

# User actions are atomic; snapshots exclude immutable sound blobs and delivered reminders.
UNDO_TABLES=("settings","categories","tasks","daily","completion_meta","completion_future")
def record_undo(c,p):
    data={t:rows(c,"SELECT * FROM "+t) for t in UNDO_TABLES}
    if p.get("action")=="purge_task":
        data["purge_reminder_delivered"]=rows(c,"SELECT d.token FROM reminder_delivered d JOIN tasks t ON t.reminder_token=d.token WHERE t.id=?",(p.get("id"),))
    c.execute("INSERT INTO undo_log(day,action,task_id,payload) VALUES (?,?,?,?)",
              (operating_day(c),p.get("action"),p.get("id"),json.dumps(data,ensure_ascii=False)))
    c.execute("DELETE FROM undo_log WHERE id NOT IN (SELECT id FROM undo_log ORDER BY id DESC LIMIT 20)")
def undo(c):
    r=c.execute("SELECT * FROM undo_log ORDER BY id DESC LIMIT 1").fetchone()
    if not r: raise ValueError("אין פעולה לביטול")
    data=json.loads(r["payload"])
    pin=extended_day(c)
    policy=c.execute("SELECT value FROM settings WHERE key='sync_conflict_policy'").fetchone()
    for t in reversed(UNDO_TABLES): c.execute("DELETE FROM "+t)
    for t in UNDO_TABLES:
        for row in data.get(t,[]):
            cols=list(row)
            c.execute("INSERT INTO "+t+"("+",".join(cols)+") VALUES ("+",".join("?" for _ in cols)+")", [row[k] for k in cols])
    c.execute("DELETE FROM settings WHERE key='extended_day'")
    if pin: c.execute("INSERT INTO settings VALUES ('extended_day',?)",(pin,))
    c.execute("DELETE FROM settings WHERE key='sync_conflict_policy'")
    if policy: c.execute("INSERT INTO settings VALUES ('sync_conflict_policy',?)",(policy[0],))
    for receipt in data.get("purge_reminder_delivered",[]):
        c.execute("INSERT OR IGNORE INTO reminder_delivered(token) VALUES (?)",(receipt["token"],))
    c.execute("DELETE FROM undo_log WHERE id=?",(r["id"],))
    normalize_completed_history(c)
def completion_value(value):
    if not isinstance(value,str): raise ValueError("תאריך השלמה לא תקין")
    x=dt.datetime.fromisoformat(value)
    if x.tzinfo or len(value) not in (16,19) or x>now(): raise ValueError("מועד ההשלמה חייב להיות בעבר או כעת")
    return x.isoformat(timespec="seconds")
def stash_later_daily(c,i,day):
    # Keep contradictory later journal rows out of the live journal, but retain
    # exact snapshots for cancellation, undo, or a later completion-date edit.
    later=rows(c,"SELECT * FROM daily WHERE task_id=? AND day>? ORDER BY day",(i,day))
    if not later: return
    saved=c.execute("SELECT payload FROM completion_future WHERE task_id=?",(i,)).fetchone()
    by_day={r["day"]:r for r in json.loads(saved[0])} if saved else {}
    by_day.update({r["day"]:r for r in later})
    c.execute("INSERT OR REPLACE INTO completion_future VALUES (?,?)",
              (i,json.dumps(list(by_day.values()),ensure_ascii=False)))
    c.execute("DELETE FROM daily WHERE task_id=? AND day>?",(i,day))
def restore_later_daily(c,i):
    saved=c.execute("SELECT payload FROM completion_future WHERE task_id=?",(i,)).fetchone()
    if not saved: return
    for row in json.loads(saved[0]):
        cols=list(row)
        c.execute("INSERT OR IGNORE INTO daily("+",".join(cols)+") VALUES ("+",".join("?" for _ in cols)+")",[row[k] for k in cols])
    c.execute("DELETE FROM completion_future WHERE task_id=?",(i,))
def normalize_completed_history(c):
    # Also repair inconsistent records left by previous versions or old undo snapshots.
    for r in c.execute("""SELECT DISTINCT t.id,substr(t.completed_at,1,10) AS day
        FROM tasks t JOIN daily d ON d.task_id=t.id
        WHERE t.completed_at IS NOT NULL AND d.day>substr(t.completed_at,1,10)""").fetchall():
        stash_later_daily(c,r["id"],r["day"])
def set_completion(c,r,value):
    value=completion_value(value); day=value[:10]; i=r["id"]
    old=r["completed_at"]
    if old and old[:10]==day:
        c.execute("UPDATE daily SET event_at=?,hidden=0 WHERE day=? AND task_id=? AND status='completed'",(value,day,i))
    else:
        if old:
            restore_later_daily(c,i)
            m=c.execute("SELECT * FROM completion_meta WHERE task_id=?",(i,)).fetchone()
            if m and m["old_status"] is None:
                c.execute("DELETE FROM daily WHERE day=? AND task_id=? AND status='completed'",(old[:10],i))
            else:
                c.execute("UPDATE daily SET status=?,event_at=? WHERE day=? AND task_id=? AND status='completed'",
                          (m["old_status"] if m else "pending",m["old_event"] if m else None,old[:10],i))
        prev=c.execute("SELECT status,event_at FROM daily WHERE day=? AND task_id=?",(day,i)).fetchone()
        c.execute("INSERT OR REPLACE INTO completion_meta VALUES (?,?,?,?)",(i,day,prev["status"] if prev else None,prev["event_at"] if prev else None))
        k=c.execute("SELECT * FROM categories WHERE id=?",(r["category_id"],)).fetchone()
        c.execute("""INSERT INTO daily(day,task_id,title,category_name,category_id,priority,deadline,status,event_at,pos,category_pos)
            VALUES (?,?,?,?,?,?,?,'completed',?,?,?) ON CONFLICT(day,task_id) DO UPDATE SET status='completed',event_at=excluded.event_at,hidden=0""",
            (day,i,r["title"],k["name"],k["id"],r["priority"],r["deadline"],value,r["pos"],k["pos"]))
    c.execute("UPDATE tasks SET completed_at=? WHERE id=?",(value,i))
    stash_later_daily(c,i,day)
def snooze_reminder(task_id,token,when):
    if not isinstance(when,dt.datetime) or when.tzinfo or when<=now():
        raise ValueError("יש לבחור מועד עתידי")
    with LOCK,contextlib.closing(connect()) as c:
        c.execute("BEGIN IMMEDIATE"); rollover(c)
        if sync.get(c,"joining"): raise ValueError("יש להמתין לסנכרון הראשוני")
        r=task(c,task_id)
        if r["reminder_token"]!=token: raise ValueError("התזכורת השתנתה או הוסרה")
        record_undo(c,{"action":"reminder_snooze","id":task_id})
        c.execute("UPDATE tasks SET reminder_at=?,reminder_token=? WHERE id=?",
                  (when.isoformat(timespec="seconds"),uuid.uuid4().hex,task_id))
        sync_capture(c,False); c.commit()
        try: daily_backup(force=True)
        except Exception as e: safe_log("Reminder backup error:",repr(e))

def save_sounds(c,p):
    for k,v in p.get("sounds",{}).items():
        if k not in ("high","normal","low"): raise ValueError("עדיפות לא תקינה")
        if v is None:
            c.execute("DELETE FROM settings WHERE key=?",("sound_"+k,)); continue
        name=textval(v.get("name"),255)
        raw=base64.b64decode(v.get("data",""),validate=True)
        if len(raw)>5*1024*1024: raise ValueError("קובץ צליל גדול מדי (5MB)")
        # PCM WAV works with Windows winsound without external codecs.
        try:
            with wave.open(io.BytesIO(raw),"rb") as f:
                if f.getnframes()==0: raise ValueError()
        except Exception: raise ValueError("יש לבחור קובץ WAV תקין (PCM)")
        digest=hashlib.sha256(raw).hexdigest()
        c.execute("INSERT OR IGNORE INTO sounds VALUES (?,?,?)",(digest,name,raw))
        c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",("sound_"+k,digest))
def journal_future_task(c,p):
    day=dayval(p.get("day"))
    r=c.execute("""SELECT t.* FROM tasks t JOIN daily d ON d.task_id=t.id
        WHERE t.id=? AND d.day=? AND d.status='completed'
        AND substr(t.completed_at,1,10)=d.day AND t.deleted_at IS NULL AND d.hidden=0""",
        (p.get("id"),day)).fetchone()
    if not r:
        raise ValueError("המשימה אינה מסומנת כהושלמה בתאריך זה. יש לרענן את היומן.")
    if r["future_state"]=="reopened":
        raise ValueError("משימת ההמשך כבר נפתחה.")
    return r

def dispatch(c,p):
    if p.get("action")=="undo": undo(c); rollover(c); return
    if p.get("action")=="journal_future" and journal_future_task(c,p)["future_state"]=="pending": return
    if p.get("action")=="task_priority" and task(c,p.get("id"))["priority"]==p.get("priority"): return
    if p.get("action")=="journal_status" and p.get("status")==p.get("expected_status"):
        journal_status_edit(c,p,operating_day(c)); return
    if p.get("action")=="extended_day":
        # Mode switches must not rewind task snapshots or resurrect a prior mode on undo.
        value=p.get("day")
        if value is not None:
            value=dayval(value)
            if value>today(): raise ValueError("לא ניתן להאריך יום עתידי")
            c.execute("INSERT OR REPLACE INTO settings VALUES ('extended_day',?)",(value,))
        else:
            c.execute("DELETE FROM settings WHERE key='extended_day'")
        # Undo snapshots include settings; retain the selected mode through undo.
        rollover(c)
        return
    last=c.execute("SELECT * FROM undo_log ORDER BY id DESC LIMIT 1").fetchone()
    if p.get("action")=="purge_task":
        if p.get("from_journal") or p.get("from_work") or p.get("from_archive"):
            if p.get("confirmed") is not True: raise ValueError("נדרש אישור למחיקה לצמיתות")
            record_undo(c,p)
            act(c,p)
        else:
            # Legacy internal calls without a UI source retain their existing semantics.
            act(c,p)
            c.execute("DELETE FROM undo_log")
        return
    if p.get("action")=="completion_cancel":
        if last and last["action"]=="complete" and last["task_id"]==p.get("id") and last["id"]==p.get("undo_id"):
            act(c,p)
            c.execute("DELETE FROM undo_log WHERE id=?",(last["id"],))
        else:
            record_undo(c,p)
            act(c,p)
        return
    merge=(p.get("action")=="completion_edit" and p.get("merge") is True and last and
           last["action"]=="complete" and last["task_id"]==p.get("id") and last["id"]==p.get("undo_id"))
    if not merge: record_undo(c,p)
    act(c,p)

class CategoryInUse(ValueError):
    def __init__(self, days):
        super().__init__("לא ניתן למחוק קטגוריה זו מפני שיש בה משימות קיימות בתאריכים:")
        self.days=days

class HistoryResetRequired(ValueError):
    pass

def purge_task_data(c,r,forget_reminder=True):
    i=r["id"]
    for table in ("completion_meta","completion_future","daily"):
        c.execute("DELETE FROM "+table+" WHERE task_id=?",(i,))
    if forget_reminder and r["reminder_token"]:
        c.execute("DELETE FROM reminder_delivered WHERE token=?",(r["reminder_token"],))
    c.execute("DELETE FROM tasks WHERE id=?",(i,))

def journal_status_edit(c,p,td):
    """Edit a recorded day, reopening an explicitly undone completion without
    overwriting already recorded days or changing a duplicated task."""
    i=p.get("id"); day=dayval(p.get("day")); status=p.get("status")
    if day>td or status not in ("pending","partial","treated","completed","cancelled"):
        raise ValueError("מצב טיפול או תאריך לא תקין")
    row=c.execute("SELECT * FROM daily WHERE task_id=? AND day=? AND hidden=0",(i,day)).fetchone()
    r=c.execute("SELECT * FROM tasks WHERE id=?",(i,)).fetchone()
    if not row or not r:
        raise ValueError("רישום הטיפול אינו קיים בתאריך זה")
    is_diary=bool(r["start_time"] is not None)
    if row["status"]!=p.get("expected_status"):
        raise ValueError("מצב הטיפול השתנה. יש לרענן ולנסות שוב.")
    if row["status"]==status: return
    if r["future_state"]=="reopened" and row["status"]=="completed":
        raise ValueError("הושלמה ונפתחה משימת המשך. כדי לשנות את ההשלמה המקורית, יש לבטל תחילה את פתיחת ההמשך.")
    event=day+"T"+(now().strftime("%H:%M:%S") if day==today() else "23:59:59")
    # The active day is not just a historical classification: its status and
    # the task's live/terminal state must agree. Do not undo a terminal action
    # belonging to another day or overwrite real intervening treatment.
    if day==td and not any(value and value[:10]!=day for value in (r["completed_at"],r["deleted_at"])):
        event=action_stamp(c)
        if status=="completed":
            if is_diary and r["deleted_at"]:
                schedule_times(c,r["category_id"],r["planned"],r["start_time"],r["end_time"],i)
            c.execute("UPDATE tasks SET deleted_at=NULL WHERE id=?",(i,))
            set_completion(c,r,event)
            return
        if r["completed_at"]:
            c.execute("UPDATE tasks SET completed_at=NULL,future_state=NULL WHERE id=?",(i,))
            c.execute("DELETE FROM completion_meta WHERE task_id=?",(i,))
            c.execute("DELETE FROM completion_future WHERE task_id=?",(i,))
        if status=="cancelled":
            c.execute("UPDATE tasks SET deleted_at=? WHERE id=?",(event,i))
        else:
            cat=r["category_id"]
            c.execute("UPDATE categories SET deleted=0 WHERE id=? AND deleted=1",(cat,))
            # A task already carried to the calendar day under extended-day mode
            # stays there; changing its active status need not rewind rollover.
            carried=(not is_diary and extended_day(c) and r["planned"]==today() and
                     not r["completed_at"] and not r["deleted_at"] and row["status"] in ("pending","partial","treated"))
            keep_future=(p.get("keep_planned") is True and p.get("view_day")==r["planned"] and r["planned"]>td and not r["completed_at"] and not r["deleted_at"])
            if r["planned"]!=day and not carried and not keep_future:
                if c.execute("SELECT 1 FROM daily WHERE task_id=? AND day>? AND (status!='pending' OR event_at IS NOT NULL) LIMIT 1",(i,day)).fetchone():
                    raise ValueError("קיימים רישומי טיפול מאוחרים יותר; לא ניתן להחזיר את המשימה ליום זה.")
                c.execute("DELETE FROM daily WHERE task_id=? AND day>? AND status='pending' AND event_at IS NULL",(i,day))
                if is_diary: schedule_times(c,cat,day,r["start_time"],r["end_time"],i)
                c.execute("UPDATE tasks SET planned=?,pos=? WHERE id=?",(day,next_pos(c,cat,day),i))
            elif is_diary and r["deleted_at"]:
                schedule_times(c,cat,r["planned"],r["start_time"],r["end_time"],i)
            c.execute("UPDATE tasks SET deleted_at=NULL WHERE id=?",(i,))
        c.execute("UPDATE daily SET status=?,event_at=? WHERE task_id=? AND day=?",
                  (status,None if status=="pending" else event,i,day))
        if status in ("partial","treated"):
            old_view=treatment_view_modes(c,day).get(i)
            early_mode="early_existing" if old_view and old_view[0]=="early_existing" else "early"
            remember_treatment_view(c,day,i,early_mode if keep_future else "stay" if extended_day(c) else None)
        else:
            remember_treatment_view(c,day,i,None)
        return
    if status=="completed":
        if is_diary and r["deleted_at"]:
            schedule_times(c,r["category_id"],r["planned"],r["start_time"],r["end_time"],i)
        c.execute("UPDATE tasks SET deleted_at=NULL WHERE id=?",(i,))
        set_completion(c,r,event)
        return
    reopening=bool(r["completed_at"] and r["completed_at"][:10]==day and row["status"]=="completed")
    if reopening:
        c.execute("UPDATE tasks SET completed_at=NULL,deleted_at=NULL,future_state=NULL WHERE id=?",(i,))
        c.execute("DELETE FROM completion_meta WHERE task_id=?",(i,))
        # Only visible journal rows count as existing history. A prior
        # completion-date adjustment may have hidden later rows; do not
        # restore them as actual treatment when the user explicitly reopens.
        # Undo and immutable sync versions retain the previous snapshot.
        c.execute("DELETE FROM completion_future WHERE task_id=?",(i,))
    if reopening:
        cat=r["category_id"]
        c.execute("UPDATE categories SET deleted=0 WHERE id=?",(cat,))
        k=category(c,cat)
        # Reopening a historical completion is an explicit action, not automatic rollover.
        # Diary tasks get today's slot only if the same hours are free; no invented intervening days.
        if is_diary: schedule_times(c,cat,td,r["start_time"],r["end_time"],i)
        pos=next_pos(c,cat,td)
        c.execute("UPDATE tasks SET planned=?,pos=? WHERE id=?",(td,pos,i))
        if not is_diary and status!="treated" and r["priority"]!="waiting":
            d=dt.date.fromisoformat(day)+dt.timedelta(days=1)
            end=dt.date.fromisoformat(td)
            values=[]
            while d<end:
                values.append((d.isoformat(),i,r["title"],k["name"],cat,r["priority"],r["deadline"],pos,k["pos"]))
                d+=dt.timedelta(days=1)
            c.executemany("""INSERT OR IGNORE INTO daily(day,task_id,title,category_name,category_id,priority,deadline,status,pos,category_pos)
                VALUES (?,?,?,?,?,?,?,'pending',?,?)""",values)
    # Past removal is a historical classification, not a live restoration.
    c.execute("UPDATE daily SET status=?,event_at=? WHERE task_id=? AND day=?",
              (status,None if status=="pending" else event,i,day))

def act(c,p):
    a=p.get("action"); td=operating_day(c); pin=extended_day(c)
    if a=="category_add":
        c.execute("INSERT INTO categories(id,name,pos,diary) VALUES (?,?,(SELECT COALESCE(MAX(pos),-1)+1 FROM categories),?)",(sync.uid(c,"categories"),textval(p.get("name")),int(p.get("diary") is True)))
    elif a=="category_edit":
        k=category(c,p.get("id")); c.execute("UPDATE categories SET name=? WHERE id=?",(textval(p.get("name")),k["id"]))
    elif a=="category_delete":
        k=category(c,p.get("id"))
        dates=[r[0] for r in c.execute("SELECT DISTINCT planned FROM tasks WHERE category_id=? AND "+active_sql()+" AND (?=0 OR planned>=? OR planned=?) ORDER BY planned",(k["id"],k["diary"],td,pin or td))]
        if dates: raise CategoryInUse(dates)
        c.execute("UPDATE categories SET deleted=1 WHERE id=?",(k["id"],))
    elif a=="category_order":
        ids=p.get("ids"); existing=[r[0] for r in c.execute("SELECT id FROM categories WHERE deleted=0")]
        if not isinstance(ids,list) or sorted(ids)!=sorted(existing): raise ValueError("סדר קטגוריות לא תקין; יש לרענן")
        c.executemany("UPDATE categories SET pos=? WHERE id=?",[(i,k) for i,k in enumerate(ids)])
    elif a in ("task_add","task_edit"):
        cat=category(c,p.get("category_id"))["id"]; title=textval(p.get("title")); day=dayval(p.get("planned"))
        if day<td: raise ValueError("לא ניתן לתכנן משימה לתאריך שעבר")
        priority=p.get("priority")
        if priority not in ("normal","high","low","waiting"): raise ValueError("עדיפות לא תקינה")
        deadline=deadlineval(p.get("deadline")); reminder=deadlineval(p.get("reminder_at")); notes=p.get("notes","")
        if not isinstance(notes,str) or len(notes)>10000: raise ValueError("הערות ארוכות מדי")
        if a=="task_edit":
            old=task(c,p.get("id"))
            if pin and day==pin and old["planned"]!=pin and c.execute("SELECT 1 FROM daily WHERE day=? AND task_id=?",(pin,old["id"])).fetchone():
                day=old["planned"]
        # A past slot needs approval only when newly created or its schedule changes.
        changed_slot=(a=="task_add" or (cat,day,p.get("start_time"),p.get("end_time"))!=(old["category_id"],old["planned"],old["start_time"],old["end_time"]))
        day,start,end=schedule_times(c,cat,day,p.get("start_time"),p.get("end_time"),p.get("id") if a=="task_edit" else None,
            push=p.get("schedule_push"),position=p.get("schedule_position"),layout=p.get("schedule_layout"),confirm_past=(p.get("confirm_past") is True) if changed_slot else None)
        if a=="task_add":
            c.execute("INSERT INTO tasks(id,category_id,title,notes,priority,planned,deadline,pos,created,reminder_at,reminder_token,start_time,end_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",(sync.uid(c,"tasks"),cat,title,notes,priority,day,deadline,next_pos(c,cat,day),stamp(),reminder,uuid.uuid4().hex if reminder else None,start,end))
        else:
            r=task(c,p.get("id"))
            if day!=r["planned"]:
                # A new planned date supersedes all earlier journal entries for this task.
                earlier=c.execute("SELECT 1 FROM daily WHERE task_id=? AND day<? LIMIT 1",(r["id"],day)).fetchone()
                if earlier and p.get("confirm_history_reset") is not True:
                    raise HistoryResetRequired("עדכון התאריך ימחק רשומות ממסד הנתונים עד לתאריך שבחרת. האם לאשר?")
                if earlier:
                    c.execute("DELETE FROM daily WHERE task_id=? AND day<?",(r["id"],day))
            if reminder and r["reminder_at"] and reminder==r["reminder_at"][:16]: reminder=r["reminder_at"]
            pos=r["pos"] if (cat,day)==(r["category_id"],r["planned"]) else next_pos(c,cat,day)
            c.execute("UPDATE tasks SET category_id=?,title=?,notes=?,priority=?,planned=?,deadline=?,pos=?,reminder_at=?,reminder_token=?,start_time=?,end_time=? WHERE id=?",(cat,title,notes,priority,day,deadline,pos,reminder,r["reminder_token"] if reminder==r["reminder_at"] else uuid.uuid4().hex if reminder else None,start,end,r["id"]))
            if title!=r["title"]:
                root=r["continuation_of"] or r["id"]
                c.execute("UPDATE tasks SET title=? WHERE id=? OR continuation_of=?",(title,root,root))
    elif a=="journal_future":
        r=journal_future_task(c,p)
        c.execute("UPDATE tasks SET future_state='pending' WHERE id=?",(r["id"],))
    elif a=="future_reopen":
        r=c.execute("SELECT * FROM tasks WHERE id=? AND completed_at IS NOT NULL AND future_state='pending'",(p.get("id"),)).fetchone()
        if not r: raise ValueError("המשימה כבר נפתחה להמשך או אינה ברשימה.")
        day=dayval(p.get("day"))
        if day<td: raise ValueError("יש לבחור את היום הנוכחי או תאריך עתידי.")
        cat=r["category_id"]
        c.execute("UPDATE categories SET deleted=0 WHERE id=?",(cat,))
        day,start,end=schedule_times(c,cat,day,r["start_time"],r["end_time"])
        # One immutable continuation ID per completed cycle, even if two
        # disconnected computers reopen the same completion independently.
        ident=continuation_id(r["id"])
        if c.execute("SELECT 1 FROM tasks WHERE id=?",(ident,)).fetchone():
            raise ValueError("משימת ההמשך כבר קיימת.")
        delta=dt.date.fromisoformat(day)-dt.date.fromisoformat(r["planned"])
        def shifted(v):
            return (dt.datetime.fromisoformat(v)+delta).isoformat(timespec="seconds" if len(v)>16 else "minutes") if v else None
        deadline,reminder=shifted(r["deadline"]),shifted(r["reminder_at"])
        token=hashlib.sha256(("continuation-reminder:"+str(ident)+":"+str(reminder)).encode()).hexdigest() if reminder else None
        c.execute("""INSERT INTO tasks(id,category_id,title,notes,priority,planned,deadline,pos,created,reminder_at,reminder_token,start_time,end_time,continuation_of)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (ident,cat,r["title"],r["notes"],r["priority"],day,deadline,next_pos(c,cat,day),r["created"],reminder,token,start,end,r["continuation_of"] or r["id"]))
        c.execute("UPDATE tasks SET future_state='reopened' WHERE id=?",(r["id"],))
    elif a=="future_remove":
        r=c.execute("SELECT * FROM tasks WHERE id=? AND completed_at IS NOT NULL AND future_state='pending'",(p.get("id"),)).fetchone()
        if not r: raise ValueError("המשימה אינה ברשימת ההמשך.")
        c.execute("UPDATE tasks SET future_state=NULL WHERE id=?",(r["id"],))
    elif a=="future_cancel":
        r=c.execute("SELECT * FROM tasks WHERE id=? AND completed_at IS NOT NULL AND future_state='reopened'",(p.get("id"),)).fetchone()
        if not r: raise ValueError("משימת ההמשך אינה קיימת.")
        child=c.execute("SELECT * FROM tasks WHERE id=?",(continuation_id(r["id"]),)).fetchone()
        if not child or child["planned"]!=p.get("expected_day") or child["planned"]<td or child["completed_at"] or child["deleted_at"] or c.execute("SELECT 1 FROM daily WHERE task_id=? AND (status!='pending' OR event_at IS NOT NULL)",(child["id"],)).fetchone():
            raise ValueError("לא ניתן לבטל המשך שכבר טופל, הושלם, הוסר או השתנה. יש לרענן.")
        purge_task_data(c,child)
        c.execute("UPDATE tasks SET future_state=NULL WHERE id=?",(r["id"],))
    elif a=="recover_task":
        recover_task(c,p)
    elif a=="journal_hide":
        day=dayval(p.get("day")); i=p.get("id")
        if not c.execute("SELECT 1 FROM daily WHERE day=? AND task_id=? AND hidden=0",(day,i)).fetchone():
            raise ValueError("רישום הטיפול אינו קיים בתאריך זה")
        c.execute("UPDATE daily SET hidden=1 WHERE day=? AND task_id=?",(day,i))
    elif a=="journal_status":
        journal_status_edit(c,p,td)
    elif a=="task_priority":
        r=task(c,p.get("id"))
        priority=p.get("priority")
        if priority not in ("normal","high","low","waiting"): raise ValueError("עדיפות לא תקינה")
        c.execute("UPDATE tasks SET priority=? WHERE id=?",(priority,r["id"]))
    elif a=="task_duplicate":
        r=task(c,p.get("id"))
        if p.get("source_planned")!=r["planned"]:
            raise ValueError("תאריך המשימה השתנה. יש לפתוח את חלונית השכפול מחדש.")
        day=dayval(p.get("planned"))
        if day<=r["planned"] or day<td:
            raise ValueError("יש לבחור תאריך מאוחר מתאריך המשימה, שאינו בעבר.")
        category(c,r["category_id"])
        delta=dt.date.fromisoformat(day)-dt.date.fromisoformat(r["planned"])
        def shifted(value):
            if not value: return None
            return (dt.datetime.fromisoformat(value)+delta).isoformat(timespec="seconds" if len(value)>16 else "minutes")
        deadline=shifted(r["deadline"]); reminder=shifted(r["reminder_at"])
        day,start,end=schedule_times(c,r["category_id"],day,r["start_time"],r["end_time"])
        c.execute("INSERT INTO tasks(id,category_id,title,notes,priority,planned,deadline,pos,created,reminder_at,reminder_token,start_time,end_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (sync.uid(c,"tasks"),r["category_id"],r["title"],r["notes"],r["priority"],day,deadline,next_pos(c,r["category_id"],day),stamp(),reminder,uuid.uuid4().hex if reminder else None,start,end))
    elif a=="task_order":
        day=dayval(p.get("day")); cat=category(c,p.get("category_id"))["id"]; r=task(c,p.get("id")); ids=p.get("ids")
        if diary_category(c,cat) or diary_category(c,r["category_id"]): raise ValueError("סדר משימות יומן נקבע לפי השעות בלבד.")
        if pin and day==pin:
            visible=read_state(c,day)["tasks"]
            if not any(x["id"]==r["id"] for x in visible): raise ValueError("המשימה אינה פעילה ביום זה")
            expected={x["id"] for x in visible if x["category_id"]==cat}|{r["id"]}
            if not isinstance(ids,list) or len(ids)!=len(expected) or set(ids)!=expected: raise ValueError("סדר משימות לא תקין; יש לרענן")
            c.execute("UPDATE tasks SET category_id=? WHERE id=?",(cat,r["id"]))
            k=category(c,cat)
            c.execute("UPDATE daily SET category_id=?,category_name=?,category_pos=? WHERE day=? AND task_id=?",(cat,k["name"],k["pos"],day,r["id"]))
            c.executemany("UPDATE tasks SET pos=? WHERE id=?",[(i,x) for i,x in enumerate(ids)])
            c.executemany("UPDATE daily SET pos=? WHERE day=? AND task_id=?",[(i,day,x) for i,x in enumerate(ids)])
            return
        if r["planned"]!=day or day<td: raise ValueError("לא ניתן לשנות את סדר המשימה בתאריך זה")
        existing=[x[0] for x in c.execute("SELECT id FROM tasks WHERE planned=? AND category_id=? AND "+active_sql(),(day,cat))]
        if r["id"] not in existing: existing.append(r["id"])
        if not isinstance(ids,list) or sorted(ids)!=sorted(existing): raise ValueError("סדר משימות לא תקין; יש לרענן")
        c.execute("UPDATE tasks SET category_id=? WHERE id=?",(cat,r["id"]))
        c.executemany("UPDATE tasks SET pos=? WHERE id=?",[(i,x) for i,x in enumerate(ids)])
    elif a in ("treated","treated_partial","treated_next","treated_schedule","untreated","complete","task_delete"):
        r=task(c,p.get("id"))
        target=pin or td
        event=action_stamp(c)
        early=a!="task_delete" and r["planned"]>td and p.get("view_day")==r["planned"]
        early_existing=False
        if early:
            old_view=treatment_view_modes(c,target).get(r["id"])
            if old_view and old_view[0] in ("early","early_existing"):
                early_existing=old_view[0]=="early_existing"
            elif pin:
                early_existing=bool(c.execute("SELECT 1 FROM daily WHERE day=? AND task_id=?",(target,r["id"])).fetchone())
            # The planned date stays unchanged for ordinary treatment. Record
            # the actual action on the operating day, even under extended day.
            if a!="complete":
                k=category(c,r["category_id"])
                c.execute("""INSERT OR IGNORE INTO daily(day,task_id,title,category_name,category_id,priority,deadline,status,pos,category_pos)
                    VALUES (?,?,?,?,?,?,?,'pending',?,?)""",(target,r["id"],r["title"],k["name"],k["id"],r["priority"],r["deadline"],r["pos"],k["pos"]))
        elif pin:
            if not c.execute("SELECT 1 FROM daily WHERE day=? AND task_id=?",(pin,r["id"])).fetchone():
                raise ValueError("משימה זו לא רשומה ביום זה, בטל מצב 'הארך יום' לפני סימון פעולות במשימה זו")
        elif a!="task_delete" and r["planned"]!=td:
            raise ValueError("אפשר לסמן טיפול או השלמה רק במשימות של היום")
        if a=="task_delete":
            # Only an untouched waiting task is removed without a journal trace.
            # Explicit treatment survives ordinary removal, as for other priorities.
            handled=c.execute("""SELECT 1 FROM daily WHERE task_id=?
                AND (status IN ('treated','partial','completed') OR event_at IS NOT NULL) LIMIT 1""",(r["id"],)).fetchone()
            if r["priority"]=="waiting" and not handled and not (r["start_time"] is not None and c.execute("SELECT 1 FROM daily WHERE task_id=? AND day<>? LIMIT 1",(r["id"],target)).fetchone()):
                purge_task_data(c,r,forget_reminder=False)
            else:
                c.execute("UPDATE tasks SET deleted_at=? WHERE id=?",(event,r["id"]))
                if pin or r["planned"]==td:
                    c.execute("UPDATE daily SET status='cancelled' WHERE day=? AND task_id=?",(target,r["id"]))
        elif a=="complete":
            set_completion(c,r,pin+"T23:59:59" if pin and not early else event)
            c.execute("UPDATE tasks SET future_state=? WHERE id=?",("pending" if p.get("future") is True else None,r["id"]))
        elif a=="treated_schedule":
            # A postponed task is still treated on its action day. Never create
            # pending journal rows in the gap; retain the task's actual metadata.
            if p.get("source_day")!=target:
                raise ValueError("יום הטיפול השתנה. יש לבחור שוב את תאריך ההעברה.")
            nxt=dayval(p.get("day"))
            if nxt<=target or nxt<td:
                raise ValueError("יש לבחור תאריך אחרי יום הטיפול שאינו לפני יום העבודה הפעיל.")
            if r["start_time"] is not None and nxt!=r["planned"]:
                schedule_times(c,r["category_id"],nxt,r["start_time"],r["end_time"],r["id"])
            # In extended-day mode there can already be journal records from
            # automatic rollover. Remove only pending records; never erase real
            # intervening actions or silently overwrite a concurrent treatment.
            if c.execute("SELECT 1 FROM daily WHERE task_id=? AND day>? AND day<? AND (status!='pending' OR event_at IS NOT NULL) LIMIT 1",(r["id"],target,nxt)).fetchone():
                raise ValueError("קיימים רישומי טיפול בין התאריכים. לא ניתן לדלג עליהם בהעברה זו.")
            c.execute("UPDATE daily SET status='treated',event_at=COALESCE(event_at,?),hidden=0 WHERE day=? AND task_id=?",(event,target,r["id"]))
            c.execute("DELETE FROM daily WHERE task_id=? AND day>? AND day<?",(r["id"],target,nxt))
            if nxt!=r["planned"]:
                c.execute("UPDATE tasks SET planned=?,pos=? WHERE id=?",(nxt,next_pos(c,r["category_id"],nxt),r["id"]))
        elif a in ("treated","treated_partial","treated_next"):
            if a=="treated_next":
                c.execute("UPDATE daily SET status='treated',event_at=COALESCE(event_at,?),hidden=0 WHERE day=? AND task_id=?",(event,target,r["id"]))
                # Follow the same eligible days as automatic rollover.
                nxt=next_rollover_day(target,rollover_options(c))
                if r["start_time"] is not None and nxt!=r["planned"]:
                    schedule_times(c,r["category_id"],nxt,r["start_time"],r["end_time"],r["id"])
                # An extended day may already have pending gap rows (e.g. after
                # a change of work-day settings). Preserve real intervening treatment.
                if pin and c.execute("SELECT 1 FROM daily WHERE task_id=? AND day>? AND day<? AND (status!='pending' OR event_at IS NOT NULL) LIMIT 1",(r["id"],target,nxt)).fetchone():
                    raise ValueError("קיימים רישומי טיפול בין התאריכים. לא ניתן לדלג עליהם בהעברה זו.")
                if pin and nxt>(dt.date.fromisoformat(target)+dt.timedelta(days=1)).isoformat():
                    c.execute("DELETE FROM daily WHERE task_id=? AND day>? AND day<? AND hidden=0",(r["id"],target,nxt))
                if pin and r["planned"]>nxt:
                    if c.execute("SELECT 1 FROM daily WHERE task_id=? AND day>? AND (status!='pending' OR event_at IS NOT NULL) LIMIT 1",(r["id"],target)).fetchone():
                        raise ValueError("קיימים רישומי טיפול מאוחרים יותר; לא ניתן להעביר את המשימה לאחור.")
                    c.execute("DELETE FROM daily WHERE task_id=? AND day>? AND hidden=0",(r["id"],target))
                if nxt!=r["planned"]:
                    c.execute("UPDATE tasks SET planned=?,pos=? WHERE id=?",(nxt,next_pos(c,r["category_id"],nxt),r["id"]))
            else:
                c.execute("UPDATE daily SET status=?,event_at=?,hidden=0 WHERE day=? AND task_id=?",("partial" if a=="treated_partial" else "treated",event,target,r["id"]))
        else:
            if early and not early_existing:
                c.execute("DELETE FROM daily WHERE day=? AND task_id=?",(target,r["id"]))
            else:
                c.execute("UPDATE daily SET status='pending',event_at=NULL WHERE day=? AND task_id=?",(target,r["id"]))
        if a in ("treated_next","treated_schedule"):
            remember_treatment_view(c,target,r["id"],"move")
        elif a in ("treated","treated_partial"):
            remember_treatment_view(c,target,r["id"],("early_existing" if early_existing else "early") if early else "stay" if pin else None)
        elif a in ("untreated","complete","task_delete"):
            remember_treatment_view(c,target,r["id"],None)
    elif a=="purge_task":
        i=p.get("id")
        if pin and p.get("from_work") and not c.execute("SELECT 1 FROM daily WHERE day=? AND task_id=?",(pin,i)).fetchone():
            raise ValueError("משימה זו לא רשומה ביום זה, בטל מצב 'הארך יום' לפני סימון פעולות במשימה זו")
        r=c.execute("SELECT * FROM tasks WHERE id=?",(i,)).fetchone()
        if not r: raise ValueError("המשימה אינה קיימת")
        purge_task_data(c,r)
    elif a=="completion_cancel":
        i=p.get("id")
        r=c.execute("SELECT * FROM tasks WHERE id=? AND completed_at IS NOT NULL",(i,)).fetchone()
        if not r or r["completed_at"]!=p.get("completed_at"): raise ValueError("מועד ההשלמה השתנה בחלון אחר; יש לרענן.")
        m=c.execute("SELECT * FROM completion_meta WHERE task_id=?",(i,)).fetchone()
        if not m: raise ValueError("לא נמצא מצב קודם של המשימה")
        if m["old_status"] is None:
            c.execute("DELETE FROM daily WHERE day=? AND task_id=? AND status='completed'",(m["day"],i))
        else:
            c.execute("UPDATE daily SET status=?,event_at=? WHERE day=? AND task_id=? AND status='completed'",(m["old_status"],m["old_event"],m["day"],i))
        c.execute("DELETE FROM completion_meta WHERE task_id=?",(i,))
        c.execute("UPDATE tasks SET completed_at=NULL,future_state=NULL WHERE id=?",(i,))
        restore_later_daily(c,i)
        # A dialog can remain open across midnight.
        if r["planned"]<td and not diary_category(c,r["category_id"]):
            d=r["planned"]
            options=rollover_options(c)
            while d<td:
                snapshot(c,d)
                d=next_rollover_day(d,options)
                c.execute("UPDATE tasks SET planned=?,pos=? WHERE id=?",(d,next_pos(c,r["category_id"],d),i))
    elif a=="completion_edit":
        r=c.execute("SELECT * FROM tasks WHERE id=? AND completed_at IS NOT NULL",(p.get("id"),)).fetchone()
        if not r: raise ValueError("המשימה אינה בארכיון")
        if r["future_state"]=="reopened":
            ident=2**52+int(hashlib.sha256(("TaskManager-continuation-v1:"+str(r["id"])).encode()).hexdigest()[:13],16)
            child=c.execute("SELECT planned FROM tasks WHERE id=?",(ident,)).fetchone()
            if child and completion_value(p.get("completed_at"))[:10]>child["planned"]:
                raise ValueError("מועד ההשלמה אינו יכול להיות מאוחר ממועד משימת ההמשך.")
        set_completion(c,r,p.get("completed_at"))
    elif a=="settings":
        v=p.get("near_hours")
        if type(v) is not int or not 0<=v<=8760: raise ValueError("יש להזין מספר שעות שלם בין 0 ל-8760")
        c.execute("UPDATE settings SET value=? WHERE key='near_hours'",(str(v),))
        for key in ("rollover_friday","rollover_saturday"):
            if key in p:
                if type(p[key]) is not bool: raise ValueError("הגדרת ימי עבודה לא תקינה")
                previous=c.execute("SELECT value FROM settings WHERE key=?",(key,)).fetchone()
                if p[key]!=(bool(previous and previous[0]=="1")):
                    c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(key,"1" if p[key] else "0"))
        save_sounds(c,p)
    else: raise ValueError("פעולה לא מוכרת")
    if a in ("task_add","task_edit","task_duplicate","future_reopen") and diary_category(c,cat if a!="task_duplicate" else r["category_id"]) and day<td:
        snapshot(c,day)
    refresh(c,td)

def backup(path):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+".tmp")
    try:
        with contextlib.closing(connect()) as src, contextlib.closing(sqlite3.connect(temp)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0]!="ok": raise RuntimeError("Backup integrity check failed")
        os.replace(temp,path)
    finally:
        if temp.exists(): temp.unlink()
def daily_backup(force=False):
    folder=DATA/"backups"; target=folder/f"tasks-{today()}.sqlite3"
    if force or not target.exists(): backup(target)
def recovery_candidates(c):
    """Read-only recovery scan, performed only when explicitly requested."""
    existing={r[0] for r in c.execute("SELECT id FROM tasks")}
    found={}
    def offer(bundle,source,at,cat=None,rank=0):
        task=bundle.get("task") or {}
        ident=task.get("id")
        if not isinstance(ident,int) or ident in existing: return
        key=(rank,at,source)
        if ident in found and found[ident][0]>=key: return
        found[ident]=(key,bundle,cat)
    for deletion in c.execute("SELECT entity,parents,at FROM sync_versions v WHERE v.entity LIKE 'task:%' AND v.body='null' AND v.device NOT LIKE 'field-merge:%' AND v.device NOT LIKE 'auto-resolution:%' AND NOT EXISTS (SELECT 1 FROM tasks t WHERE v.entity='task:'||t.id) ORDER BY v.at DESC"):
        for parent in json.loads(deletion["parents"]):
            old=c.execute("SELECT body FROM sync_versions WHERE id=? AND body!='null'",(parent,)).fetchone()
            if old:
                offer(json.loads(old[0]),"היסטוריית סנכרון – לפני המחיקה",deletion["at"],rank=1)
    for r in c.execute("SELECT v.entity,v.body,v.at FROM sync_versions v WHERE v.entity LIKE 'task:%' AND v.body!='null' AND NOT EXISTS (SELECT 1 FROM tasks t WHERE v.entity='task:'||t.id) ORDER BY v.at DESC"):
        body=json.loads(r["body"])
        if body:
            offer(body,"היסטוריית סנכרון",r["at"])
    # Daily and pre-update snapshots may include unsynced work.
    workspace=sync.get(c,"workspace")
    for path in sorted((DATA/"backups").glob("*.sqlite3")):
        try:
            with contextlib.closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as src:
                src.row_factory=sqlite3.Row
                tables={r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"tasks","daily","categories"}<=tables: continue
                other=sync.get(src,"workspace") if "sync_config" in tables else None
                if other and workspace and other!=workspace: continue
                at=dt.datetime.fromtimestamp(path.stat().st_mtime,dt.timezone.utc).isoformat()
                for r in src.execute("SELECT * FROM tasks"):
                    if r["id"] in existing: continue
                    i=r["id"]
                    bundle={"task":dict(r),"daily":rows(src,"SELECT * FROM daily WHERE task_id=? ORDER BY day",(i,)),"meta":None,"future":None}
                    for table,key in (("completion_meta","meta"),("completion_future","future")):
                        if table in tables:
                            a=src.execute("SELECT * FROM "+table+" WHERE task_id=?",(i,)).fetchone()
                            if a: bundle[key]=dict(a)
                    cat=src.execute("SELECT * FROM categories WHERE id=?",(r["category_id"],)).fetchone()
                    offer(bundle,path.name,at,dict(cat) if cat else None)
        except (OSError,sqlite3.Error,ValueError): continue
    return found

def recovery_token(candidate):
    return hashlib.sha256(sync.dump(candidate).encode("utf-8")).hexdigest()

def recovery_list(c):
    result=[]
    for ident,candidate in recovery_candidates(c).items():
        (_,at,source),bundle,_=candidate
        t=bundle["task"]
        result.append(dict(id=str(ident),title=t["title"],source=source,at=at,planned=t["planned"],
            active=not (t.get("completed_at") or t.get("deleted_at")),days=len(bundle["daily"]),token=recovery_token(candidate)))
    return sorted(result,key=lambda r:r["at"],reverse=True)

def recover_task(c,p):
    try: ident=int(p.get("id"))
    except (TypeError,ValueError): raise ValueError("מזהה שחזור לא תקין")
    candidate=recovery_candidates(c).get(ident)
    if not candidate or recovery_token(candidate)!=p.get("token"):
        raise ValueError("מקור השחזור השתנה או שהמשימה כבר קיימת. פתח מחדש את רשימת השחזור.")
    _,b,cat=candidate
    r=b["task"]; k=r["category_id"]
    if not c.execute("SELECT 1 FROM categories WHERE id=?",(k,)).fetchone():
        if cat is None:
            old=c.execute("SELECT body FROM sync_versions WHERE entity=? AND body!='null' ORDER BY at DESC LIMIT 1",("category:"+str(k),)).fetchone()
            cat=json.loads(old[0]) if old else None
        if not cat: raise ValueError("לא נמצא מידע על הקטגוריה המקורית")
        sync.insert(c,"categories",dict(cat,deleted=0))
    elif not r.get("completed_at") and not r.get("deleted_at"):
        c.execute("UPDATE categories SET deleted=0 WHERE id=?",(k,))
    sync.insert(c,"tasks",r)
    for row in b["daily"]: sync.insert(c,"daily",row)
    for table,key in (("completion_meta","meta"),("completion_future","future")):
        if b.get(key): sync.insert(c,table,b[key])
    # Restoring an old diary appointment must not introduce overlaps.
    if r.get("start_time") and not r.get("deleted_at"):
        x,y=sync.diary_interval(r["planned"],r["start_time"],r["end_time"])
        for a in c.execute("SELECT * FROM tasks WHERE category_id=? AND id<>? AND start_time IS NOT NULL AND deleted_at IS NULL",(k,ident)):
            u,v=sync.diary_interval(a["planned"],a["start_time"],a["end_time"])
            if x<v and u<y: raise ValueError("השחזור חופף למשימת יומן קיימת. יש לפנות את השעות לפני שחזור.")
    rollover(c)

def restore(path):
    path=path.resolve()
    if path==DB or not path.is_file(): raise ValueError("Invalid backup path")
    # Run only with the application stopped.
    with contextlib.closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as src:
        if src.execute("PRAGMA integrity_check").fetchone()[0]!="ok": raise ValueError("Backup damaged")
        tables={r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"settings","categories","tasks","daily"}<=tables: raise ValueError("Not a task manager backup")
        if "sync_config" in tables and src.execute("SELECT 1 FROM sync_config WHERE key='workspace'").fetchone():
            raise ValueError("גיבוי של סביבת סנכרון לא ניתן לשחזור רגיל; יש לשמור אותו ולבצע שחזור מבוקר")
        init()
        with contextlib.closing(connect()) as dst:
            if sync.get(dst,"workspace"): raise ValueError("לא ניתן לשחזר גיבוי מעל סביבת סנכרון פעילה")
        backup(DATA/"backups"/("before-restore-"+now().strftime("%Y%m%d-%H%M%S")+".sqlite3"))
        with contextlib.closing(connect()) as dst: src.backup(dst)
        init()
        with contextlib.closing(connect()) as dst, dst: sync.put(dst,"device",uuid.uuid4().hex)


def sync_once():
    # Local writes remain available during shared-folder I/O.
    with SYNC_RUN:
        try:
            with LOCK,contextlib.closing(connect()) as c:
                if not sync.get(c,"enabled"): return
                with c:
                    c.execute("BEGIN IMMEDIATE")
                    if not sync.get(c,"joining"):
                        rollover(c); sync_capture(c)
                    plan=sync.export_plan(c)
                    path=Path(sync.get(c,"path"))
                    known={r[0] for r in c.execute("SELECT id FROM sync_files")}
            marker=sync.publish(path,plan)
            with LOCK,contextlib.closing(connect()) as c, c:
                sync.mark_published(c,plan)
            packets=sync.read_packets(path,marker,known)
            with LOCK,contextlib.closing(connect()) as c:
                if packets or sync.unresolved(c): backup(DATA/"backups"/"before-sync.sqlite3")
                with c:
                    c.execute("BEGIN IMMEDIATE")
                    if not sync.get(c,"joining"): sync_capture(c)
                    changed=sync.ingest_packets(c,packets)
                    rollover(c); sync_capture(c)
                    plan=sync.export_plan(c)
                if changed: daily_backup(force=True)
            sync.publish(path,plan)
            with LOCK,contextlib.closing(connect()) as c, c:
                sync.mark_published(c,plan)
                sync.put(c,"last",stamp()); sync.put(c,"error","")
                moved=sync.get(c,"relocation_pending",[])
                if moved:
                    sync.put(c,"relocation_notice",{"id":uuid.uuid4().hex,"count":len(set(moved))})
                    sync.put(c,"relocation_pending",[])
        except Exception as e:
            with LOCK,contextlib.closing(connect()) as c, c: sync.put(c,"error",str(e))
            safe_log("Sync:",repr(e),flush=True)
def sync_request(p):
    op=p.get("op")
    if op=="browse":
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            result=Path(d)/"folder.txt"
            subprocess.run([sys.executable,str(BASE/"choose_folder.pyw"),str(result)],check=True,timeout=300,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            return {"path":result.read_text(encoding="utf-8") if result.exists() else None}
    if op=="status":
        with LOCK,contextlib.closing(connect()) as c: return sync.status(c)
    if op=="ack_notice":
        with LOCK,contextlib.closing(connect()) as c,c:
            notice=sync.get(c,"relocation_notice")
            if notice and notice["id"]==p.get("id"): sync.put(c,"relocation_notice",None)
            return sync.status(c)
    if op=="now":
        sync_once()
    elif op=="configure":
        with SYNC_RUN, LOCK,contextlib.closing(connect()) as c:
            backup(DATA/"backups"/"before-sync-setup.sqlite3")
            with c:
                c.execute("BEGIN IMMEDIATE")
                if p.get("enabled") is False:
                    if sync.get(c,"joining"): raise ValueError("יש להשלים תחילה את ההצטרפות")
                    sync.put(c,"enabled",False)
                else: sync.configure(c,p,DATA)
        if p.get("enabled"): sync_once()
    elif op=="resolve":
        with SYNC_RUN, LOCK,contextlib.closing(connect()) as c:
            if sync.get(c,"joining"): raise ValueError("יש להמתין להצטרפות")
            with c:
                c.execute("BEGIN IMMEDIATE")
                sync.resolve(c,p["entity"],p["choice"],p["expected"])
                rollover(c); sync_capture(c)
                c.execute("DELETE FROM undo_log")
                sync.put(c,"revision",sync.get(c,"revision",0)+1)
        sync_once()
    else: raise ValueError("פעולת סנכרון לא מוכרת")
    SYNC_WAKE.set()
    with LOCK,contextlib.closing(connect()) as c: return sync.status(c)
def sync_worker():
    try:
        with LOCK,contextlib.closing(connect()) as c:
            initial=sync.get(c,"enabled",False) and sync.get(c,"startup",True)
        if initial: sync_once()
        while not STOP_EVENT.is_set():
            with LOCK,contextlib.closing(connect()) as c:
                enabled=sync.get(c,"enabled",False); interval=sync.get(c,"interval",5)
            if SYNC_WAKE.wait(interval*60 if enabled and interval else 3600):
                SYNC_WAKE.clear()
                continue
            if STOP_EVENT.is_set(): break
            if enabled and interval: sync_once()
    except Exception as e: safe_log("Sync worker:",repr(e),flush=True)


def install_root():
    path=os.environ.get("TASK_MANAGER_INSTALL_ROOT")
    if not path: raise ValueError("יש להתקין את התוכנה באמצעות המתקין החדש כדי להפעיל עדכונים")
    root=Path(path)
    if not (root/"controller.pyw").is_file(): raise ValueError("מנגנון ההתקנה אינו זמין")
    return root
def launch_update_check(manual=False):
    global UPDATE_PROCESS
    root=install_root()
    with UPDATE_LOCK:
        if UPDATE_PROCESS is not None and UPDATE_PROCESS.poll() is None:
            return
        updates.set_status(root,"בודק עדכונים ב-GitHub…","checking")
        try:
            UPDATE_PROCESS=subprocess.Popen([sys.executable,str(root/"controller.pyw"),"--check"]+(["--manual"] if manual else []),
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except Exception:
            updates.set_status(root,"לא ניתן להפעיל את מנגנון העדכון. ראה server.log.","error")
            raise
def update_status(root):
    with UPDATE_LOCK:
        st=updates.status(root)
        if st["phase"] in ("checking","installing"):
            if UPDATE_PROCESS is not None and UPDATE_PROCESS.poll() is not None:
                st=updates.status(root)
                if st["phase"] in ("checking","installing"):
                    updates.set_status(root,"בדיקת העדכון הופסקה. ניתן לנסות שוב.","error")
                    st=updates.status(root)
            elif UPDATE_PROCESS is None and st["last"]:
                # During an update the new server has no child handle yet.
                # A stale status after a crash must not leave the UI spinning forever.
                try:
                    if (dt.datetime.now()-dt.datetime.fromisoformat(st["last"])).total_seconds()>600:
                        updates.set_status(root,"בדיקת העדכון לא הסתיימה. ניתן לנסות שוב.","error")
                        st=updates.status(root)
                except ValueError: pass
        return st
def update_request(p):
    root=install_root(); op=p.get("op")
    if op=="status": return update_status(root)
    if op=="configure":
        updates.save_config(root,p.get("automatic") is True)
        return update_status(root)
    if op=="check":
        launch_update_check(True)
        return update_status(root)
    raise ValueError("פעולה לא מוכרת")
def update_worker():
    if os.environ.get("TASK_MANAGER_SKIP_STARTUP_UPDATE")=="1" or STOP_EVENT.wait(15): return
    try:
        root=install_root()
        if updates.config(root).get("automatic"): launch_update_check()
    except Exception as e: safe_log("Update worker:",repr(e),flush=True)


WORK_VISIBILITY_KEYS = {"showCompleted", "byPriority", "hideWaiting", "hideEmpty"}
WORK_VISIBILITY_LOCK = threading.Lock()

def valid_work_visibility(record):
    return (isinstance(record,dict) and type(record.get("revision")) is int
            and 0 < record["revision"] <= 9007199254740991
            and isinstance(record.get("values"),dict) and set(record["values"]) == WORK_VISIBILITY_KEYS
            and all(type(v) is bool for v in record["values"].values()))

def read_work_visibility():
    try:
        record=updates.read_json(DATA/"work-visibility.json")
        return record if valid_work_visibility(record) else None
    except (OSError, ValueError):
        return None

def save_work_visibility(record):
    if not valid_work_visibility(record): raise ValueError("העדפות תצוגה אינן תקינות")
    with WORK_VISIBILITY_LOCK:
        previous=read_work_visibility()
        if previous is None or record["revision"]>previous["revision"]:
            updates.atomic(DATA/"work-visibility.json",updates.jsonbytes(record))
    return {"saved":True}

class Handler(BaseHTTPRequestHandler):
    def send_bytes(self,data,ctype="application/json; charset=utf-8",code=200,extra=None):
        self.send_response(code); self.send_header("Content-Type",ctype); self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store, no-cache, must-revalidate, max-age=0"); self.send_header("Pragma","no-cache"); self.send_header("Expires","0"); self.send_header("X-TaskManager-Version",VERSION); self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self'; script-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        for k,v in (extra or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(data)
    def reply(self,value,code=200): self.send_bytes(json.dumps(value,ensure_ascii=False).encode(),code=code)
    def local(self):
        return self.headers.get("Host","") in (f"127.0.0.1:{self.server.server_port}",f"localhost:{self.server.server_port}")
    def authenticated(self):
        token=self.headers.get("X-TaskManager-Token","")
        return token.isascii() and hmac.compare_digest(token,self.server.access_token)
    def do_GET(self):
        if not self.local(): return self.reply({"error":"Invalid host"},403)
        u=urlsplit(self.path)
        try:
            if u.path.startswith("/api/") and not self.authenticated(): return self.reply({"error":"יש לפתוח את התוכנה מקיצור הדרך של חשבון המשתמש."},403)
            if u.path=="/api/version":
                return self.reply({"application":"TaskManager","version":VERSION})
            if u.path in ("/","/app.js","/style.css","/favicon.ico"):
                file,typ={"/":("index.html","text/html"),"/app.js":("app.js","application/javascript"),"/style.css":("style.css","text/css"),"/favicon.ico":("favicon.ico","image/x-icon")}[u.path]
                return self.send_bytes((BASE/file).read_bytes(),typ+"; charset=utf-8")
            if u.path=="/api/state":
                params=parse_qs(u.query)
                with LOCK,contextlib.closing(connect()) as c:
                    c.execute("BEGIN IMMEDIATE"); rollover(c)
                    sync_capture(c); result=read_state(c,params.get("day",[operating_day(c)])[0]); c.commit(); daily_backup()
                if params.get("work_visibility")==["1"]: result["work_visibility"]=read_work_visibility()
                return self.reply(result)
            if u.path=="/api/recovery":
                with LOCK,contextlib.closing(connect()) as c:
                    return self.reply({"items":recovery_list(c)})
            if u.path=="/api/upcoming":
                raw=parse_qs(u.query).get("category_id")
                category_id=int(raw[0]) if raw else None
                with LOCK,contextlib.closing(connect()) as c:
                    result=upcoming_tasks(c,category_id)
                return self.reply({"tasks":result})
            if u.path=="/api/task-history":
                i=int(parse_qs(u.query).get("id",["0"])[0])
                with LOCK,contextlib.closing(connect()) as c:
                    result=task_history(c,i)
                return self.reply(result)
            if u.path=="/api/backup":
                with LOCK,contextlib.closing(connect()) as c:
                    c.execute("BEGIN IMMEDIATE"); rollover(c); sync_capture(c); c.commit(); daily_backup()
                    with tempfile.TemporaryDirectory() as tmp:
                        p=Path(tmp)/"backup.sqlite3"; backup(p); data=p.read_bytes()
                return self.send_bytes(data,"application/octet-stream",extra={"Content-Disposition":f'attachment; filename="tasks-{today()}.sqlite3"'})
            return self.reply({"error":"Not found"},404)
        except (ValueError,TypeError) as e: return self.reply({"error":str(e)},400)
        except Exception as e:
            safe_log("GET error:",repr(e)); return self.reply({"error":"שגיאה בשרת. הנתונים לא נמחקו."},500)
    def do_POST(self):
        if not self.local() or not self.authenticated() or self.headers.get("Origin") not in (None,f"http://{self.headers.get('Host')}") or self.headers.get_content_type()!="application/json":
            return self.reply({"error":"Forbidden"},403)
        if self.headers.get("X-TaskManager-Version")!=VERSION:
            return self.reply({"error":"גרסת הדף אינה תואמת לשרת. יש לסגור כרטיסיות ישנות ולהפעיל את הגרסה החדשה."},409)
        if self.path=="/api/shutdown":
            STOP_EVENT.set(); SYNC_WAKE.set()
            with LOCK: self.reply({"stopping":True})
            return
        if STOP_EVENT.is_set(): return self.reply({"error":"התוכנה מתעדכנת או נסגרת. נסה שוב לאחר הפעלה."},503)
        if self.path not in ("/api/action","/api/sync","/api/update","/api/work-visibility"): return self.reply({"error":"Not found"},404)
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=23000000: raise ValueError("בקשה לא תקינה")
            p=json.loads(self.rfile.read(n))
            if not isinstance(p,dict): raise ValueError("בקשה לא תקינה")
            if self.path=="/api/sync": return self.reply(sync_request(p))
            if self.path=="/api/update": return self.reply(update_request(p))
            if self.path=="/api/work-visibility": return self.reply(save_work_visibility(p))
            with LOCK,contextlib.closing(connect()) as c:
                if STOP_EVENT.is_set(): return self.reply({"error":"התוכנה נסגרת. השינוי לא נשמר."},503)
                if sync.get(c,"joining"): raise ValueError("יש להמתין לסנכרון הראשוני לפני שינוי נתונים")
                if sync.get(c,"workspace") and p.get("sync_revision")!=sync.get(c,"revision",0): raise ValueError("הנתונים השתנו בעקבות סנכרון. יש לרענן את הדף ולנסות שוב.")
                c.execute("BEGIN IMMEDIATE"); rollover(c); sync_capture(c); c.commit()
                if p.get("action")=="purge_task" and not (p.get("from_journal") or p.get("from_work") or p.get("from_archive")):
                    raise ValueError("נדרש אישור למחיקה לצמיתות")
                daily_backup()
                if p.get("action")=="purge_task" and (p.get("from_journal") or p.get("from_work") or p.get("from_archive")):
                    if p.get("confirmed") is not True: raise ValueError("נדרש אישור למחיקה לצמיתות")
                    source="archive" if p.get("from_archive") else "journal" if p.get("from_journal") else "work"
                    backup(DATA/"backups"/(("before-"+source+"-delete-")+now().strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:8]+".sqlite3"))
                c.execute("BEGIN IMMEDIATE"); dispatch(c,p); sync_capture(c,p.get("action")=="extended_day"); result=read_state(c,operating_day(c) if p.get("action")=="extended_day" else p.get("view_day") or operating_day(c)); result["undo_id"]=(c.execute("SELECT MAX(id) FROM undo_log").fetchone()[0]); c.commit()
                try: daily_backup(force=True)
                except Exception as e:
                    safe_log("Backup error:",repr(e)); result["backup_warning"]="השינוי נשמר, אך הגיבוי האוטומטי נכשל. יש לבדוק את מקום האחסון וליצור גיבוי ידני."
            return self.reply(result)
        except ScheduleConflict as e: return self.reply({"error":str(e),"code":"schedule_conflict","options":e.options,"placement":e.placement},409)
        except SchedulePast as e: return self.reply({"error":str(e),"code":"schedule_past"},409)
        except CategoryInUse as e: return self.reply({"error":str(e),"code":"category_in_use","dates":e.days},409)
        except HistoryResetRequired as e: return self.reply({"error":str(e),"code":"history_reset_required"},409)
        except (ValueError,TypeError,KeyError,sqlite3.IntegrityError) as e: return self.reply({"error":str(e)},400)
        except Exception as e:
            safe_log("POST error:",repr(e)); return self.reply({"error":"שגיאה בשרת; הפעולה לא אושרה."},500)
    def log_message(self,*args): pass

@contextlib.contextmanager
def data_guard():
    DATA.mkdir(parents=True,exist_ok=True)
    with (DATA/"server.lock").open("a+b") as f:
        f.seek(0,2)
        if not f.tell(): f.write(b"0"); f.flush()
        f.seek(0)
        try:
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as e: raise RuntimeError("מסד הנתונים כבר בשימוש על ידי מופע אחר.") from e
        try: yield
        finally:
            f.seek(0)
            if os.name=="nt": msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            else: fcntl.flock(f,fcntl.LOCK_UN)
def publish_endpoint(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    try:
        with os.fdopen(os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"wb") as f:
            f.write(updates.jsonbytes(value))
        os.replace(tmp,path)
    finally: tmp.unlink(missing_ok=True)
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--port",type=int,default=0)
    ap.add_argument("--no-browser",action="store_true")
    ap.add_argument("--no-desktop",action="store_true")
    ap.add_argument("--restore",type=Path)
    args=ap.parse_args()
    with data_guard(): run_server(args)

def run_server(args):
    if args.restore:
        # Refuse a restore while any server is using the normal port.
        try:
            guard=ThreadingHTTPServer(("127.0.0.1",args.port),Handler)
        except OSError as e:
            raise RuntimeError("יש לסגור את התוכנה לפני שחזור גיבוי") from e
        try: restore(args.restore)
        finally: guard.server_close()
        safe_log("Restore complete")
        return
    STOP_EVENT.clear()
    # Reserve the port before accessing the database, so another copy cannot migrate it.
    try: srv=ThreadingHTTPServer(("127.0.0.1",args.port),Handler)
    except OSError as e: raise RuntimeError("כתובת התוכנה תפוסה. יש לסגור את הגרסה הקודמת.") from e
    worker=None
    srv.access_token=os.environ.get("TASK_MANAGER_ACCESS_TOKEN") or secrets.token_hex(32)
    endpoint=Path(os.environ.get("TASK_MANAGER_INSTALL_ROOT",str(DATA)))/"endpoint.json"
    try:
        init()
        with LOCK,contextlib.closing(connect()) as c:
            c.execute("BEGIN IMMEDIATE"); rollover(c); sync_capture(c); c.commit(); daily_backup()
        publish_endpoint(endpoint,{"port":srv.server_port,"token":srv.access_token})
        url=f"http://127.0.0.1:{srv.server_port}/"
        browser_url=url+"#access="+srv.access_token
        safe_log(f"Task Manager {VERSION}: {url} | Data: {DB}",flush=True)
        worker=threading.Thread(target=srv.serve_forever,daemon=True)
        worker.start()
        sync_thread=threading.Thread(target=sync_worker,daemon=True); sync_thread.start()
        if os.environ.get("TASK_MANAGER_INSTALL_ROOT"):
            threading.Thread(target=update_worker,daemon=True).start()
        if not args.no_browser: webbrowser.open(browser_url)
        if not args.no_desktop and os.environ.get("TASK_MANAGER_NO_UI")!="1":
            try:
                from reminders import run_desktop
                run_desktop(sys.modules[__name__])
            except Exception as e:
                globals()["REMINDER_STATUS"]="תזכורות שולחניות אינן זמינות: "+str(e)
                safe_log("Desktop reminders unavailable:",repr(e),flush=True)
                STOP_EVENT.wait()
        else:
            globals()["REMINDER_STATUS"]="תזכורות שולחניות כבויות במצב בדיקה"
            STOP_EVENT.wait()
    except KeyboardInterrupt: pass
    finally:
        if worker is not None:
            srv.shutdown()
            worker.join()
        srv.server_close()

if __name__=="__main__": main()
