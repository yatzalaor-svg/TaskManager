"""Integration tests for local sync (temporary databases only)."""
import contextlib
import tempfile
from pathlib import Path
import shutil
import server as api
import sync_engine as eng

def init_all_days():
    """Legacy regression cases deliberately exercise seven-day rollover.
    New default and configurable workdays are tested independently below."""
    api.init()
    with contextlib.closing(api.connect()) as c,c:
        c.executemany("INSERT OR IGNORE INTO settings VALUES (?, '1')",
                      [("rollover_friday",),("rollover_saturday",)])

def test():
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared"; share.mkdir()
        def select(n):
            api.DATA=base/n; api.DB=api.DATA/"tasks.sqlite3"
        def use(n):
            select(n); init_all_days()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c: return [dict(r) for r in c.execute(sql,args)]
        def st():
            with contextlib.closing(api.connect()) as c: return eng.status(c)
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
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
        use("a"); orig=add("existing");cfg("create")
        use("b");cfg("join");assert q("SELECT id FROM tasks")==[{"id":orig}]
        b=add("B");select("a");a=add("A");assert a!=b;sync()
        select("b");sync();select("a");sync()
        assert {r["title"] for r in q("SELECT title FROM tasks")}=={"existing","A","B"}
        edit(orig,"A edit");select("b");edit(orig,"B edit");sync();select("a");x=sync()
        assert not x["conflicts"];assert q("SELECT title FROM tasks WHERE id=?",(orig,))[0]["title"]=="B edit"
        select("b");assert not sync()["conflicts"];assert q("SELECT title FROM tasks WHERE id=?",(orig,))[0]["title"]=="B edit"
        share.rename(base/"offline");b2=add("offline B");x=api.sync_request({"op":"now"});assert x["error"] and x["pending"]
        use("b");assert st()["pending"];(base/"offline").rename(share);sync();select("a");sync()
        assert q("SELECT title FROM tasks WHERE id=?",(b2,))[0]["title"]=="offline B"
        act("complete",id=orig);sync();select("b");sync();assert q("SELECT completed_at FROM tasks WHERE id=?",(orig,))[0]["completed_at"]
        select("a");act("undo");sync();select("b");sync();assert q("SELECT completed_at FROM tasks WHERE id=?",(orig,))[0]["completed_at"] is None
        act("purge_task",id=orig);select("a");edit(orig,"other edit");sync();select("b");x=sync()
        assert q("SELECT title FROM tasks WHERE id=?",(orig,))==[{"title":"other edit"}] and not x["conflicts"]
        select("a");x=sync();assert q("SELECT title FROM tasks WHERE id=?",(orig,))==[{"title":"other edit"}]
        select("b");assert not sync()["conflicts"]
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
    print("PASS: bootstrap, concurrent inserts, automatic resolution, offline persistence, completion/undo, purge, disable/re-enable, delayed files, integrity.")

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
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c:
                return [dict(r) for r in c.execute(sql,args)]
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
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
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c: return [dict(r) for r in c.execute(sql,args)]
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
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
                api.DATA=p/n; api.DB=api.DATA/"tasks.sqlite3"; init_all_days()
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

def test_automatic_midnight_resolution():
    """A later automatic rollover must not overwrite an earlier human treatment."""
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared"; share.mkdir()
        clock=[dt.date(2030,1,10)]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30))
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def sync():
            x=api.sync_request({"op":"now"})
            assert not x["error"] and not x["conflicts"],x
        def configure(create):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
            assert not x["error"],x
        def act(a,legacy=False,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c)
                api.dispatch(c,dict(action=a,**kw))
                if legacy: eng.capture(c)
                else: api.sync_capture(c,False)
        def rollover(legacy=False):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c)
                if legacy: eng.capture(c)
                else: api.sync_capture(c)
        def query(sql,args=()):
            with contextlib.closing(api.connect()) as c: return [tuple(r) for r in c.execute(sql,args)]
        def journal(i):
            return query("SELECT day,status FROM daily WHERE task_id=? ORDER BY day",(i,))
        try:
            use("a");act("task_add",category_id=1,title="midnight",notes="",priority="normal",planned=api.today())
            i=query("SELECT id FROM tasks")[0][0];configure(True)
            use("b");configure(False)
            use("c");configure(False)
            # A legacy user treatment and two later legacy rollovers reproduce
            # the actual screenshot; source IDs and arrival order do not matter.
            use("a");act("treated",legacy=True,id=i)
            clock[0]+=dt.timedelta(days=1)
            rollover(legacy=True)
            use("b");rollover(legacy=True)
            use("c");rollover()
            sync()
            use("b");sync()
            use("a");sync()
            for n in ("b","c","a"):
                use(n);sync()
                assert journal(i)==[("2030-01-10","treated"),("2030-01-11","pending")],(n,journal(i))
                assert query("SELECT COUNT(*) FROM sync_heads WHERE entity=?",("task:"+str(i),))==[(1,)]
            # Explicit cancellation of today's treatment is a real action and
            # must not be confused with a new pending rollover.
            use("a");act("treated",id=i);sync()
            use("b");sync();act("untreated",id=i)
            use("a");api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,31));act("treated",id=i) # later human action wins
            use("b");sync()
            use("a");sync()
            use("c");sync()
            for n in ("a","b","c"):
                use(n);sync()
                assert journal(i)[-1]==("2030-01-11","treated")
                assert query("PRAGMA integrity_check")==[("ok",)]
                assert not query("PRAGMA foreign_key_check")
            # Existing unresolved legacy records must be reconciled even with
            # no new packets, without the old manual UI.
            use("a")
            with contextlib.closing(api.connect()) as c,c:
                entity="task:"+str(i)
                parent=eng.heads(c,entity)[0]["id"]
                import json
                body=json.loads(eng.heads(c,entity)[0]["body"])
                import copy
                first=copy.deepcopy(body); first["task"]["notes"]="older"
                last=copy.deepcopy(body); last["task"]["notes"]="newer"
                eng.new_version(c,entity,first,[parent],False)
                eng.new_version(c,entity,last,[parent],False)
                assert eng.unresolved(c)
                assert eng.ingest_packets(c,[])
                assert not eng.unresolved(c)
                assert c.execute("SELECT notes FROM tasks WHERE id=?",(i,)).fetchone()[0]=="newer"
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: legacy midnight rollover, three devices, latest action, existing conflict repair and integrity.")


def test_field_level_merge():
    """Non-conflicting changes merge, both policies apply only to concurrent
    conflicts; deletion is not privileged. Test the same workspace in 3 DBs."""
    import datetime as dt
    import time
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp);share=base/"shared";share.mkdir()
        api.today=lambda:"2030-01-10"
        api.now=lambda:dt.datetime(2030,1,10,12,30)
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c: return [dict(r) for r in c.execute(sql,args)]
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
            time.sleep(.002)
        def config(create=False,policy=None):
            args=dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create)
            if policy is not None: args["conflict_policy"]=policy
            x=api.sync_request(args);assert not x["error"],x
            return x
        def sync():
            x=api.sync_request({"op":"now"});assert not x["error"] and not x["conflicts"],x
            return x
        def task(i):
            rows=q("SELECT * FROM tasks WHERE id=?",(i,))
            return rows[0] if rows else None
        def edit(i,**kw):
            t=task(i)
            args={k:t[k] for k in ("category_id","title","notes","priority","planned","deadline","reminder_at")}
            args.update(kw)
            act("task_edit",id=i,**args)
        def add(title):
            act("task_add",category_id=1,title=title,notes="",priority="normal",planned=api.today())
            return q("SELECT id FROM tasks WHERE title=?",(title,))[0]["id"]
        def converge():
            for n in ("a","b","c","a","c","b","a"):
                use(n);sync()
        def check(i,**kw):
            for n in ("a","b","c"):
                use(n)
                t=task(i)
                if kw:
                    assert t is not None,(n,i,kw)
                    assert all(t[k]==v for k,v in kw.items()),(n,{k:t[k] for k in kw},kw)
                else: assert t is None,(n,t)
                assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}]
                assert not q("PRAGMA foreign_key_check")
        try:
            use("a")
            i=add("original")
            j=add("latest-delete");k=add("latest-edit")
            l=add("first-delete");m=add("first-edit")
            n=add("soft-first-delete");o=add("soft-first-edit")
            p=add("soft-latest-edit");r=add("soft-latest-delete")
            config(True);use("b");config();use("c");config()
            # Three concurrent edits; receive one pair before the third.
            use("a");edit(i,deadline="2030-01-20T17:00")
            use("b");edit(i,priority="high")
            use("c");edit(i,notes="third branch")
            use("a");sync();use("b");sync();use("a");sync()
            use("c");sync();converge()
            check(i,deadline="2030-01-20T17:00",priority="high",notes="third branch")
            for name in ("a","b","c"):
                use(name)
                d=q("SELECT deadline,priority FROM daily WHERE task_id=? AND day=?",(i,api.today()))
                assert d==[{"deadline":"2030-01-20T17:00","priority":"high"}],d
            # Conflicting title + independent note/priority on the same
            # revision. Keep both non-conflicting values, last title wins.
            use("a");edit(i,title="A title",notes="A note")
            use("b");edit(i,title="B title",priority="low")
            converge();check(i,title="B title",notes="A note",priority="low")
            use("a");edit(j,title="earlier edit");act("purge_task",id=k)
            use("b");act("purge_task",id=j);edit(k,title="later edit")
            use("a");act("task_delete",id=p);edit(r,title="earlier soft edit")
            use("b");edit(p,title="later soft edit");act("task_delete",id=r)
            converge();check(j);check(k,title="later edit")
            check(p,title="later soft edit",deleted_at=None)
            use("a");assert task(r)["deleted_at"] is not None
            # Shared first-action policy changes only by explicit setting.
            assert config(policy="earliest")["conflict_policy"]=="earliest"
            converge()
            for name in ("a","b","c"):
                use(name);assert sync()["conflict_policy"]=="earliest"
            # Earliest conflict wins, independent fields still merge.
            use("a");edit(i,title="first title",priority="high")
            use("b");edit(i,title="second title",deadline="2030-01-23T18:30")
            converge();check(i,title="first title",priority="high",deadline="2030-01-23T18:30")
            # A later *causal* edit after observing both is not a conflict.
            use("c");edit(i,title="observed both")
            converge();check(i,title="observed both")
            use("a");act("purge_task",id=l);edit(m,title="first edit")
            act("task_delete",id=n);edit(o,title="first soft edit")
            use("b");edit(l,title="second edit");act("purge_task",id=m)
            edit(n,title="second soft edit");act("task_delete",id=o)
            converge();check(l);check(m,title="first edit")
            check(o,title="first soft edit",deleted_at=None)
            for name in ("a","b","c"):
                use(name);assert task(n)["deleted_at"] is not None
            # Change back and verify the setting itself is not undone
            # when the user undoes a task action.
            use("a");edit(i,notes="undo target");config(policy="latest")
            act("undo");assert sync()["conflict_policy"]=="latest"
            converge();check(i,notes="A note")
            for name in ("a","b","c"):
                use(name);assert sync()["conflict_policy"]=="latest"
            # Latest actual treatment vs an earlier completion on a
            # concurrent branch: do not retain a contradictory archive row.
            use("a");act("complete",id=i)
            use("b");act("treated",id=i)
            converge();check(i,completed_at=None)
            for name in ("a","b","c"):
                use(name);assert q("SELECT status FROM daily WHERE task_id=?",(i,))==[{"status":"treated"}]
            # Latest completion should prevail over earlier treatment.
            use("a");act("treated",id=i)
            use("b");act("complete",id=i)
            converge()
            for name in ("a","b","c"):
                use(name);assert task(i)["completed_at"]
                assert q("SELECT status FROM daily WHERE task_id=?",(i,))==[{"status":"completed"}]
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: per-field 3-device merge, causal edits, both conflict policies, hard/soft removal ordering, shared policy, undo and coherent journal.")


