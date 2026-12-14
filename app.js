 "use strict";
const VERSION="6.4.12";
let accessToken="";
try{
 const fromLaunch=new URLSearchParams(location.hash.slice(1)).get("access");
 if(fromLaunch&&/^[0-9a-f]{64}$/.test(fromLaunch)){
  accessToken=fromLaunch;
  sessionStorage.setItem("tm-access",fromLaunch);
  history.replaceState(null,"",location.pathname+location.search);
 }else accessToken=sessionStorage.getItem("tm-access")||"";
}catch{}
const authHeaders=()=>({"X-TaskManager-Token":accessToken});
const $=id=>document.getElementById(id);
const el=(tag,cls,text)=>{const x=document.createElement(tag);if(cls)x.className=cls;if(text!==undefined)x.textContent=text;return x};
const btn=(text,fn,cls="",title="")=>{const b=el("button",cls,text);b.type="button";b.onclick=fn;if(title){b.setAttribute("data-hint",title);b.setAttribute("aria-label",title)}return b};
const add=(parent,...children)=>{for(const child of children)if(child)parent.append(child);return parent};
let stopped=false, undoQueued=false, pendingLoad=null;
let S=null, viewDay=null, tab="work", busy=false, editTask=null, catId=null, planned="", deadline="", dateCallback=null, drag=null, toastTimer;
let upcomingGroup="day", upcomingCategory=null, upcomingData=null, upcomingError="", upcomingRequest=0, pendingUpcomingJump=null;
let upcomingFilters=["",""], regularFilters=["",""];
let reminder="", completionTask=null, completionDay="", completionMerge=null, archiveMode="all", archiveGroup="day", archiveFrom="", archiveTo="", soundChanges={};
const priorities={high:"דחוף",normal:"רגיל",low:"נמוכה",waiting:"בהמתנה"};
const statuses={pending:["○ לא טופלה","pending"],partial:["◐ טופלה, טרם הושלמה","partial"],treated:["◑ טופל, נדרש המשך","continuation"],completed:["✓ הושלמה","done"],rescheduled:["↪ הועברה לתאריך אחר","muted"],cancelled:["− הוסרה","muted"]};
const greg=new Intl.DateTimeFormat("he-IL",{calendar:"gregory",day:"2-digit",month:"2-digit",year:"numeric",timeZone:"UTC"});
const heb=new Intl.DateTimeFormat("he-IL-u-ca-hebrew",{day:"numeric",month:"long",year:"numeric",timeZone:"UTC"});
function dateObj(d){return new Date(d+"T12:00:00Z")}
function weekdayName(d){return ["יום ראשון","יום שני","יום שלישי","יום רביעי","יום חמישי","יום שישי","מוצאי שבת"][dateObj(d).getUTCDay()]}
function manual(d){if(!d)return "";const [y,m,a]=d.split("-");return `${a}/${m}/${y}`}
function gematria(n){if(!n)return "";let s="";for(const [v,l] of [[400,"ת"],[300,"ש"],[200,"ר"],[100,"ק"],[90,"צ"],[80,"פ"],[70,"ע"],[60,"ס"],[50,"נ"],[40,"מ"],[30,"ל"],[20,"כ"]])while(n>=v){s+=l;n-=v}if(n===15)s+="טו";else if(n===16)s+="טז";else{if(n>=10){s+="י";n-=10}if(n>0)s+="אבגדהוזחט"[n-1]}return s.length>1?s.slice(0,-1)+"״"+s.slice(-1):s+"׳"}
function hebDate(d){const a=Object.fromEntries(heb.formatToParts(dateObj(d)).map(p=>[p.type,p.value]));const y=Number(a.year);if(!Number.isFinite(y)||y<1000||y>=10000)return heb.format(dateObj(d));return gematria(Number(a.day))+" ב"+a.month+" "+gematria(y%1000)}
function fmt(d,withDay=false){if(!d)return "ללא תאריך";return (withDay?weekdayName(d)+" · ":"")+hebDate(d)+" | "+manual(d)}
function fmtTime(t){return t?fmt(t.slice(0,10))+(t.length>10?" · "+t.slice(11,16):""):""}
function shift(d,n){const x=dateObj(d);x.setUTCDate(x.getUTCDate()+n);return x.toISOString().slice(0,10)}
function parseDate(v){const m=v.trim().match(/^(\d{1,2})[/.](\d{1,2})[/.](\d{4})$/);let d;if(m)d=`${m[3]}-${m[2].padStart(2,"0")}-${m[1].padStart(2,"0")}`;else if(/^\d{4}-\d{2}-\d{2}$/.test(v.trim()))d=v.trim();else return null;try{return d>="0001-01-01"&&dateObj(d).toISOString().slice(0,10)===d?d:null}catch{return null}}
function error(msg){$("error").textContent=msg||"";$("error").hidden=!msg}
function toast(msg){$("toast").textContent=msg;$("toast").hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$("toast").hidden=true,2300)}
async function request(url,body){
 const r=await fetch(url,body?{method:"POST",cache:"no-store",headers:{...authHeaders(),"Content-Type":"application/json","X-TaskManager-Version":VERSION},body:JSON.stringify(body)}:{cache:"no-store",headers:authHeaders()});
 if(r.headers.get("X-TaskManager-Version")!==VERSION){
  if(!body&&r.headers.get("X-TaskManager-Version")&& !document.querySelector("dialog[open]"))location.replace(location.origin+"/");
  throw new Error("הגרסה השתנתה. סגור חלוניות פתוחות ורענן את הדף. שינוי שלא נשמר לא נרשם.");
 }
 const j=await r.json();if(!r.ok){const e=new Error(j.error||"שגיאת תקשורת");e.code=j.code;e.dates=j.dates;e.options=j.options;e.placement=j.placement;throw e}
 if((url.startsWith("/api/state")||url==="/api/action")&&j.version!==VERSION)throw new Error("גרסת הנתונים אינה תואמת");
 return j
}
async function load(day=viewDay,quiet=false,beforeRender=null){if(stopped||drag)return false;if(busy){if(quiet)return false;return new Promise(resolve=>{if(pendingLoad)pendingLoad.resolve(false);pendingLoad={day,beforeRender,resolve}})}busy=true;try{const first=!S,params=new URLSearchParams();if(day)params.set("day",day);if(first)params.set("work_visibility","1");let result=await request("/api/state"+(params.size?"?"+params.toString():""));if(first)restoreWorkVisibility(result.work_visibility);if(quiet&&S&&viewDay===S.today&&result.today!==S.today)result=await request("/api/state");S=result;viewDay=S.day;error("");if(beforeRender)beforeRender();render();if(tab==="upcoming")refreshUpcoming();return true}catch(e){error("לא ניתן לטעון את הנתונים: "+e.message);return false}finally{busy=false;flushUndo()}}
async function action(a,p={},target=viewDay,closeId=null){if(busy||stopped)return false;busy=true;try{const payload={...p,action:a,view_day:target,sync_revision:S?.sync?.revision??0};try{S=await request("/api/action",payload)}catch(e){if(a!=="task_edit"||e.code!=="history_reset_required")throw e;if(!confirm(e.message))return false;S=await request("/api/action",{...payload,confirm_history_reset:true})}viewDay=S.day;error("");if(closeId)$(closeId).close();render();if(tab==="upcoming")refreshUpcoming();if(S.backup_warning)error(S.backup_warning);else toast("נשמר");return true}catch(e){if(e.code==="category_in_use"){showCategoryDates(e.dates,p.id);return false}error(e.message);if(closeId==="completionDialog")$("completionError").textContent=e.message;else if(closeId==="editor"){error("");showEditorFeedback(e,p,target,a)}else if(closeId!=="taskHistoryDialog"&&(closeId||e.message.startsWith("משימה זו לא רשומה ביום זה")))alert(e.message);return false}finally{busy=false;flushUndo()}}
const workVisibilityIds=["showCompleted","byPriority","hideWaiting","hideEmpty"];
const workVisibilityKey="tm-work-visibility-v1";
let workVisibilityRevision=0;
function validWorkVisibility(record){
 return Number.isSafeInteger(record?.revision)&&record.revision>0&&workVisibilityIds.every(id=>typeof record.values?.[id]==="boolean");
}
function restoreWorkVisibility(serverRecord=null){
 let local=null;
 try{local=JSON.parse(localStorage.getItem(workVisibilityKey)||"null")}catch{}
 const saved=validWorkVisibility(serverRecord)&&(!validWorkVisibility(local)||serverRecord.revision>=local.revision)?serverRecord:local;
 if(!validWorkVisibility(saved))return;
 workVisibilityRevision=Math.max(workVisibilityRevision,saved.revision);
 for(const id of workVisibilityIds)$(id).checked=saved.values[id];
 if(saved===local&&(!validWorkVisibility(serverRecord)||local.revision>serverRecord.revision))persistWorkVisibility(local);
}
function persistWorkVisibility(record){
 // Separate from task changes/undo/sync; keepalive allows the save to finish after tab closure.
 fetch("/api/work-visibility",{method:"POST",cache:"no-store",keepalive:true,headers:{...authHeaders(),"Content-Type":"application/json","X-TaskManager-Version":VERSION},body:JSON.stringify(record)})
 .then(r=>{if(!r.ok)throw new Error("preferences not saved");})
 .catch(()=>{ /* Same-origin localStorage remains the fallback. */ });
}
function saveWorkVisibility(){
 const record={revision:workVisibilityRevision=Math.max(Date.now(),workVisibilityRevision+1),values:Object.fromEntries(workVisibilityIds.map(id=>[id,$(id).checked]))};
 try{localStorage.setItem(workVisibilityKey,JSON.stringify(record))}catch{}
 persistWorkVisibility(record);
}
function workVisibilityChanged(){saveWorkVisibility();render()}
function changeTab(t){
 if(tab==="upcoming"&&t!=="upcoming"){
  upcomingFilters=[$("search").value,$("filter").value];
  [$("search").value,$("filter").value]=regularFilters;
  pendingUpcomingJump=null;++upcomingRequest;
 }else if(tab!=="upcoming"&&t==="upcoming"){
  regularFilters=[$("search").value,$("filter").value];
  [$("search").value,$("filter").value]=upcomingFilters;
 }
 tab=t;
}
function setTab(t){changeTab(t);render()}
function filtered(items){const q=$("search").value.trim().toLocaleLowerCase("he");const f=$("filter").value;return items.filter(t=>(!q||(t.title+" "+(t.notes||"")).toLocaleLowerCase("he").includes(q))&&(!f||t.priority===f))}
function journalStatusMatches(t,selected){
 // Rescheduling is classified by whether the task was treated on that day.
 return !selected||t.status===selected||(t.status==="rescheduled"&&selected===(t.event_at?"treated":"pending"));
}
function priorityView(){return tab==="work"&&$("byPriority").checked&&viewDay>=S.today}
function canReorder(){return !$("search").value.trim()&&(priorityView()||(!$("filter").value&&!$("hideWaiting").checked))}
// Manual ordering in priority view is a browser-local display preference, never a task/category mutation.
const priorityKeys=["high","normal","low","waiting"], priorityOrders=new Map();
try{
 const raw=JSON.parse(localStorage.getItem("tm-priority-view-order")||"[]");
 if(Array.isArray(raw))for(const entry of raw.slice(-120)){
  if(Array.isArray(entry)&&typeof entry[0]==="string"&&Array.isArray(entry[1]?.base)&&Array.isArray(entry[1]?.order))priorityOrders.set(entry[0],entry[1]);
 }
}catch{}
function priorityKey(p){return viewDay+"|"+p}
function naturalPriorityGroup(p){
 const byCategory=new Map();
 for(const t of S.tasks)if(t.priority===p){
  if(!byCategory.has(t.category_id))byCategory.set(t.category_id,[]);
  byCategory.get(t.category_id).push(t);
 }
 return S.categories.flatMap(k=>byCategory.get(k.id)||[]);
}
function priorityGroup(p){
 const base=naturalPriorityGroup(p), saved=priorityOrders.get(priorityKey(p));
 if(!saved)return base;
 // When regular order changes, return to that order. Newly created tasks retain their normal slots.
 const baseIds=base.map(t=>t.id), current=new Set(baseIds), known=new Set(saved.base);
 const common=baseIds.filter(id=>known.has(id)), before=saved.base.filter(id=>current.has(id));
 if(common.length!==before.length||common.some((id,i)=>id!==before[i]))return base;
 const commonSet=new Set(common), order=saved.order.filter(id=>commonSet.has(id));
 if(order.length!==common.length||new Set(order).size!==common.length)return base;
 const tasks=new Map(base.map(t=>[t.id,t]));let i=0;
 return base.map(t=>commonSet.has(t.id)?tasks.get(order[i++]):t);
}
function storePriorityOrder(p,items){
 const key=priorityKey(p);
 priorityOrders.delete(key);
 priorityOrders.set(key,{base:naturalPriorityGroup(p).map(t=>t.id),order:items.map(t=>t.id)});
 while(priorityOrders.size>120)priorityOrders.delete(priorityOrders.keys().next().value);
 try{localStorage.setItem("tm-priority-view-order",JSON.stringify([...priorityOrders]))}catch{}
 render();
}
function visiblePriorityGroup(p){
 return filtered(priorityGroup(p)).filter(t=>!$("hideWaiting").checked||t.priority!=="waiting");
}
function movePriorityTask(t,offset){
 const list=priorityGroup(t.priority),i=list.findIndex(x=>x.id===t.id),next=i+offset;
 if(t.diary||i<0||next<0||next>=list.length)return;
 // Move the selected row, preserving the order of all remaining rows.
 list.splice(next,0,list.splice(i,1)[0]);storePriorityOrder(t.priority,list);
}
function dropPriorityTask(id,target,after){
 const task=S.tasks.find(t=>t.id===id),other=S.tasks.find(t=>t.id===target);
 if(!task||!other||task.diary||task.priority!==other.priority||id===target)return;
 const list=priorityGroup(task.priority).filter(t=>t.id!==id),i=list.findIndex(t=>t.id===target);
 if(i<0)return;list.splice(i+(after?1:0),0,task);storePriorityOrder(task.priority,list);
}
function showReorderHint(){const d=$("reorderDialog");if(!d.open)d.showModal()}
function statusContent(x,label,status){if(status==="treated"){x.append(el("span","continuation-symbol",label[0]),document.createTextNode(label.slice(1)))}else x.textContent=label;return x}
function statusNode(t,day=viewDay){let [label,cls]=statuses[t.status]||statuses.pending;if(t.status==="completed"&&t.future_state==="reopened")label="✓ הושלם, המשך בעתיד";if(t.status==="pending"&&day===S.today){label="○ ממתינה לטיפול";cls="pending"}if(["rescheduled","cancelled"].includes(t.status))label+=t.event_at?" · טופלה באותו יום":" · לא טופלה";return statusContent(el("span",cls),label,t.status)}
function dueNode(t){if(!t.deadline)return null;let delta=new Date(t.deadline)-new Date(S.work_now||S.server_now);let cls="deadline",prefix="מועד סיום";if(delta<=0){cls="overdue";prefix="⚠ עבר הזמן"}else if(delta<=S.near_hours*3600000){cls="near";prefix="הזמן מתקרב"}const x=el("span",cls);if(cls==="near"){const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg");svg.setAttribute("viewBox","0 0 20 20");svg.setAttribute("aria-hidden","true");svg.setAttribute("class","hourglass-icon");const path=document.createElementNS(ns,"path");path.setAttribute("d","M5 2.5h10M5 17.5h10M6 3v2.2c0 2.1 2.7 3.3 4 4.8-1.3 1.5-4 2.7-4 4.8V17M14 3v2.2c0 2.1-2.7 3.3-4 4.8 1.3 1.5 4 2.7 4 4.8V17M8 15l2-2 2 2");path.setAttribute("fill","none");path.setAttribute("stroke","currentColor");path.setAttribute("stroke-width","1.5");path.setAttribute("stroke-linecap","round");path.setAttribute("stroke-linejoin","round");svg.append(path);x.append(svg)}x.append(document.createTextNode(prefix+": "+fmtTime(t.deadline)));return x}
function render(){if(!S||stopped)return; renderSyncBadge(S.sync);renderRelocationNotice(S.sync);$("futureButton").hidden=tab!=="work";$("workVisibility").hidden=tab!=="work"||viewDay<S.today;$("futureButton").textContent="↻ "+S.archive.filter(t=>t.future_state==="pending").length;$("versionLabel").textContent=VERSION; $("extendDay").textContent=S.extended_day?weekdayName(S.extended_day)+" "+hebDate(S.extended_day):"הארך יום";$("extendDay").classList.toggle("active",!!S.extended_day);$("extendDay").setAttribute("aria-pressed",String(!!S.extended_day));$("extendDay").removeAttribute("title");$("extendDay").dataset.hint=S.extended_day?"מצב יום ארוך פעיל: פעולות טיפול משויכות ליום זה. לחץ לסיום או Ctrl + לחיצה לבחירת תאריך.":"הארכת היום מעבר לחצות. Ctrl + לחיצה לבחירת תאריך קודם." ;$("archiveHeader").hidden=tab!=="archive"&&!(tab==="upcoming"&&upcomingCategory); $("todayLabel").textContent="היום: "+fmt(S.today,true);$("dateChoose").textContent=fmt(viewDay,true);$("dateBar").hidden=tab==="archive"||tab==="upcoming";$("stats").hidden=tab==="archive"||tab==="upcoming";$("archiveGrouping").hidden=tab!=="archive"&&tab!=="upcoming";$("journalStatusFilter").hidden=tab!=="history";$("newTask").hidden=tab!=="work"||viewDay<S.today;$("newCat").hidden=tab!=="work"||viewDay<S.today;$("workTab").classList.toggle("active",tab==="work");$("historyTab").classList.toggle("active",tab==="history");$("archiveTab").classList.toggle("active",tab==="archive");$("upcomingTab").classList.toggle("active",tab==="upcoming");
const h=tab==="work"&&viewDay===S.today&&S.extended_day?S.action_daily:S.daily;let counts=h.reduce((r,t)=>(r[t.status]=(r[t.status]||0)+1,r),{});const stats=$("stats");stats.replaceChildren();if(viewDay>S.today){stats.textContent=`${S.tasks.length} משימות מתוכננות`}else{
  const entries=[["completed","הושלמו"],["partial","טרם הושלמו"],["treated","נדרש המשך"],["pending",viewDay===S.today?"ממתינות":"לא טופלו"]];
  entries.forEach(([key,label],i)=>{if(i)stats.append(document.createTextNode(" · "));stats.append(el("span","stat-"+statuses[key][1],`${counts[key]||0} ${label}`))});
 }
renderContent(next=>{
 if(tab==="archive")renderArchive(next);
 else if(tab==="upcoming")renderUpcoming(next);
 else{$("archiveHeader").replaceChildren();if(tab==="history"||viewDay<S.today)renderHistory(next);else renderWork(next)}
})}
function renderContent(build){
 const c=$("content");
 try{
  // Synchronous construction: the browser cannot paint between these operations.
  // Retain the existing fast render path and recover explicitly on exceptions.
  c.replaceChildren();
  build(c);
 }catch(e){
  // A failed render must not leave a blank list or live controls for another date.
  const retry=btn("טעינה מחדש",()=>load(viewDay),"small");
  c.replaceChildren(add(el("div","empty"),el("p","","לא ניתן להציג את המשימות עקב שגיאת תצוגה. נסה לטעון מחדש."),retry));
  error("שגיאה בהצגת הנתונים: "+e.message);console.error(e);
 }
}
function moveCategory(id,offset){const ids=S.categories.map(c=>c.id),i=ids.indexOf(id),j=i+offset;if(j<0||j>=ids.length)return;[ids[i],ids[j]]=[ids[j],ids[i]];action("category_order",{ids})}
function moveTask(t,offset){if(!canReorder()){showReorderHint();return}if(priorityView()){movePriorityTask(t,offset);return}const ids=S.tasks.filter(x=>x.category_id===t.category_id).map(x=>x.id),i=ids.indexOf(t.id),j=i+offset;if(j<0||j>=ids.length)return;[ids[i],ids[j]]=[ids[j],ids[i]];action("task_order",{id:t.id,category_id:t.category_id,day:viewDay,ids})}
function attachDrag(handle,kind,id){
handle.addEventListener("pointerdown",e=>{
 if(e.button!==0||busy||drag||stopped)return;
 e.preventDefault();try{handle.setPointerCapture(e.pointerId)}catch{return}
 drag={kind,id,pointer:e.pointerId,startX:e.clientX,startY:e.clientY,x:e.clientX,y:e.clientY,moved:false,handle};
 handle.classList.add("dragging");
});
handle.addEventListener("pointermove",e=>{
 if(!drag||drag.pointer!==e.pointerId)return;
 drag.x=e.clientX;drag.y=e.clientY;
 if(!drag.moved&&Math.hypot(e.clientX-drag.startX,e.clientY-drag.startY)<5)return;
 drag.moved=true;if(drag.kind==="task"&&!canReorder())return;markDrop(document.elementFromPoint(e.clientX,e.clientY),e.clientY);
});
handle.addEventListener("pointerup",e=>{
 if(!drag||drag.pointer!==e.pointerId)return;
 if(drag.moved&&drag.kind==="task"&&!canReorder()){clearDrag();showReorderHint();return}const hit=drag.moved?findDrop(document.elementFromPoint(e.clientX,e.clientY),e.clientY):null;
 if(hit)performDrop(hit);else clearDrag();
});
handle.addEventListener("pointercancel",()=>{if(drag?.handle===handle)clearDrag()});
handle.addEventListener("lostpointercapture",()=>{if(drag?.handle===handle)clearDrag()});
}
function scrollDrag(){
 if(drag?.moved&&(drag.kind!=="task"||canReorder())){
  const dy=drag.y<70?-15:drag.y>innerHeight-70?15:0;
  if(dy){window.scrollBy(0,dy);markDrop(document.elementFromPoint(drag.x,drag.y),drag.y)}
 }
 requestAnimationFrame(scrollDrag);
}
requestAnimationFrame(scrollDrag);
function clearMarks(){document.querySelectorAll(".drop-before,.drop-after,.drop-zone").forEach(x=>x.classList.remove("drop-before","drop-after","drop-zone"))}
function clearDrag(){if(drag)drag.handle.classList.remove("dragging");drag=null;clearMarks()}
function findDrop(node,y){if(!drag||!node)return null;if(drag.kind==="category"){const x=node.closest(".category");if(!x)return null;return {x,cat:Number(x.dataset.cat),after:y>x.getBoundingClientRect().top+x.getBoundingClientRect().height/2}}
if(priorityView()){
  const row=node.closest(".priority-task-list .task[data-task]"),source=S.tasks.find(t=>t.id===drag.id);
  const target=row&&S.tasks.find(t=>t.id===Number(row.dataset.task));
  if(!source||!target||source.diary||source.priority!==target.priority)return null;
  return {x:row,task:target.id,priority:true,after:y>row.getBoundingClientRect().top+row.getBoundingClientRect().height/2};
 }
 if(S.categories.find(k=>k.id===Number(node.closest(".category")?.dataset.cat))?.diary)return null;const t=node.closest(".task[data-task]");if(t)return {x:t,task:Number(t.dataset.task),cat:Number(t.closest(".category").dataset.cat),after:y>t.getBoundingClientRect().top+t.getBoundingClientRect().height/2};const k=node.closest(".category");return k?{x:k,cat:Number(k.dataset.cat),after:true}:null}
function markDrop(node,y){clearMarks();const hit=findDrop(node,y);if(hit)hit.x.classList.add(drag.kind==="task"&&!hit.task?"drop-zone":hit.after?"drop-after":"drop-before");return hit}
function performDrop(hit){const d=drag;clearDrag();if(!d||!hit)return;if(d.kind==="category"){if(d.id===hit.cat)return;const ids=S.categories.map(c=>c.id).filter(id=>id!==d.id),i=ids.indexOf(hit.cat);ids.splice(i+(hit.after?1:0),0,d.id);action("category_order",{ids});return}
if(d.id===hit.task)return;if(hit.priority){dropPriorityTask(d.id,hit.task,hit.after);return}const ids=S.tasks.filter(t=>t.category_id===hit.cat&&t.id!==d.id).map(t=>t.id);const i=hit.task?ids.indexOf(hit.task)+(hit.after?1:0):ids.length;ids.splice(i,0,d.id);action("task_order",{id:d.id,category_id:hit.cat,day:viewDay,ids})}
function handle(kind,id,priority="",disabled=false){const x=el("span","drag "+(priority?"grip-"+priority:""));const dots=el("span","grip-dots");for(let i=0;i<(kind==="category"?4:6);i++)dots.append(el("i"));x.append(dots);x.setAttribute("aria-label","גרירה לשינוי סדר");x.dataset.hint="גרירה לשינוי סדר";if(disabled){x.classList.add("fixed-grip");x.dataset.hint="סדר אוטומטי לפי השעות";x.setAttribute("aria-label",x.dataset.hint)}else attachDrag(x,kind,id);return x}
let activeJournalById=new Map();
function renderWork(c){
 activeJournalById=new Map((viewDay===S.today?(S.extended_day?S.action_daily:S.daily):[]).map(t=>[t.task_id,t]));
 if(priorityView()){
  const flat=el("section","priority-task-list category");
  for(const p of priorityKeys){
   const group=visiblePriorityGroup(p);
   group.forEach((t,i)=>flat.append(renderTask(t,i,group.length)));
  }
  if(!flat.children.length)flat.append(el("div","empty","אין משימות מוצגות בתאריך זה"));
  c.append(flat);
 }else renderCategorizedWork(c);
 if($("showCompleted").checked){
  const journal=viewDay===S.today&&S.extended_day?S.action_daily:S.daily;
  // A treated task may still be active (Shift + click); do not show it twice.
  const hideWaiting=$("hideWaiting").checked;
  const visibleActive=new Set(filtered(S.tasks).filter(t=>!hideWaiting||t.priority!=="waiting").map(t=>t.id));
  const finished=filtered(journal).filter(t=>(t.status==="completed"||
   (t.status==="treated"&&!visibleActive.has(t.task_id)))&&(!hideWaiting||t.priority!=="waiting"));
  if(finished.length){
   const box=el("section","work-completed");
   box.setAttribute("aria-label","משימות שהושלמו או שטופלו ונדרש המשך בתאריך המוצג");
   for(const t of finished)box.append(historyRow(t,true));
   c.append(box);
  }
 }
 if(!c.childNodes.length)c.append(el("div","empty","אין משימות מוצגות בתאריך זה"));
}
function renderCategorizedWork(c){if(!S.categories.length){c.append(el("div","empty","אין קטגוריות. יש להוסיף קטגוריה כדי להתחיל."));return}const all=filtered(S.tasks).filter(t=>!$("hideWaiting").checked||t.priority!=="waiting");S.categories.forEach((k,i)=>{const box=el("section","category");box.dataset.cat=k.id;const head=el("div","category-head");const list=all.filter(t=>t.category_id===k.id);if($("hideEmpty").checked&&!list.length)return;let up=btn("↑",()=>moveCategory(k.id,-1),"iconbtn","העלאת קטגוריה"),down=btn("↓",()=>moveCategory(k.id,1),"iconbtn","הורדת קטגוריה");up.disabled=i===0;down.disabled=i===S.categories.length-1;
const ca=add(el("div","category-actions"),up,down,btn("עריכה",()=>openCat(k),"small"),rowIcon("remove",()=>action("category_delete",{id:k.id}),"הסרת קטגוריה"));
add(head,handle("category",k.id),el("h2","",k.name+(k.diary?" · יומן":"")),btn("+",()=>openEditor(null,k.id),"category-add","הוספת משימה בקטגוריה"),categoryUpcomingButton(k),el("span","count",`${list.length} ${k.name}`),ca);box.append(head);
const l=el("div","task-list");if(!list.length)l.append(el("div","empty","אין משימות בתאריך זה"));list.forEach((t,j)=>l.append(renderTask(t,j,list.length)));box.append(l);c.append(box)});}
// Upcoming scheduled tasks are fetched only while their tab is active.
function categoryUpcomingButton(k){
 const b=btn("",()=>openUpcoming(k),"category-add category-upcoming","משימות עתידיות בקטגוריה: "+k.name);
 const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg"),path=document.createElementNS(ns,"path");
 svg.setAttribute("viewBox","0 0 24 24");svg.setAttribute("aria-hidden","true");
 svg.setAttribute("fill","none");svg.setAttribute("stroke","currentColor");svg.setAttribute("stroke-width","1.7");svg.setAttribute("stroke-linecap","round");svg.setAttribute("stroke-linejoin","round");
 path.setAttribute("d","M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2zM7 3v4M17 3v4M3 10h18M10 13l3 3-3 3");
 svg.append(path);b.append(svg);return b;
}
function openUpcoming(category=null){
 if(!S||stopped)return;
 pendingUpcomingJump=null;
 upcomingCategory=category;upcomingData=null;upcomingError="";
 changeTab("upcoming");render();refreshUpcoming();
}
async function refreshUpcoming(){
 if(tab!=="upcoming"||stopped)return;
 const token=++upcomingRequest,category=upcomingCategory;
 try{
  const data=await request("/api/upcoming"+(category?"?category_id="+encodeURIComponent(category.id):""));
  if(token!==upcomingRequest||tab!=="upcoming")return;
  upcomingData=data.tasks;upcomingError="";
 }catch(e){
  if(token!==upcomingRequest||tab!=="upcoming")return;
  upcomingData=null;upcomingError=e.message;
 }
 renderContent(renderUpcoming);
}
function renderUpcoming(c){
 const scope=$("archiveHeader");scope.replaceChildren();
 scope.hidden=!upcomingCategory;
 if(upcomingCategory)scope.append(add(el("div","archive-controls"),el("span","muted","קטגוריה: "+upcomingCategory.name),btn("כל הקטגוריות",()=>openUpcoming())));
 const groupBar=$("archiveGrouping");groupBar.replaceChildren();
 groupBar.setAttribute("aria-label","קיבוץ משימות עתידיות לפי תאריך");
 for(const [value,label] of [["day","הצג לפי יום"],["hebrew","לפי חודש עברי"],["gregory","לפי חודש לועזי"]]){
  const b=btn(label,()=>{upcomingGroup=value;render()},upcomingGroup===value?"active":"");
  b.setAttribute("aria-pressed",String(upcomingGroup===value));groupBar.append(b);
 }
 if(upcomingError){c.append(el("p","error-text",upcomingError));return}
 if(!upcomingData){c.append(el("p","muted","טוען משימות…"));return}
 const list=filtered(upcomingData),groups=new Map();
 for(const t of list){
  const g=archiveGroupInfo(t.planned,upcomingGroup);
  if(!groups.has(g.key))groups.set(g.key,{label:g.label,items:[]});
  groups.get(g.key).items.push(t);
 }
 for(const {label,items} of groups.values()){
  const box=add(el("section","history-group archive-group"),el("h2","",label));
  for(const t of items){
   const title=el("span","task-title",t.title),m=add(el("div","archive-main"),title);
   title.dataset.hint=t.title;
   const details=[...(upcomingCategory?[]:[[t.category_name,""]]),[priorities[t.priority],"priority-label priority-"+t.priority],
    ...(t.created?[["עדכן ביום "+fmt(t.created.slice(0,10)),"archive-created"]]:[]),
    ...(t.notes?[[t.notes,"upcoming-notes"]]:[])];
   for(const [detail,cls] of details){
    const text=el("span","muted archive-detail "+cls,detail);text.dataset.hint=detail;
    const dot=el("span","archive-dot","•");dot.setAttribute("aria-hidden","true");add(m,dot,text);
   }
   const date=upcomingGroup==="day"?null:el("span","archive-completion-date",fmt(t.planned,true));
   const row=add(el("div","history-row archive-row upcoming-row"),m,date,t.diary?scheduleRange(t.start_time,t.end_time):null);
   row.tabIndex=0;row.setAttribute("role","button");row.setAttribute("aria-label","מעבר למשימה "+t.title+" · "+fmt(t.planned,true));
   row.onclick=()=>openUpcomingTask(t);row.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();openUpcomingTask(t)}};
   box.append(row);
  }
  c.append(box);
 }
 if(!list.length)c.append(el("div","empty","אין משימות עתידיות להצגה."));
}
async function openUpcomingTask(t){
 if(tab!=="upcoming"||stopped)return;
 if(busy){pendingUpcomingJump=t;return}
 let found=false;
 const loaded=await load(t.planned,false,()=>{
  if(tab!=="upcoming")return;
  const task=S.tasks.find(x=>x.id===t.id);
  if(!task||viewDay<S.today)return;
  changeTab("work");
  // Only clear regular filters which would hide the selected task.
  const q=$("search").value.trim().toLocaleLowerCase("he");
  if(q&&!(task.title+" "+(task.notes||"")).toLocaleLowerCase("he").includes(q))$("search").value="";
  if($("filter").value&&$("filter").value!==task.priority)$("filter").value="";
  if(task.priority==="waiting"&&$("hideWaiting").checked){$("hideWaiting").checked=false;saveWorkVisibility()}
  found=true;
 });
 if(!loaded)return;
 if(!found){if(tab==="upcoming")toast("המשימה אינה זמינה עוד בתאריך זה");return}
 const row=document.querySelector(`.task[data-task="${t.id}"]`);
 if(row){row.scrollIntoView({block:"center"});row.tabIndex=-1;row.focus({preventScroll:true});}
}
$("upcomingTab").onclick=()=>openUpcoming();
function showCategoryDates(dates,categoryId){
 error("");
 const box=$("categoryDateRows");box.replaceChildren();
 for(const d of dates||[])box.append(btn(fmt(d,true),async()=>{$("categoryDatesDialog").close();changeTab("work");if($("byPriority").checked){$("byPriority").checked=false;saveWorkVisibility()}await load(d);document.querySelector(`.category[data-cat="${categoryId}"]`)?.scrollIntoView({block:"start"})},"category-date-option"));
 $("categoryDatesDialog").showModal();
}
// Same eligible days as server.py next_rollover_day; manual dates remain unrestricted.
function nextTreatmentDay(day){
 let next=shift(day,1);
 while((dateObj(next).getUTCDay()===5&&!S.rollover_friday)||(dateObj(next).getUTCDay()===6&&!S.rollover_saturday))next=shift(next,1);
 return next;
}
function treatmentButtonStatus(t){return viewDay>S.today&&!t.action_day?"pending":t.status}
function treatTask(t,e){
 if(t.diary&&(e.altKey||e.ctrlKey)){toast("משימת יומן אינה מועברת ליום אחר. לסימון נדרש המשך לחץ Shift.");return}
 if(e.altKey){
  const source=S.extended_day||S.today, min=shift(source,1)>S.today?shift(source,1):S.today;
  const next=nextTreatmentDay(nextTreatmentDay(source));
  const defaultDay=next>min?next:min;
  const originView=viewDay;
  openDate(defaultDay,d=>action("treated_schedule",{id:t.id,day:d,source_day:source},originView),min,null,"טופל היום — לאיזה יום להעביר?");
  return;
 }
 const status=treatmentButtonStatus(t);
 action(e.ctrlKey?"treated_next":e.shiftKey?(status==="treated"?"untreated":"treated"):(["treated","partial"].includes(status)?"untreated":"treated_partial"),{id:t.id});
}
function rowIcon(kind,fn,label){
 const b=btn("",fn,"iconbtn row-icon "+kind+"-icon",label),ns="http://www.w3.org/2000/svg";
 const svg=document.createElementNS(ns,"svg");svg.setAttribute("viewBox","0 0 24 24");svg.setAttribute("aria-hidden","true");
 svg.setAttribute("fill","none");svg.setAttribute("stroke","currentColor");svg.setAttribute("stroke-width","1.7");svg.setAttribute("stroke-linecap","round");svg.setAttribute("stroke-linejoin","round");
 const path=document.createElementNS(ns,"path");
 const history=document.createElementNS(ns,"path");
 if(kind==="remove")path.setAttribute("d","M6 6l12 12M18 6L6 18");
 else if(kind==="duplicate")path.setAttribute("d","M8 8h12v12H8zM16 5V4H4v12h1");
 else if(kind==="history"){
  path.setAttribute("d","M3 5v5h5");
  history.setAttribute("d","M5.8 9A8 8 0 1 1 8 18.9M12 8v4l2.8 1.8");
 }
 svg.append(path);
 if(kind==="history")svg.append(history);
 b.append(svg);return b;
}
function gregNextMonth(d){
 const x=dateObj(d),day=x.getUTCDate();x.setUTCDate(1);x.setUTCMonth(x.getUTCMonth()+1);
 const end=new Date(x);end.setUTCMonth(end.getUTCMonth()+1,0);x.setUTCDate(Math.min(day,end.getUTCDate()));
 return x.toISOString().slice(0,10);
}
function hebrewDayNumber(d){return Number(calendarHeb.formatToParts(dateObj(d)).find(p=>p.type==="day").value)}
function hebNextMonth(d){
 const day=hebrewDayNumber(d),start=shift(d,1-day);
 const next=hebrewDayNumber(shift(start,29))===1?shift(start,29):shift(start,30);
 const length=hebrewDayNumber(shift(next,29))===1?29:30;
 return shift(next,Math.min(day,length)-1);
}
function openDuplicate(t){
 const base=t.planned,origin=viewDay,min=shift(base,1)>S.today?shift(base,1):S.today;
 const dlg=$("duplicateDialog"),choices=$("duplicateChoices");
 $("duplicateName").textContent=t.title;
 choices.replaceChildren();
 const duplicate=d=>action("task_duplicate",{id:t.id,source_planned:base,planned:d},origin,"duplicateDialog");
 for(const [label,d] of [["לעוד שבוע",shift(base,7)],["לעוד חודש בתאריך העברי",hebNextMonth(base)],["לעוד חודש בתאריך הלועזי",gregNextMonth(base)]]){
  const b=btn(label,()=>duplicate(d),"duplicate-option");b.append(el("span","muted",fmt(d,true)));b.disabled=d<min;choices.append(b);
 }
 choices.append(btn("בחירת תאריך עצמאי",()=>openDate(shift(base,7)>=min?shift(base,7):min,duplicate,min,null,"שכפל — בחירת תאריך"),"duplicate-option"));
 dlg.showModal();
}
function openPriority(t){
 const dlg=$("priorityDialog"), choices=$("priorityChoices");
 choices.replaceChildren();
 for(const key of ["high","normal","low","waiting"]){
  const b=btn(priorities[key],async()=>{
   if(key===t.priority){dlg.close();return}
   if(busy)return;
   for(const option of choices.children)option.disabled=true;
   try{await action("task_priority",{id:t.id,priority:key},viewDay,"priorityDialog")}
   finally{for(const option of choices.children)option.disabled=false}
  },"priority-option priority-"+key+(key===t.priority?" selected":""));
  b.setAttribute("aria-pressed",String(key===t.priority));
  choices.append(b);
 }
 dlg.showModal();
 choices.querySelector(".selected").focus();
}
function reminderNode(t){
 if(!t.reminder_at)return null;
 const past=t.reminder_at<=(S.work_now||S.server_now);
 const tag=el("span","reminder-tag"+(past?" reminder-past":""));
 const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg"),path=document.createElementNS(ns,"path");
 svg.setAttribute("viewBox","0 0 24 24");svg.setAttribute("aria-hidden","true");svg.setAttribute("class","reminder-bell");
 path.setAttribute("d","M12 22a2 2 0 0 0 2-2h-4a2 2 0 0 0 2 2Zm6-6v-5a6 6 0 0 0-5-5.92V3a1 1 0 0 0-2 0v2.08A6 6 0 0 0 6 11v5l-2 2v1h16v-1Z");
 path.setAttribute("fill","currentColor");svg.append(path);
 tag.append(svg,document.createTextNode(" "+fmtTime(t.reminder_at)));
 tag.title=(past?"מועד התזכורת חלף: ":"תזכורת: ")+fmtTime(t.reminder_at);return tag;
}
function renderTask(t,j,len){
 const row=el("div","task");row.dataset.task=t.id;
 const main=el("div","task-main"),meta=el("div","task-meta");
 const title=el("span","task-title",t.title);title.title=t.title;
 const notes=t.notes?el("span","notes",t.notes):null;if(notes)notes.title=t.notes;
 const due=dueNode(t);if(due)due.title=due.textContent;
 add(meta,btn(priorities[t.priority],()=>openPriority(t),"priority-label priority-"+t.priority,"שינוי עדיפות: "+priorities[t.priority]),due,reminderNode(t),viewDay>=S.today&&t.status!=="pending"?activeStatusNode(t):null);
 add(main,title,meta,notes);
 const ac=el("div","actions");
 const historyButton=rowIcon("history",()=>openTaskHistory(t,false,true),"היסטוריית טיפול במשימה");
 if(viewDay>=S.today){
  add(ac,historyButton,btn(["treated","partial"].includes(treatmentButtonStatus(t))?"ביטול טיפול":"טופל היום",e=>treatTask(t,e),"small treated",t.diary?"לחיצה רגילה: טופלה, טרם הושלמה / ביטול טיפול. Shift + לחיצה: טופל, נדרש המשך. משימת יומן אינה עוברת ליום אחר.":"לחיצה רגילה: טופלה, טרם הושלמה / ביטול טיפול. Shift + לחיצה: טופל, נדרש המשך (נשאר היום). Ctrl + לחיצה: נדרש המשך והעבר ליום העבודה הבא לפי ההגדרות. Alt + לחיצה: נדרש המשך והעבר לתאריך לבחירה."),btn("✓ הושלם",e=>completeNow(t,e),"small complete","לחיצה רגילה: הושלם. Ctrl + לחיצה: הושלם והוסף לרשימת המשימות להמשך בעתיד."));
 } else add(ac,historyButton);
 let up=btn("↑",()=>moveTask(t,-1),"iconbtn","העלאת משימה"),down=btn("↓",()=>moveTask(t,1),"iconbtn","הורדת משימה");
 const blocked=!canReorder();
 up.disabled=!!t.diary||(!blocked&&j===0);down.disabled=!!t.diary||(!blocked&&j===len-1);
 if(blocked){up.classList.add("reorder-blocked");down.classList.add("reorder-blocked")}
 add(ac,rowIcon("duplicate",()=>openDuplicate(t),"שכפל משימה"),up,down,btn("עריכה",()=>openEditor(t),"small"),rowIcon("remove",e=>e.ctrlKey?openTaskHistory(t,true,true):action("task_delete",{id:t.id,from_work:true}),t.priority==="waiting"?"הסרה רגילה: ללא רישום אם לא טופלה; אחרת כמו משימה רגילה. Ctrl + לחיצה: מחיקה לצמיתות":"הסרה רגילה: שמירה ביומן. Ctrl + לחיצה: מחיקה לצמיתות מכל הימים ומהארכיון"));
 return add(row,handle("task",t.id,t.priority,!!t.diary),main,t.diary?scheduleRange(t.start_time,t.end_time):null,ac)
}
function purgeButton(t){return btn("×",()=>openTaskHistory(t,true,false,true),"journal-delete","מחיקה לצמיתות מכל הימים ומהארכיון לאחר אישור")}
function activeStatusNode(t){
 const node=statusNode(t);
 if(t.diary)return node;
 const entry=activeJournalById.get(t.id)||(t.action_day?{...t,task_id:t.id,day:t.action_day}:null);
 if(!entry)return node;
 const button=btn("",()=>openJournalStatus(entry,true),"task-status-button","שינוי מצב טיפול");
 button.append(...node.childNodes);node.append(button);return node;
}
function openJournalStatus(t,fromWork=false){
 const dlg=$("journalEditDialog"),choices=$("journalEditChoices");
 const day=t.day||viewDay;
 const target=fromWork?viewDay:day;
 choices.replaceChildren();
 for(const key of ["completed","partial","treated","pending","cancelled"]){
  const current=key===t.status;
  const b=btn("",async()=>{
   if(current){dlg.close();return}
   if(busy)return;
   for(const option of choices.children)option.disabled=true;
   try{await action("journal_status",{id:t.task_id,day,status:key,expected_status:t.status,...(fromWork&&viewDay>S.today?{keep_planned:true}:{})},target,"journalEditDialog")}
   finally{for(const option of choices.children)option.disabled=false}
  },"journal-edit-option history-"+key+(current?" selected":""));
  statusContent(b,key==="pending"&&day===S.today?"○ ממתינה לטיפול":statuses[key][0],key);
  b.setAttribute("aria-pressed",String(current));
  choices.append(b);
 }
 dlg.showModal();
 (choices.querySelector(".selected")||choices.firstChild).focus();
}
async function jumpToTask(day,id,completed=false,dialog=null){
 if(stopped||!day)return;
 let found=false;
 const ok=await load(day,false,()=>{
  const task=completed?S.daily.find(x=>x.task_id===id&&x.status==="completed"):S.tasks.find(x=>x.id===id);
  const historical=!completed&&day<S.today?S.daily.find(x=>x.task_id===id):null;
  const item=task||historical||(!completed?S.daily.find(x=>x.task_id===id):null);
  if(dialog&&$(dialog).open)$(dialog).close();
  changeTab("work");
  if(!item)return;
  const q=$("search").value.trim().toLocaleLowerCase("he");
  if(q&&!(item.title+" "+(item.notes||"")).toLocaleLowerCase("he").includes(q))$("search").value="";
  if($("filter").value&&$("filter").value!==item.priority)$("filter").value="";
  let changed=false;
  if(item.priority==="waiting"&&$("hideWaiting").checked){$("hideWaiting").checked=false;changed=true}
  if((!task||completed)&&!$("showCompleted").checked){$("showCompleted").checked=true;changed=true}
  if(changed)saveWorkVisibility();found=true;
 });
 if(!ok)return;
 if(!found){toast("המשימה אינה זמינה עוד בתאריך זה");return}
 const row=document.querySelector(completed?`.journal-row[data-task="${id}"]`:`.task[data-task="${id}"], .journal-row[data-task="${id}"]`);
 if(row){row.scrollIntoView({block:"center"});row.tabIndex=-1;row.focus({preventScroll:true});}
}
function continuationStatus(t,dialog=null,allowCancel=true){
 const id=t.task_id??t.id;
 const node=btn("",()=>jumpToTask(t.continuation_day,t.continuation_id,false,dialog),"journal-status-button done","המשך ביום "+fmt(t.continuation_day,true));
 statusContent(node,"✓ הושלם, המשך בעתיד","completed");
 const cancel=allowCancel&&t.continuation_cancellable?btn("ביטול המשך לעתיד",async()=>{
  if(await action("future_cancel",{id,expected_day:t.continuation_day})){
   if(dialog&&$(dialog).open){$(dialog).close();}
  }else if(dialog&&$(dialog).open&&$("error").textContent)alert($("error").textContent);
 },"small","ביטול משימת ההמשך בלבד"):null;
 return [cancel,node];
}
function historyRow(t,fromWork=false){
 const r=el("div","history-row journal-row history-"+(Object.hasOwn(statuses,t.status)?t.status:"pending"));r.dataset.task=t.task_id;
 const m=add(el("div","journal-main"),el("span","task-title",t.title),
  fromWork?el("span","work-completed-dot","•"):null,
  fromWork?el("span","muted work-completed-category",t.category_name):null,
  fromWork?el("span","work-completed-dot","•"):null,
  el("span","muted",priorities[t.priority]),t.start_time?scheduleRange(t.start_time,t.end_time):null);
 m.firstChild.title=t.title;
 const completed=t.status==="completed", canQueue=completed&&t.future_state!=="reopened";
 const node=statusNode(t);
 const status=(!canQueue&&(t.diary||(completed&&t.future_state==="reopened")))?node:btn("",async e=>{
  if(canQueue&&e.ctrlKey){
   if(t.future_state==="pending"){toast("המשימה כבר ברשימת ההמשך");return}
   if(await action("journal_future",{id:t.task_id,day:t.day},viewDay))toast("המשימה נוספה לרשימת ההמשך בעתיד");
   return;
  }
  if(!t.diary)openJournalStatus(t,fromWork);
  else toast("Ctrl + לחיצה: הוספה לרשימת ההמשך בעתיד");
 },"journal-status-button "+(statuses[t.status]||statuses.pending)[1],canQueue?(t.diary?"Ctrl + לחיצה: הוספה לרשימת ההמשך בעתיד":"לחיצה רגילה: שינוי מצב טיפול. Ctrl + לחיצה: הוספה לרשימת ההמשך בעתיד"):"שינוי מצב טיפול");
 if(status!==node)status.append(...node.childNodes);
 const controls=completed&&t.future_state==="reopened"&&t.continuation_day?continuationStatus(t):[status];
  const side=add(el("div","journal-status"),...controls,t.event_at?el("span","muted","שעה: "+t.event_at.slice(11,16)):null);
 const remove=btn("×",e=>{
   if(e.ctrlKey)openTaskHistory(t,true);
   else action("journal_hide",{id:t.task_id,day:t.day});
  },"journal-delete","לחיצה רגילה: הסרת הרישום מתאריך זה בלבד. Ctrl + לחיצה: מחיקה לצמיתות מכל ההיסטוריה לאחר אישור.");
 return add(r,m,side,btn("↺",()=>openTaskHistory(t),"journal-history","היסטוריית טיפול במשימה"),remove)
}
let historyRequest=0;
async function openTaskHistory(t,confirmPurge=false,fromWork=false,fromArchive=false){
 const taskId=fromWork||fromArchive?t.id:t.task_id;
 const dlg=$("taskHistoryDialog"),token=++historyRequest,body=$("taskHistoryRows");
 const panel=$("taskHistoryPurge"),approve=$("taskHistoryPurgeConfirm"),feedback=$("taskHistoryPurgeError");
 const close=dlg.querySelector("[data-close]");
 panel.hidden=!confirmPurge;approve.disabled=true;approve.onclick=null;
 feedback.hidden=true;feedback.textContent="";
 if(confirmPurge){
  const target=viewDay;
  approve.onclick=async()=>{
   if(approve.disabled||busy||stopped||token!==historyRequest||!dlg.open)return;
   approve.disabled=true;close.disabled=true;feedback.hidden=true;
   try{
    if(await action("purge_task",{id:taskId,...(fromArchive?{from_archive:true}:fromWork?{from_work:true}:{from_journal:true}),confirmed:true},target,"taskHistoryDialog"))return;
    feedback.textContent=$("error").textContent||"המחיקה לא אושרה. יש לנסות שוב.";
    feedback.hidden=false;
   }finally{close.disabled=false;if(dlg.open&&token===historyRequest)approve.disabled=false}
  };
 }
 $("taskHistoryName").textContent=t.title;body.replaceChildren(el("p","muted","טוען היסטוריה…"));
 dlg.showModal();if(confirmPurge)close.focus();
 try{
  const result=await request("/api/task-history?id="+encodeURIComponent(taskId));
  if(token!==historyRequest||!dlg.open)return;
  $("taskHistoryName").textContent=result.title;
  body.replaceChildren();
  for(const entry of result.history){
   const line=el("div","history-row task-history-entry history-"+entry.status);
   const controls=entry.status==="completed"&&entry.future_state==="reopened"&&entry.continuation_day&&!confirmPurge?continuationStatus(entry,"taskHistoryDialog"):[statusNode(entry,entry.day)];
    add(line,el("span","task-history-date",fmt(entry.day,true)),...controls,entry.event_at?el("span","muted","שעה: "+entry.event_at.slice(11,16)):null);
   body.append(line);
  }
  if(!result.history.length)body.append(el("p","empty","אין רישומי טיפול למשימה."));
  if(confirmPurge)approve.disabled=false;
 }catch(e){if(token===historyRequest&&dlg.open)body.replaceChildren(el("p","error-text",e.message))}
}
$("taskHistoryDialog").addEventListener("cancel",e=>{
 if($("taskHistoryDialog").querySelector("[data-close]").disabled)e.preventDefault();
});
function renderHistory(c){if(viewDay>S.today){c.append(el("div","empty","טרם נוצר יומן טיפול לתאריך עתידי."));return}const list=filtered(S.daily).filter(t=>tab!=="history"||journalStatusMatches(t,$("journalStatusFilter").value)),groups=new Map();for(const t of list){const key=t.category_id;if(!groups.has(key))groups.set(key,{name:t.category_name,items:[]});groups.get(key).items.push(t)}for(const g of groups.values()){const box=add(el("section","history-group"),el("h2","",g.name));g.items.forEach(t=>box.append(historyRow(t)));c.append(box)}if(!list.length)c.append(el("div","empty",tab==="history"&&$("journalStatusFilter").value?"אין משימות התואמות את מצב הטיפול שנבחר.":"אין רישומי טיפול לתאריך זה."))}
function archiveGroupInfo(day,mode){
 if(mode==="day")return {key:day,label:fmt(day,true)};
 if(mode==="gregory")return {key:day.slice(0,7),label:calendarGreg.format(dateObj(day))};
 const h=Object.fromEntries(calendarHeb.formatToParts(dateObj(day)).map(p=>[p.type,p.value]));
 const y=Number(h.year);return {key:h.year+"-"+h.month,label:h.month+" "+gematria(y%1000)}
}
function renderArchive(c){
 const bar=el("div","archive-controls"), select=el("select");
 for(const [value,label] of [["all","כל התאריכים"],["day","יום מסוים"],["range","טווח ימים"]]){const o=el("option","",label);o.value=value;select.append(o)}
 select.value=archiveMode;select.onchange=()=>{archiveMode=select.value;archiveFrom=archiveFrom||S.today;archiveTo=archiveTo||S.today;render()};
 add(bar,select);
 if(archiveMode!=="all"){
  add(bar,btn((archiveMode==="day"?"יום: ":"מיום: ")+fmt(archiveFrom||S.today),()=>openDate(archiveFrom||S.today,d=>{archiveFrom=d;if(archiveTo<d)archiveTo=d;render()})));
  if(archiveMode==="range")add(bar,btn("עד יום: "+fmt(archiveTo||S.today),()=>openDate(archiveTo||S.today,d=>{archiveTo=d;render()},archiveFrom)));
 }
 $("archiveHeader").replaceChildren(bar);
 const list=filtered(S.archive).filter(t=>{const day=t.completed_at.slice(0,10);return archiveMode==="all"||(archiveMode==="day"?day===archiveFrom:day>=archiveFrom&&day<=archiveTo)});
 const groupBar=$("archiveGrouping");groupBar.replaceChildren();groupBar.setAttribute("aria-label","קיבוץ ארכיון לפי תאריך");
 for(const [value,label] of [["day","הצג לפי יום"],["hebrew","לפי חודש עברי"],["gregory","לפי חודש לועזי"]]){
  const b=btn(label,()=>{archiveGroup=value;render()},archiveGroup===value?"active":"");b.setAttribute("aria-pressed",String(archiveGroup===value));groupBar.append(b);
 }
 const groups=new Map();
 for(const t of list){
  const day=t.completed_at.slice(0,10),g=archiveGroupInfo(day,archiveGroup);
  if(!groups.has(g.key))groups.set(g.key,{label:g.label,items:[]});
  groups.get(g.key).items.push(t)
 }
 for(const {label,items} of groups.values()){
  const box=add(el("section","history-group archive-group"),el("h2","",label));
  for(const t of items){
   const title=el("span","task-title",t.title);title.title=t.title;
   const m=add(el("div","archive-main"),title);
   const created=t.created?"נוספה: "+fmt(t.created.slice(0,10))+(t.created.length>10?" · "+t.created.slice(11,16):""):"";
   const details=[[t.category_name,""],[priorities[t.priority],""],...(created?[[created," archive-created"]]:[])];
   for(const [detail,cls] of details){const text=el("span","muted archive-detail"+cls,detail);text.title=detail;const dot=el("span","archive-dot","•");dot.setAttribute("aria-hidden","true");add(m,dot,text)}
   const date=archiveGroup==="day"?null:el("span","archive-completion-date",fmt(t.completed_at.slice(0,10)));
   box.append(add(el("div","history-row history-completed archive-row"),m,date,...(t.future_state==="reopened"&&t.continuation_day?[...continuationStatus(t),el("span","done"," · "+t.completed_at.slice(11,16))]:[el("span","done",(t.future_state==="reopened"?"✓ הושלם, המשך בעתיד":"✓ הושלמה")+" · "+t.completed_at.slice(11,16))]),btn("עריכת מועד השלמה",()=>openCompletion(t),"small"),btn("↗",()=>jumpToTask(t.completed_at.slice(0,10),t.id,true),"journal-history","מעבר ליום ההשלמה"),btn("↺",()=>openTaskHistory(t,false,false,true),"journal-history","היסטוריית טיפול במשימה"),purgeButton(t)))
  }c.append(box)
 }
 if(!list.length)c.append(el("div","empty","אין משימות שהושלמו להצגה."));
}
async function completeNow(t,e){
 if(await action("complete",{id:t.id,future:!!e?.ctrlKey})){
  const done=S.archive.find(x=>x.id===t.id);
  if(done)openCompletion(done,S.undo_id);
 }
}
function renderFutureList(){
 const box=$("futureRows");box.replaceChildren();
 const q=$("futureSearch").value.trim().toLocaleLowerCase("he");
 const list=S.archive.filter(t=>t.future_state==="pending"&&(!q||(t.title+" "+t.category_name+" "+(t.notes||"")).toLocaleLowerCase("he").includes(q)));
 for(const t of list){
  const b=btn(t.title,()=>openDate(S.today,async d=>{
    if(await action("future_reopen",{id:t.id,day:d},d,"futureDialog"))toast("המשימה נוספה להמשך");
   },S.today,null,"לאיזה תאריך להוסיף את המשימה?"),"future-option");
  b.append(el("span","muted",t.category_name+" · "+fmt(t.completed_at.slice(0,10))));
   const jump=btn("↗",()=>jumpToTask(t.completed_at.slice(0,10),t.id,true,"futureDialog"),"iconbtn","מעבר ליום ההשלמה");
   const remove=btn("×",async()=>{
    if(await action("future_remove",{id:t.id}))renderFutureList();
   },"journal-delete","הסרה מרשימת המשימות להמשך בעתיד בלבד");
   box.append(add(el("div","future-list-row"),b,jump,remove));
 }
 if(!list.length)box.append(el("p","empty",q?"אין משימות התואמות לחיפוש.":"אין משימות להמשך בעתיד."));
}
function openFutureList(){
 $("futureSearch").value="";renderFutureList();$("futureDialog").showModal();$("futureSearch").focus();
}
$("futureSearch").oninput=renderFutureList;
$("futureButton").onclick=openFutureList;
function openCompletion(t,merge=null){
 completionTask=t;completionMerge=merge;completionDay=t.completed_at.slice(0,10);
 $("completionHeading").textContent=merge?"✓ המשימה הושלמה":"עריכת מועד השלמה";
 $("completionName").textContent=t.title;$("completionDateButton").textContent=fmt(completionDay,true);
 $("completionTime").value=t.completed_at.slice(11);$("completionError").textContent="";
 $("completionClose").textContent=merge?"ביטול השלמה":"ביטול";
 $("completionDialog").showModal();$("completionOk").focus();
}
$("completionDateButton").onclick=()=>openDate(completionDay,d=>{completionDay=d;$("completionDateButton").textContent=fmt(d,true);$("completionTime").focus()});
$("completionDialog").addEventListener("keydown",e=>{if(e.key==="Enter"&&e.target.id!=="completionDateButton"&&e.target.id!=="completionClose"){e.preventDefault();$("completionForm").requestSubmit()}});
async function cancelCompletion(){
 if(completionMerge===null){$("completionDialog").close();return}
 if(busy)return;
 if(await action("completion_cancel",{id:completionTask.id,completed_at:completionTask.completed_at,undo_id:completionMerge},viewDay,"completionDialog"))toast("ההשלמה בוטלה");
}
$("completionClose").onclick=cancelCompletion;
$("completionDialog").addEventListener("cancel",e=>{e.preventDefault();cancelCompletion()});
$("completionForm").onsubmit=async e=>{
 e.preventDefault();
 const time=$("completionTime").value;
 if(!time)return;
 const value=completionDay+"T"+(time.length===5?time+":00":time);
 if(value===completionTask.completed_at){$("completionDialog").close();return}
 await action("completion_edit",{id:completionTask.id,completed_at:value,merge:completionMerge!==null,undo_id:completionMerge},viewDay,"completionDialog");
};
function flushUndo(){
 if(busy)return;
 if(undoQueued){undoQueued=false;undoLast();if(busy)return}
 if(pendingLoad){
  const next=pendingLoad;pendingLoad=null;
  if(stopped){next.resolve(false);return}
  load(next.day,false,next.beforeRender).then(next.resolve);return;
 }
 if(pendingUpcomingJump&&!busy){
  const t=pendingUpcomingJump;pendingUpcomingJump=null;
  if(tab==="upcoming")setTimeout(()=>openUpcomingTask(t),0);
 }
}
async function undoLast(){
 if(stopped)return;
 if(busy){undoQueued=true;return}
 if(!S?.undo_available){toast("אין פעולה לביטול");return}
 if($("completionDialog").open&&completionMerge!==null){await cancelCompletion();return}
 if($("completionDialog").open)$("completionDialog").close();
 if(await action("undo"))toast("הפעולה האחרונה בוטלה");
}
$("extendDay").onclick=e=>{
 if(!S)return;
 if(e.ctrlKey){openDate(S.extended_day||S.today,d=>action("extended_day",{day:d}),null,S.calendar_today);return}
 action("extended_day",{day:S.extended_day?null:shift(S.calendar_today||S.today,-1)});
};
document.addEventListener("keydown",e=>{
 if((e.ctrlKey||e.metaKey)&&!e.shiftKey&&(e.code==="KeyZ"||e.key.toLowerCase()==="z")){
  // In the main screen Ctrl+Z undoes the saved operation, even with search focused.
  if(document.querySelector("dialog[open]:not(#completionDialog)"))return;
  e.preventDefault();undoLast();
 }
});
let calendarMode="hebrew",calendarCursor="",dateMin=null,dateMax=null;
const calendarHeb=new Intl.DateTimeFormat("he-IL-u-ca-hebrew-nu-latn",{day:"numeric",month:"long",year:"numeric",timeZone:"UTC"});
const calendarGreg=new Intl.DateTimeFormat("he-IL-u-ca-gregory-nu-latn",{month:"long",year:"numeric",timeZone:"UTC"});
function calendarParts(d){
 if(calendarMode==="gregory"){const [year,month,day]=d.split("-").map(Number);return {year,month,day}}
 const a=Object.fromEntries(calendarHeb.formatToParts(dateObj(d)).map(p=>[p.type,p.value]));return {year:Number(a.year),month:a.month,day:Number(a.day)}
}
function monthStart(d){return shift(d,1-calendarParts(d).day)}
function dateAllowed(d){return !!d&&(!dateMin||d>=dateMin)&&(!dateMax||d<=dateMax)}
function showCalendar(){
 const panel=$("calendarPanel");panel.replaceChildren();
 const start=monthStart(calendarCursor),p=calendarParts(start);
 const heading=calendarMode==="hebrew"?p.month+" "+gematria(p.year%1000):calendarGreg.format(dateObj(start));
 const prev=btn("→",()=>{calendarCursor=shift(start,-1);showCalendar()},"","חודש קודם");
 const next=btn("←",()=>{calendarCursor=shift(start,35);showCalendar()},"","חודש הבא");
 add(panel,add(el("div","calendar-heading"),prev,el("strong","",heading),next));
 const grid=el("div","calendar-grid");
 for(const w of ["א","ב","ג","ד","ה","ו","ש"])grid.append(el("span","calendar-weekday",w));
 const first=shift(start,-dateObj(start).getUTCDay());
 const selected=$("dateNative").value,actual=S?.today||start;
 for(let i=0;i<42;i++){
   const d=shift(first,i),part=calendarParts(d),inMonth=part.year===p.year&&part.month===p.month;
   const b=btn(calendarMode==="hebrew"?gematria(part.day):String(part.day),()=>setDateSelection(d),"calendar-day"+(inMonth?"":" other-month")+(d===selected?" selected":"")+(d===actual?" today":""),fmt(d,true));
   b.disabled=!dateAllowed(d);b.setAttribute("aria-pressed",String(d===selected));grid.append(b);
 }
 panel.append(grid);
 const toggle=btn(calendarMode==="hebrew"?"לוח לועזי":"לוח עברי",()=>{calendarMode=calendarMode==="hebrew"?"gregory":"hebrew";showCalendar()},"calendar-toggle");
 const todayBtn=btn("היום",()=>setDateSelection(actual));todayBtn.disabled=!dateAllowed(actual);
 add(panel,add(el("div","calendar-footer"),todayBtn,toggle,btn("ניקוי",()=>setDateSelection(""))));
 const base=selected||calendarCursor;$("dateForward").disabled=!dateAllowed(shift(base,1));$("dateBack").disabled=!dateAllowed(shift(base,-1));
}
function setDateSelection(d){
 if(d&&!dateAllowed(d))return;
 $("dateNative").value=d;$("dateManual").value=manual(d);$("datePreview").textContent=d?fmt(d,true):"";$("dateError").textContent="";
 if(d)calendarCursor=d;showCalendar()
}
function openDate(value,callback,min=null,max=null,heading="בחירת תאריך"){
  $("dateHeading").textContent=heading;
 dateCallback=callback;dateMin=min;dateMax=max;calendarCursor=value||S?.today||new Date().toISOString().slice(0,10);
 if(min&&calendarCursor<min)calendarCursor=min;if(max&&calendarCursor>max)calendarCursor=max;
 setDateSelection(value?calendarCursor:"");$("dateDialog").showModal();if(heading==="לאיזה תאריך להוסיף את המשימה?")$("dateForm").querySelector('button[type="submit"]').focus();
}
$("dateForward").onclick=()=>setDateSelection(shift($("dateNative").value||calendarCursor,1));
$("dateBack").onclick=()=>setDateSelection(shift($("dateNative").value||calendarCursor,-1));
$("dateManual").oninput=()=>{const d=parseDate($("dateManual").value);$("dateNative").value=d||"";$("datePreview").textContent=d?fmt(d,true):"";$("dateError").textContent="";if(d){calendarCursor=d;showCalendar()}};
$("dateForm").onsubmit=e=>{e.preventDefault();const d=parseDate($("dateManual").value);if(!dateAllowed(d)){$("dateError").textContent="יש להזין תאריך תקין בטווח המותר";return}const cb=dateCallback;$("dateDialog").close();cb(d)};
function editDates(){$("plannedButton").textContent=fmt(planned,true);$("deadlineButton").textContent=deadline?fmt(deadline,true):"ללא מועד סיום";$("reminderButton").textContent=reminder?fmt(reminder,true):"ללא תזכורת"}
let editorPlacement=null;
const editorSave=()=>$("editForm").querySelector('button[type="submit"]');
function clearEditorFeedback(){
 const box=$("editorFeedback");box.replaceChildren();box.hidden=true;box.classList.remove("schedule-conflict-feedback");editorPlacement=null;editorSave().disabled=false;
}
function scheduleRange(start,end,day=null,endDay=null,referenceDay=null){
 const dateLabel=d=>d.split("-").reverse().join("/");
 const overnight=endDay&&day?endDay!==day:end<start;
 const showDate=day&&referenceDay&&day!==referenceDay;
 const left=(showDate?dateLabel(day)+" ":"")+start;
 const right=(overnight&&day?dateLabel(endDay||shift(day,1))+" ":"")+end;
 const range=el("bdi","schedule-time",left+" – "+right+(overnight&&!day?" (+1)":""));range.dir="ltr";if(overnight)range.title="שעת הסיום ביום הבא";return range;
}
function showEditorFeedback(e,p,target,a){
 clearEditorFeedback();
 const box=$("editorFeedback");box.hidden=false;
 box.append(el("span","editor-feedback-message",e.message));
 const retry=extra=>{clearEditorFeedback();action(a,{...p,...extra},target,"editor")};
 if(e.code==="schedule_past")box.append(btn("הוסף בכל זאת",()=>retry({confirm_past:true}),"small"));
 if(e.code!=="schedule_conflict")return;
 box.classList.add("schedule-conflict-feedback");
 const controls=el("div","schedule-options"),placement=e.placement;
 const labels={down:"דחוף משימות אחרות כלפי מטה",up:"דחוף משימות אחרות כלפי מעלה",move_down:"לשבץ משימה נוכחית כלפי מטה?",move_up:"לשבץ משימה נוכחית כלפי מעלה?"};
 box.append(controls);editorSave().disabled=true;
 if(!placement?.rows?.length)return;
 const picker=el("section","schedule-picker");picker.hidden=true;
 const buttons={};
 const chooseDirection=direction=>{
  editorPlacement=null;editorSave().disabled=true;
  picker.replaceChildren();picker.hidden=false;
  for(const [key,b] of Object.entries(buttons))b.setAttribute("aria-pressed",String(key===direction));
  const direct=placement.direct?.[direction];
  const options=new Map((placement.candidates[direction]||[]).map(x=>[x.position,x]));
  const instruction=el("p","schedule-picker-instruction",(direct?"ניתן לבחור אפשרות אחרת. ":"בחר או גרור למקום שיבוץ. ")+"השעות המקוריות בירוק, והשעות המוצעות לאחר שינוי בכתום. רק שמירה תבצע את השיבוץ.");
  const newPreview=el("span","schedule-preview-time");newPreview.hidden=true;
  const newTimes=add(el("div","schedule-picker-times"),scheduleRange(p.start_time,p.end_time,placement.day,null,placement.day),newPreview);
  const card=add(el("div","schedule-new-card"),el("span","",(direct?"":"↕ ")+p.title),newTimes);
  card.draggable=!direct;card.style.cursor=direct?"default":"grab";
  if(!direct)card.setAttribute("aria-label","גרירת המשימה החדשה");
  const dragType="application/x-taskmanager-schedule";
  let dragging=false;
  card.ondragstart=ev=>{if(direct)return;dragging=true;ev.dataTransfer.setData(dragType,direction);ev.dataTransfer.effectAllowed="move"};
  card.ondragend=()=>{dragging=false;picker.querySelectorAll(".schedule-drop-active").forEach(x=>x.classList.remove("schedule-drop-active"))};
  const list=el("div","schedule-picker-list"),slotButtons=[],previewRows=new Map(),rowNodes=new Map();
  const summary=el("p","schedule-preview-summary","טרם נבחר מיקום לשיבוץ.");
  const select=pos=>{
   const option=direct||options.get(pos);if(!option)return;
   editorPlacement={action:a,p:{...p,schedule_push:direction,schedule_position:direct?null:pos,schedule_layout:placement.layout},target};
   editorSave().disabled=false;
   newPreview.replaceChildren();
   newPreview.hidden=option.day===placement.day&&option.start===p.start_time&&option.end===p.end_time;
   if(!newPreview.hidden)add(newPreview,el("span","","חדש: "),scheduleRange(option.start,option.end,option.day,option.end_day,placement.day));
   const changes=new Map(option.changes.map(x=>[x.id,x]));
   for(const [id,preview] of previewRows){
    const change=changes.get(id);preview.replaceChildren();preview.hidden=!change;
    if(change)add(preview,el("span","","חדש: "),scheduleRange(change.start,change.end,change.day,change.end_day,placement.day));
   }
   for(const [i,slot] of slotButtons)slot.setAttribute("aria-pressed",String(i===pos));
   if(direct){
    // Order the preview by the proposed start, not the original schedule.
    const ordered=Array.from(rowNodes.values(),({row,node})=>{
     const effective=changes.get(row.id)||row;
     return {node,key:effective.day+"T"+effective.start};
    });
    ordered.push({node:card,key:option.day+"T"+option.start});
    ordered.sort((x,y)=>x.key<y.key?-1:x.key>y.key?1:0);
    list.replaceChildren(...ordered.map(x=>x.node));
   }else{
    const selected=slotButtons.find(([i])=>i===pos)?.[1];
    if(selected)selected.insertAdjacentElement(direction==="place_up"?"beforebegin":"afterend",card);
   }
   summary.replaceChildren(el("span","","מיקום נבחר: "),scheduleRange(option.start,option.end,option.day,option.end_day,placement.day),el("span",""," · "+option.shifted+" משימות יוזזו. לחץ על שמירה לביצוע."));
  };
  const appendRow=row=>{
   const preview=el("span","schedule-preview-time");preview.hidden=true;previewRows.set(row.id,preview);
   const times=add(el("div","schedule-picker-times"),scheduleRange(row.start,row.end,row.day,row.end_day,placement.day),preview);
   const node=add(el("div","schedule-picker-row"),el("span","schedule-picker-name",row.title+(row.completed?" · הושלמה":"")),times);
   rowNodes.set(row.id,{row,node});list.append(node);
  };
  for(let i=0;i<=placement.rows.length;i++){
   if(!direct){
    const option=options.get(i);
    const slot=btn("",()=>select(i),"schedule-drop-slot");
    slot.disabled=!option;slot.setAttribute("aria-pressed","false");slotButtons.push([i,slot]);
    if(option){
     add(slot,el("span","","שבץ כאן · "),scheduleRange(option.start,option.end,option.day,option.end_day,placement.day));
     slot.ondragover=ev=>{if(!dragging)return;ev.preventDefault();ev.dataTransfer.dropEffect="move";slot.classList.add("schedule-drop-active")};
     slot.ondragleave=()=>slot.classList.remove("schedule-drop-active");
     slot.ondrop=ev=>{if(!dragging||ev.dataTransfer.getData(dragType)!==direction)return;ev.preventDefault();dragging=false;slot.classList.remove("schedule-drop-active");select(i)};
    }else slot.textContent="אין אפשרות לשבץ כאן בכיוון זה (משימה שהושלמה או תאריך מחוץ לטווח)";
    list.append(slot);
   }
   if(i<placement.rows.length)appendRow(placement.rows[i]);
  }
  const outside=(placement.outside_rows||[]).filter(row=>!direct||direct.changes.some(change=>change.id===row.id));
  if(outside.length){
   if(!direct)list.append(el("p","schedule-picker-instruction","משימות בתאריכים נוספים שעשויות לזוז בעקבות השיבוץ:"));
   for(const row of outside)appendRow(row);
  }
  add(picker,instruction,card,list,summary);
  if(direct)select(null);
 };
 const addChoice=(direction,label)=>{
  const button=btn(label,()=>chooseDirection(direction),"small schedule-placement-toggle");
  button.setAttribute("aria-pressed","false");buttons[direction]=button;controls.append(button);
 };
 for(const direction of e.options||[])if(Object.hasOwn(labels,direction)&&placement.direct?.[direction])addChoice(direction,labels[direction]);
 for(const [direction,label] of [["place_down","גרור לשיבוץ והזז השאר למטה"],["place_up","גרור לשיבוץ והזז השאר למעלה"]]){
  if(placement.candidates[direction]?.length)addChoice(direction,label);
 }
 controls.dataset.count=String(controls.children.length);
 box.append(picker);
}
function nextReminderHour(base){
 const h=Number(base.slice(11,13))+1;
 return {time:String(h%24).padStart(2,"0")+":00",day:shift(base.slice(0,10),h===24?1:0)};
}
function localNow(){
 const d=new Date(),pad=n=>String(n).padStart(2,"0");
 return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
let reminderSuggestion=null;
function updateOvernightHint(){
 const a=$("startTime").value,b=$("endTime").value;
 $("overnightHint").hidden=!(a&&b&&b<a);
}
$("startTime").addEventListener("input",updateOvernightHint);
$("endTime").addEventListener("input",updateOvernightHint);
function updateScheduleFields(){
 const diary=!!S.categories.find(k=>k.id===Number($("taskCat").value))?.diary;
 $("scheduleFields").hidden=!diary;$("deadlineFields").hidden=diary;$("deadlineTime").disabled=diary;
 for(const id of ["startTime","endTime"]){$(id).required=diary;$(id).disabled=!diary}
 updateOvernightHint();
}
$("taskCat").onchange=updateScheduleFields;
function openEditor(t=null,cat=null){if(!S)return;if(!S.categories.length){openCat();return}editTask=t;clearEditorFeedback();const s=$("taskCat");s.replaceChildren();S.categories.forEach(k=>{if(t&&k.id!==t.category_id&&(t.diary||k.diary))return;const o=el("option","",k.name);o.value=k.id;s.append(o)});s.value=t?t.category_id:cat||S.categories[0].id;$("editTitle").textContent=t?"עריכת משימה":"משימה חדשה";$("taskTitle").value=t?.title||"";$("taskPriority").value=t?.priority||"normal";$("taskNotes").value=t?.notes||"";planned=t?(S.extended_day&&viewDay===S.today&&t.registered_for_action?S.today:t.planned):viewDay;deadline=t?.deadline?.slice(0,10)||"";$("deadlineTime").value=t?.deadline?.slice(11,16)||"23:59";reminder=t?.reminder_at?.slice(0,10)||"";reminderSuggestion=nextReminderHour(t?.created||(S.work_now||localNow()));$("reminderTime").value=t?.reminder_at?.slice(11,16)||reminderSuggestion.time;$("startTime").value=t?.start_time||"";$("endTime").value=t?.end_time||"";updateScheduleFields();editDates();$("editor").showModal();$("taskTitle").focus()}
$("plannedButton").onclick=()=>openDate(planned,d=>{planned=d;clearEditorFeedback();editDates()},S.today);
$("deadlineButton").onclick=()=>openDate(deadline||planned,d=>{deadline=d;clearEditorFeedback();editDates()});
$("reminderButton").onclick=()=>openDate(reminder||(reminderSuggestion.time==="00:00"&&planned===shift(reminderSuggestion.day,-1)?reminderSuggestion.day:planned),d=>{reminder=d;clearEditorFeedback();editDates()});
$("clearReminder").onclick=()=>{reminder="";clearEditorFeedback();editDates()};
$("clearDeadline").onclick=()=>{deadline="";clearEditorFeedback();editDates()};
$("editForm").addEventListener("input",clearEditorFeedback);$("editForm").addEventListener("change",clearEditorFeedback);
$("editForm").onsubmit=e=>{e.preventDefault();if(editorPlacement){const selected=editorPlacement;clearEditorFeedback();action(selected.action,selected.p,selected.target,"editor");return}clearEditorFeedback();action(editTask?"task_edit":"task_add",{id:editTask?.id,category_id:Number($("taskCat").value),title:$("taskTitle").value,priority:$("taskPriority").value,notes:$("taskNotes").value,planned,start_time:$("startTime").disabled?null:$("startTime").value,end_time:$("endTime").disabled?null:$("endTime").value,deadline:deadline&&!$("deadlineTime").disabled?deadline+"T"+($("deadlineTime").value||"23:59"):null,reminder_at:reminder?reminder+"T"+($("reminderTime").value||"09:00"):null},planned,"editor")};
function openCat(k=null){catId=k?.id||null;$("catHeading").textContent=k?"עריכת קטגוריה":"קטגוריה חדשה";$("catName").value=k?.name||"";$("catDiary").checked=!!k?.diary;$("catDiary").disabled=!!k;$("categoryDialog").showModal();$("catName").focus()}
$("categoryForm").onsubmit=e=>{e.preventDefault();action(catId?"category_edit":"category_add",{id:catId,name:$("catName").value,diary:$("catDiary").checked},viewDay,"categoryDialog")};
$("settingsBtn").onclick=()=>{
 if(!S)return;$("nearHours").value=S.near_hours;$("rolloverFriday").checked=!!S.rollover_friday;$("rolloverSaturday").checked=!!S.rollover_saturday;soundChanges={};
 $("reminderStatus").textContent=S.reminder_status; $("syncSummary").textContent=syncMessage(S.sync);
 const box=$("soundFields");box.replaceChildren();
 for(const k of ["high","normal","low"]){
  const label=el("label","",priorities[k]),name=el("span","muted",S.sound_names[k]),file=el("input");file.type="file";file.accept=".wav,audio/wav,audio/x-wav";
  file.onchange=()=>{const f=file.files[0];if(!f)return;if(f.size>5*1024*1024){alert("הקובץ גדול מדי (5MB)");file.value="";return}soundChanges[k]=f;name.textContent=f.name};
  add(label,name,file,btn("חזרה לצליל ברירת מחדל",()=>{soundChanges[k]=null;file.value="";name.textContent="צליל ברירת מחדל"},"small"));box.append(label);
 }
 $("settingsDialog").showModal()
};
function encodeFile(file){return new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve({name:file.name,data:String(r.result).split(",")[1]});r.onerror=()=>reject(r.error);r.readAsDataURL(file)})}
$("settingsForm").onsubmit=async e=>{
 e.preventDefault();const submit=e.submitter||$("settingsForm").querySelector('[type="submit"]');submit.disabled=true;
 try{const sounds={};for(const [k,f] of Object.entries(soundChanges))sounds[k]=f?await encodeFile(f):null;
 await action("settings",{near_hours:Number($("nearHours").value),rollover_friday:$("rolloverFriday").checked,rollover_saturday:$("rolloverSaturday").checked,sounds},viewDay,"settingsDialog")
 }catch(err){alert("קריאת קובץ הצליל נכשלה: "+err.message)}finally{submit.disabled=false}
};
document.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>$(b.dataset.close).close());
$("newTask").onclick=()=>openEditor();$("newCat").onclick=()=>openCat();$("workTab").onclick=()=>setTab("work");$("historyTab").onclick=()=>setTab("history");$("archiveTab").onclick=()=>setTab("archive");$("search").oninput=render;$("filter").onchange=render;for(const id of workVisibilityIds)$(id).onchange=workVisibilityChanged;$("journalStatusFilter").onchange=render;
$("dateChoose").onclick=()=>{if(S)openDate(viewDay,d=>load(d))};$("goToday").onclick=()=>{if(S)load(null)};$("prevDay").onclick=()=>{if(S)load(shift(viewDay,-1))};$("nextDay").onclick=()=>{if(S)load(shift(viewDay,1))};
setInterval(()=>{if(!document.querySelector("dialog[open]")&&!drag&&!document.hidden)load(viewDay,true)},30000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&!drag&&!document.querySelector("dialog[open]"))load(viewDay,true)});
$("shutdownBtn").onclick=async()=>{
 if(!confirm("לסיים את פעולת התוכנה? תזכורות לא יופיעו עד להפעלה מחדש."))return;
 if(busy)return;
 try{
  await request("/api/shutdown",{});
  stopped=true; $("settingsDialog").close(); error("התוכנה נסגרה. להפעלה מחדש לחץ על Start Task Manager.vbs.");
  $("versionLabel").textContent=VERSION+" · כבויה";
  document.querySelectorAll("button,input,select,textarea").forEach(x=>x.disabled=true);
 }catch(e){error(e.message)}
};

