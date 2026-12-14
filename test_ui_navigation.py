"""Browser regression tests for 6.4.13; run with Playwright and Chromium installed.
No runtime dependencies are added to Task Manager. All data is temporary.
"""
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import statistics
import tempfile
from urllib.parse import urlsplit, parse_qs
from playwright.sync_api import sync_playwright
import server as api

ROOT = Path(__file__).resolve().parent
DAY, PAST, FUTURE = "2026-12-10", "2026-12-09", "2026-12-11"
IDS = ["showCompleted", "byPriority", "hideWaiting", "hideEmpty"]

def fixtures(include_diary=False):
    original = api.DATA, api.DB, api.today, api.now
    with tempfile.TemporaryDirectory() as tmp:
        try:
            api.DATA = Path(tmp)
            api.DB = api.DATA / "tasks.sqlite3"
            api.today = lambda: PAST
            api.now = lambda: dt.datetime(2026,12,9,12)
            api.init()
            with contextlib.closing(api.connect()) as c, c:
                def act(action, **kw):
                    api.dispatch(c, dict(action=action, **kw))
                def add(title, day, category=1, priority="normal"):
                    act("task_add", title=title, category_id=category, planned=day, priority=priority, notes="", deadline=None, reminder_at=None)
                    return c.execute("SELECT id FROM tasks WHERE title=?", (title,)).fetchone()[0]
                old = add("Completed yesterday", PAST)
                act("complete", id=old, view_day=PAST)
                api.today = lambda: DAY
                api.now = lambda: dt.datetime(2026,12,10,12)
                for i in range(200):
                    add("Active task %03d" % i, DAY, i%3+1, "waiting" if i%10==0 else "normal")
                current = add("Completed today", DAY)
                act("complete", id=current, view_day=DAY)
                future = add("Future task", FUTURE)
                if include_diary:
                    act("category_add",name="Diary",diary=True)
                    cat=c.execute("SELECT id FROM categories WHERE diary=1").fetchone()[0]
                    act("task_add",title="Diary today",category_id=cat,planned=DAY,priority="normal",start_time="14:00",end_time="15:00",deadline=FUTURE+"T18:00")
                    diary=c.execute("SELECT id FROM tasks WHERE title='Diary today'").fetchone()[0]
                    act("treated_partial",id=diary)
                states = {day: api.read_state(c,day) for day in [PAST,DAY,FUTURE]}
                return states, old, current, future
        finally:
            api.DATA, api.DB, api.today, api.now = original

def make_page(browser, root, states, version, storage=None):
    context=browser.new_context(viewport={"width":1440,"height":900})
    page=context.new_page()
    errors=[]
    page.on("pageerror",lambda e: errors.append(str(e)))
    requests=[]
    storage={} if storage is None else storage
    def backend(url, options):
        u=urlsplit(url)
        if u.path=="/api/state":
            params=parse_qs(u.query)
            day=params.get("day",[DAY])[0]
            requests.append(day)
            data=dict(states[day],version=version)
            if params.get("work_visibility")==["1"]:
                data["work_visibility"]=api.read_work_visibility()
            return {"status":200,"data":data,"version":version}
        if u.path=="/api/task-history":
            i=int(parse_qs(u.query)["id"][0])
            entries=[r for state in states.values() for r in state["daily"] if r["task_id"]==i]
            return {"status":200,"data":{"title":entries[0]["title"],"history":entries},"version":version}
        if u.path=="/api/action":
            payload=json.loads(options["body"])
            assert payload["action"] in ("treated_next","treated_schedule","journal_status"), payload
            return {"status":200,"data":dict(states[payload["view_day"]],version=version),"version":version}
        if u.path=="/api/work-visibility":
            return {"status":200,"data":api.save_work_visibility(json.loads(options["body"])),"version":version}
        if u.path=="/api/version":
            return {"status":200,"data":{"version":version},"version":version}
        raise AssertionError("Unexpected API request "+url)
    def initialize(pg):
        pg.expose_function("tmBackend",backend)
        pg.expose_function("tmStore",lambda key,val:storage.update({key:val}))
        html=(root/"index.html").read_text()
        # Use the actual HTML/CSS/JS in Chromium. Direct navigation is not
        # required; this bridge also works in browser sandboxes.
        import re
        html=re.sub(r'<link[^>]+href="/(?:style.css|favicon.ico)[^>]*>',"",html)
        html=re.sub(r'<script defer src="/app.js[^>]*></script>',"",html)
        pg.set_content(html)
        pg.add_style_tag(content=(root/"style.css").read_text())
        pg.evaluate("""stored=>{
          let items={...stored};
          Object.defineProperty(window,'localStorage',{configurable:true,value:{getItem:k=>items[k]??null,setItem:(k,v)=>{items[k]=String(v);void window.tmStore(k,String(v))}}});
          Object.defineProperty(window,'sessionStorage',{configurable:true,value:{getItem:()=>null,setItem:()=>{}}});
          window.__holdNext=false;window.__release=null;window.__tmCalls=[];
          window.fetch=async (url,opts={})=>{
            window.__tmCalls.push({url,body:opts.body?JSON.parse(opts.body):null});
            if(window.__holdNext && url.startsWith('/api/state')) {
              window.__holdNext=false;
              await new Promise(resolve=>{window.__release=resolve});
            }
            const r=await window.tmBackend(url,opts);
            return {ok:r.status>=200&&r.status<300,status:r.status,headers:{get:k=>k.toLowerCase()==='x-taskmanager-version'?r.version:null},json:async()=>r.data};
          };
        }""",storage)
        pg.add_script_tag(content=(root/"app.js").read_text())
        pg.wait_for_function("typeof S !== 'undefined' && S && !busy")
    initialize(page)
    return context,page,errors,requests,initialize