def test_waiting_priority():
    import datetime as dt
    import sqlite3
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp);share=base/"shared";share.mkdir()
        clock=[dt.date(2030,1,10)]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30))
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c: return [dict(r) for r in c.execute(sql,args)]
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,a=="extended_day")
        def add(title,priority="normal"):
            act("task_add",category_id=1,title=title,notes="",priority=priority,planned=api.today())
            return q("SELECT id FROM tasks WHERE title=?",(title,))[0]["id"]
        def config(create=False):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
            assert not x["error"],x
        def sync():
            x=api.sync_request({"op":"now"});assert not x["error"] and not x["conflicts"],x
        def roll():
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c)
        def journal(i):
            return q("SELECT day,status,priority FROM daily WHERE task_id=? ORDER BY day",(i,))
        try:
            # Build a real pre-upgrade schema, including linked data and undo.
            api.DATA=base/"a";api.DATA.mkdir();api.DB=api.DATA/"tasks.sqlite3"
            with contextlib.closing(sqlite3.connect(api.DB)) as c,c:
                c.executescript(api.SCHEMA.replace(",'waiting'","").replace(", diary INTEGER NOT NULL DEFAULT 0 CHECK(diary IN (0,1))","").replace(", start_time TEXT, end_time TEXT",""))
                c.execute("INSERT INTO settings VALUES ('last_day',?),('near_hours','24')",(api.today(),))
                c.execute("INSERT INTO categories(id,name,pos,deleted) VALUES (1,'old',0,0)")
                c.execute("INSERT INTO tasks(id,category_id,title,notes,priority,planned,deadline,pos,created,completed_at,deleted_at) VALUES (1,1,'old','notes','normal',?,NULL,0,?,NULL,NULL)",(api.today(),api.stamp()))
                api.snapshot(c,api.today())
            use("a")
            assert q("SELECT title,notes FROM tasks WHERE id=1")==[{"title":"old","notes":"notes"}]
            assert journal(1)[0]["status"]=="pending"
            assert (api.DATA/"backups"/"before-v5.8.0-priority.sqlite3").is_file()
            assert not q("PRAGMA foreign_key_check")
            i=add("waiting","waiting")
            j=add("switch")
            k=add("extended")
            l=add("waiting-treated","waiting")
            act("treated",id=l)
            config(True);use("b");config();use("c");config()
            # Change priority on one device while another rolls forward.
            use("a");act("task_priority",id=j,priority="waiting")
            clock[0]+=dt.timedelta(days=1)
            use("b");roll()
            use("a");roll()
            use("c");roll()
            for n in ("a","b","c","a","c","b","a"):
                use(n);sync()
            for n in ("a","b","c"):
                use(n)
                for ident in (i,j):
                    assert journal(ident)==[{"day":api.today(),"status":"pending","priority":"waiting"}],(n,ident,journal(ident))
                assert journal(l)[0]["status"]=="treated"
                assert not q("PRAGMA foreign_key_check")
            # Extended completion default, manual adjustment and ordinary completion.
            use("a");act("extended_day",day="2030-01-10");act("complete",id=k)
            assert q("SELECT completed_at FROM tasks WHERE id=?",(k,))[0]["completed_at"]=="2030-01-10T23:59:59"
            act("completion_edit",id=k,completed_at="2030-01-10T20:00:00")
            assert q("SELECT completed_at FROM tasks WHERE id=?",(k,))[0]["completed_at"]=="2030-01-10T20:00:00"
            act("extended_day",day=None)
            # Quick change can be undone; untouched waiting removal is a purge.
            # An explicitly treated waiting task uses normal removal.
            act("task_priority",id=j,priority="high");act("undo")
            assert q("SELECT priority FROM tasks WHERE id=?",(j,))[0]["priority"]=="waiting"
            act("task_delete",id=i)
            assert not journal(i) and not q("SELECT * FROM tasks WHERE id=?",(i,))
            act("undo");assert journal(i)[0]["status"]=="pending"
            act("task_delete",id=i)
            act("task_delete",id=l)
            assert journal(l)==[
                {"day":"2030-01-10","status":"treated","priority":"waiting"},
                {"day":"2030-01-11","status":"cancelled","priority":"waiting"}]
            assert q("SELECT deleted_at FROM tasks WHERE id=?",(l,))[0]["deleted_at"]
            act("undo");assert journal(l)[0]["status"]=="treated"
            act("task_delete",id=l)
            # Same-day treatment and normal removal keep the same journal
            # status/event behavior for waiting and regular tasks.
            same=add("waiting-same-day","waiting")
            regular=add("regular-same-day")
            for ident in (same,regular):
                act("treated",id=ident)
                act("task_delete",id=ident)
            def action_rows(ident):
                return q("SELECT day,status,event_at FROM daily WHERE task_id=? ORDER BY day",(ident,))
            assert action_rows(same)==action_rows(regular)
            assert action_rows(same)[0]["event_at"]
            # Completion behaves like all other priorities.
            w=add("waiting-complete","waiting")
            act("complete",id=w)
            assert journal(w)==[{"day":api.today(),"status":"completed","priority":"waiting"}]
            act("complete",id=1)
            assert q("SELECT completed_at FROM tasks WHERE id=1")[0]["completed_at"]=="2030-01-11T12:30:00"
            for n in ("a","b","c","a","b"):
                use(n);sync()
                assert not journal(i) and not q("SELECT * FROM tasks WHERE id=?",(i,))
                assert journal(l)==[
                    {"day":"2030-01-10","status":"treated","priority":"waiting"},
                    {"day":"2030-01-11","status":"cancelled","priority":"waiting"}]
                assert q("SELECT deleted_at FROM tasks WHERE id=?",(l,))[0]["deleted_at"]
                assert q("SELECT completed_at FROM tasks WHERE id=?",(w,))[0]["completed_at"]
                assert journal(w)==[{"day":api.today(),"status":"completed","priority":"waiting"}]
                assert action_rows(same)==action_rows(regular) and action_rows(same)[0]["event_at"]
                assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}]
                assert not q("PRAGMA foreign_key_check")
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: waiting schema migration, quick priority and undo, midnight merge, waiting deletion, actual treatments and extended completion.")

def test_historical_titles():
    """Task identity, not the historical snapshot title, controls display."""
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared"; share.mkdir()
        clock=[dt.date(2030,1,10)]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30,45))
        def use(name):
            api.DATA=base/name; api.DB=api.DATA/"tasks.sqlite3"; init_all_days()
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c); api.sync_capture(c)
                api.dispatch(c,dict(action=a,**kw)); api.sync_capture(c,False)
        def state(day):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c); api.sync_capture(c)
                return api.read_state(c,day)
        def config(create=False):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
            assert not x["error"],x
        def sync_now():
            x=api.sync_request({"op":"now"})
            assert not x["error"] and not x["conflicts"],x
        def historical(day,ident):
            return next(r for r in state(day)["daily"] if r["task_id"]==ident)
        def rename(ident,title):
            act("task_edit",id=ident,category_id=1,title=title,notes="",priority="normal",planned=api.today())
        d0="2030-01-10"; d1="2030-01-11"; d2="2030-01-12"
        try:
            use("a")
            act("task_add",category_id=1,title="original",notes="",priority="normal",planned=d0)
            task=state(d0)["tasks"][0]; ident=task["id"]; created=task["created"]
            assert created==d0+"T12:30:45"
            act("task_duplicate",id=ident,source_planned=d0,planned=d1)
            duplicate=state(d1)["tasks"][0]["id"]
            assert duplicate!=ident
            act("treated",id=ident)
            config(True); use("b"); config()
            clock[0]+=dt.timedelta(days=1)
            use("a"); state(d1); rename(ident,"renamed")
            assert historical(d0,ident)["title"]=="renamed"
            assert historical(d0,ident)["status"]=="treated"
            assert historical(d1,duplicate)["title"]=="original"
            act("undo")
            assert historical(d0,ident)["title"]=="original"
            rename(ident,"final name")
            # An offline treatment on another device still carries the old
            # title in its journal snapshot. The canonical rename must win.
            use("b"); act("treated",id=ident); sync_now()
            use("a"); sync_now()
            use("b"); sync_now()
            for name in ("a","b"):
                use(name)
                for day in (d0,d1):
                    r=historical(day,ident)
                    assert r["title"]=="final name" and r["status"]=="treated",(name,day,r)
                assert historical(d1,duplicate)["title"]=="original"
            clock[0]+=dt.timedelta(days=1)
            use("a"); act("complete",id=ident); sync_now()
            use("b"); sync_now()
            for name in ("a","b"):
                use(name)
                r=next(r for r in state(d2)["archive"] if r["id"]==ident)
                assert r["created"]==created and r["title"]=="final name"
                assert historical(d2,ident)["status"]=="completed"
                assert historical(d0,ident)["title"]=="final name"
                assert historical(d1,duplicate)["title"]=="original"
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: retroactive visible title, historical status preservation, duplicate isolation, undo, concurrent treatment and archive creation time.")