function relocationMessage(s){
 const n=s?.relocation_notice?.count||0;
 return n===1?"בעקבות חפיפת משימות בקטגוריה במחשבים שונים, הועברה משימה חופפת לקטגוריה רגילה":
  n>1?`בעקבות חפיפת משימות בקטגוריה במחשבים שונים, הועברו ${n} משימות חופפות לקטגוריות רגילות`:"";
}
function renderRelocationNotice(s){
 const box=$("relocationNotice"),msg=relocationMessage(s);
 box.hidden=!msg;$("relocationText").textContent=msg;
}
$("relocationDismiss").onclick=async()=>{
 const id=S?.sync?.relocation_notice?.id;if(!id)return;
 try{const result=await request("/api/sync",{op:"ack_notice",id});S.sync=result;renderRelocationNotice(result);renderSyncBadge(result)}
 catch(e){error(e.message)}
};
function syncMessage(s){
 if(!s)return "סנכרון לא הוגדר";
 if(s.joining)return "ממתין לסנכרון ראשוני"+(s.error?" — "+s.error:"");
 if(!s.enabled)return "סנכרון כבוי";
 if(s.error)return "סנכרון לא הושלם — "+s.error;
 return (s.last?"סנכרון מקומי אחרון: "+fmtTime(s.last):"טרם בוצע סנכרון")+" · חבילות שטרם יוצאו: "+s.pending+(relocationMessage(s)?"\n"+relocationMessage(s):"");
}
function renderSyncBadge(s){
 const b=$("syncBadge");b.hidden=!s?.workspace;
 b.textContent=s?.joining?"ממתין לסנכרון":!s?.enabled?"סנכרון כבוי":s.error?"⚠ סנכרון":s.pending?"↻ ממתין":"↻ סנכרון";
 b.classList.toggle("sync-warning",!!s?.error);b.dataset.hint=syncMessage(s);b.setAttribute("aria-label",b.dataset.hint);
}
function syncView(s,fill=false){
 if(fill){
  $("syncEnabled").checked=s.enabled;$("syncPath").value=s.path;$("syncInterval").value=String(s.interval);$("syncStartup").checked=s.startup;$("syncPolicy").value=s.conflict_policy||"latest";$("syncPolicy").dataset.original=$("syncPolicy").value;
 }
 if(!fill&&$("syncPolicy").value===$("syncPolicy").dataset.original){$("syncPolicy").value=s.conflict_policy||"latest";$("syncPolicy").dataset.original=$("syncPolicy").value;}
 $("syncDetails").textContent=syncMessage(s);$("syncNow").disabled=!s.enabled;
 const panel=$("syncConflicts");panel.replaceChildren();
 renderSyncBadge(s);$("syncSummary").textContent=syncMessage(s);
}
let syncBusy=false;
async function syncCall(p,fill=false){
 if(syncBusy||busy)return;
 syncBusy=true;busy=true;
 const buttons=$("syncDialog").querySelectorAll("button");buttons.forEach(b=>b.disabled=true);
 $("syncDetails").textContent="מתבצע סנכרון או עדכון הגדרות…";
 try{
  const s=await request("/api/sync",p);
  const r=await request("/api/state"+(viewDay?"?day="+encodeURIComponent(viewDay):""));
  S=r;viewDay=S.day;render();if(tab==="upcoming")refreshUpcoming();syncView(S.sync,fill);
 }catch(e){$("syncDetails").textContent=e.message}
 finally{syncBusy=false;busy=false;buttons.forEach(b=>b.disabled=false);$("syncNow").disabled=!S?.sync?.enabled;flushUndo()}
}
function openSync(){
 if(!S?.sync)return;
 syncView(S.sync,true);$("syncDialog").showModal();
}
$("openSync").onclick=openSync;$("syncBadge").onclick=openSync;
$("syncNow").onclick=()=>syncCall({op:"now"});
$("syncBrowse").onclick=async()=>{
 const b=$("syncBrowse");b.disabled=true;
 try{const x=await request("/api/sync",{op:"browse"});if(x.path)$("syncPath").value=x.path}
 catch(e){$("syncDetails").textContent="לא ניתן לפתוח בחירת תיקייה. ניתן להקליד נתיב ידנית. "+e.message}
 finally{b.disabled=false}
};
$("syncForm").onsubmit=e=>{
 e.preventDefault();const enabled=$("syncEnabled").checked;
 const first=enabled&&!S?.sync?.workspace;
 if(first&&!confirm("האם שירות הענן סיים לסנכרן את התיקייה? אם היא ריקה, תיווצר סביבת סנכרון חדשה. יש לחבר מחשבים נוספים רק לאחר שהקבצים הגיעו אליהם."))return;
 syncCall({op:"configure",enabled,path:$("syncPath").value.trim(),interval:Number($("syncInterval").value),startup:$("syncStartup").checked,conflict_policy:$("syncPolicy").value!==$("syncPolicy").dataset.original?$("syncPolicy").value:undefined,mode:"auto",allow_create:!!first},true);
};

