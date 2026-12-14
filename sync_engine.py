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

FORMAT = 1  # existing workspace manifest
EVENT_FORMAT = 7  # hidden journal entries; old clients fail closed
DEFAULT_CATEGORIES = ["פרויקטים פתוחים","משימות לביצוע","טלפונים לביצוע"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_config(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_versions(id TEXT PRIMARY KEY,entity TEXT NOT NULL,parents TEXT NOT NULL,body TEXT NOT NULL,device TEXT NOT NULL,at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS sync_versions_entity ON sync_versions(entity);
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
    for r in c.execute("SELECT * FROM categories"):
        row=dict(r)
        if not row.get("diary"): row.pop("diary",None)
        out["category:"+str(r["id"])]=row
    tasks={r["id"]:{"task":dict(r),"daily":[],"meta":None,"future":None} for r in c.execute("SELECT * FROM tasks")}
    for bundle in tasks.values():
        for field in ("start_time","end_time","future_state","continuation_of"):
            if bundle["task"].get(field) is None: bundle["task"].pop(field,None)
    for r in c.execute("SELECT * FROM daily ORDER BY day,task_id"):
        row=dict(r)
        if not row.get("hidden"): row.pop("hidden",None)
        tasks[r["task_id"]]["daily"].append(row)
    for table,key in [("completion_meta","meta"),("completion_future","future")]:
        for r in c.execute("SELECT * FROM "+table): tasks[r["task_id"]][key]=dict(r)
    out.update({"task:"+str(i):v for i,v in tasks.items()})
    for k in ("near_hours","sound_high","sound_normal","sound_low"):
        r=c.execute("SELECT value FROM settings WHERE key=?",(k,)).fetchone()
        if k=="near_hours": out["setting:"+k]=r[0] if r else "24"
        elif r:
            s=c.execute("SELECT * FROM sounds WHERE id=?",(r[0],)).fetchone()
            if s: out["setting:"+k]={"id":s["id"],"name":s["name"],"data":base64.b64encode(s["data"]).decode("ascii")}
    for k in ("rollover_friday","rollover_saturday"):
        r=c.execute("SELECT value FROM settings WHERE key=?",(k,)).fetchone()
        if r: out["setting:"+k]=r[0]
    r=c.execute("SELECT value FROM settings WHERE key='sync_conflict_policy'").fetchone()
    if r: out["setting:sync_conflict_policy"]=r[0]
    return out
def heads(c,e):
    return list(c.execute("SELECT v.* FROM sync_heads h JOIN sync_versions v ON v.id=h.id WHERE h.entity=? ORDER BY v.id",(e,)))
def automatic_change(before, after):
    """Legacy rollover/refresh snapshots are not new user actions."""
    if not isinstance(before,dict) or not isinstance(after,dict) or "task" not in before or "task" not in after:
        return False
    x,y=before["task"],after["task"]
    if x["completed_at"] or x["deleted_at"] or y["completed_at"] or y["deleted_at"]: return False
    if y["planned"]<x["planned"]: return False
    if any(x.get(k)!=y.get(k) for k in set(x)|set(y) if k not in ("planned","pos")): return False
    if x["planned"]==y["planned"] and x["pos"]!=y["pos"]: return False
    if before["meta"]!=after["meta"] or before["future"]!=after["future"]: return False
    old={r["day"]:r for r in before["daily"]}; new={r["day"]:r for r in after["daily"]}
    for day in old.keys()-new.keys():
        r=old[day]
        if not (r["priority"]=="waiting" and r["status"]=="pending" and r["event_at"] is None and day<y["planned"]):
            return False
    for day,r in new.items():
        if day in old:
            if (r["status"],r["event_at"],r.get("hidden",0))!=(old[day]["status"],old[day]["event_at"],old[day].get("hidden",0)): return False
        elif r["status"]!="pending" or r["event_at"] is not None: return False
    return True


# A merge is a view of immutable revisions, not a new user edit.  Keep the
# original causal provenance even when a third, delayed branch arrives later.
def _synthetic(r):
    return r["device"].startswith(("auto-resolution:", "field-merge:"))

def _order(r):
    return (dt.datetime.fromisoformat(r["at"]).astimezone(dt.timezone.utc), r["id"])

def _policy(c):
    r=c.execute("SELECT value FROM settings WHERE key='sync_conflict_policy'").fetchone()
    return r[0] if r and r[0] in ("latest","earliest") else "latest"

def _flatten(entity, body):
    if body is None: return {}
    if entity.startswith("task:"):
        t=body["task"]
        special={"planned","completed_at","deleted_at","reminder_at","reminder_token","category_id","pos","start_time","end_time","future_state"}
        fields={("field",k):v for k,v in t.items() if k not in special}
        fields[("location",)]=[t["category_id"],t["pos"],t.get("start_time"),t.get("end_time"),t["planned"] if t.get("start_time") is not None else None]
        fields[("reminder",)]=[t.get("reminder_at"),t.get("reminder_token")]
        fields[("planned",)]=t["planned"]
        fields[("terminal",)]=[t["completed_at"],t["deleted_at"],body.get("meta"),body.get("future"),t.get("future_state")]
        for r in body["daily"]:
            day=r["day"]
            fields[("day",day)]=[r["status"],r["event_at"]]
            fields[("journal",day,"hidden")]=r.get("hidden",0)
            for k,v in r.items():
                if k not in ("day","task_id","status","event_at","hidden"): fields[("journal",day,k)]=v
        return fields
    if entity.startswith("category:"): return {("field",k):v for k,v in body.items()}
    return {("value",):body}

_MISSING=object()

def _flow_key(k):
    return k[0] in ("planned","terminal","day")

def _inflate(entity, fields, c=None):
    fields={k:v for k,v in fields.items() if v is not _MISSING}
    if entity.startswith("category:"): return {k[1]:v for k,v in fields.items()}
    if not entity.startswith("task:"): return fields.get(("value",))
    t={k[1]:v for k,v in fields.items() if k[0]=="field"}
    t["category_id"],t["pos"],start,end,slot_day=fields[("location",)]
    if start is not None or end is not None: t["start_time"],t["end_time"]=start,end
    t["reminder_at"],t["reminder_token"]=fields[("reminder",)]
    t["planned"]=slot_day if slot_day is not None else fields[("planned",)]
    t["completed_at"],t["deleted_at"],meta,future,flag=fields[("terminal",)]
    if t["completed_at"] and flag: t["future_state"]=flag
    daily=[]
    for key,value in fields.items():
        if key[0]!="day": continue
        day=key[1]
        r={k[2]:v for k,v in fields.items() if k[0]=="journal" and k[1]==day}
        if not r.get("hidden"): r.pop("hidden",None)
        r.update(day=day,task_id=t["id"],status=value[0],event_at=value[1])
        daily.append(r)
    # Discard unattended waiting snapshots of ordinary tasks before the new
    # planned date, not diary records (including before a category conversion).
    diary_categories={}
    def historic_diary(r):
        k=r.get("category_id")
        if k is None or k==t["category_id"] or c is None: return False
        if k not in diary_categories:
            cat=c.execute("SELECT diary FROM categories WHERE id=?",(k,)).fetchone()
            if cat is not None: diary_categories[k]=bool(cat[0])
            else:
                old=c.execute("SELECT body FROM sync_versions WHERE entity=? AND body!='null' ORDER BY id DESC LIMIT 1",("category:"+str(k),)).fetchone()
                diary_categories[k]=bool(old and json.loads(old[0]).get("diary"))
        return diary_categories[k]
    daily=[r for r in daily if not (start is None and r.get("priority")=="waiting" and r["status"]=="pending"
                                    and r["event_at"] is None and r["day"]<t["planned"] and not historic_diary(r))]
    # Completion is one linked operation: preserve exactly one completion
    # record, and keep later journal entries only in the restoration stash.
    if t["completed_at"]:
        end=t["completed_at"][:10]
        saved={r["day"]:r for r in json.loads(future["payload"])} if future else {}
        for r in daily:
            if r["day"]>end: saved[r["day"]]=r
        daily=[r for r in daily if r["day"]<=end]
        if saved: future={"task_id":t["id"],"payload":json.dumps([saved[d] for d in sorted(saved)],ensure_ascii=False)}
        # A losing concurrent completion must not leave a second completed row.
        for r in daily:
            if r["status"]=="completed" and r["day"]!=end:
                r["status"]="pending"; r["event_at"]=None
        row=next((r for r in daily if r["day"]==end),None)
        if row is None: raise ValueError("רישום ההשלמה לא התקבל בשלמותו")
        row["status"]="completed"; row["event_at"]=t["completed_at"]
    else:
        # A losing terminal action must not survive as an archive row.
        for r in daily:
            if r["status"]=="completed":
                r["status"]="pending";r["event_at"]=None
        meta=future=None
    return {"task":t,"daily":sorted(daily,key=lambda r:r["day"]),"meta":meta,"future":future}

def merge_body(c,entity,h,policy):
    """Merge concurrent field edits using a causal DAG, not arrival order.

    A causal successor always supersedes its own previous value. Only
    independent branches compete by the chosen timestamp rule. Rollover is
    lower priority than real edits; a hard deletion competes with any actual
    edit of that entity, never with an automatic snapshot. Synthetic merges
    are transparent, so they cannot acquire an artificial timestamp.
    """
    if len(h)==1 and not _synthetic(h[0]): return json.loads(h[0]["body"])
    by_id={r["id"]:r for r in c.execute("SELECT * FROM sync_versions WHERE entity=?",(entity,))}
    # Iterative topological traversal, limited to ancestors of current heads.
    order=[]; seen=set(); pending=[(r["id"],False) for r in reversed(h)]
    while pending:
        i,done=pending.pop()
        if i in seen: continue
        if done:
            seen.add(i);order.append(i);continue
        pending.append((i,True))
        pending.extend((p,False) for p in reversed(json.loads(by_id[i]["parents"])) if p not in seen)
    ancestors={};bits={};flat={};body={};events=[]
    for n,i in enumerate(order):
        r=by_id[i]; parents=json.loads(r["parents"])
        bits[i]=1<<n; mask=0
        for p in parents: mask|=ancestors[p]|bits[p]
        ancestors[i]=mask
        b=json.loads(r["body"]);body[i]=b; f=_flatten(entity,b);flat[i]=f
        if _synthetic(r): continue
        # Explicit historical manual resolution is an actual decision and
        # supersedes all of its parents, even if it matches one of them.
        before=body[parents[0]] if len(parents)==1 else None
        previous=flat[parents[0]] if len(parents)==1 else {}
        keys=set(f)|set(previous)
        if len(parents)>1:
            for p in parents: keys.update(flat[p])
        changes={k:f.get(k,_MISSING) for k in keys if len(parents)>1 or f.get(k,_MISSING)!=previous.get(k,_MISSING)}
        auto=bool(len(parents)==1 and (r["device"].endswith(":automatic") or
                  (not r["device"].endswith(":user") and automatic_change(before,b))))
        # A hard purge is not an edit of every field: retain previous values
        # for a concurrent edit that wins the existence conflict.
        if b is None: changes={}
        existence=(b is not None) if not auto and (changes or b is None or not parents or before is None) else None
        if changes or existence is not None: events.append((i,changes,auto,existence))
    def precedes(a,b): return bool(bits[a]&ancestors[b])
    def concurrent(a,b): return a!=b and not precedes(a,b) and not precedes(b,a)
    def front(values):
        result=[]
        for i,v,auto in values:
            result=[x for x in result if not precedes(x[0],i)]
            # All events are topologically ordered.
            result.append((i,v,auto))
        return result
    def pick(values,force_latest=False,key=None):
        all_values=values
        values=front(values)
        if key in (("planned",),("location",)) and len(values)>1:
            def origin(item):
                i,_,auto=item
                if not auto: return i
                before=front([x for x in all_values if not x[2] and precedes(x[0],i)])
                fn=max if policy=="latest" else min
                return fn(before,key=lambda x:_order(by_id[x[0]]))[0] if before else None
            candidates=[(v,origin(v)) for v in values]
            candidates=[(v,o) for v,o in candidates if not any(
                other is not None and (o is None or precedes(o,other))
                for _,other in candidates)]
            if candidates and any(o is not None for _,o in candidates):
                fn=max if policy=="latest" else min
                chosen=fn((o for _,o in candidates if o is not None),key=lambda o:_order(by_id[o]))
                same=[v for v,o in candidates if o==chosen]
                return max(same,key=lambda x:(x[1] if key==("planned",) and isinstance(x[1],str) else "",_order(by_id[x[0]])))
        human=[x for x in values if not x[2]]
        if human: values=human
        # Automatic changes always prefer the newest, not the first
        # background snapshot. For policy itself, always prefer latest.
        fn=max if force_latest or not human or policy=="latest" else min
        return fn(values,key=lambda x:_order(by_id[x[0]]))
    existence=[(i,ex,auto) for i,_,auto,ex in events if ex is not None]
    if not existence or not pick(existence)[1]: return None
    existence_front=front(existence)
    actual_tips={i for i,alive,_ in existence_front if alive}
    # Treat scheduling/terminal transitions and their journal effects as
    # linked changes when they really conflict. Ordinary edits of different
    # journal days are independent. Fields such as title/deadline/priority
    # are never discarded by a losing workflow action.
    flow=[(i,{k:v for k,v in ch.items() if _flow_key(k)},auto)
          for i,ch,auto,_ in events if any(_flow_key(k) for k in ch)]
    human_flow=[(i,ch) for i,ch,a in flow if not a]
    structural=lambda ch: ("planned",) in ch or ("terminal",) in ch
    def flow_conflict(a,b):
        if not (structural(a) or structural(b)): return False
        if any(a[k]!=b[k] for k in a.keys()&b.keys()): return True
        for structural_patch,other in ((a,b),(b,a)):
            term=structural_patch.get(("terminal",))
            if term is not None and term is not _MISSING and (term[0] or term[1]):
                cutoff=(term[0] or term[1])[:10]
                if any(k[0]=="day" and k[1]>=cutoff for k in other): return True
            # Explicit schedule and another treatment in the skipped interval
            # are incompatible; an earlier journal date remains independent.
            day=structural_patch.get(("planned",))
            if isinstance(day,str) and any(k[0]=="day" and k[1]<day and k in structural_patch for k in other):
                return True
        return False
    # Consider only events still represented in at least one causal field
    # frontier; a subsequent explicit edit of all their effects supersedes them.
    flow_keys={}
    for i,ch in human_flow:
        for k,v in ch.items(): flow_keys.setdefault(k,[]).append((i,v,False))
    active_flow={i for vals in flow_keys.values() for i,_,_ in front(vals)}
    contenders=[(i,ch) for i,ch in human_flow if i in active_flow]
    contenders.sort(key=lambda x:_order(by_id[x[0]]),reverse=policy=="latest")
    accepted=[]; rejected=set()
    # A regular removal (not just a permanent purge) conflicts with a
    # concurrent human edit of the same task, even of an unrelated field.
    # Compare actual causal tips, not an automatic refresh or export time.
    for i,ch in contenders:
        term=ch.get(("terminal",))
        if i not in actual_tips or not isinstance(term,list) or not term[1]: continue
        rivals=[j for j in actual_tips if concurrent(i,j)]
        if rivals:
            fn=max if policy=="latest" else min
            chosen=fn([i]+rivals,key=lambda j:_order(by_id[j]))
            if chosen!=i: rejected.add(i)
    for i,ch in contenders:
        if i in rejected: continue
        if any(concurrent(i,j) and flow_conflict(ch,other) for j,other in accepted):
            rejected.add(i)
        else: accepted.append((i,ch))
    registers={}
    for i,ch,auto,_ in events:
        for k,v in ch.items():
            if i in rejected and _flow_key(k): continue
            if auto and _flow_key(k) and any(precedes(j,i) and structural(chj)
                    and not any(precedes(j,a) and precedes(a,i) and structural(cha) for a,cha in accepted)
                    for j,chj in contenders if j in rejected):
                continue
            # A row's metadata must remain recoverable if the competing
            # removal of that row loses; existence is tracked separately.
            if k[0]=="journal" and v is _MISSING: continue
            registers.setdefault(k,[]).append((i,v,auto))
    fields={k:pick(vals,force_latest=entity=="setting:sync_conflict_policy",key=k)[1] for k,vals in registers.items()}
    # A concurrent edit of free-form notes must not erase the original
    # diary hours when the selected location is a relocation. A subsequent
    # (causal) user edit of those notes is intentionally respected.
    if entity.startswith("task:"):
        loc=("location",); notes=("field","notes")
        if loc in registers and notes in registers:
            li,lv,_=pick(registers[loc],key=loc)
            ni,nv,_=pick(registers[notes],key=notes)
            if by_id[li]["device"].startswith("diary-relocation:") and concurrent(li,ni) and isinstance(nv,str):
                marker="שעות יומן מקוריות: "
                chosen=body[li]["task"]["notes"]
                line=next((line for line in reversed(chosen.splitlines()) if line.startswith(marker)),None)
                if line and line not in nv.splitlines():
                    fields[notes]=nv+("\n" if nv else "")+line
    # A winning explicit postponement/reset or terminal transition suppresses
    # pending rows introduced by a concurrent background rollover.
    if entity.startswith("task:"):
        human_struct=[(i,ch) for i,ch in accepted if structural(ch)]
        for k,vals in registers.items():
            if k[0]!="day" or fields[k] is _MISSING or fields[k][0]!="pending": continue
            i,_,auto=pick(vals)
            if not auto: continue
            for j,ch in human_struct:
                if not concurrent(i,j): continue
                dest=ch.get(("planned",))
                if isinstance(dest,str) and k[1]<dest and k not in flat[j]:
                    fields[k]=_MISSING;break
    return _inflate(entity,fields,c)

def winner(c,h):
    # Only used to display/select a snapshot when old unresolved data is
    # encountered before the next reconciliation.
    return max(h,key=_order) if h else None

def conflicts(c):
    return []

def unresolved(c):
    return c.execute("SELECT 1 FROM sync_heads GROUP BY entity HAVING COUNT(*)>1 LIMIT 1").fetchone() is not None

def reconcile(c):
    entities=[r[0] for r in c.execute("SELECT entity FROM sync_heads GROUP BY entity HAVING COUNT(*)>1 ORDER BY entity")]
    # The shared policy must be resolved before other entities. Its own
    # concurrent edits always use latest, avoiding self-referential rules.
    pe="setting:sync_conflict_policy"
    ph=heads(c,pe)
    policy=merge_body(c,pe,ph,"latest") if ph else _policy(c)
    if policy not in ("latest","earliest"): policy="latest"
    merged=[]
    for entity in entities:
        h=heads(c,entity)
        b=merge_body(c,entity,h,"latest" if entity==pe else policy)
        parents=sorted(r["id"] for r in h)
        identity=dump(["field-merge-v1",entity,parents,policy if entity!=pe else "latest",b])
        v=dict(id=hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32],entity=entity,
               parents=parents,body=b,device="field-merge:v1",at=max(h,key=_order)["at"])
        assert add_version(c,v)
        merged.append(v)
    queue(c,merged)
    return len(merged)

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
def new_version(c,e,b,parents,automatic=None):
    v=dict(id=uuid.uuid4().hex,entity=e,body=b,parents=sorted(parents),device=get(c,"device")+(":automatic" if automatic is True else ":user" if automatic is False else ""),at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds"))
    assert add_version(c,v)
    return v
def queue(c,vs):
    if not vs: return
    i=uuid.uuid4().hex
    packet=dict(format=EVENT_FORMAT,workspace=get(c,"workspace"),id=i,versions=vs)
    c.execute("INSERT INTO sync_outbox(id,body) VALUES (?,?)",(i,dump(packet)))
def set_shadow(c,rec):
    c.execute("DELETE FROM sync_shadow")
    c.executemany("INSERT INTO sync_shadow VALUES (?,?)",[(k,dump(v)) for k,v in rec.items()])
def capture(c,automatic=None):
    cur=records(c); old={r[0]:r[1] for r in c.execute("SELECT * FROM sync_shadow")}
    versions=[]
    for e in sorted(set(cur)|set(old)):
        b=cur.get(e)
        if dump(b)==old.get(e,"null"): continue
        h=heads(c,e)
        # When a conflict is open, editing the visible version does not discard alternatives.
        parents=[r["id"] for r in h if r["body"]==old.get(e,"null")] if h else []
        if h and not parents: parents=[winner(c,h)["id"]]
        # Do not classify creation/deletion or non-rollover changes as automatic.
        auto=automatic
        if auto is True and not automatic_change(json.loads(old.get(e,"null")),b): auto=False
        if auto is True and len(parents)>1:
            parents=[winner(c,[r for r in h if r["id"] in parents])["id"]]
        versions.append(new_version(c,e,b,parents,auto))
    queue(c,versions)
    if versions: set_shadow(c,cur)
    return len(versions)
def insert(c,table,r):
    cols=list(r)
    # Validate against actual schema before using names in SQL.
    allowed={x[1] for x in c.execute("PRAGMA table_info("+table+")")}
    if not set(cols)<=allowed: raise ValueError("שדות סנכרון לא מוכרים")
    c.execute("INSERT INTO "+table+"("+",".join(cols)+") VALUES ("+",".join("?" for _ in cols)+")", [r[k] for k in cols])
def _schedule_key(body):
    if not isinstance(body,dict) or not isinstance(body.get("task"),dict): return None
    t=body["task"]
    return (t["category_id"],t["planned"],t.get("start_time"),t.get("end_time"))

def schedule_order(c,entity,current):
    """Timestamp of the user operation defining the current diary slot, not a
    later note/status edit, export, or synthetic merge."""
    revisions={r["id"]:r for r in c.execute("SELECT * FROM sync_versions WHERE entity=?",(entity,))}
    reachable=set()
    todo=[r["id"] for r in heads(c,entity)]
    while todo:
        i=todo.pop()
        if i in reachable: continue
        reachable.add(i)
        todo.extend(json.loads(revisions[i]["parents"]))
    target=_schedule_key(current)
    exact=[]; parts=[]
    for i in reachable:
        r=revisions[i]
        if _synthetic(r) or r["device"].endswith(":automatic"): continue
        key=_schedule_key(json.loads(r["body"]))
        if key is None: continue
        parents=[_schedule_key(json.loads(revisions[p]["body"])) for p in json.loads(r["parents"])]
        if parents and all(p==key for p in parents): continue
        if key==target: exact.append(r)
        # A slot assembled by field merge may have no single matching ancestor.
        if any(key[j]==target[j] and (not parents or any(p is None or p[j]!=key[j] for p in parents)) for j in range(4)):
            parts.append(r)
    candidates=exact or parts or heads(c,entity)
    return _order(max(candidates,key=_order))

def _relocation_version(c,entity,body):
    """Make a durable, repeatable operation rather than a local-only move."""
    h=heads(c,entity)
    parents=sorted(r["id"] for r in h)
    at=max(h,key=_order)["at"] if h else "1970-01-01T00:00:00+00:00"
    identity=dump(["diary-relocation-v1",entity,parents,body])
    v=dict(id=hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32],
           entity=entity,parents=parents,body=body,device="diary-relocation:v1",at=at)
    assert add_version(c,v)
    return v

def diary_interval(day, start, end):
    import re
    if not all(isinstance(v,str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",v) for v in (start,end)) or start==end:
        raise ValueError("יש להזין שעות התחלה וסיום שונות ותקינות.")
    def minutes(t):
        h,m=map(int,t.split(":")); return h*60+m
    base=dt.date.fromisoformat(day).toordinal()*1440
    a,b=base+minutes(start),base+minutes(end)
    return a,b+(1440 if b<a else 0)

def diary_clock(value):
    day,minute=divmod(value,1440)
    return dt.date.fromordinal(day).isoformat(),f"{minute//60:02d}:{minute%60:02d}"

def diary_slot(a,b):
    day,start=diary_clock(a)
    end_day,end=diary_clock(b)
    return day,start,end,end_day

def resolve_diary_overlaps(c):
    """Keep the preferred slots; move all overlapping losers into ordinary
    categories without deleting tasks, their histories, or existing notes."""
    groups={}
    for r in c.execute("""SELECT t.*,k.diary FROM tasks t JOIN categories k ON k.id=t.category_id
              WHERE k.diary=1 OR t.start_time IS NOT NULL OR t.end_time IS NOT NULL
              ORDER BY t.category_id,t.planned,t.start_time,t.id"""):
        if not r["diary"]: raise ValueError("התקבלו שעות יומן לא תקינות בסנכרון.")
        a,b=diary_interval(r["planned"],r["start_time"],r["end_time"])
        if not r["deleted_at"]: groups.setdefault(r["category_id"],[]).append((a,b,dict(r)))
    losers=[]
    for key,group in sorted(groups.items()):
        if len(group)<2: continue
        if all(a[1]<=b[0] for a,b in zip(group,group[1:])): continue
        ordered=sorted(group,key=lambda x:schedule_order(c,"task:"+str(x[2]["id"]),{"task":x[2]}),reverse=_policy(c)=="latest")
        accepted=[]
        for a,b,r in ordered:
            if any(a<y and b>x for x,y,_ in accepted):
                losers.append(r)
            else: accepted.append((a,b,r))
    if not losers: return
    cats=[dict(r) for r in c.execute("SELECT * FROM categories WHERE deleted=0 ORDER BY pos,id")]
    ordinary=[r for r in cats if not r["diary"]]
    versions=[]
    if not ordinary:
        # A shared deterministic ID prevents two devices from creating duplicate
        # backup categories for the same workspace.
        seed=dump(["diary-backup-v1",get(c,"workspace")])
        ident=2**52+int(hashlib.sha256(seed.encode()).hexdigest()[:13],16)
        entity="category:"+str(ident)
        old=c.execute("SELECT * FROM categories WHERE id=?",(ident,)).fetchone()
        if old and old["diary"]: raise ValueError("מזהה קטגוריית הגיבוי תפוס")
        if old:
            c.execute("UPDATE categories SET deleted=0 WHERE id=?",(ident,))
        else:
            c.execute("INSERT INTO categories(id,name,pos,deleted,diary) VALUES (?,?,?,0,0)",
                      (ident,"קטגורית גיבוי",max((r["pos"] for r in cats),default=-1)+1))
        k=dict(c.execute("SELECT * FROM categories WHERE id=?",(ident,)).fetchone())
        k.pop("diary",None)
        versions.append(_relocation_version(c,entity,k))
        ordinary=[k]
    by_id={r["id"]:r for r in cats}
    # Stable ordering for multiple relocated tasks in a single materialization.
    for r in sorted(losers,key=lambda r:(r["category_id"],r["planned"],r["start_time"],r["id"])):
        source=by_id.get(r["category_id"]) or dict(c.execute("SELECT * FROM categories WHERE id=?",(r["category_id"],)).fetchone())
        source_key=(source["pos"],source["id"])
        preceding=[k for k in ordinary if (k["pos"],k["id"])<source_key]
        if preceding:
            dest=preceding[-1]; aggregate="MAX"; default=-1; delta=1
        else:
            dest=ordinary[0]; aggregate="MIN"; default=1; delta=-1
        pos=c.execute(f"""SELECT COALESCE({aggregate}(pos),?) FROM tasks WHERE category_id=? AND planned=? AND completed_at IS NULL AND deleted_at IS NULL""",
                      (default,dest["id"],r["planned"])).fetchone()[0]+delta
        text=f"שעות יומן מקוריות: {r['start_time']}–{r['end_time']}" + (" (עד למחרת)" if r["end_time"]<r["start_time"] else "")
        notes=r["notes"]+("\n" if r["notes"] else "")+text
        c.execute("UPDATE tasks SET category_id=?,pos=?,start_time=NULL,end_time=NULL,notes=? WHERE id=?",
                  (dest["id"],pos,notes,r["id"]))
        c.execute("UPDATE daily SET category_id=?,category_name=?,category_pos=?,pos=? WHERE task_id=?",
                  (dest["id"],dest["name"],dest["pos"],pos,r["id"]))
        saved=c.execute("SELECT payload FROM completion_future WHERE task_id=?",(r["id"],)).fetchone()
        if saved:
            history=json.loads(saved[0])
            for row in history: row.update(category_id=dest["id"],category_name=dest["name"],category_pos=dest["pos"],pos=pos)
            c.execute("UPDATE completion_future SET payload=? WHERE task_id=?",(json.dumps(history,ensure_ascii=False),r["id"]))
        # The original immutable slot remains in the version history. Store the
        # conversion itself as a version so later syncs cannot silently undo it.
        body={"task":dict(c.execute("SELECT * FROM tasks WHERE id=?",(r["id"],)).fetchone()),
              "daily":[dict(d) for d in c.execute("SELECT * FROM daily WHERE task_id=? ORDER BY day",(r["id"],))],
              "meta":None,"future":None}
        for field in ("start_time","end_time","future_state","continuation_of"):
            if body["task"].get(field) is None: body["task"].pop(field,None)
        for table,key in (("completion_meta","meta"),("completion_future","future")):
            v=c.execute("SELECT * FROM "+table+" WHERE task_id=?",(r["id"],)).fetchone()
            if v: body[key]=dict(v)
        versions.append(_relocation_version(c,"task:"+str(r["id"]),body))
    queue(c,versions)
    put(c,"relocation_pending",sorted(set(get(c,"relocation_pending",[]))|{r["id"] for r in losers}))

def materialize(c):
    """Apply complete selected task bundles atomically; no mixed completion history."""
    selected={}
    for (e,) in c.execute("SELECT DISTINCT entity FROM sync_heads").fetchall():
        selected[e]=json.loads(winner(c,heads(c,e))["body"])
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
        if not t["completed_at"] and not t["deleted_at"] and cats[k]["deleted"] and (not cats[k].get("diary") or t["planned"]>=dt.date.today().isoformat()):
            cats[k]=dict(cats[k],deleted=0)
    # Category snapshots can be replaced without violating foreign keys.
    for i,v in cats.items():
        if v is None: continue
        if v["id"]!=i: raise ValueError("מזהה קטגוריה לא תקין")
        if cur.get("category:"+str(i))==v: continue
        c.execute("INSERT INTO categories(id,name,pos,deleted,diary) VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,pos=excluded.pos,deleted=excluded.deleted,diary=excluded.diary",(i,v["name"],v["pos"],v["deleted"],v.get("diary",0)))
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
        elif k in ("rollover_friday","rollover_saturday"):
            if v is None: c.execute("DELETE FROM settings WHERE key=?",(k,))
            elif v in ("0","1"): c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(k,v))
            else: raise ValueError("הגדרת ימי עבודה לא תקינה")
        elif k=="sync_conflict_policy":
            if v not in ("latest","earliest"): raise ValueError("העדפת סנכרון לא תקינה")
            c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(k,v))
        elif k in ("sound_high","sound_normal","sound_low"):
            if v is None: c.execute("DELETE FROM settings WHERE key=?",(k,))
            else:
                raw=base64.b64decode(v["data"],validate=True)
                if len(raw)>5*1024*1024 or hashlib.sha256(raw).hexdigest()!=v["id"]: raise ValueError("צליל לא תקין")
                c.execute("INSERT OR IGNORE INTO sounds VALUES (?,?,?)",(v["id"],v["name"],raw))
                c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(k,v["id"]))
        else: raise ValueError("הגדרה לא מוכרת")
    # Explicit rescheduling removes superseded rows at the source. A past
    # pending classification can now be an intentional journal edit. Future
    # pending rows on a diary moved back are not scheduled appointments.
    c.execute("""DELETE FROM daily WHERE status='pending' AND event_at IS NULL AND EXISTS
        (SELECT 1 FROM tasks t JOIN categories k ON k.id=t.category_id
         WHERE t.id=daily.task_id AND k.diary=1 AND t.planned<daily.day)""")
    resolve_diary_overlaps(c)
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
    policy=p.get("conflict_policy")
    if policy is not None and policy not in ("latest","earliest"): raise ValueError("העדפת סנכרון לא תקינה")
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
        if policy is not None and policy!="latest":
            c.execute("INSERT OR REPLACE INTO settings VALUES ('sync_conflict_policy',?)",(policy,))
        capture(c)
    elif mode=="join":
        d=manifest(path); workspace=d["workspace"]
        if c.execute("SELECT 1 FROM tasks LIMIT 1").fetchone(): raise ValueError("במחשב זה קיימות משימות. אין להצטרף לפני גיבוי והכנת מסד ריק.")
        existing=[r[0] for r in c.execute("SELECT name FROM categories ORDER BY id")]
        if existing not in ([],DEFAULT_CATEGORIES,DEFAULT_CATEGORIES+["הוצאות קבלות"]): raise ValueError("במחשב זה קיימות קטגוריות מותאמות. יש להכין מסד ריק לאחר גיבוי.")
        c.execute("DELETE FROM undo_log"); c.execute("DELETE FROM categories")
        c.execute("DELETE FROM settings WHERE key IN ('sound_high','sound_normal','sound_low','rollover_friday','rollover_saturday')")
        put(c,"workspace",workspace)
        set_shadow(c,records(c))
        # Ignore default near-hours until seed has arrived. Block editing until successful first join.
        put(c,"joining",True)
    else: raise ValueError("מצב סנכרון לא תקין")
    # Joining inherits the existing workspace policy. Only a device already
    # in the workspace can explicitly change it.
    if get(c,"workspace") and not get(c,"joining") and policy is not None and policy!=_policy(c):
        c.execute("INSERT OR REPLACE INTO settings VALUES ('sync_conflict_policy',?)",(policy,))
        capture(c,False)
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
        if packet["workspace"]!=marker["workspace"] or packet["format"] not in (FORMAT,2,3,4,5,6,EVENT_FORMAT) or packet["id"]!=i: raise ValueError("קובץ סנכרון אינו שייך לסביבה")
        packets.append((i,hashlib.sha256(raw).hexdigest(),packet["versions"]))
    if marker["seed"] not in known and not any(i==marker["seed"] for i,_,_ in packets):
        raise ValueError("נתוני הפתיחה טרם הגיעו לתיקייה; יש להמתין לסנכרון הקבצים")
    return packets
def ingest_packets(c,packets):
    todo=[v for _,_,vs in packets for v in vs]
    # Also notify a device receiving a relocation already resolved elsewhere.
    # Ignore previously received versions and historical imports on initial join.
    incoming=set()
    if not get(c,"joining"):
        for v in todo:
            if v["entity"].startswith("task:") and v["device"].startswith("diary-relocation:") and not c.execute("SELECT 1 FROM sync_versions WHERE id=?",(v["id"],)).fetchone():
                ident=int(v["entity"].split(":")[1])
                r=c.execute("SELECT start_time FROM tasks WHERE id=?",(ident,)).fetchone()
                if not r or r[0] is not None: incoming.add(ident)
    while todo:
        rest=[v for v in todo if not add_version(c,v)]
        if len(rest)==len(todo): raise ValueError("ממתין לקבצי סנכרון קודמים שטרם הגיעו")
        todo=rest
    c.executemany("INSERT INTO sync_files VALUES (?,?)",[(i,d) for i,d,_ in packets])
    reconciled=reconcile(c)
    changed=materialize(c) if packets or reconciled or get(c,"joining") else False
    if incoming:
        moved={i for i in incoming if c.execute("SELECT 1 FROM tasks WHERE id=? AND start_time IS NULL",(i,)).fetchone()}
        if moved: put(c,"relocation_pending",sorted(set(get(c,"relocation_pending",[]))|moved))
    put(c,"joining",False)
    return changed
def status(c):
    return dict(conflict_policy=_policy(c),enabled=get(c,"enabled",False),workspace=bool(get(c,"workspace")),joining=get(c,"joining",False),path=get(c,"path",""),interval=get(c,"interval",5),startup=get(c,"startup",True),last=get(c,"last"),relocation_notice=get(c,"relocation_notice"),error=get(c,"error",""),revision=get(c,"revision",0),conflicts=conflicts(c),pending=c.execute("SELECT COUNT(*) FROM sync_outbox WHERE sent=0").fetchone()[0])
def resolve(c,e,choice,expected):
    h=heads(c,e)
    if sorted(expected)!=sorted(r["id"] for r in h): raise ValueError("ההתנגשות השתנתה; יש לרענן")
    if len({r["body"] for r in h})<2: raise ValueError("אין התנגשות פתוחה")
    v=next((r for r in h if r["id"]==choice),None)
    if v is None: raise ValueError("גרסה לא קיימת")
    capture(c)
    h=heads(c,e)
    if sorted(expected)!=sorted(r["id"] for r in h): raise ValueError("המשימה השתנתה מקומית; סנכרן שוב לפני הכרעה")
    queue(c,[new_version(c,e,json.loads(v["body"]),[r["id"] for r in h],False)])
    materialize(c)