def test_treatment_modes():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared"; share.mkdir()
        clock=[dt.date(2030,1,10)]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30,45))
        def use(name):
            api.DATA=base/name; api.DB=api.DATA/"tasks.sqlite3"; init_all_days()
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c); api.sync_capture(c)
                api.dispatch(c,dict(action=a,**kw)); api.sync_capture(c,False)
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c:
                return api.rows(c,sql,args)
        def add(name,priority="normal"):
            act("task_add",category_id=1,title=name,notes="",priority=priority,planned=api.today())
            return q("SELECT id FROM tasks WHERE title=?",(name,))[0]["id"]
        def hist(i):
            with contextlib.closing(api.connect()) as c:
                return [(r["day"],r["status"]) for r in api.task_history(c,i)["history"]]
        def config(create=False):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
            assert not x["error"],x
        def sync_now():
            x=api.sync_request({"op":"now"})
            assert not x["error"] and not x["conflicts"],x
        try:
            use("a")
            i=add("old"); act("treated",id=i)
            # Reconstruct the prior CHECK constraint, retaining actual rows and undo.
            with contextlib.closing(api.connect()) as c:
                old=c.execute("SELECT sql FROM sqlite_master WHERE name='daily'").fetchone()[0]
                c.execute("PRAGMA foreign_keys=OFF")
                with c:
                    c.execute("ALTER TABLE daily RENAME TO daily_old")
                    c.execute(old.replace(",'partial'",""))
                    c.execute("INSERT INTO daily SELECT * FROM daily_old")
                    c.execute("DROP TABLE daily_old")
            use("a")
            assert (api.DATA/"backups"/"before-v5.9.0-treatment.sqlite3").is_file()
            d0=api.today()
            assert hist(i)==[(d0,"treated")]
            config(True); use("b"); config()
            clock[0]+=dt.timedelta(days=1); d1=api.today()
            use("a"); act("treated_partial",id=i)
            assert hist(i)==[(d1,"partial"),(d0,"treated")]
            act("undo"); assert hist(i)[0]==(d1,"pending")
            act("treated_partial",id=i); sync_now()
            use("b"); sync_now()
            assert hist(i)==[(d1,"partial"),(d0,"treated")]
            # Shift retains the current day; Ctrl and Alt reschedule.
            j=add("shift"); act("treated",id=j)
            assert hist(j)==[(d1,"treated")]
            assert q("SELECT planned FROM tasks WHERE id=?",(j,))[0]["planned"]==d1
            k=add("ctrl"); act("treated_next",id=k)
            assert hist(k)==[(d1,"treated")]
            l=add("alt"); act("treated_schedule",id=l,day="2030-01-14",source_day=d1)
            assert hist(l)==[(d1,"treated")]
            m=add("waiting","waiting"); act("treated_partial",id=m)
            sync_now(); use("a"); sync_now()
            assert hist(m)==[(d1,"partial")]
            clock[0]+=dt.timedelta(days=1); d2=api.today()
            act("complete",id=i)
            assert hist(i)[0]==(d2,"completed")
            act("completion_edit",id=i,completed_at=d1+"T11:00:00")
            assert hist(i)==[(d1,"completed"),(d0,"treated")]
            act("undo"); assert hist(i)[0]==(d2,"completed") and hist(i)[1]==(d1,"partial")
            act("completion_edit",id=i,completed_at=d1+"T11:00:00")
            sync_now(); use("b"); sync_now()
            assert hist(i)==[(d1,"completed"),(d0,"treated")]
            assert hist(m)==[(d2,"pending"),(d1,"partial")]
            assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}]
            assert not q("PRAGMA foreign_key_check")
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: legacy status migration, partial/continuation, sync, undo, waiting and retrospective archive completion.")


def test_diary_categories():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp);share=base/"shared";share.mkdir()
        clock=[dt.date(2030,1,10)]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30))
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
        def reject(fn):
            try: fn()
            except ValueError: return
            raise AssertionError("Invalid diary action accepted")
        def payload(title,start,end,day=None,category_id=None,**kw):
            return dict(title=title,start_time=start,end_time=end,category_id=cat if category_id is None else category_id,planned=day or api.today(),priority=kw.get("priority","normal"),notes="",confirm_past=True)
        def add(title,start,end,**kw):
            act("task_add",**payload(title,start,end,**kw))
            return q("SELECT id FROM tasks WHERE title=?",(title,))[0]["id"]
        def configure(create=False):
            result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
            assert not result["error"],result
        def sync_now(ok=True):
            result=api.sync_request({"op":"now"})
            assert bool(result["error"])!=ok,result
            return result
        def roll():
            with contextlib.closing(api.connect()) as c,c:api.rollover(c);api.sync_capture(c)
        def state():
            with contextlib.closing(api.connect()) as c:return api.read_state(c,api.today())
        try:
            use("a");act("category_add",name="Diary",diary=True)
            cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
            late=add("late","14:00","15:00",priority="waiting")
            early=add("early","08:00","09:00")
            next_one=add("next","09:00","10:00")
            ordinary=add("ordinary",None,None,category_id=1)
            assert [r["id"] for r in state()["tasks"] if r["category_id"]==cat]==[early,next_one,late]
            for start,end in [("08:59","09:30"),("07:00","09:30"),("09:00","09:00"),("10:00","09:00"),("", "12:00"),("24:00","25:00")]:
                reject(lambda:add("invalid",start,end))
            reject(lambda:act("task_edit",id=early,**payload("early","08:30","09:30")))
            act("task_edit",id=early,**payload("early",None,None,category_id=1))
            assert q("SELECT category_id,start_time,end_time FROM tasks WHERE id=?",(early,))==[{"category_id":1,"start_time":None,"end_time":None}]
            act("undo")
            reject(lambda:act("task_order",id=early,category_id=cat,day=api.today(),ids=[early,next_one,late]))
            reject(lambda:act("task_order",id=ordinary,category_id=cat,day=api.today(),ids=[early,next_one,late,ordinary]))
            act("treated_next",id=early)
            assert q("SELECT planned FROM tasks WHERE id=?",(early,))==[{"planned":"2030-01-11"}]
            act("undo")
            act("treated_partial",id=early);act("complete",id=next_one)
            reject(lambda:add("completed overlap","09:15","09:30"))
            d0=api.today();configure(True);use("b");configure()
            assert len([r for r in state()["tasks"] if r["category_id"]==cat])==2
            clock[0]+=dt.timedelta(days=1);roll()
            assert [r["id"] for r in state()["tasks"]]==[ordinary]
            assert q("SELECT status FROM daily WHERE task_id=? AND day=?",(late,d0))==[{"status":"pending"}]
            assert q("SELECT status FROM daily WHERE task_id=? AND day=?",(early,d0))==[{"status":"partial"}]
            assert q("SELECT status FROM daily WHERE task_id=? AND day=?",(next_one,d0))==[{"status":"completed"}]
            assert not q("SELECT 1 FROM daily WHERE day=? AND category_id=?",(api.today(),cat))
            act("extended_day",day=d0)
            with contextlib.closing(api.connect()) as c:
                extended=api.read_state(c,api.operating_day(c))
            assert extended["today"]==d0 and {r["id"] for r in extended["tasks"] if r["category_id"]==cat}=={early,late}
            act("treated",id=late);act("extended_day",day=None)
            sync_now();use("a");sync_now()
            assert q("SELECT status FROM daily WHERE task_id=? AND day=?",(late,d0))==[{"status":"treated"}]
            assert q("SELECT planned FROM tasks WHERE id=?",(early,))==[{"planned":d0}]
            # Overlapping independent creations never stop synchronization.
            one=add("one","11:00","12:00")
            use("b");two=add("two","11:30","12:30");sync_now()
            use("a");sync_now();use("b");sync_now();use("a");sync_now()
            for n in ("a","b"):
                use(n)
                a=q("SELECT * FROM tasks WHERE id=?",(one,))[0]
                b=q("SELECT * FROM tasks WHERE id=?",(two,))[0]
                assert a["category_id"]!=cat and a["start_time"] is None and "11:00" in a["notes"] and "12:00" in a["notes"],a
                assert b["category_id"]==cat and b["start_time"]=="11:30",b
            assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}]
            assert not q("PRAGMA foreign_key_check")
        finally:api.DATA,api.DB,api.today,api.now=original
    print("PASS: diary order, required times, overlap checks, treatment, extended day, no carryover, sync and automatic overlap relocation.")

def test_diary_overlap_policies():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    try:
        for policy,placement in (("latest","above"),("earliest","below"),("latest","backup")):
            with tempfile.TemporaryDirectory() as tmp:
                base=Path(tmp);share=base/"shared";share.mkdir()
                day="2031-04-10"
                api.today=lambda:day
                api.now=lambda:dt.datetime.fromisoformat(day+"T12:00:00")
                def use(n):
                    api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
                def q(sql,args=()):
                    with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
                def act(a,**kw):
                    with contextlib.closing(api.connect()) as c,c:
                        api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
                def config(create=False):
                    result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create,conflict_policy=policy if create else None))
                    assert not result["error"],result
                def sync_now():
                    result=api.sync_request({"op":"now"})
                    assert not result["error"] and not result["conflicts"],result
                    return result
                def add(title,start=None,end=None,category_id=None,notes=""):
                    act("task_add",title=title,category_id=category_id if category_id is not None else cat,planned=day,priority="normal",notes=notes,start_time=start,end_time=end,confirm_past=True)
                    return q("SELECT id FROM tasks WHERE title=?",(title,))[0]["id"]
                use("a");act("category_add",name="Diary",diary=True)
                cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
                if placement=="backup":
                    for k in (1,2,3): act("category_delete",id=k)
                    dest=None
                elif placement=="above":
                    dest=3;anchor=add("anchor",category_id=dest)
                else:
                    act("category_order",ids=[cat,1,2,3]);dest=1;anchor=add("anchor",category_id=dest)
                config(True);use("b");config();use("c");config()
                use("a");a=add("first","09:00","10:00",notes="first note")
                use("b");b=add("second","09:30","10:30",notes="second note")
                use("a")
                # A newer priority edit must not make the earlier scheduling
                # action win in latest mode.
                act("task_priority",id=a,priority="high")
                sync_now();use("b");n1=sync_now();use("c");n2=sync_now();use("a");n3=sync_now();use("b");sync_now()
                for n in (n1,n2,n3):
                    assert n["relocation_notice"]["count"]==1,n
                notice=n3["relocation_notice"]
                use("a");api.sync_request({"op":"ack_notice","id":notice["id"]})
                assert not sync_now()["relocation_notice"]
                loser,winner=(a,b) if policy=="latest" else (b,a)
                snapshots=[]
                for n in ("a","b","c"):
                    use(n)
                    win=q("SELECT * FROM tasks WHERE id=?",(winner,))[0]
                    lose=q("SELECT * FROM tasks WHERE id=?",(loser,))[0]
                    assert win["category_id"]==cat and win["start_time"] is not None,win
                    assert lose["start_time"] is None and lose["end_time"] is None,lose
                    assert "שעות יומן מקוריות" in lose["notes"] and ("first note" if loser==a else "second note") in lose["notes"],lose
                    if placement=="backup":
                        backup=q("SELECT id,name FROM categories WHERE deleted=0 AND diary=0")
                        assert len(backup)==1 and backup[0]["name"]=="קטגורית גיבוי",backup
                        assert lose["category_id"]==backup[0]["id"]
                    else:
                        assert lose["category_id"]==dest,lose
                        anchor_pos=q("SELECT pos FROM tasks WHERE id=?",(anchor,))[0]["pos"]
                        assert (lose["pos"]>anchor_pos if placement=="above" else lose["pos"]<anchor_pos),lose
                    assert q("SELECT category_id FROM daily WHERE task_id=?",(loser,))==[{"category_id":lose["category_id"]}]
                    assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}] and not q("PRAGMA foreign_key_check")
                    snapshots.append(q("SELECT * FROM tasks ORDER BY id"))
                assert snapshots[0]==snapshots[1]==snapshots[2]
                # Repeated sync and a later winner edit cannot silently move
                # the saved ordinary task back into the diary category.
                use("b");act("task_priority",id=winner,priority="low");sync_now()
                use("a");sync_now()
                assert q("SELECT start_time FROM tasks WHERE id=?",(loser,))==[{"start_time":None}]
    finally: api.DATA,api.DB,api.today,api.now=original
    print("PASS: diary overlap latest/earliest, actual scheduling timestamps, nearest ordinary category, first/last positions, backup category, three-device convergence.")

