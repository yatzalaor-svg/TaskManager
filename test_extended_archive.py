"""Regression: operating day, destination day, early treatment, and archive purge."""
import contextlib
import datetime as dt
import tempfile
from pathlib import Path
import server as api

def test():
    original=api.DATA,api.DB,api.today,api.now
    with tempfile.TemporaryDirectory() as tmp:
        try:
            api.DATA=Path(tmp);api.DB=api.DATA/"tasks.sqlite3"
            clock=[dt.date(2026,12,8)]
            api.today=lambda:clock[0].isoformat()
            api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30,0))
            api.init()
            old="2026-12-08";current="2026-12-09";future="2026-12-10"
            with contextlib.closing(api.connect()) as c,c:
                c.execute("INSERT OR REPLACE INTO settings VALUES ('rollover_friday','1')")
                def act(name,**kw):
                    api.dispatch(c,dict(action=name,**kw))
                def add(title,day=old,priority="normal"):
                    act("task_add",title=title,category_id=1,planned=day,priority=priority,notes="")
                    return c.execute("SELECT id FROM tasks WHERE title=?",(title,)).fetchone()[0]
                def live(i,day):
                    return next((r for r in api.read_state(c,day)["tasks"] if r["id"]==i),None)
                def journal(i,day):
                    return next((r for r in api.journal_rows(c,day) if r["task_id"]==i),None)
                def record(i):
                    return c.execute("SELECT * FROM tasks WHERE id=?",(i,)).fetchone()
                def assert_pending(i,day):
                    row=live(i,day)
                    assert row and row["status"]=="pending" and not row.get("action_day"),(i,day,row)
                def reject(name,**kw):
                    try: act(name,**kw)
                    except ValueError: return
                    raise AssertionError("invalid action accepted")
                move,shift,partial,alt,done,early,legacy=[add(x) for x in ("move","shift","partial","alt","done","early","legacy")]
                scheduled=add("early future",future)
                clock[0]=dt.date.fromisoformat(current)
                api.rollover(c)
                act("extended_day",day=old)
                assert all(live(i,old) for i in (move,shift,partial,alt,done,early,legacy))
                # Ctrl moves to the calendar day, although rollover already did so.
                act("treated_next",id=move,view_day=old)
                assert not live(move,old) and journal(move,old)["status"]=="treated"
                assert_pending(move,current)
                assert journal(move,current)["status"]=="pending"
                act("undo")
                assert live(move,old)["status"]=="pending"
                act("treated_next",id=move,view_day=old)
                # Shift deliberately stays on the operating day; regular treatment too.
                act("treated",id=shift,view_day=old)
                assert live(shift,old)["status"]=="treated"
                assert_pending(shift,current)
                act("treated_partial",id=partial,view_day=old)
                assert live(partial,old)["status"]=="partial"
                assert_pending(partial,current)
                act("untreated",id=partial,view_day=old)
                assert live(partial,old)["status"]=="pending"
                # Alt to later day has no gap records.
                act("treated_schedule",id=alt,source_day=old,day=future,view_day=old)
                assert not live(alt,old) and journal(alt,old)["status"]=="treated"
                assert not journal(alt,current)
                assert_pending(alt,future)
                # Explicit early treatment still appears on the chosen future row,
                # but no treatment is recorded in its future journal.
                act("treated_partial",id=scheduled,view_day=future)
                assert live(scheduled,future)["status"]=="partial"
                assert live(scheduled,future)["action_day"]==old
                assert not live(scheduled,old) and not journal(scheduled,future)
                act("untreated",id=scheduled,view_day=future)
                assert not journal(scheduled,old)
                assert_pending(scheduled,future)
                # A carried task already has a historical row; cancelling an early
                # treatment from the calendar-day view must preserve that row.
                act("treated_partial",id=early,view_day=current)
                assert live(early,current)["status"]=="partial"
                act("untreated",id=early,view_day=current)
                assert journal(early,old)["status"]=="pending"
                assert_pending(early,current)
                # An existing 6.4.8 Ctrl transfer can be inferred from its undo log.
                act("treated_next",id=legacy,view_day=old)
                c.execute("DELETE FROM settings WHERE key=?",(api.treatment_view_key(old,legacy),))
                assert not live(legacy,old)
                assert_pending(legacy,current)
                # Regular completion stays on the operating day at the established hour.
                act("complete",id=done,view_day=old)
                assert record(done)["completed_at"]==old+"T23:59:59"
                assert journal(done,old)["status"]=="completed" and not journal(done,current)
                # Archive confirmation and full undo, including historical rows.
                before=api.task_history(c,done)
                reject("purge_task",id=done,from_archive=True)
                assert record(done)
                act("purge_task",id=done,from_archive=True,confirmed=True)
                assert not record(done) and not journal(done,old)
                act("undo")
                assert api.task_history(c,done)==before and record(done)["completed_at"]==old+"T23:59:59"
                # End extension, re-enter and keep both action modes distinct.
                act("extended_day",day=None)
                assert_pending(move,current)
                assert_pending(shift,current)
                act("extended_day",day=old)
                assert not live(move,old) and live(shift,old)["status"]=="treated"
                assert_pending(move,current)
                act("extended_day",day=None)
                # Normal-day transfer no longer displays today's treatment tomorrow.
                i=add("normal transfer",current)
                act("treated_next",id=i,view_day=current)
                assert_pending(i,future) and journal(i,current)["status"]=="treated"
                assert not c.execute("PRAGMA foreign_key_check").fetchall()
                assert c.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: extended-day Ctrl/Shift/Alt/ordinary treatment, separate destination, undo, early treatment, legacy transfer, archive purge and integrity")

