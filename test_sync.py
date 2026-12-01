"""Integration tests for local sync (temporary databases only)."""
import contextlib
import tempfile
from pathlib import Path
import shutil
import server as api
import sync_engine as eng

def test():
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared"; share.mkdir()
        def select(n):
            api.DATA=base/n; api.DB=api.DATA/"tasks.sqlite3"
        def use(n):
            select(n); api.init()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c: return [dict(r) for r in c.execute(sql,args)]
        def st():
            with contextlib.closing(api.connect()) as c: return eng.status(c)
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c)
        def add(title):
            act("task_add",title=title,category_id=1,planned=api.today(),priority="normal",notes="",deadline=None,reminder_at=None)
            return q("SELECT id FROM tasks WHERE title=?",(title,))[0]["id"]
        def edit(i,title):
            act("task_edit",id=i,title=title,category_id=1,planned=api.today(),priority="normal",notes="",deadline=None,reminder_at=None)
        def cfg(mode,path=None):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(path or share),interval=60,startup=True,mode="auto",allow_create=(mode=="create")))
            assert not x["error"],x
            return x
        def sync():
            x=api.sync_request({"op":"now"});assert not x["error"],x;return x
        def resolve(c,title):
            choice=next(v["id"] for v in c["options"] if v["title"].startswith(title))
            x=api.sync_request(dict(op="resolve",entity=c["entity"],choice=choice,expected=[v["id"] for v in c["options"]]))
            assert not x["error"] and not x["conflicts"],x
        use("a"); orig=add("existing");cfg("create")
        use("b");cfg("join");assert q("SELECT id FROM tasks")==[{"id":orig}]
        b=add("B");select("a");a=add("A");assert a!=b;sync()
        select("b");sync();select("a");sync()
        assert {r["title"] for r in q("SELECT title FROM tasks")}=={"existing","A","B"}
        edit(orig,"A edit");select("b");edit(orig,"B edit");sync();select("a");x=sync()
        assert len(x["conflicts"])==1;resolve(x["conflicts"][0],"A edit")
        select("b");assert not sync()["conflicts"];assert q("SELECT title FROM tasks WHERE id=?",(orig,))[0]["title"]=="A edit"
        share.rename(base/"offline");b2=add("offline B");x=api.sync_request({"op":"now"});assert x["error"] and x["pending"]
        use("b");assert st()["pending"];(base/"offline").rename(share);sync();select("a");sync()
        assert q("SELECT title FROM tasks WHERE id=?",(b2,))[0]["title"]=="offline B"
        act("complete",id=orig);sync();select("b");sync();assert q("SELECT completed_at FROM tasks WHERE id=?",(orig,))[0]["completed_at"]
        select("a");act("undo");sync();select("b");sync();assert q("SELECT completed_at FROM tasks WHERE id=?",(orig,))[0]["completed_at"] is None
        act("purge_task",id=orig);select("a");edit(orig,"other edit");sync();select("b");x=sync()
        assert not q("SELECT * FROM tasks WHERE id=?",(orig,)) and len(x["conflicts"])==1
        select("a");x=sync();assert not q("SELECT * FROM tasks WHERE id=?",(orig,))
        resolve(x["conflicts"][0],"מחיקה לצמיתות");select("b");assert not sync()["conflicts"]
        api.sync_request({"op":"configure","enabled":False});edit(b2,"changed while disabled");assert st()["pending"]
        cfg("join");select("a");sync();assert q("SELECT title FROM tasks WHERE id=?",(b2,))[0]["title"]=="changed while disabled"
        # Simulate separate local cloud folders, with a delayed dependency file.
        remote=base/"remote";shutil.copytree(share,remote)
        use("c");cfg("join",remote)
        select("a");new=add("delayed first");sync();edit(new,"delayed second");sync()
        additions=[p for p in share.glob("tm-event-*.json") if not (remote/p.name).exists()]
        import json
        second=next(p for p in additions if any(v["body"] and v["entity"]=="task:"+str(new) and v["body"]["task"]["title"]=="delayed second" for v in json.loads(p.read_text(encoding="utf-8"))["versions"]))
        shutil.copy2(second,remote/second.name);select("c")
        x=api.sync_request({"op":"now"});assert x["error"];assert not q("SELECT * FROM tasks WHERE id=?",(new,))
        for p in additions: shutil.copy2(p,remote/p.name)
        sync();assert q("SELECT title FROM tasks WHERE id=?",(new,))[0]["title"]=="delayed second"
        for n in ("a","b","c"):
            select(n);assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}];assert not q("PRAGMA foreign_key_check")
    print("PASS: bootstrap, concurrent inserts, conflicts, resolution, offline persistence, completion/undo, purge, disable/re-enable, delayed files, integrity.")

