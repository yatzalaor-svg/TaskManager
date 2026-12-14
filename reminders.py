"""Native desktop reminders, independent of browser visibility."""
import contextlib
import datetime as dt
import tempfile
import os
import io
import math
import struct
import wave
from pathlib import Path
import tkinter as tk
import tkinter.font as tkfont

def custom_time(value, current):
    if len(value)!=5 or value[2]!=":" or not (value[:2]+value[3:]).isdigit():
        raise ValueError("יש להזין שעה בפורמט  HH:MM")
    try: target=current.replace(hour=int(value[:2]),minute=int(value[3:]),second=0,microsecond=0)
    except ValueError: raise ValueError("שעה לא תקינה")
    if target<=current: target+=dt.timedelta(days=1)
    return target

def default_sound_path():
    """Use an actual Windows WAV, independent of the user's sound-scheme aliases."""
    media=Path(os.environ.get("WINDIR",os.environ.get("SystemRoot",r"C:\Windows")))/"Media"
    for name in ("Windows Notify System Generic.wav","Windows Notify.wav","Windows Ding.wav","Windows Notify Calendar.wav"):
        path=media/name
        if path.is_file(): return path
    return None

def default_sound_bytes():
    # Small deterministic PCM fallback; no download, third-party asset or codec.
    rate=22050
    out=io.BytesIO()
    samples=[]
    for freq in (660,880):
        length=int(rate*.16)
        for i in range(length):
            envelope=min(1,i/220,(length-i)/650)
            samples.append(int(10000*envelope*math.sin(2*math.pi*freq*i/rate)))
        samples.extend([0]*int(rate*.035))
    with wave.open(out,"wb") as f:
        f.setparams((1,2,rate,0,"NONE","not compressed"))
        f.writeframes(struct.pack("<"+"h"*len(samples),*samples))
    return out.getvalue()

# Diary entries do not become active again after their scheduled day ends.
# A deliberately later reminder is nevertheless an explicit action, and a
# pinned workday is still active even after calendar midnight.
REMINDER_ACTIVE_SQL = """(t.start_time IS NULL OR t.planned>=COALESCE(
    (SELECT value FROM settings WHERE key='extended_day'),date('now','localtime'))
    OR substr(t.reminder_at,1,10)>t.planned)"""

