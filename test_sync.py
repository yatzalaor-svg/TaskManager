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
if __name__=="__main__":test()