def test_sync():
    original=api.DATA,api.DB,api.today,api.now
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); share=base/"shared"; share.mkdir()
        clock=[dt.date(2026,12,8)]
        api.today=lambda:clock[0].isoformat()
        api.now=lambda:dt.datetime.combine(clock[0],dt.time(12,30))
        old="2026-12-08"; current="2026-12-09"
        def use(device):
            api.DATA=base/device;api.DB=api.DATA/"tasks.sqlite3";api.init()
        def act(name,**kw):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c)
                api.dispatch(c,dict(action=name,**kw));api.sync_capture(c,name=="extended_day")
        def configure(create=False):
            result=api.sync_request(dict(op="configure",enabled=True,path=str(share),interval=60,startup=True,mode="auto",allow_create=create))
            assert not result["error"],result
        def exchange():
            result=api.sync_request({"op":"now"})
            assert not result["error"] and not result["conflicts"],result
        def history(i):
            with contextlib.closing(api.connect()) as c:
                return [(r["day"],r["status"]) for r in api.task_history(c,i)["history"]]
        def state(day):
            with contextlib.closing(api.connect()) as c,c:
                api.rollover(c);api.sync_capture(c)
                return api.read_state(c,day)
        try:
            use("a")
            for title in ("carry","archive"):
                act("task_add",title=title,category_id=1,planned=old,priority="normal",notes="")
            with contextlib.closing(api.connect()) as c:
                ids={r["title"]:r["id"] for r in c.execute("SELECT id,title FROM tasks")}
            carry,arch=ids["carry"],ids["archive"]
            act("complete",id=arch,view_day=old)
            configure(True);use("b");configure()
            clock[0]=dt.date.fromisoformat(current)
            use("a");state(current);act("extended_day",day=old)
            act("treated_next",id=carry,view_day=old);exchange()
            use("b");exchange()
            assert history(carry)==[(current,"pending"),(old,"treated")]
            assert next(t for t in state(current)["tasks"] if t["id"]==carry)["status"]=="pending"
            use("a");exchange()
            assert not any(t["id"]==carry for t in state(old)["tasks"])
            act("purge_task",id=arch,from_archive=True,confirmed=True);exchange()
            use("b");exchange()
            assert not any(t["id"]==arch for t in state(current)["archive"])
            use("a");act("undo");exchange()
            use("b");exchange()
            assert history(arch)==[(old,"completed")]
            assert any(t["id"]==arch for t in state(current)["archive"])
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: two-device extended-day journal and archive delete/undo convergence")

if __name__=="__main__":
    test()
    test_sync()