def run_desktop(api):
    root=tk.Tk()
    root.withdraw()
    api.REMINDER_STATUS="תזכורות שולחניות פעילות כל עוד התוכנה פועלת"
    current=None
    temp=None
    active=None
    bg="#ffffff"; ink="#1f2937"; muted="#586779"
    def stop_sound():
        nonlocal temp
        try:
            import winsound
            winsound.PlaySound(None,0)
        except Exception: pass
        if temp:
            try: Path(temp).unlink()
            except OSError: pass
            temp=None
    def play(sound):
        nonlocal temp
        try:
            import winsound
            if not sound:
                path=default_sound_path()
                if path:
                    try:
                        winsound.PlaySound(str(path),winsound.SND_FILENAME|winsound.SND_ASYNC|winsound.SND_NODEFAULT)
                        return
                    except RuntimeError:
                        pass
                sound=default_sound_bytes()
            with tempfile.NamedTemporaryFile(suffix=".wav",delete=False) as f:
                temp=f.name; f.write(sound)
            winsound.PlaySound(temp,winsound.SND_FILENAME|winsound.SND_ASYNC|winsound.SND_NODEFAULT)
        except Exception:
            root.bell()
    def dismiss():
        nonlocal current,active
        stop_sound()
        if current:
            current.destroy(); current=None
        active=None
    def show(r,sound):
        nonlocal current,active
        current=tk.Toplevel(root)
        active=(r["id"],r["reminder_token"])
        w,h=460,232
        current.withdraw()
        current.title("ניהול משימות — תזכורת")
        current.attributes("-topmost",True)
        current.resizable(False,False)
        current.configure(bg=bg)
        label={"high":"דחוף","normal":"רגיל","low":"נמוכה","waiting":"בהמתנה"}[r["priority"]]
        color={"high":"#b32424","normal":"#235fa0","low":"#177348","waiting":"#6b7280"}[r["priority"]]
        tk.Frame(current,bg=color,height=4).pack(fill="x")
        def lab(parent,text,font,fg=ink):
            return tk.Label(parent,text=text,font=font,fg=fg,bg=bg,anchor="e")
        def button(parent,text,command,primary=False):
            b=tk.Button(parent,text=text,command=command,font=("Segoe UI",10,"bold" if primary else "normal"),
                bg="#145c50" if primary else "#eaf0f5",fg="white" if primary else ink,
                activebackground="#10483f" if primary else "#d9e5ee",activeforeground="white" if primary else ink,
                relief="flat",bd=0,highlightthickness=1,highlightbackground="#d4dfe7",padx=8,pady=3,cursor="hand2")
            return b
        body=tk.Frame(current,bg=bg); body.pack(fill="both",expand=True,padx=16,pady=(6,5))
        lab(body,"●  תזכורת  ·  "+label,("Segoe UI",12,"bold"),color).pack(fill="x")
        title=r["title"]
        # Fixed popup dimensions: keep very long titles bounded.
        font=tkfont.Font(root=current,family="Segoe UI",size=15,weight="bold")
        title_view=title.replace("\\n"," ")
        while font.measure(title_view)>415 and len(title_view)>1:
            title_view=title_view[:-2].rstrip("…")+"…"
        title_label=lab(body,title_view,("Segoe UI",15,"bold"))
        title_label.configure(wraplength=420,justify="right")
        title_label.pack(fill="x",pady=(1,0))
        cat=r["category_name"]; lab(body,cat if len(cat)<=65 else cat[:62]+"…",("Segoe UI",10),muted).pack(fill="x")
        tk.Frame(body,bg="#e3e9ef",height=1).pack(fill="x",pady=(5,4))
        lab(body,"הזכר לי שוב בעוד",("Segoe UI",10,"bold"),muted).pack(fill="x")
        options=tk.Frame(body,bg=bg); options.pack(fill="x",pady=(2,3))
        error=tk.StringVar(value="")
        def snooze(when):
            try: api.snooze_reminder(r["id"],r["reminder_token"],when)
            except Exception as e:
                error.set(str(e)); return
            dismiss()
        for i,(mins,text) in enumerate([(5,"5 דקות"),(10,"10 דקות"),(30,"30 דקות"),(60,"שעה")]):
            options.columnconfigure(3-i,weight=1)
            button(options,text,lambda m=mins:snooze(api.now()+dt.timedelta(minutes=m))).grid(row=0,column=3-i,sticky="ew",padx=2)
        custom=tk.Frame(body,bg=bg); custom.pack(fill="x",pady=(2,0))
        value=tk.StringVar(value=(api.now()+dt.timedelta(hours=1)).strftime("%H:%M"))
        entry=tk.Entry(custom,textvariable=value,width=6,font=("Segoe UI",11),justify="center",relief="solid",bd=1)
        def set_custom():
            try: when=custom_time(value.get().strip(),api.now())
            except ValueError as e: error.set(str(e)); return
            snooze(when)
        def preview(*_):
            try:
                n=api.now(); t=custom_time(value.get().strip(),n)
                error.set("התזכורת תופיע היום" if t.date()==n.date() else "התזכורת תופיע מחר")
            except ValueError: error.set("יש להזין שעה בפורמט HH:MM")
        lab(custom,"שעה אחרת:",("Segoe UI",10),muted).pack(side="right",padx=(4,0))
        entry.pack(side="right",padx=4)
        button(custom,"קבע תזכורת",set_custom).pack(side="right",padx=3)
        ok=button(custom,"אישור",dismiss,True); ok.pack(side="left")
        tk.Label(body,textvariable=error,font=("Segoe UI",9),fg=muted,bg=bg,anchor="e").pack(fill="x")
        value.trace_add("write",preview)
        preview()
        current.protocol("WM_DELETE_WINDOW",dismiss)
        current.bind("<Return>",lambda e: set_custom() if e.widget==entry else dismiss())
        current.bind("<Escape>",lambda e:dismiss())
        current.update_idletasks()
        current.geometry(f"{w}x{h}+{max(0,(current.winfo_screenwidth()-w)//2)}+{max(0,(current.winfo_screenheight()-h)//2)}")
        current.deiconify(); current.lift()
        try: current.focus_force(); ok.focus_set()
        except tk.TclError: pass
        play(sound)
    def poll():
        if api.STOP_EVENT.is_set():
            dismiss(); root.quit(); return
        try:
            if active is not None:
                with api.LOCK,contextlib.closing(api.connect()) as c:
                    still=c.execute(f"SELECT 1 FROM tasks t WHERE id=? AND reminder_token=? AND completed_at IS NULL AND deleted_at IS NULL AND {REMINDER_ACTIVE_SQL}",active).fetchone()
                if not still: dismiss()
            if current is None:
                with api.LOCK,contextlib.closing(api.connect()) as c:
                    r=c.execute(f"""SELECT t.*,k.name category_name FROM tasks t JOIN categories k ON k.id=t.category_id
                       WHERE t.completed_at IS NULL AND t.deleted_at IS NULL AND {REMINDER_ACTIVE_SQL} AND t.reminder_at<=? AND t.reminder_token IS NOT NULL
                       AND NOT EXISTS(SELECT 1 FROM reminder_delivered x WHERE x.token=t.reminder_token)
                       ORDER BY t.reminder_at,t.id LIMIT 1""",(api.stamp(),)).fetchone()
                    if r:
                        sound=c.execute("SELECT data FROM sounds WHERE id=(SELECT value FROM settings WHERE key=?)",("sound_"+r["priority"],)).fetchone()
                        show(r,sound[0] if sound else None)
                        with c: c.execute("INSERT OR IGNORE INTO reminder_delivered VALUES (?)",(r["reminder_token"],))
        except Exception as e:
            print("Reminder error:",repr(e))
            dismiss()
        finally:
            root.after(1000,poll)
    root.after(1000,poll)
    try: root.mainloop()
    finally: stop_sound()