let updateState=null, updatePoll=null, updateInFlight=false, updateStarted=0, updateNewVersion=false;
function updateActive(x){return x?.phase==="checking"||x?.phase==="installing"}
function showUpdate(x,fill=false,quiet=false){
 updateState=x;
 if(fill)$("updateAuto").checked=x.automatic;
 const active=updateActive(x);
 $("updateProgress").hidden=!active;
 $("updateProgressText").textContent=x.phase==="installing"?"מתקין את העדכון…":"בודק עדכונים ב-GitHub…";
 $("updateDetails").textContent=quiet&&!active&&!updateNewVersion?"":x.message+(x.last?" · "+fmtTime(x.last):"");
 $("updateDetails").className=x.phase==="error"?"update-error":(["success","current"].includes(x.phase)?"update-success":"");
 $("updateCheck").disabled=active||updateNewVersion;
 $("updatesForm").querySelector('button[type="submit"]').disabled=active||updateNewVersion;
 $("updateReload").hidden=!updateNewVersion||active;
}
function scheduleUpdatePoll(){
 clearTimeout(updatePoll); updatePoll=setTimeout(pollUpdate,1000);
}
async function pollUpdate(){
 if(updateInFlight){scheduleUpdatePoll();return}
 updateInFlight=true;
 try{
  const r=await fetch("/api/version",{cache:"no-store",headers:authHeaders()});
  if(!r.ok)throw new Error("server unavailable");
  const v=await r.json();
  if(v.application!=="TaskManager")throw new Error("server unavailable");
  updateNewVersion=v.version!==VERSION;
  const sr=await fetch("/api/update",{method:"POST",cache:"no-store",headers:{...authHeaders(),"Content-Type":"application/json","X-TaskManager-Version":v.version},body:JSON.stringify({op:"status"})});
  if(!sr.ok)throw new Error("status unavailable");
  const x=await sr.json();
  $("updateVersion").textContent=v.version;
  showUpdate(x);
  if(updateActive(x)){scheduleUpdatePoll();return}
  if(updateNewVersion){
   // Do not reload over another open form containing unsaved edits.
   if(!Array.from(document.querySelectorAll("dialog[open]")).some(d=>d.id!=="updatesDialog")){
    try{sessionStorage.setItem("tm-update-result",x.message)}catch{}
    location.replace(location.origin+"/"); return
   }
  }
  if(!$("updatesDialog").open)toast(x.message);
  updateStarted=0;
 }catch(e){
  if(Date.now()-updateStarted<360000){
   $("updateProgress").hidden=false;
   $("updateProgressText").textContent="ממתין לתשובה ממנגנון העדכונים…";
   scheduleUpdatePoll();
  }else{
   showUpdate({phase:"error",message:"לא התקבלה תשובה ממנגנון העדכונים. אפשר לבדוק שוב.",last:""});
   updateStarted=0;
  }
 }finally{updateInFlight=false}
}
async function updateCall(p,fill=false){
 if(updateInFlight)return;
 updateInFlight=true;
 try{
  if(p.op==="check"){
   updateStarted=Date.now();
   showUpdate({phase:"checking",message:"בודק עדכונים…",last:""});
  }
  const x=await request("/api/update",p);
  showUpdate(x,fill,p.op==="status"||p.op==="configure");
  if(updateActive(x)){if(!updateStarted)updateStarted=Date.now();scheduleUpdatePoll()}
 }catch(e){showUpdate({phase:"error",message:e.message,last:""});updateStarted=0}
 finally{updateInFlight=false}
}
$("openUpdates").onclick=()=>{
 $("updateVersion").textContent=VERSION;
 if(!updateActive(updateState)&&!updateNewVersion)$("updateDetails").textContent="";
 $("updatesDialog").showModal();updateCall({op:"status"},true);
};
$("updatesForm").onsubmit=e=>{e.preventDefault();updateCall({op:"configure",automatic:$("updateAuto").checked},true)};
$("updateCheck").onclick=()=>updateCall({op:"check"});
$("updateReload").onclick=()=>{
 location.replace(location.origin+"/");
};
load();
try{const msg=sessionStorage.getItem("tm-update-result");if(msg){sessionStorage.removeItem("tm-update-result");toast(msg)}}catch{}