def test_journal_status_edit():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);share=base/"shared";share.mkdir()
            clock=[dt.date(2031,5,1)]
            api.today=lambda:clock[0].isoformat()
            api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,0))
            def use(n):
                api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
            def q(sql,args=()):
                with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
            def act(a,**kw):
                with contextlib.closing(api.connect()) as c,c:
                    api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
            def change(i,day,old,new):
                act("journal_status",id=i,day=day,expected_status=old,status=new)
            def hist(i):
                return [(r["day"],r["status"]) for r in q("SELECT day,status FROM daily WHERE task_id=? ORDER BY day",(i,))]
            def add(title,category=1,**kw):
                act("task_add",title=title,category_id=category,planned=api.today(),priority="normal",notes="",**kw)
                return q("SELECT id FROM tasks WHERE title=?",(title,))[0]["id"]
            def cfg(create=False):
                result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
                assert not result["error"],result
            def sync_now():
                result=api.sync_request({"op":"now"});assert not result["error"],result
            use("a")
            d0=api.today()
            partial=add("partial reopen");continuation=add("continuation reopen");removed=add("removed reopen")
            for i in (partial,continuation,removed):act("complete",id=i)
            act("category_add",name="Diary",diary=True)
            cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
            diary=add("diary",cat,start_time="09:00",end_time="10:00",confirm_past=True)
            cfg(True);use("b");cfg()
            clock[0]+=dt.timedelta(days=3);td=api.today()
            use("a")
            change(partial,d0,"completed","partial")
            assert hist(partial)==[(d0,"partial"),("2031-05-02","pending"),("2031-05-03","pending"),(td,"pending")]
            act("undo");assert hist(partial)==[(d0,"completed")]
            change(partial,d0,"completed","partial")
            change(continuation,d0,"completed","treated")
            assert hist(continuation)==[(d0,"treated"),(td,"pending")]
            change(removed,d0,"completed","cancelled")
            assert hist(removed)==[(d0,"cancelled"),("2031-05-02","pending"),("2031-05-03","pending"),(td,"pending")]
            change(diary,d0,"pending","partial")
            assert hist(diary)==[(d0,"partial")]
            act("undo");assert hist(diary)==[(d0,"pending")]
            change(diary,d0,"pending","partial")
            try:change(partial,d0,"completed","treated")
            except ValueError:pass
            else:raise AssertionError("Stale status edit accepted")
            sync_now();use("b");sync_now()
            assert hist(partial)==[(d0,"partial"),("2031-05-02","pending"),("2031-05-03","pending"),(td,"pending")]
            assert hist(continuation)==[(d0,"treated"),(td,"pending")]
            assert hist(diary)==[(d0,"partial")]
            for i in (partial,continuation,removed):
                assert q("SELECT planned,completed_at,deleted_at FROM tasks WHERE id=?",(i,))==[{"planned":td,"completed_at":None,"deleted_at":None}]
            # Completing a historical row must replace that date and suppress
            # subsequent rows; the same edit can be undone.
            change(partial,"2031-05-02","pending","completed")
            assert hist(partial)==[(d0,"partial"),("2031-05-02","completed")]
            act("undo")
            assert hist(partial)[-1]==(td,"pending")
            assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}] and not q("PRAGMA foreign_key_check")
    finally:api.DATA,api.DB,api.today,api.now=original
    print("PASS: historical status choices, reopening with/without intervening pending days, removal classification, diary status changes, undo and sync.")


def test_current_status_transitions():
    """Live status changes must update both the journal and the work list."""
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); share=base/"shared"; share.mkdir()
            clock=[dt.date(2031,5,5)]
            api.today=lambda:clock[0].isoformat()
            api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,0))
            def use(name):
                api.DATA=base/name; api.DB=api.DATA/"tasks.sqlite3"; init_all_days()
            def act(a,**kw):
                with contextlib.closing(api.connect()) as c,c:
                    api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
            def state(day=None):
                with contextlib.closing(api.connect()) as c,c:
                    api.rollover(c); return api.read_state(c,day or api.operating_day(c))
            def add(title,priority="normal"):
                act("task_add",title=title,category_id=1,planned=api.today(),priority=priority,notes="")
                return next(t["id"] for t in state()["tasks"] if t["title"]==title)
            def change(i,old,new,day=None):
                act("journal_status",id=i,day=day or api.today(),expected_status=old,status=new)
            def check(i,status,live,day=None):
                s=state(day)
                assert next(t["status"] for t in s["daily"] if t["task_id"]==i)==status
                matches=[t for t in s["tasks"] if t["id"]==i]
                assert bool(matches)==live,(status,matches)
                if live: assert matches[0]["status"]==status
                assert (i in [t["id"] for t in s["archive"]])==(status=="completed")
            use("a")
            d=api.today(); nxt=(clock[0]+dt.timedelta(days=1)).isoformat()
            i=add("live")
            act("treated_partial",id=i);check(i,"partial",True)
            act("untreated",id=i);check(i,"pending",True)
            act("task_delete",id=i);check(i,"cancelled",False)
            change(i,"cancelled","pending");check(i,"pending",True)
            change(i,"pending","partial");check(i,"partial",True)
            change(i,"partial","treated");check(i,"treated",True)
            change(i,"treated","completed");check(i,"completed",False)
            change(i,"completed","cancelled");check(i,"cancelled",False)
            change(i,"cancelled","partial");check(i,"partial",True)
            act("treated_next",id=i);check(i,"treated",False)
            assert i in [t["id"] for t in state(nxt)["tasks"]]
            change(i,"treated","pending");check(i,"pending",True)
            assert i not in [t["id"] for t in state(nxt)["tasks"]]
            act("undo");check(i,"treated",False)
            assert i in [t["id"] for t in state(nxt)["tasks"]]
            change(i,"treated","partial");check(i,"partial",True)
            # Synchronize the live restoration with a second device.
            result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=True))
            assert not result["error"],result
            use("b")
            result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=False))
            assert not result["error"],result
            check(i,"partial",True)
            act("task_delete",id=i);check(i,"cancelled",False)
            change(i,"cancelled","pending");check(i,"pending",True)
            assert not api.sync_request({"op":"now"})["error"]
            use("a");assert not api.sync_request({"op":"now"})["error"]
            check(i,"pending",True)
            # Editing a removed task from an elapsed day does not revive it.
            j=add("removed yesterday");act("task_delete",id=j)
            clock[0]+=dt.timedelta(days=1)
            change(j,"cancelled","pending",d)
            assert next(t["status"] for t in state(d)["daily"] if t["task_id"]==j)=="pending"
            assert j not in [t["id"] for t in state()["tasks"]]
            # Extended-day treatment continues to use its selected active day.
            act("extended_day",day=d)
            act("treated_partial",id=i);check(i,"partial",True,d)
            act("untreated",id=i);check(i,"pending",True,d)
            with contextlib.closing(api.connect()) as c:
                assert c.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
                assert not c.execute("PRAGMA foreign_key_check").fetchall()
    finally: api.DATA,api.DB,api.today,api.now=original
    print("PASS: current journal status transitions, partial treatment, restore, undo, sync and extended day.")


def test_future_continuation_and_defaults():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    try:
        for policy in ("latest","earliest"):
            with tempfile.TemporaryDirectory() as tmp:
                base=Path(tmp);share=base/"shared";share.mkdir()
                day="2031-06-01"; clock=[dt.datetime.fromisoformat(day+"T09:00:00")]
                api.today=lambda:day;api.now=lambda:clock[0]
                def use(n):
                    api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
                def q(sql,args=()):
                    with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
                def state():
                    with contextlib.closing(api.connect()) as c:return api.read_state(c,day)
                def act(a,**kw):
                    with contextlib.closing(api.connect()) as c,c:
                        api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
                def sync_now():
                    result=api.sync_request({"op":"now"})
                    assert not result["error"] and not result["conflicts"],result
                def config(create=False):
                    result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=5,startup=True,mode="auto",allow_create=create,conflict_policy=policy if create else None))
                    assert not result["error"],result
                use("a")
                assert [r["name"] for r in q("SELECT name FROM categories ORDER BY pos")]==eng.DEFAULT_CATEGORIES
                assert state()["sync"]["interval"]==5
                act("task_add",title="cycle",category_id=1,planned=day,priority="normal",notes="keep")
                i=q("SELECT id FROM tasks")[0]["id"]
                act("complete",id=i,future=True)
                assert state()["archive"][0]["future_state"]=="pending"
                assert state()["daily"][0]["future_state"]=="pending"
                act("undo"); assert state()["tasks"][0]["id"]==i and not state()["archive"]
                act("complete",id=i,future=True)
                act("future_reopen",id=i,day=day)
                assert state()["archive"][0]["future_state"]=="reopened"
                assert state()["tasks"][0]["continuation_of"]==i
                assert len(state()["daily"])==2
                act("undo"); assert state()["archive"][0]["future_state"]=="pending" and not state()["tasks"]
                config(True);use("b");config();use("c");config()
                use("a");clock[0]+=dt.timedelta(minutes=1);act("future_reopen",id=i,day="2031-06-03")
                use("b");clock[0]+=dt.timedelta(minutes=1);act("future_reopen",id=i,day="2031-06-05")
                sync_now();use("a");sync_now();use("c");sync_now();use("b");sync_now()
                chosen="2031-06-05" if policy=="latest" else "2031-06-03"
                snapshots=[]
                for n in ("a","b","c"):
                    use(n); archive=state()["archive"]
                    assert len(archive)==1 and archive[0]["future_state"]=="reopened"
                    child=q("SELECT * FROM tasks WHERE continuation_of=?",(i,))
                    assert len(child)==1 and child[0]["planned"]==chosen,child
                    assert child[0]["notes"]=="keep"
                    assert q("SELECT day,status FROM daily ORDER BY day")==[{"day":day,"status":"completed"}]
                    assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}] and not q("PRAGMA foreign_key_check")
                    snapshots.append(child)
                assert snapshots[0]==snapshots[1]==snapshots[2]
                day=chosen;clock[0]=dt.datetime.fromisoformat(day+"T09:00:00")
                use("a"); j=snapshots[0][0]["id"]
                act("task_edit",id=j,title="renamed",category_id=1,planned=day,priority="normal",notes="keep")
                assert q("SELECT DISTINCT title FROM tasks")==[{"title":"renamed"}]
                act("complete",id=j,future=True)
                act("future_reopen",id=j,day=day)
                assert len(state()["archive"])==2
                assert len(state()["tasks"])==1
                with contextlib.closing(api.connect()) as c:
                    assert len(api.task_history(c,j)["history"])==3
                sync_now();use("b");sync_now()
                assert len(state()["archive"])==2 and len(state()["tasks"])==1
                # Category deletion blocked by all active dates, with no mutations.
                act("task_add",title="tomorrow",category_id=1,planned="2031-06-09",priority="normal")
                try:act("category_delete",id=1)
                except api.CategoryInUse as e:assert e.days==[day,"2031-06-09"],e.days
                else:raise AssertionError("category deletion accepted")
                act("category_delete",id=2)
                assert q("SELECT deleted FROM categories WHERE id=2")==[{"deleted":1}]
    finally:api.DATA,api.DB,api.today,api.now=original
    print("PASS: defaults, continuation queue, same-day and future reopening, both conflict policies, 3-device convergence, repeated completions, history, rename, undo and category dates.")

