"""Regression tests for the read-only upcoming view (temporary database)."""
import contextlib
import datetime as dt
import tempfile
from pathlib import Path
import server as api

def test_upcoming():
    original=api.DATA,api.DB
    with tempfile.TemporaryDirectory() as tmp:
        try:
            api.DATA=Path(tmp); api.DB=api.DATA/"tasks.sqlite3"
            api.init()
            with contextlib.closing(api.connect()) as c,c:
                today=api.operating_day(c)
                def day(n): return (dt.date.fromisoformat(today)+dt.timedelta(days=n)).isoformat()
                def add(title,category,planned,priority="normal"):
                    api.dispatch(c,dict(action="task_add",title=title,category_id=category,planned=planned,priority=priority,notes="",deadline=None,reminder_at=None))
                    return c.execute("SELECT id FROM tasks WHERE title=?",(title,)).fetchone()[0]
                add("Today",1,today)
                add("Later",1,day(12))
                first=add("First",1,day(1))
                c.execute("UPDATE tasks SET created=? WHERE id=?",("2024-01-02T12:34:56",first))
                add("Waiting",2,day(1),"waiting")
                add("Far",2,day(365))
                deleted=add("Deleted",1,day(3))
                completed=add("Completed",1,day(4))
                c.execute("UPDATE tasks SET deleted_at=? WHERE id=?",(api.stamp(),deleted))
                c.execute("UPDATE tasks SET completed_at=? WHERE id=?",(api.stamp(),completed))
                before=c.total_changes
                assert [r["title"] for r in api.upcoming_tasks(c)]==["First","Waiting","Later","Far"]
                assert [r["title"] for r in api.upcoming_tasks(c,1)]==["First","Later"]
                assert api.upcoming_tasks(c,1)[0]["created"]=="2024-01-02T12:34:56"
                assert next(r for r in api.read_state(c,day(1))["tasks"] if r["id"]==first)["created"]=="2024-01-02T12:34:56"
                assert [r["title"] for r in api.upcoming_tasks(c,2)]==["Waiting","Far"]
                assert not api.upcoming_tasks(c,3)
                assert not api.upcoming_tasks(c,99999)
                assert c.total_changes==before
                assert [r["title"] for r in api.read_state(c,today)["tasks"]]==["Today"]
                assert {r["title"] for r in api.read_state(c,day(1))["tasks"]}=={"First","Waiting"}
                assert c.total_changes==before
        finally: api.DATA,api.DB=original
    print("PASS: upcoming chronological grouping, category filtering, exclusion, read-only and unchanged daily view")
if __name__=="__main__": test_upcoming()