/* Interactive hints use the existing offset tooltip, not native title popups. */
document.querySelectorAll("button[title]").forEach(b=>{
 b.dataset.hint=b.title;if(!b.hasAttribute("aria-label"))b.setAttribute("aria-label",b.title);b.removeAttribute("title");
});
let hintTarget=null,hintTimer=null,hintX=0,hintY=0;
function hideModifierHint(){
 clearTimeout(hintTimer);hintTarget=null;$("modifierHint").hidden=true;
}
function positionModifierHint(){
 const hint=$("modifierHint"),r=hintTarget.getBoundingClientRect(),gap=28;
 const x=Math.max(8,Math.min(hintX-hint.offsetWidth/2,innerWidth-hint.offsetWidth-8));
 let y=Math.max(r.bottom+10,hintY+gap);
 if(y+hint.offsetHeight>innerHeight-8)y=Math.min(r.top-10,hintY-gap)-hint.offsetHeight;
 if(y<8){
  // Large controls may leave space only relative to the pointer itself.
  y=hintY+gap+hint.offsetHeight<=innerHeight-8?hintY+gap:Math.max(8,hintY-gap-hint.offsetHeight);
 }
 hint.style.left=x+"px";hint.style.top=y+"px";
}
document.addEventListener("pointerover",e=>{
 const target=e.target.closest("[data-hint]");
 if(!target||target===hintTarget||e.pointerType==="touch")return;
 hideModifierHint();hintTarget=target;hintX=e.clientX;hintY=e.clientY;
 hintTimer=setTimeout(()=>{
  if(hintTarget!==target||!target.isConnected)return;
  const hint=$("modifierHint"),host=target.closest("dialog[open]")||document.body;
   if(hint.parentNode!==host)host.append(hint);
   hint.textContent=target.dataset.hint;hint.hidden=false;positionModifierHint();
 },350);
});
document.addEventListener("pointermove",e=>{
 if(!hintTarget)return;
  if(!hintTarget.isConnected){hideModifierHint();return}
 hintX=e.clientX;hintY=e.clientY;
 if(!$("modifierHint").hidden)positionModifierHint();
});
document.addEventListener("pointerout",e=>{if(hintTarget&&!hintTarget.contains(e.relatedTarget))hideModifierHint()});
document.addEventListener("pointerdown",hideModifierHint);
 document.addEventListener("close",hideModifierHint,true);