def test_default_reminder_sound():
    import os,io,wave
    import reminders
    old=os.environ.get("WINDIR")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["WINDIR"]=tmp
            media=Path(tmp)/"Media";media.mkdir()
            assert reminders.default_sound_path() is None
            data=reminders.default_sound_bytes()
            with wave.open(io.BytesIO(data),"rb") as f:
                assert f.getnchannels()==1 and f.getsampwidth()==2 and f.getnframes()>0
                assert any(f.readframes(f.getnframes()))
            sample=media/"Windows Notify System Generic.wav";sample.write_bytes(data)
            assert reminders.default_sound_path()==sample
    finally:
        if old is None:os.environ.pop("WINDIR",None)
        else:os.environ["WINDIR"]=old
    print("PASS: default sound path and valid audible PCM fallback.")


def test_multiple_relocation_notices():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);share=base/"shared";share.mkdir();day="2031-07-01"
            api.today=lambda:day
            api.now=lambda:dt.datetime.fromisoformat(day+"T08:00:00")
            def use(n):
                api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
            def q(sql,args=()):
                with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
            def act(a,**kw):
                with contextlib.closing(api.connect()) as c,c:
                    api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
            def config(create=False):
                result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=5,startup=True,mode="auto",allow_create=create))
                assert not result["error"],result
            def sync_now():
                result=api.sync_request({"op":"now"})
                assert not result["error"],result
                return result
            def add(name,start,end):
                act("task_add",title=name,category_id=cat,planned=day,priority="normal",start_time=start,end_time=end,confirm_past=True)
            use("a");act("category_add",name="diary",diary=True);cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
            config(True);use("b");config()
            use("a");add("a1","08:00","09:00");add("a2","10:00","11:00")
            use("b");add("b1","08:30","09:30");add("b2","10:30","11:30")
            sync_now();use("a");r=sync_now()
            assert r["relocation_notice"]["count"]==2,r
            use("b");r=sync_now();assert r["relocation_notice"]["count"]==2,r
            assert len(q("SELECT id FROM tasks WHERE start_time IS NULL"))==2
            ident=r["relocation_notice"]["id"]
            api.sync_request({"op":"ack_notice","id":ident})
            assert sync_now()["relocation_notice"] is None
    finally:api.DATA,api.DB,api.today,api.now=original
    print("PASS: multi-task relocation count, notice on both devices, no repeat after dismissal.")



def test_diary_push_and_past_confirmation():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp);share=base/"share";share.mkdir()
        day="2030-01-10"
        api.today=lambda:day
        api.now=lambda:dt.datetime(2030,1,10,12,30)
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
        def reject(expected,fn):
            try:fn()
            except expected:return
            raise AssertionError("Expected rejection: "+expected.__name__)
        def create(title,start,end,**kw):
            act("task_add",title=title,category_id=cat,planned=day,priority="normal",start_time=start,end_time=end,**kw)
        def times():
            return {r["title"]:(r["start_time"],r["end_time"]) for r in q("SELECT title,start_time,end_time FROM tasks WHERE category_id=?",(cat,))}
        def sync_now():
            result=api.sync_request({"op":"now"});assert not result["error"],result
        try:
            use("a");act("category_add",name="Diary",diary=True)
            cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
            reject(api.SchedulePast,lambda:create("past","10:00","10:15"))
            assert not times()
            create("past","10:00","10:15",confirm_past=True)
            create("A","13:00","13:30");create("B","13:30","14:00");create("C","14:45","15:15")
            before=times()
            def preview(title,start,end):
                try: create(title,start,end)
                except api.ScheduleConflict as e: return e.placement
                raise AssertionError("missing conflict preview")
            def assert_direct(placement,direction,wanted,title):
                opt=placement["direct"][direction]
                ids={r["id"]:r["title"] for r in placement["rows"]+placement["outside_rows"]}
                predicted=times()
                for ch in opt["changes"]:
                    predicted[ids[ch["id"]]]=(ch["start"],ch["end"])
                predicted[title]=(opt["start"],opt["end"])
                assert predicted==wanted,(predicted,wanted)
            placement=preview("new","13:15","13:45")
            assert times()==before
            assert_direct(placement,"down",{"past":("10:00","10:15"),"A":("13:45","14:15"),"B":("14:15","14:45"),"C":("14:45","15:15"),"new":("13:15","13:45")},"new")
            assert_direct(placement,"up",dict(before,A=("12:15","12:45"),B=("12:45","13:15"),new=("13:15","13:45")),"new")
            reject(api.ScheduleConflict,lambda:create("new","13:15","13:45",schedule_push="down",schedule_layout="stale"))
            assert times()==before
            create("new","13:15","13:45",schedule_push="down",schedule_layout=placement["layout"])
            after=times()
            assert after=={"past":("10:00","10:15"),"A":("13:45","14:15"),"B":("14:15","14:45"),"C":("14:45","15:15"),"new":("13:15","13:45")},after
            act("undo");assert times()==before
            create("new","13:15","13:45",schedule_push="up",schedule_layout=placement["layout"])
            assert times()["A"]==("12:15","12:45") and times()["B"]==("12:45","13:15"),times()
            act("undo");assert times()==before
            # Screenshot regression: 19:21–21:40 hits only the end of the new slot.
            act("category_add",name="Screenshot",diary=True)
            oldcat=cat
            cat=q("SELECT id FROM categories WHERE name='Screenshot'")[0]["id"]
            create("morning","08:00","09:00",confirm_past=True)
            create("short","21:37","21:40");create("last","21:41","22:00")
            screenshot_before=times()
            try:create("screenshot","19:21","21:40")
            except api.ScheduleConflict as e: assert set(e.options)=={"down","move_up"},e.options
            else: raise AssertionError("missing conflict")
            placement=preview("screenshot","19:21","21:40")
            assert_direct(placement,"move_up",dict(screenshot_before,screenshot=("19:18","21:37")),"screenshot")
            assert times()==screenshot_before
            create("screenshot","19:21","21:40",schedule_push="move_up",schedule_layout=placement["layout"])
            assert times()==dict(screenshot_before,screenshot=("19:18","21:37")),times()
            act("undo");assert times()==screenshot_before
            create("screenshot","19:21","21:40",schedule_push="down")
            assert times()=={"morning":("08:00","09:00"),"short":("21:40","21:43"),"last":("21:43","22:02"),"screenshot":("19:21","21:40")},times()
            act("undo");assert times()==screenshot_before
            # An isolated start-side overlap leaves a slot below.
            create("isolated","15:00","15:15")
            before_reverse=times()
            try:create("reverse","15:10","15:30")
            except api.ScheduleConflict as e: assert set(e.options)=={"up","move_down"},e.options
            else: raise AssertionError("missing reverse conflict")
            placement=preview("reverse","15:10","15:30")
            assert_direct(placement,"move_down",dict(before_reverse,reverse=("15:15","15:35")),"reverse")
            assert times()==before_reverse
            create("reverse","15:10","15:30",schedule_push="move_down",schedule_layout=placement["layout"])
            assert times()==dict(before_reverse,reverse=("15:15","15:35")),times()
            act("undo");assert times()==before_reverse
            create("reverse","15:10","15:30",schedule_push="up")
            assert times()["isolated"]==("14:55","15:10"),times()
            act("undo");assert times()==before_reverse
            # Selected insertion boundaries: reproduce screenshots 45/46.
            act("category_add",name="Drag placement",diary=True)
            cat=q("SELECT id FROM categories WHERE name='Drag placement'")[0]["id"]
            for title,start,end in [("A","18:00","19:00"),("B","19:00","19:50"),("C","19:50","20:20"),("D","21:05","22:05")]:
                create(title,start,end)
            original_slots=times()
            def layout_for_new():
                try:create("drag new","18:30","19:30")
                except api.ScheduleConflict as e:return e.placement
                raise AssertionError("missing conflict")
            for direction,index,wanted in [
                ("place_down",1,{"A":("18:00","19:00"),"drag new":("19:00","20:00"),"B":("20:00","20:50"),"C":("20:50","21:20"),"D":("21:20","22:20")}),
                ("place_up",1,{"A":("17:00","18:00"),"drag new":("18:00","19:00"),"B":("19:00","19:50"),"C":("19:50","20:20"),"D":("21:05","22:05")}),
                ("place_up",3,{"A":("17:00","18:00"),"B":("18:00","18:50"),"C":("18:50","19:20"),"drag new":("19:20","20:20"),"D":("21:05","22:05")}),
                ("place_down",3,{"A":("18:00","19:00"),"B":("19:00","19:50"),"C":("19:50","20:20"),"drag new":("20:20","21:20"),"D":("21:20","22:20")})]:
                placement=layout_for_new()
                option=next(x for x in placement["candidates"][direction] if x["position"]==index)
                assert (option["start"],option["end"])==wanted["drag new"],option
                ids={str(r["id"]):r["title"] for r in placement["rows"]}
                predicted=dict(original_slots)
                for change in option["changes"]:
                    predicted[ids[change["id"]]]=(change["start"],change["end"])
                predicted["drag new"]=(option["start"],option["end"])
                assert predicted==wanted,(predicted,wanted)
                assert option["shifted"]==len(option["changes"])
                assert {x["position"] for x in placement["candidates"]["place_down"]}==set(range(5))
                assert {x["position"] for x in placement["candidates"]["place_up"]}==set(range(5))
                reject(api.ScheduleConflict,lambda:create("drag new","18:30","19:30",schedule_push=direction,schedule_position=index,schedule_layout="stale"))
                assert times()==original_slots
                create("drag new","18:30","19:30",schedule_push=direction,schedule_position=index,schedule_layout=placement["layout"])
                assert times()==wanted,(direction,index,times(),wanted)
                act("undo");assert times()==original_slots
            # Disallow moving a completed appointment. Recompute after state change.
            placement=layout_for_new()
            act("complete",id=q("SELECT id FROM tasks WHERE category_id=? AND title='A'",(cat,))[0]["id"])
            reject(api.ScheduleConflict,lambda:create("drag new","18:30","19:30",schedule_push="place_up",schedule_position=1,schedule_layout=placement["layout"]))
            placement=layout_for_new()
            assert not any(x["position"]==1 for x in placement["candidates"]["place_up"])
            act("undo");assert times()==original_slots
            # Persist a chosen insertion and verify convergence below with all categories.
            placement=layout_for_new()
            create("drag new","18:30","19:30",schedule_push="place_down",schedule_position=3,schedule_layout=placement["layout"])
            drag_cat=cat;drag_expected=times()
            cat=oldcat
            create("end","23:00","23:55")
            before=times()
            create("overflow","23:30","23:59",schedule_push="down")
            assert times()["end"]==("23:59","00:54"),times()
            act("undo");assert times()==before
            create("start","00:05","00:25",confirm_past=True)
            before=times()
            create("underflow","00:10","00:30",confirm_past=True,schedule_push="up")
            assert times()["start"]==("23:50","00:10"),times()
            assert q("SELECT planned FROM tasks WHERE title='start'")==[{"planned":"2030-01-09"}]
            act("undo");assert times()==before
            act("complete",id=q("SELECT id FROM tasks WHERE category_id=? AND title='A'",(cat,))[0]["id"])
            reject(api.ScheduleConflict,lambda:create("fixed","13:15","13:25",schedule_push="down"))
            assert times()==before
            result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=5,startup=True,mode="auto",allow_create=True));assert not result["error"],result
            use("b");result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=5,startup=True,mode="auto",allow_create=False));assert not result["error"],result
            assert times()==before
            use("a");create("new","13:45","14:15",schedule_push="down",deadline=day+"T23:59")
            expected=times()
            assert expected["B"]==("14:15","14:45") and expected["C"]==("14:45","15:15"),expected
            assert q("SELECT deadline FROM tasks WHERE title='new'")==[{"deadline":day+"T23:59"}]
            sync_now();use("b");sync_now()
            assert times()==expected,(times(),expected)
            cat=drag_cat;assert times()==drag_expected,(times(),drag_expected)
            assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}]
            assert not q("PRAGMA foreign_key_check")
        finally:api.DATA,api.DB,api.today,api.now=original
    print("PASS: diary cascade both directions, past confirmation, undo, fixed completions, day boundaries, atomic failure, optional deadline, sync.")


