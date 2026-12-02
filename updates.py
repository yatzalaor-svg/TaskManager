"""Authenticated GitHub software updates, protocol 1. Standard library."""
import base64, contextlib, hashlib, hmac, io, json, os, re, secrets, tempfile, uuid, zipfile
from pathlib import Path

MAX = 20 * 1024 * 1024
PROTOCOL = 2
# Future compatible packages must preserve the data schema and this controller protocol.
FILES = {"version.json","server.py","sync_engine.py","reminders.py","choose_folder.pyw",
         "launcher.pyw","updates.py","app.js","index.html","style.css","README_HE.md","test_sync.py","favicon.ico","TaskManager.ico"}
def version_tuple(v):
    if not isinstance(v,str) or not re.fullmatch(r"(0|[1-9]\d{0,3})\.(0|[1-9]\d{0,3})\.(0|[1-9]\d{0,3})",v):
        raise ValueError("Invalid version")
    return tuple(map(int,v.split(".")))
def atomic(p,data):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_name(p.name+"."+uuid.uuid4().hex+".tmp")
    try:
        with tmp.open("xb") as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        tmp.unlink(missing_ok=True)
def jsonbytes(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode("utf-8")
def read_json(p,default=None):
    try: return json.loads(Path(p).read_text(encoding="utf-8"))
    except FileNotFoundError: return default
# Trust is provisioned by the initial installer; never read keys from synced folders.
def trust(root):
    t=read_json(Path(root)/"release-trust.json",{})
    if not isinstance(t,dict) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",t.get("repository","")):
        raise ValueError("לא הוגדר מאגר GitHub במתקין")
    if not re.fullmatch(r"[0-9a-f]{512,1024}",t.get("n","")) or t.get("e")!=65537:
        raise ValueError("Invalid release public key")
    return t
def config(root):
    c=read_json(Path(root)/"github-updates.json",{}) or {}
    return {"automatic":c.get("automatic",True) is True}
def status(root):
    s=read_json(Path(root)/"update-status.json",{}) or {}
    try: repo=trust(root)["repository"]
    except ValueError: repo=""
    return {"automatic":config(root)["automatic"],"repository":repo,
            "message":s.get("message","טרם נבדקו עדכונים" if repo else "התקן מחבילת GitHub כדי להגדיר מקור עדכונים"),"last":s.get("last",""),"phase":s.get("phase","idle")}
def set_status(root,msg,phase="idle"):
    import datetime
    atomic(Path(root)/"update-status.json",jsonbytes({"message":msg,"phase":phase,"last":datetime.datetime.now().isoformat(timespec="seconds")}))
def save_config(root,automatic):
    d={"automatic":bool(automatic)}
    atomic(Path(root)/"github-updates.json",jsonbytes(d));return d

def inspect_release(raw):
    if not isinstance(raw,bytes) or len(raw)>MAX: raise ValueError("Invalid package size")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        infos=z.infolist()
        if {x.filename for x in infos}!=FILES or len(infos)!=len(FILES) or sum(x.file_size for x in infos)>MAX:
            raise ValueError("Invalid package contents")
        if any(x.is_dir() or x.flag_bits&1 for x in infos): raise ValueError("Invalid package entry")
        m=json.loads(z.read("version.json"))
        if set(m)!={"version","protocol","schema_compatible"} or m["protocol"]!=PROTOCOL or m["schema_compatible"] is not True:
            raise ValueError("This update requires manual installation with a new installer")
        v=m["version"]; version_tuple(v)
        if ('VERSION = "'+v+'"').encode() not in z.read("server.py"): raise ValueError("Server version mismatch")
        if ('const VERSION="'+v+'"').encode() not in z.read("app.js"): raise ValueError("UI version mismatch")
        if z.testzip(): raise ValueError("Damaged package")
    return v

def verify_signature(raw,sig,t):
    # RSA PKCS#1 v1.5 SHA-256: compare the entire encoded message, not a suffix.
    n=int(t["n"],16); e=t["e"]; k=(n.bit_length()+7)//8
    if k<256 or e!=65537 or len(sig)!=k or int.from_bytes(sig,"big")>=n:
        raise ValueError("Invalid signature")
    digest=bytes.fromhex("3031300d060960864801650304020105000420")+hashlib.sha256(raw).digest()
    expected=b"\x00\x01"+b"\xff"*(k-len(digest)-3)+b"\x00"+digest
    actual=pow(int.from_bytes(sig,"big"),e,n).to_bytes(k,"big")
    if not hmac.compare_digest(expected,actual): raise ValueError("חתימת העדכון אינה תקינה")
def download(url,limit):
    import urllib.request, urllib.parse, urllib.error, ssl
    class SafeRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            x=urllib.parse.urlsplit(newurl)
            if x.scheme!="https" or x.hostname not in ("github.com","api.github.com","release-assets.githubusercontent.com","objects.githubusercontent.com"):
                raise ValueError("Untrusted redirect")
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    def fetch(context):
        opener=urllib.request.build_opener(SafeRedirect(),urllib.request.HTTPSHandler(context=context))
        req=urllib.request.Request(url,headers={"User-Agent":"TaskManager-updater","Accept":"application/vnd.github+json"})
        with opener.open(req,timeout=25) as f:
            return f.read(limit+1)
    context=ssl.create_default_context()
    try:
        raw=fetch(context)
    except (urllib.error.URLError,ssl.SSLCertVerificationError) as exc:
        cause=exc.reason if isinstance(exc,urllib.error.URLError) else exc
        # Python 3.13 enables strict X.509 checks. Some locally trusted legacy
        # CA chains omit AKI. Retry only this error with normal PKIX checks;
        # hostname, chain, expiry and trusted CA validation stay enabled.
        strict=getattr(ssl,"VERIFY_X509_STRICT",0)
        if (not isinstance(cause,ssl.SSLCertVerificationError)
            or "missing authority key identifier" not in str(getattr(cause,"verify_message","")).lower()
            or not context.verify_flags & strict):
            raise
        compatible=ssl.create_default_context()
        compatible.verify_flags &= ~strict
        raw=fetch(compatible)
    if len(raw)>limit: raise ValueError("Update too large")
    return raw
def newest(root,current):
    t=trust(root); repo=t["repository"]
    j=json.loads(download("https://api.github.com/repos/"+repo+"/releases/latest",1024*1024))
    tag=j["tag_name"]
    if not isinstance(tag,str) or not tag.startswith("v"): raise ValueError("Invalid release tag")
    v=tag[1:]
    if version_tuple(v)<=version_tuple(current): return None
    if j.get("draft") or j.get("prerelease"): return None
    names={a["name"] for a in j["assets"]}
    if not {"release.zip","release.zip.sig"}<=names: raise ValueError("עדכון זה מחייב התקנה ידנית או שטרם הושלם פרסומו")
    base="https://github.com/"+repo+"/releases/download/"+tag+"/"
    raw=download(base+"release.zip",MAX)
    sig=download(base+"release.zip.sig",1024)
    verify_signature(raw,sig,t)
    if inspect_release(raw)!=v: raise ValueError("Release version mismatch")
    return v,raw

def stage(root,raw):
    v=inspect_release(raw); dest=Path(root)/"versions"/v
    if dest.exists():
        if not (dest/"release.zip").is_file() or (dest/"release.zip").read_bytes()!=raw:
            raise ValueError("Different package already installed for this version")
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if any(not (dest/n).is_file() or (dest/n).read_bytes()!=z.read(n) for n in FILES):
                raise ValueError("Installed files were changed")
        return dest
    dest.parent.mkdir(parents=True,exist_ok=True)
    import shutil
    temp=Path(tempfile.mkdtemp(prefix=".stage-",dir=dest.parent))
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for n in FILES: (temp/n).write_bytes(z.read(n))
        (temp/"release.zip").write_bytes(raw)
        temp.rename(dest)
    finally:
        if temp.exists(): shutil.rmtree(temp)
    return dest
