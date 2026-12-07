"""Regression tests for early treatment and continuation controls."""
import contextlib
import datetime as dt
import tempfile
from pathlib import Path
import server as api

def test():
    original=api.DATA,api.DB,api.today,api.now
    with tempfile.TemporaryDirectory() as tmp:
        try:
            api.DATA=Path(tmp); api.DB=api.DATA/"tasks.sqlite3"
            api.today=lambda:"2026-12-07"
            api.now=lambda:dt.datetime(2026,12,7,12,0)
            api.init()
            with contextlib.closing(api.connect()) as c,c:
                day="2026-12-07"; future="2026-12-10"
                def action(name,**kw):
                    api.dispatch(c,dict(action=name,**kw))
                def add(title,planned=day):
                    action("task_add",title=title,category_id=1,planned=planned,priority="normal",notes="",deadline=None,reminder_at=None)
                    return c.execute("SELECT id FROM tasks WHERE title=?",(title,)).fetchone()[0]
                def row(i): return c.execute("SELECT * FROM tasks WHERE id=?",(i,)).fetchone()
                def daily(i,d): return c.execute("SELECT * FROM daily WHERE task_id=? AND day=?",(i,d)).fetchone()
                i=add("early",future)
                action("treated_partial",id=i,view_day=future)
                assert row(i)["planned"]==future and daily(i,day)["status"]=="partial"
                assert not daily(i,future)
                assert api.read_state(c,future)["tasks"][0]["status"]=="partial"
                assert not any(t["id"]==i for t in api.read_state(c,day)["tasks"])
                action("untreated",id=i,view_day=future)
                assert not daily(i,day)
                action("treated",id=i,view_day=future)
                assert daily(i,day)["status"]=="treated"
                action("journal_status",id=i,day=day,status="partial",expected_status="treated",keep_planned=True,view_day=future)
                assert row(i)["planned"]==future
                action("complete",id=i,view_day=future,future=True)
                assert row(i)["completed_at"][:10]==day and daily(i,day)["status"]=="completed"
                assert not daily(i,future)
                action("future_remove",id=i)
                assert row(i)["future_state"] is None and daily(i,day)["status"]=="completed"
                action("undo")
                assert row(i)["future_state"]=="pending"
                action("future_reopen",id=i,day=future)
                child=api.continuation_id(i)
                assert row(child)["planned"]==future
                state=api.read_state(c,day)
                for rec in [next(t for t in state["archive"] if t["id"]==i),next(t for t in state["daily"] if t["task_id"]==i),api.task_history(c,i)["history"][0]]:
                    assert rec["continuation_day"]==future and rec["continuation_id"]==child
                action("future_cancel",id=i,expected_day=future)
                assert row(child) is None and row(i)["future_state"] is None
                assert daily(i,day)["status"]=="completed"
                action("undo")
                assert row(child) and row(i)["future_state"]=="reopened"
                action("future_cancel",id=i,expected_day=future)
                action("journal_future",id=i,day=day)
                action("future_reopen",id=i,day=future)
                assert row(child) and row(i)["future_state"]=="reopened"
                action("treated_partial",id=child,view_day=future)
                c.commit()
                try:
                    with c:
                        action("future_cancel",id=i,expected_day=future)
                except ValueError:
                    pass
                else: raise AssertionError("already treated continuation was cancelled")
                assert row(child)
                # Extended mode records treatment on its selected operating day.
                k=add("extended",future)
                action("extended_day",day="2026-12-06")
                action("treated_partial",id=k,view_day=future)
                assert daily(k,"2026-12-06")["status"]=="partial" and not daily(k,day)
                assert not any(t["id"]==k for t in api.read_state(c,"2026-12-06")["tasks"])
                action("complete",id=k,view_day=future)
                assert daily(k,"2026-12-06")["status"]=="completed" and row(k)["completed_at"].startswith("2026-12-06")
                assert not c.execute("PRAGMA foreign_key_check").fetchall()
        finally:
            api.DATA,api.DB,api.today,api.now=original
    print("PASS: early treatment, extended day, queue removal, continuation link/cancel/undo and protection of handled continuation")

if __name__=="__main__": test()