def run(old_root=None):
    states, old, current, future=fixtures()
    with tempfile.TemporaryDirectory() as pref, sync_playwright() as pw:
        api.DATA=Path(pref)
        browser=pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or shutil.which("chromium") or None,args=["--no-sandbox"])
        ctx,page,errors,requests,initialize=make_page(browser,ROOT,states,api.VERSION)
        assert page.locator(".task[data-task]").count()==200
        # All active rows have the same on-demand history control as the journal, now as an icon button beside "טופל היום".
        assert page.locator(".task .history-icon").count()==200
        assert page.evaluate("window.__tmCalls.filter(x=>x.url.startsWith('/api/task-history')).length")==0
        row=page.locator(".task").first
        taskid=row.get_attribute("data-task")
        hb=row.get_by_role("button",name="היסטוריית טיפול במשימה")
        xb=row.locator(".remove-icon")
        treat=row.locator(".treated")
        assert hb.bounding_box()["x"]>treat.bounding_box()["x"]+treat.bounding_box()["width"]
        assert xb.bounding_box()["x"]<hb.bounding_box()["x"]
        assert row.locator(".actions").evaluate("e=>getComputedStyle(e).gridTemplateColumns.split(' ').filter(x=>x!=='').length")==8
        css="e=>{const s=getComputedStyle(e);return ['fontSize','lineHeight','color','backgroundColor','borderTopWidth','borderRadius','padding','height','width'].map(k=>s[k])}"
        xCss=xb.evaluate(css)
        assert hb.evaluate("e=>getComputedStyle(e).backgroundColor")==xCss[3]
        assert hb.locator("svg").get_attribute("viewBox")=="0 0 16 16"
        assert hb.locator("svg path").count()==1
        assert hb.bounding_box()["width"]==xb.bounding_box()["width"]
        assert hb.bounding_box()["height"]==xb.bounding_box()["height"]
        # Preserve the shared action-column alignment with the category header.
        assert abs(xb.bounding_box()["x"]-page.locator(".category-actions .remove-icon").first.bounding_box()["x"])<1
        hb.click()
        page.wait_for_function("document.querySelectorAll('#taskHistoryRows .task-history-entry').length>0")
        assert page.locator("#taskHistoryPurge").evaluate("e=>e.hidden")
        contents=page.locator("#taskHistoryRows").inner_text()
        assert page.evaluate("window.__tmCalls.filter(x=>x.url.startsWith('/api/task-history')).at(-1).url")=="/api/task-history?id="+taskid
        page.locator('#taskHistoryDialog [data-close]').click()
        page.locator("#historyTab").click()
        jh=page.locator(f'.journal-row[data-task="{taskid}"] .journal-history')
        # The work-tab control now uses an icon-button style; the journal keeps its compact button style.
        jh.click()
        page.wait_for_function("document.querySelectorAll('#taskHistoryRows .task-history-entry').length>0")
        assert page.locator("#taskHistoryRows").inner_text()==contents
        page.locator('#taskHistoryDialog [data-close]').click()
        page.locator("#workTab").click()
        # History read does not enable purge or send any mutation; Ctrl+X still warns.
        assert page.evaluate("window.__tmCalls.filter(x=>x.url==='/api/action').length")==0
        xb.click(modifiers=["Control"])
        page.wait_for_function("!document.getElementById('taskHistoryPurgeConfirm').disabled")
        assert not page.locator("#taskHistoryPurge").evaluate("e=>e.hidden")
        page.locator('#taskHistoryDialog [data-close]').click()
        # Thursday: all independent settings; the date picker still allows Friday.
        treat=row.locator(".treated")
        for f,s,expected in [(False,False,"2026-12-14"),(True,False,"2026-12-13"),(False,True,"2026-12-13"),(True,True,"2026-12-12")]:
            page.evaluate("([f,s])=>{S.rollover_friday=f;S.rollover_saturday=s}",[f,s])
            treat.click(modifiers=["Alt"])
            assert page.locator("#dateNative").input_value()==expected
            page.locator('#dateDialog [data-close]').click()
        page.evaluate("S.rollover_friday=false;S.rollover_saturday=false;S.extended_day='2026-12-10';S.calendar_today='2026-12-11'")
        treat.click(modifiers=["Alt"])
        assert page.locator("#dateNative").input_value()=="2026-12-14"
        page.locator("#dateManual").fill("11/12/2026")
        page.locator('#dateForm button[type="submit"]').click()
        page.wait_for_function("!busy")
        assert page.evaluate("window.__tmCalls.filter(x=>x.url==='/api/action').at(-1).body.day")=="2026-12-11"
        treat.click(modifiers=["Control"])
        page.wait_for_function("!busy")
        assert page.evaluate("window.__tmCalls.filter(x=>x.url==='/api/action').at(-1).body.action")=="treated_next"
        print("PASS: per-row history icon layout, identical history contents, read-only and lazy fetch, purge protection, Ctrl and four Alt defaults, extended-day and manual weekend selection")
        # Native clicks, then entirely new browser context (new port/origin):
        # the server-side preference file survives even without browser storage.
        for i in IDS:
            page.locator("#"+i).check()
        page.wait_for_function("window.__release === null")
        for _ in range(100):
            if api.read_work_visibility() and all(api.read_work_visibility()["values"].values()): break
            page.wait_for_timeout(20)
        assert all(api.read_work_visibility()["values"].values())
        ctx2,new,_,_,_=make_page(browser,ROOT,states,api.VERSION)
        assert all(new.locator("#"+i).is_checked() for i in IDS)
        ctx2.close()
        for i in IDS:
            page.locator("#"+i).uncheck()
        for _ in range(100):
            if api.read_work_visibility() and not any(api.read_work_visibility()["values"].values()): break
            page.wait_for_timeout(20)
        assert not any(api.read_work_visibility()["values"].values())
        saved=api.read_work_visibility()
        api.save_work_visibility({"revision":saved["revision"]-1,"values":dict.fromkeys(IDS,True)})
        assert api.read_work_visibility()==saved
        try:
            api.save_work_visibility({"revision":saved["revision"]+1,"values":{"showCompleted":True}})
            raise AssertionError("invalid preferences accepted")
        except ValueError: pass
        ctx2,new,_,_,_=make_page(browser,ROOT,states,api.VERSION)
        assert not any(new.locator("#"+i).is_checked() for i in IDS)
        ctx2.close()
        page.locator("#historyTab").click()
        assert page.locator(".history-dates").count()==0
        page.locator("#prevDay").click()
        page.wait_for_function(f"viewDay === '{PAST}' && !busy")
        assert page.get_by_text("Completed yesterday",exact=True).count()==1
        page.locator("#goToday").click()
        page.wait_for_function(f"viewDay === '{DAY}' && !busy")
        page.locator("#workTab").click()
        # Hold a background request, then click Today while a date load is in flight.
        page.evaluate("window.__holdNext=true")
        page.locator("#prevDay").click()
        page.wait_for_function("busy")
        page.locator("#goToday").click()
        page.wait_for_function("pendingLoad !== null")
        page.evaluate("window.__release();window.__release=null")
        page.wait_for_function(f"viewDay === '{DAY}' && !busy && pendingLoad === null")
        assert page.locator(".task[data-task]").count()==200
        assert requests[-2:]==[PAST,DAY]
        # Archive jump to an exact old completed row.
        page.locator("#archiveTab").click()
        row=page.locator(".archive-row").filter(has_text="Completed yesterday")
        row.get_by_role("button",name="מעבר ליום ההשלמה").click()
        page.wait_for_function(f"viewDay === '{PAST}' && tab === 'work' && !busy")
        assert page.locator(f'.journal-row[data-task="{old}"]').count()==1
        assert page.evaluate("document.activeElement.dataset.task")==str(old)
        # Also jump to completion today (must show completed even if unchecked).
        page.locator("#archiveTab").click()
        page.locator(".archive-row").filter(has_text="Completed today").get_by_role("button",name="מעבר ליום ההשלמה").click()
        page.wait_for_function(f"viewDay === '{DAY}' && tab === 'work' && !busy")
        assert page.locator(f'.journal-row[data-task="{current}"]').count()==1
        # Cancel completion editing while a refresh is in flight, without issuing a mutation.
        page.locator("#archiveTab").click()
        page.locator(".archive-row").filter(has_text="Completed today").get_by_role("button",name="עריכת מועד השלמה").click()
        page.evaluate("window.__holdNext=true")
        page.evaluate("void load(viewDay,true)")
        page.wait_for_function("busy")
        page.locator("#completionClose").click()
        assert not page.locator("#completionDialog").evaluate("(d)=>d.open")
        page.evaluate("window.__release();window.__release=null")
        page.wait_for_function("!busy")
        page.locator("#workTab").click()
        assert page.locator(".task[data-task]").count()==200
        # Rendering error is visible, retry restores the real list.
        page.evaluate("renderContent(()=>{throw new Error('regression-test')})")
        assert page.get_by_role("button",name="טעינה מחדש").count()==1
        page.get_by_role("button",name="טעינה מחדש").click()
        page.wait_for_function("!busy && document.querySelectorAll('.task[data-task]').length===200")
        assert not errors, errors
        print("PASS: checkbox persistence, journal navigation, queued Today, archive jumps, completion cancellation, retry")
        if old_root:
            old_version=json.loads((old_root/"version.json").read_text())["version"]
            old_ctx,old_page,old_errors,*_=make_page(browser,old_root,states,old_version)
            # Same filters, data, viewport, and Chromium. Force layout for both versions.
            page.evaluate("for (const id of ['showCompleted','byPriority','hideWaiting','hideEmpty']) document.getElementById(id).checked=false;render()")
            def bench(pg):
                return pg.evaluate("""()=>{for(let i=0;i<8;i++){render();void document.getElementById('content').offsetHeight}
                const times=[];for(let i=0;i<30;i++){const t=performance.now();render();void document.getElementById('content').offsetHeight;times.push(performance.now()-t)}return times}""")
            measurements=[[],[]]
            for i in range(4):
                for j,pg in ([(0,old_page),(1,page)] if i%2==0 else [(1,page),(0,old_page)]):
                    pg.bring_to_front()
                    measurements[j].extend(bench(pg))
            print("PERF",json.dumps({"old_median_ms":statistics.median(measurements[0]),"new_median_ms":statistics.median(measurements[1]),"n_each":len(measurements[0])}))
            assert not old_errors, old_errors
            old_ctx.close()
        ctx.close()
        # A separate fixture exercises the actual diary controls, without
        # affecting the ordinary 200-task performance comparison above.
        diary_states,*_=fixtures(True)
        ctx,page,errors,requests,_=make_page(browser,ROOT,diary_states,api.VERSION)
        diary_row=page.locator(".task").filter(has_text="Diary today")
        ident=diary_row.get_attribute("data-task")
        assert diary_row.locator(".task-status-button").count()==1
        diary_row.locator(".task-status-button").click()
        assert page.locator("#journalEditChoices button").count()==5
        page.locator("#journalEditChoices .history-treated").click()
        page.wait_for_function("!busy")
        assert page.evaluate("window.__tmCalls.filter(x=>x.url==='/api/action').at(-1).body.status")=="treated"
        page.locator("#historyTab").click()
        journal=page.locator(f'.journal-row[data-task="{ident}"]')
        journal.get_by_role("button",name="שינוי מצב טיפול").click()
        assert page.locator("#journalEditChoices button").count()==5
        page.locator("#journalEditChoices .history-completed").click()
        page.wait_for_function("!busy")
        assert page.evaluate("window.__tmCalls.filter(x=>x.url==='/api/action').at(-1).body.status")=="completed"
        page.locator("#workTab").click()
        diary_row.locator(".treated").click(modifiers=["Control"])
        page.wait_for_function("!busy")
        assert page.evaluate("window.__tmCalls.filter(x=>x.url==='/api/action').at(-1).body.action")=="treated_next"
        diary_row.locator(".treated").click(modifiers=["Alt"])
        assert page.locator("#dateNative").input_value()=="2026-12-14"
        page.locator('#dateDialog [data-close]').click()
        diary_row.get_by_role("button",name="עריכה").click()
        assert page.locator("#scheduleFields").is_visible() and page.locator("#deadlineFields").is_visible()
        assert page.locator("#taskCat option").count()>1
        page.locator("#taskCat").select_option("1")
        assert not page.locator("#scheduleFields").is_visible() and page.locator("#deadlineFields").is_visible()
        page.locator('#editor [data-close]').click()
        assert not errors,errors
        print("PASS: diary work/journal status buttons, Ctrl/Alt, deadline and category editor")
        ctx.close()
        browser.close()

if __name__=="__main__":
    import sys
    run(Path(sys.argv[1]).resolve() if len(sys.argv)>1 else None)