def test_scheduled_treatment():
    """ALT + treatment: no intermediate journal rows, safe undo and sync."""
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared"; share.mkdir()
        d0=dt.date(2030,1,10)
        clock=[d0]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30))
        def day(n): return (d0+dt.timedelta(days=n)).isoformat()
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";api.init()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c:
                return [dict(r) for r in c.execute(sql,args)]
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c)
        def advance(n):
            clock[0]=d0+dt.timedelta(days=n)
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c)
        def add(title):
            act("task_add",title=title,category_id=1,planned=api.today(),priority="high",notes="הערה",deadline=day(10)+"T18:00",reminder_at=day(9)+"T09:00")
            return q("SELECT id FROM tasks WHERE title=?",(title,))[0]["id"]
        def journal(i):
            return [(r["day"],r["status"]) for r in q("SELECT day,status FROM daily WHERE task_id=? ORDER BY day",(i,))]
        def planned(i):
            return q("SELECT planned FROM tasks WHERE id=?",(i,))[0]["planned"]
        def sync_now():
            x=api.sync_request({"op":"now"});assert not x["error"],x
        def configure(create):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
            assert not x["error"],x
        def reject(a,**kw):
            try: act(a,**kw)
            except ValueError: pass
            else: raise AssertionError("Invalid scheduled treatment accepted")
        try:
            use("a")
            i=add("postpone")
            configure(True)
            initial=q("SELECT * FROM tasks WHERE id=?",(i,))[0]
            reject("treated_schedule",id=i,day=day(0),source_day=day(0))
            reject("treated_schedule",id=i,day=day(3),source_day=day(-1))
            assert journal(i)==[(day(0),"pending")] and planned(i)==day(0)
            act("treated_schedule",id=i,day=day(3),source_day=day(0))
            assert journal(i)==[(day(0),"treated")] and planned(i)==day(3)
            now=q("SELECT * FROM tasks WHERE id=?",(i,))[0]
            assert all(now[k]==initial[k] for k in ("notes","priority","deadline","reminder_at","reminder_token"))
            act("undo")
            assert journal(i)==[(day(0),"pending")] and planned(i)==day(0)
            act("treated_schedule",id=i,day=day(3),source_day=day(0));sync_now()
            use("b");configure(False)
            assert journal(i)==[(day(0),"treated")] and planned(i)==day(3)
            advance(1);assert journal(i)==[(day(0),"treated")]
            advance(2);assert journal(i)==[(day(0),"treated")]
            advance(3);assert journal(i)==[(day(0),"treated"),(day(3),"pending")]
            advance(4);assert journal(i)==[(day(0),"treated"),(day(3),"pending"),(day(4),"pending")]
            # Retrospective action after rollover: remove pending gap rows.
            j=add("retro")
            advance(6)
            assert journal(j)==[(day(4),"pending"),(day(5),"pending"),(day(6),"pending")]
            act("extended_day",day=day(4))
            act("treated_schedule",id=j,day=day(8),source_day=day(4))
            assert journal(j)==[(day(4),"treated")] and planned(j)==day(8)
            act("undo")
            assert journal(j)==[(day(4),"pending"),(day(5),"pending"),(day(6),"pending")] and planned(j)==day(6)
            # Never erase genuine later treatment as a side effect of postponement.
            act("extended_day",day=None)
            act("treated",id=j)
            act("extended_day",day=day(4))
            reject("treated_schedule",id=j,day=day(8),source_day=day(4))
            assert journal(j)[-1]==(day(6),"treated") and planned(j)==day(6)
            act("extended_day",day=None)
            # Existing CTRL and ordinary treatment remain unchanged.
            k=add("ctrl")
            act("treated",id=k);assert journal(k)==[(day(6),"treated")] and planned(k)==day(6)
            act("untreated",id=k);assert journal(k)==[(day(6),"pending")]
            act("treated_next",id=k);assert journal(k)==[(day(6),"treated")] and planned(k)==day(7)
            assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}]
            assert not q("PRAGMA foreign_key_check")
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: scheduled treatment, validation, undo, sync, skipped days, retrospective safety, normal/Ctrl treatment.")