document.addEventListener("scroll",hideModifierHint,true);
window.addEventListener("resize",hideModifierHint);

$("downloadBackup").onclick=async e=>{
 e.preventDefault();
 try{
  const response=await fetch("/api/backup",{headers:authHeaders(),cache:"no-store"});
  if(!response.ok)throw new Error("לא ניתן להוריד גיבוי");
  const objectURL=URL.createObjectURL(await response.blob());
  const a=document.createElement("a");a.href=objectURL;a.download="tasks-"+(S?.calendar_today||"backup")+".sqlite3";
  a.click();setTimeout(()=>URL.revokeObjectURL(objectURL),60000);
 }catch(e){error(e.message)}
};

$("recoverTasks").onclick=async()=>{
 const dlg=$("recoveryDialog"),body=$("recoveryRows");
 body.replaceChildren(el("p","muted","מחפש עותקים קודמים…"));dlg.showModal();
 try{
  const data=await request("/api/recovery");
  body.replaceChildren();
  if(!data.items.length){body.append(el("p","muted","לא נמצאו משימות חסרות בגיבויים המקומיים ובהיסטוריית הסנכרון."));return}
  for(const t of data.items){
   const line=el("div","history-row");
   const detail=el("div","");add(detail,el("strong","",t.title),el("div","muted",fmt(t.planned)+" · "+(t.active?"פעילה":"סגורה")+" · "+t.days+" רישומי יומן · "+t.source));
   add(line,detail,btn("שחזר",async()=>{
    if(!confirm("לשחזר את המשימה "+t.title+" ואת ההיסטוריה הזמינה שלה?"))return;
    if(await action("recover_task",{id:t.id,token:t.token},viewDay,"recoveryDialog"))toast("המשימה שוחזרה");
   },"small"));body.append(line);
  }
 }catch(e){body.replaceChildren(el("p","error-text",e.message))}
};