def test_journal_future_queue():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);share=base/"shared";share.mkdir()
            clock=[dt.datetime(2031,8,1,12,0)]
            api.today=lambda:clock[0].date().isoformat()
            api.now=lambda:clock[0]
            def use(n):
                api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
            def act(a,**kw):
                with contextlib.closing(api.connect()) as c,c:
                    api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
            def q(sql,args=()):
                with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
            def state(day):
                with contextlib.closing(api.connect()) as c:return api.read_state(c,day)
            def config(create=False):
                result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=5,startup=True,mode="auto",allow_create=create))
                assert not result["error"],result
            def sync_now():
                result=api.sync_request({"op":"now"})
                assert not result["error"],result
            def reject(i,day):
                try:act("journal_future",id=i,day=day)
                except ValueError:return
                raise AssertionError("Invalid completion queued")
            use("a")
            d0=api.today()
            act("task_add",category_id=1,title="completed before queue",planned=d0,priority="normal")
            i=q("SELECT id FROM tasks")[0]["id"]
            reject(i,d0)
            act("complete",id=i)
            old=q("SELECT completed_at FROM tasks WHERE id=?",(i,))
            original_journal=q("SELECT * FROM daily WHERE task_id=?",(i,))
            assert state(d0)["archive"][0]["future_state"] is None
            clock[0]+=dt.timedelta(days=3)
            day=api.today()
            reject(i,day)
            act("journal_future",id=i,day=d0)
            assert state(d0)["archive"][0]["future_state"]=="pending"
            assert state(d0)["daily"][0]["future_state"]=="pending"
            assert q("SELECT completed_at FROM tasks WHERE id=?",(i,))==old
            assert q("SELECT * FROM daily WHERE task_id=?",(i,))==original_journal
            undo_count=q("SELECT COUNT(*) AS n FROM undo_log")
            act("journal_future",id=i,day=d0)
            assert q("SELECT COUNT(*) AS n FROM undo_log")==undo_count
            act("undo")
            assert state(d0)["archive"][0]["future_state"] is None
            assert q("SELECT * FROM daily WHERE task_id=?",(i,))==original_journal
            config(True);use("b");config()
            use("a");act("journal_future",id=i,day=d0);sync_now()
            use("b");sync_now()
            assert state(d0)["archive"][0]["future_state"]=="pending"
            assert not state(day)["tasks"]
            act("future_reopen",id=i,day=day)
            assert state(d0)["archive"][0]["future_state"]=="reopened"
            assert q("SELECT completed_at FROM tasks WHERE id=?",(i,))==old
            assert q("SELECT * FROM daily WHERE task_id=?",(i,))==original_journal
            assert len(state(day)["tasks"])==1
            reject(i,d0)
            sync_now();use("a");sync_now()
            assert state(d0)["archive"][0]["future_state"]=="reopened"
            assert len(state(day)["tasks"])==1
            assert not state("2031-08-02")["daily"] and not state("2031-08-03")["daily"]
            # Diary completions can also be queued without enabling journal status editing.
            act("category_add",name="Diary",diary=True)
            cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
            act("task_add",category_id=cat,title="completed diary",planned=day,priority="normal",start_time="12:00",end_time="13:00")
            k=q("SELECT id FROM tasks WHERE title='completed diary'")[0]["id"]
            act("complete",id=k)
            act("journal_future",id=k,day=day)
            assert next(x for x in state(day)["archive"] if x["id"]==k)["future_state"]=="pending"
            assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}] and not q("PRAGMA foreign_key_check")
    finally:
        api.DATA,api.DB,api.today,api.now=original
    print("PASS: historical completion queue, idempotence, undo, diary, sync, preserved completion and no intervening rows.")

def test_overnight_diary():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);share=root/"shared";share.mkdir()
        d0,d1,d2="2032-05-10","2032-05-11","2032-05-12"
        api.today=lambda:d0
        api.now=lambda:dt.datetime(2032,5,10,12)
        def use(n):
            api.DATA=root/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
        def create(title,day,start,end,**kw):
            act("task_add",category_id=cat,title=title,planned=day,priority="normal",start_time=start,end_time=end,**kw)
        def slots():
            return {r["title"]:(r["planned"],r["start_time"],r["end_time"]) for r in q("SELECT title,planned,start_time,end_time FROM tasks WHERE category_id=?",(cat,))}
        def state(day):
            with contextlib.closing(api.connect()) as c:return api.read_state(c,day)
        def configure(make=False):
            result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=5,startup=True,mode="auto",allow_create=make))
            assert not result["error"],result
        def sync_now():
            result=api.sync_request(dict(op="now"));assert not result["error"],result
        try:
            use("a");act("category_add",name="Overnight",diary=True)
            cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
            create("overnight",d0,"23:30","00:30")
            assert [r["title"] for r in state(d0)["tasks"] if r["category_id"]==cat]==["overnight"]
            assert not [r for r in state(d1)["tasks"] if r["category_id"]==cat]
            try:create("next overlap",d1,"00:00","00:20")
            except api.ScheduleConflict: pass
            else:raise AssertionError("cross-midnight overlap accepted")
            create("early",d1,"00:30","01:30")
            create("later",d1,"01:30","02:30")
            before=slots()
            try:create("new",d0,"23:45","00:45")
            except api.ScheduleConflict as e: placement=e.placement
            else:raise AssertionError("missing conflict")
            assert slots()==before
            selected=next(r for r in placement["candidates"]["place_down"] if r["position"]==1)
            assert (selected["day"],selected["start"],selected["end"])==(d1,"00:30","01:30"),selected
            assert len(selected["changes"])==2
            create("new",d0,"23:45","00:45",schedule_push="place_down",schedule_position=1,schedule_layout=placement["layout"])
            assert slots()=={"overnight":(d0,"23:30","00:30"),"new":(d1,"00:30","01:30"),
                "early":(d1,"01:30","02:30"),"later":(d1,"02:30","03:30")},slots()
            assert {r["title"] for r in state(d1)["tasks"] if r["category_id"]==cat}=={"new","early","later"}
            act("undo");assert slots()==before
            # Cascade crosses two dates, moving a task's start date as well.
            create("insert",d0,"23:00","23:45",schedule_push="down")
            assert slots()["overnight"]==(d0,"23:45","00:45")
            assert slots()["early"]==(d1,"00:45","01:45")
            assert slots()["later"]==(d1,"01:45","02:45")
            act("undo");assert slots()==before
            create("full",d0,"23:00","00:30",schedule_push="down")
            assert slots()["overnight"]==(d1,"00:30","01:30")
            assert slots()["early"]==(d1,"01:30","02:30")
            assert slots()["later"]==(d1,"02:30","03:30")
            assert not q("SELECT d.* FROM daily d JOIN tasks t ON t.id=d.task_id WHERE t.title='overnight' AND d.day=?",(d0,))
            expected=slots()
            configure(True);use("b");configure()
            assert slots()==expected,slots()
            # Independently created cross-date conflicts use the same policy as other collisions.
            create("remote",d2,"00:00","01:00")
            use("a");create("local",d1,"23:30","00:30");sync_now()
            use("b");sync_now();use("a");sync_now();use("b");sync_now()
            for n in ("a","b"):
                use(n)
                pair=q("SELECT title,category_id,start_time,end_time FROM tasks WHERE title IN ('local','remote')")
                assert len(pair)==2 and sum(r["category_id"]==cat for r in pair)==1,pair
                assert sum(r["start_time"] is None for r in pair)==1,pair
                assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}] and not q("PRAGMA foreign_key_check")
        finally:api.DATA,api.DB,api.today,api.now=original
    print("PASS: overnight tasks, date association, cross-day overlap, placement preview, cascade, undo, sync and cross-date conflict.")