def test_duplicate_task():
    """Copies are independent entities, with relative due/reminder dates and no history."""
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared";share.mkdir()
        api.today=lambda:"2030-01-10"
        api.now=lambda:dt.datetime(2030,1,10,12,30)
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";api.init()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c: return [dict(r) for r in c.execute(sql,args)]
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c)
        def config(create):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
            assert not x["error"],x
        def sync():
            x=api.sync_request({"op":"now"});assert not x["error"],x
        try:
            use("a")
            act("task_add",category_id=1,title="משימה",notes="הערה",priority="high",planned="2030-01-10",deadline="2030-01-12T23:59",reminder_at="2030-01-11T09:00")
            source=q("SELECT * FROM tasks")[0]; i=source["id"]
            act("treated",id=i);config(True);sync()
            use("b");config(False);sync()
            use("a")
            for bad in ["2030-01-09","2030-01-10"]:
                try: act("task_duplicate",id=i,source_planned="2030-01-10",planned=bad)
                except ValueError: pass
                else: raise AssertionError("Invalid duplicate date accepted")
            try: act("task_duplicate",id=i,source_planned="2030-01-11",planned="2030-01-17")
            except ValueError: pass
            else: raise AssertionError("Stale source date accepted")
            act("task_duplicate",id=i,source_planned="2030-01-10",planned="2030-01-17")
            clone=q("SELECT * FROM tasks WHERE id!=?",(i,))[0]; j=clone["id"]
            assert j!=i and clone["reminder_token"]!=source["reminder_token"]
            for k in ("title","notes","priority","category_id"): assert clone[k]==source[k]
            assert clone["planned"]=="2030-01-17" and clone["deadline"]=="2030-01-19T23:59" and clone["reminder_at"]=="2030-01-18T09:00"
            assert clone["completed_at"] is None and clone["deleted_at"] is None
            assert not q("SELECT * FROM daily WHERE task_id=?",(j,))
            assert q("SELECT status FROM daily WHERE task_id=?",(i,))==[{"status":"treated"}]
            sync();use("b");sync()
            assert q("SELECT * FROM tasks WHERE id=?",(j,))==[clone]
            use("a");act("undo");sync();use("b");sync()
            assert not q("SELECT * FROM tasks WHERE id=?",(j,))
            assert q("SELECT status FROM daily WHERE task_id=?",(i,))==[{"status":"treated"}]
            assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}]
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: task duplication, relative dates, independent reminder, validation, journal, sync and undo.")

def test_install_order():
    """A fresh local installation may precede cloud initialization and delivery."""
    original=api.DATA,api.DB
    try:
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); one=p/"cloud-one"; two=p/"cloud-two"; one.mkdir(); two.mkdir()
            def select(n):
                api.DATA=p/n; api.DB=api.DATA/"tasks.sqlite3"; api.init()
            def conf(path,create=False):
                return api.sync_request(dict(op="configure",enabled=True,path=str(path),interval=60,startup=True,mode="auto",allow_create=create))
            select("second")
            with contextlib.closing(api.connect()) as db:
                assert not db.execute("SELECT 1 FROM tasks").fetchone()
            try: conf(two)
            except ValueError: pass
            else: raise AssertionError("Empty folder accepted without confirmation")
            with contextlib.closing(api.connect()) as db:
                assert not eng.get(db,"workspace")
            select("first")
            with contextlib.closing(api.connect()) as db, db:
                api.rollover(db)
                api.dispatch(db,dict(action="task_add",title="existing",category_id=1,planned=api.today(),priority="normal",notes="",deadline=None,reminder_at=None))
                api.sync_capture(db)
            assert not conf(one,True)["error"]
            for f in one.iterdir(): shutil.copy2(f,two/f.name)
            select("second")
            assert not conf(two)["error"]
            with contextlib.closing(api.connect()) as db:
                assert db.execute("SELECT title FROM tasks").fetchone()[0]=="existing"
                assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    finally:
        api.DATA,api.DB=original
    print("PASS: second installation before first export, safe empty folder, later join and import.")

if __name__=="__main__":
    test()
    test_scheduled_treatment()
    test_duplicate_task()
    test_install_order()