def test_workday_rollover():
    """Friday/Saturday independently enabled; manual plans and history survive."""
    import datetime as dt
    original=api.DATA,api.DB,api.today,api.now
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp);share=base/"shared";share.mkdir()
        thu=dt.date(2030,1,10)
        assert thu.weekday()==3
        clock=[thu]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30))
        def day(n):return (thu+dt.timedelta(days=n)).isoformat()
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";api.init()
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c)
                api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
        def advance(n):
            clock[0]=thu+dt.timedelta(days=n)
            with contextlib.closing(api.connect()) as c,c:api.rollover(c);api.sync_capture(c)
        def add(name,n=0,priority="normal",cat=1,**kw):
            act("task_add",title=name,category_id=cat,planned=day(n),priority=priority,notes="",deadline=None,reminder_at=None,**kw)
            return q("SELECT id FROM tasks WHERE title=?",(name,))[0]["id"]
        def planned(i):return q("SELECT planned FROM tasks WHERE id=?",(i,))[0]["planned"]
        def journal(i):return [(r["day"],r["status"]) for r in q("SELECT day,status FROM daily WHERE task_id=? ORDER BY day",(i,))]
        def settings(f,s):act("settings",near_hours=24,rollover_friday=f,rollover_saturday=s,sounds={})
        def flags():
            with contextlib.closing(api.connect()) as c:
                state=api.read_state(c,api.today())
                return state["rollover_friday"],state["rollover_saturday"]
        def configure(create):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=5,startup=True,mode="auto",allow_create=create))
            assert not x["error"],x
        def sync_now():
            x=api.sync_request({"op":"now"});assert not x["error"],x
        try:
            # Four combinations, including a program closed over the weekend.
            for f,s in [(False,False),(True,False),(False,True),(True,True)]:
                clock[0]=thu;use(f"combo-{f}-{s}")
                assert flags()==(False,False)
                if f or s:settings(f,s)
                # Ctrl uses the next eligible day, including all four flag combinations.
                ctrl=add("ctrl")
                act("treated_next",id=ctrl,view_day=day(0))
                dest=1 if f else 2 if s else 3
                assert planned(ctrl)==day(dest) and journal(ctrl)==[(day(0),"treated")]
                act("undo")
                assert planned(ctrl)==day(0) and journal(ctrl)==[(day(0),"pending")]
                normal=add("normal");waiting=add("waiting",priority="waiting")
                friday=add("manual friday",1);sat=add("manual saturday",2)
                act("category_add",name="Diary",diary=True)
                cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
                diary=add("manual diary",1,cat=cat,start_time="16:00",end_time="17:00")
                advance(3)
                assert planned(normal)==planned(friday)==planned(sat)==planned(waiting)==day(3)
                assert journal(normal)==[(day(n),"pending") for n in [0]+([1] if f else [])+([2] if s else [])+[3]],journal(normal)
                assert journal(friday)==[(day(n),"pending") for n in [1]+([2] if s else [])+[3]],journal(friday)
                assert journal(sat)==[(day(2),"pending"),(day(3),"pending")]
                assert journal(waiting)==[(day(3),"pending")]
                assert planned(diary)==day(1) and journal(diary)==[(day(1),"pending")]
                assert flags()==(f,s)
                assert q("PRAGMA integrity_check")==[{"integrity_check":"ok"}] and not q("PRAGMA foreign_key_check")
            # Turning on Friday after Thursday's transition does not pull a
            # task back from Sunday. The next weekend observes the new flags.
            clock[0]=thu;use("changes")
            i=add("old")
            advance(1);assert planned(i)==day(3) and journal(i)==[(day(0),"pending")]
            settings(True,True)
            assert planned(i)==day(3) and journal(i)==[(day(0),"pending")]
            f=add("friday",1);advance(2)
            assert planned(f)==day(2) and planned(i)==day(3)
            settings(False,False)
            assert planned(f)==day(2)
            advance(3);assert journal(i)==[(day(0),"pending"),(day(3),"pending")]
            assert journal(f)==[(day(1),"pending"),(day(2),"pending"),(day(3),"pending")]
            advance(7);settings(True,False);advance(8)
            assert planned(i)==day(8)
            advance(9);assert planned(i)==day(10)
            # Ctrl respects work days; explicit Alt/manual planning remains unrestricted.
            clock[0]=thu;use("explicit")
            i=add("ctrl");act("treated_next",id=i);assert planned(i)==day(3)
            j=add("alt");act("treated_schedule",id=j,day=day(2),source_day=day(0));assert planned(j)==day(2)
            advance(1);assert planned(i)==day(3) and planned(j)==day(2)
            # Undo of a settings save is forward-only like any other save.
            settings(True,True);act("undo");assert flags()==(False,False)
            # Extended Thursday, after Friday rollover and a change of work days.
            clock[0]=thu;use("extended-weekend")
            settings(True,True)
            e=add("extended transfer");handled=add("handled Friday")
            advance(1);act("treated",id=handled)
            settings(False,False);act("extended_day",day=day(0))
            assert journal(e)==[(day(0),"pending"),(day(1),"pending")]
            act("treated_next",id=e,view_day=day(0))
            assert planned(e)==day(3) and journal(e)==[(day(0),"treated")]
            act("undo")
            assert planned(e)==day(1) and journal(e)==[(day(0),"pending"),(day(1),"pending")]
            before=journal(handled)
            try:act("treated_next",id=handled,view_day=day(0))
            except ValueError:pass
            else:raise AssertionError("intervening actual treatment must not be discarded")
            assert journal(handled)==before and planned(handled)==day(1)
            act("treated_next",id=e,view_day=day(0));act("extended_day",day=None)
            advance(3)
            assert planned(e)==day(3) and journal(e)==[(day(0),"treated"),(day(3),"pending")]
            # Shared flags are independent sync entities; both edits merge.
            clock[0]=thu;use("a");i=add("shared")
            configure(True);use("b");configure(False);assert flags()==(False,False)
            use("a");settings(True,False)
            use("b");settings(False,True)
            sync_now();use("a");sync_now();assert flags()==(True,True)
            use("b");sync_now();assert flags()==(True,True)
            use("a")
            advance(1);assert planned(i)==day(1)
            sync_now();use("b");sync_now();assert planned(i)==day(1)
            advance(2);sync_now();use("a");sync_now();assert planned(i)==day(2)
            settings(False,False);sync_now();use("b");sync_now()
            assert flags()==(False,False) and planned(i)==day(2)
            assert journal(i)==[(day(0),"pending"),(day(1),"pending"),(day(2),"pending")]
            advance(3);sync_now();use("a");sync_now();assert planned(i)==day(3)
        finally:api.DATA,api.DB,api.today,api.now=original
    print("PASS: four workday combinations, explicit weekend plans, no retroactive change, settings undo, independent sync and weekend rollover.")


def test_journal_hide_extended_recovery():
    import datetime as dt
    original=(api.DATA,api.DB,api.today,api.now)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared";share.mkdir()
        clock=[dt.date(2030,1,7)]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(13,0))
        def use(n):
            api.DATA=base/n;api.DB=api.DATA/"tasks.sqlite3";init_all_days()
        def act(a,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c)
                api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
        def state(day=None):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c)
                return api.read_state(c,day or api.operating_day(c))
        def q(sql,args=()):
            with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
        def add(name,day=None,cat=1,**kw):
            act("task_add",title=name,category_id=cat,planned=day or state()["today"],priority="normal",notes="",**kw)
            return q("SELECT id FROM tasks WHERE title=?",(name,))[0]["id"]
        def configure(create):
            x=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=5,startup=True,mode="auto",allow_create=create))
            assert not x["error"],x
        def sync_now():
            x=api.sync_request({"op":"now"});assert not x["error"],x
        def visible(i,day):
            return any(r["task_id"]==i for r in state(day)["daily"])
        def recover(i):
            with contextlib.closing(api.connect()) as c:
                item=next(x for x in api.recovery_list(c) if x["id"]==str(i))
            act("recover_task",id=item["id"],token=item["token"])
        try:
            use("a"); d0=api.today(); i=add("one"); k=add("two")
            act("treated_partial",id=i)
            configure(True);use("b");configure(False);use("a")
            clock[0]+=dt.timedelta(days=1);d1=api.today()
            assert visible(i,d0) and visible(i,d1)
            act("journal_hide",id=i,day=d0)
            assert not visible(i,d0) and visible(i,d1)
            assert any(x["id"]==i for x in state()["tasks"])
            act("undo");assert visible(i,d0)
            act("journal_hide",id=i,day=d1);assert not visible(i,d1)
            sync_now();use("b");sync_now()
            assert visible(i,d0) and not visible(i,d1)
            assert any(x["id"]==i for x in state()["tasks"])
            use("a");sync_now();assert not visible(i,d1)
            # Hide completion in journal without deleting archive or prior history.
            act("complete",id=k)
            act("journal_hide",id=k,day=d1)
            assert visible(k,d0) and not visible(k,d1)
            assert any(x["id"]==k for x in state()["archive"])
            sync_now();use("b");sync_now()
            assert visible(k,d0) and not visible(k,d1)
            assert any(x["id"]==k for x in state()["archive"])
            use("a")
            # Both work and journal hard deletes require confirmation and support undo.
            try: act("purge_task",id=i,from_journal=True)
            except ValueError: pass
            else: raise AssertionError("Unconfirmed purge accepted")
            try: act("purge_task",id=i,from_work=True)
            except ValueError: pass
            else: raise AssertionError("Unconfirmed work purge accepted")
            def snapshot(i):
                return [q("SELECT * FROM "+table+" WHERE "+key+"=? ORDER BY "+order,(i,))
                        for table,key,order in (("tasks","id","id"),("daily","task_id","day"),
                                                ("completion_meta","task_id","task_id"),("completion_future","task_id","task_id"))]
            before_i,before_k=snapshot(i),snapshot(k)
            undo_count=q("SELECT COUNT(*) AS n FROM undo_log")[0]["n"]
            act("purge_task",id=i,from_work=True,confirmed=True)
            assert not any(snapshot(i))
            assert q("SELECT COUNT(*) AS n FROM undo_log")[0]["n"]==min(20,undo_count+1)
            act("purge_task",id=k,from_journal=True,confirmed=True)
            assert not any(snapshot(k))
            # The deletion reaches the second device before Undo.
            sync_now();use("b");sync_now();assert not q("SELECT * FROM tasks WHERE id IN (?,?)",(i,k))
            use("a");act("undo");assert snapshot(k)==before_k and not any(snapshot(i))
            act("undo");assert snapshot(i)==before_i
            sync_now();use("b");sync_now()
            assert snapshot(i)==before_i and snapshot(k)==before_k
            use("a");act("purge_task",id=i,from_journal=True,confirmed=True)
            act("purge_task",id=k,from_journal=True,confirmed=True)
            sync_now();use("b");sync_now();assert not q("SELECT * FROM tasks WHERE id IN (?,?)",(i,k))
            use("a");recover(i);recover(k)
            assert visible(i,d0) and not visible(i,d1)
            assert any(x["id"]==i for x in state()["tasks"])
            assert any(x["id"]==k for x in state()["archive"]) and visible(k,d0) and not visible(k,d1)
            sync_now();use("b");sync_now()
            assert any(x["id"]==i for x in state()["tasks"])
            assert visible(k,d0) and not visible(k,d1)
            # Extend prior date, add normal and diary items, complete one,
            # reopen mode after multiple state requests, then roll forward.
            use("a");act("extended_day",day=d0)
            assert state()["day"]==state()["today"]==d0
            j=add("past new")
            z=add("past completed")
            act("category_add",name="schedule",diary=True)
            cat=q("SELECT id FROM categories WHERE diary=1")[0]["id"]
            diary=add("past diary",cat=cat,start_time="08:00",end_time="09:00",confirm_past=True)
            assert all(x["planned"]==d0 for x in state()["tasks"] if x["id"] in (j,z,diary))
            assert visible(j,d0) and visible(diary,d0)
            act("complete",id=z);assert next(x for x in state()["archive"] if x["id"]==z)["completed_at"]==d0+"T23:59:59"
            act("extended_day",day=None)
            assert next(x for x in state()["tasks"] if x["id"]==j)["planned"]==d1
            assert not any(x["id"]==diary for x in state()["tasks"]) and visible(diary,d0)
            # Non-synced recovery from a local backup.
            use("offline")
            x=add("backup-only")
            api.backup(api.DATA/"backups"/"recovery-test.sqlite3")
            act("purge_task",id=x)
            other=add("untouched")
            recover(x)
            assert {r["id"] for r in state()["tasks"]}=={x,other}
            reminder=add("delivered reminder",reminder_at=d1+"T14:00")
            token=q("SELECT reminder_token FROM tasks WHERE id=?",(reminder,))[0]["reminder_token"]
            with contextlib.closing(api.connect()) as c,c:
                c.execute("INSERT INTO reminder_delivered(token) VALUES (?)",(token,))
            act("purge_task",id=reminder,from_work=True,confirmed=True)
            assert not q("SELECT * FROM reminder_delivered WHERE token=?",(token,))
            act("undo")
            assert q("SELECT reminder_token FROM tasks WHERE id=?",(reminder,))[0]["reminder_token"]==token
            assert q("SELECT * FROM reminder_delivered WHERE token=?",(token,))
            assert not q("PRAGMA foreign_key_check")
        finally: api.DATA,api.DB,api.today,api.now=original
    print("PASS: day-only hide, undo, two-device sync, archive integrity, confirmed purge, selective recovery from sync and backup, extended-day new tasks and rollover.")

def test_diary_parity():
    """Diary appointments use normal treatment actions without automatic carryover."""
    import datetime as dt
    original=api.DATA,api.DB,api.today,api.now
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);share=base/'shared';share.mkdir()
            start=dt.date(2030,1,10);clock=[start]
            def day(n):return (start+dt.timedelta(days=n)).isoformat()
            api.today=lambda:clock[0].isoformat()
            api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,0))
            def use(name):
                api.DATA=base/name;api.DB=api.DATA/'tasks.sqlite3';api.init()
            def act(a,**kw):
                with contextlib.closing(api.connect()) as c,c:
                    api.rollover(c);api.sync_capture(c);api.dispatch(c,dict(action=a,**kw));api.sync_capture(c,False)
            def q(sql,args=()):
                with contextlib.closing(api.connect()) as c:return [dict(r) for r in c.execute(sql,args)]
            def hist(i):return [(r['day'],r['status']) for r in q('SELECT day,status FROM daily WHERE task_id=? ORDER BY day',(i,))]
            def task(i):return q('SELECT * FROM tasks WHERE id=?',(i,))[0]
            def state(d):
                with contextlib.closing(api.connect()) as c:return api.read_state(c,d)
            def change(i,d,old,new):act('journal_status',id=i,day=d,expected_status=old,status=new)
            def add(title,h,n=0,priority='normal'):
                act('task_add',title=title,category_id=cat,planned=day(n),priority=priority,start_time=f'{h:02d}:00',end_time=f'{h:02d}:30',confirm_past=True,notes='keep',deadline=day(10)+'T18:00',reminder_at=day(9)+'T09:00')
                return q('SELECT id FROM tasks WHERE title=?',(title,))[0]['id']
            def advance(n):
                clock[0]=start+dt.timedelta(days=n)
                with contextlib.closing(api.connect()) as c,c:api.rollover(c);api.sync_capture(c)
            def config(create):
                r=api.sync_request(dict(op='configure',enabled=True,path=str(share),interval=60,startup=True,mode='auto',allow_create=create));assert not r['error'],r
            def sync():
                r=api.sync_request({'op':'now'});assert not r['error'],r
            def reject(fn):
                try:fn()
                except api.ScheduleConflict:return
                raise AssertionError('Conflicting appointment accepted')
            use('a');act('category_add',name='Diary',diary=True);cat=q('SELECT id FROM categories WHERE diary=1')[0]['id']
            normal=add('untouched',8);waiting=add('waiting',9,priority='waiting');partial=add('partial',10);done=add('done',11)
            ctrl=add('ctrl',13,priority='waiting');alt=add('alt',14);blocked=add('blocked',15);add('occupied',15,3)
            # Current journal changes restore or terminate the real task, with Undo.
            change(partial,day(0),'pending','partial');change(partial,day(0),'partial','treated')
            change(partial,day(0),'treated','cancelled');assert task(partial)['deleted_at']
            change(partial,day(0),'cancelled','pending');assert not task(partial)['deleted_at']
            change(partial,day(0),'pending','partial')
            change(done,day(0),'pending','completed');assert task(done)['completed_at']
            change(done,day(0),'completed','pending');assert not task(done)['completed_at']
            change(done,day(0),'pending','completed')
            # All combinations of weekend settings affect explicit Ctrl.
            for fri,sat,target in [(False,False,3),(True,False,1),(False,True,2),(True,True,1)]:
                act('settings',near_hours=24,rollover_friday=fri,rollover_saturday=sat)
                act('treated_next',id=ctrl);assert task(ctrl)['planned']==day(target) and hist(ctrl)==[(day(0),'treated')]
                assert task(ctrl)['start_time']=='13:00' and task(ctrl)['end_time']=='13:30'
                act('undo');assert hist(ctrl)==[(day(0),'pending')]
            act('settings',near_hours=24,rollover_friday=False,rollover_saturday=False)
            before=task(blocked),hist(blocked),q('SELECT id FROM undo_log')
            reject(lambda:act('treated_next',id=blocked));assert (task(blocked),hist(blocked),q('SELECT id FROM undo_log'))==before
            reject(lambda:act('treated_schedule',id=blocked,source_day=day(0),day=day(3)));assert (task(blocked),hist(blocked),q('SELECT id FROM undo_log'))==before
            act('treated_next',id=ctrl);act('treated_schedule',id=alt,source_day=day(0),day=day(4))
            assert task(alt)['planned']==day(4) and hist(alt)==[(day(0),'treated')]
            assert task(alt)['deadline']==day(10)+'T18:00' and task(alt)['reminder_at']==day(9)+'T09:00'
            # Category changes use required hours and keep the optional deadline.
            act('task_add',title='convert',category_id=1,planned=day(0),priority='normal',notes='keep',deadline=day(10)+'T18:00')
            i=q("SELECT id FROM tasks WHERE title='convert'")[0]['id']
            edit=dict(id=i,title='convert',category_id=cat,planned=day(0),priority='normal',notes='keep',deadline=day(10)+'T18:00',start_time='17:00',end_time='17:30')
            act('task_edit',**edit);assert task(i)['category_id']==cat and task(i)['start_time']=='17:00'
            act('task_edit',**dict(edit,category_id=1,start_time=None,end_time=None));assert task(i)['category_id']==1 and task(i)['start_time'] is None
            act('undo');assert task(i)['category_id']==cat and task(i)['deadline']==day(10)+'T18:00'
            config(True);use('b');config(False);use('a');advance(3)
            for t,st in [(normal,'pending'),(waiting,'pending'),(partial,'partial'),(done,'completed'),(blocked,'pending')]:
                assert task(t)['planned']==day(0) and hist(t)==[(day(0),st)],(t,hist(t))
                assert not any(x['id']==t for x in state(day(3))['tasks'])
            # Past status corrections remain on the original day. Pending records
            # on explicitly moved diary tasks must survive sync, including waiting.
            change(normal,day(0),'pending','partial');assert task(normal)['planned']==day(0)
            change(ctrl,day(0),'treated','pending');assert hist(ctrl)==[(day(0),'pending'),(day(3),'pending')]
            change(waiting,day(0),'pending','treated');change(waiting,day(0),'treated','pending')
            change(done,day(0),'completed','partial');assert task(done)['planned']==day(3) and not task(done)['completed_at']
            assert hist(done)==[(day(0),'partial'),(day(3),'pending')]
            sync();use('b');sync()
            for t,expected in [(normal,[(day(0),'partial')]),(waiting,[(day(0),'pending')]),(ctrl,[(day(0),'pending'),(day(3),'pending')]),(done,[(day(0),'partial'),(day(3),'pending')]),(alt,[(day(0),'treated')])]:
                assert hist(t)==expected,(t,hist(t),expected)
            advance(5)
            assert task(ctrl)['planned']==day(3) and task(alt)['planned']==day(4) and task(done)['planned']==day(3)
            assert hist(alt)==[(day(0),'treated'),(day(4),'pending')]
            # Extended day allows editing the original diary appointment.
            act('extended_day',day=day(0));assert any(t['id']==normal for t in state(day(0))['tasks'])
            change(normal,day(0),'partial','treated');assert task(normal)['planned']==day(0)
            act('extended_day',day=None);assert not any(t['id']==normal for t in state(day(5))['tasks'])
            sync();use('a');sync();assert hist(normal)==[(day(0),'treated')]
            for n in ('a','b'):
                use(n);assert q('PRAGMA integrity_check')==[{'integrity_check':'ok'}] and not q('PRAGMA foreign_key_check')
    finally:api.DATA,api.DB,api.today,api.now=original
    print('PASS: diary current/historical statuses, explicit Ctrl/Alt, all workdays, conflict rollback, category edit/deadline, waiting history, no rollover, undo and two-device sync.')

def test_diary_reminder_eligibility():
    import sqlite3
    from reminders import REMINDER_ACTIVE_SQL
    with contextlib.closing(sqlite3.connect(":memory:")) as c:
        c.executescript("""CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE tasks(id INTEGER,start_time TEXT,planned TEXT,reminder_at TEXT);
            INSERT INTO settings VALUES('extended_day','2030-01-13');
            INSERT INTO tasks VALUES
              (1,NULL,'2030-01-10','2030-01-10T09:00'),
              (2,'09:00','2030-01-10','2030-01-10T09:00'),
              (3,'09:00','2030-01-10','2030-01-14T09:00'),
              (4,'09:00','2030-01-13','2030-01-13T09:00');""")
        sql="SELECT id FROM tasks t WHERE "+REMINDER_ACTIVE_SQL+" ORDER BY id"
        assert c.execute(sql).fetchall()==[(1,),(3,),(4,)]
        c.execute("UPDATE settings SET value='2030-01-10' WHERE key='extended_day'")
        assert c.execute(sql).fetchall()==[(1,),(2,),(3,),(4,)]
    print("PASS: reminder eligibility for normal tasks, explicit later diary reminders, expired appointments and extended day.")

if __name__=="__main__":
    test()
    test_scheduled_treatment()
    test_duplicate_task()
    test_install_order()
    test_automatic_midnight_resolution()
    test_field_level_merge()
    test_waiting_priority()
    test_historical_titles()

    test_treatment_modes()

    test_diary_categories()
    test_diary_overlap_policies()
    test_journal_status_edit()
    test_current_status_transitions()

    test_future_continuation_and_defaults()
    test_default_reminder_sound()
    test_multiple_relocation_notices()

    test_diary_push_and_past_confirmation()

    test_journal_future_queue()

    test_overnight_diary()

    test_workday_rollover()

    test_journal_hide_extended_recovery()

    test_diary_parity()
    test_diary_reminder_eligibility()
