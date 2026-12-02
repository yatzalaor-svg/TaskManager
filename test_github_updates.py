"""Tests using generated temporary key and mock GitHub downloads. No real network."""
import contextlib, io, json, os, shutil, socket, subprocess, sys, tempfile, urllib.request, zipfile
from pathlib import Path
import updates as u
HERE=Path(__file__).resolve().parent
CURRENT=json.loads((HERE/"version.json").read_text(encoding="utf-8"))["version"]
NEXT="5.5.1" if CURRENT=="5.5.0" else ".".join(CURRENT.split(".")[:2]+[str(int(CURRENT.split(".")[2])+1)])
BAD=".".join(NEXT.split(".")[:2]+[str(int(NEXT.split(".")[2])+1)])
def release(v,broken=False):
    b=io.BytesIO()
    with zipfile.ZipFile(b,"w",zipfile.ZIP_DEFLATED) as z:
        for n in sorted(u.FILES):
            raw=(HERE/n).read_bytes()
            if n in ("version.json","server.py","app.js","index.html"):
                raw=raw.replace(CURRENT.encode(),v.encode())
            if broken and n=="server.py": raw=b"raise RuntimeError('test startup failure')\n"+raw
            z.writestr(n,raw)
    return b.getvalue()
def reject(fn):
    try: fn()
    except (ValueError,zipfile.BadZipFile): return
    raise AssertionError("Invalid package accepted")
def key():
    from cryptography.hazmat.primitives.asymmetric import rsa
    k=rsa.generate_private_key(public_exponent=65537,key_size=3072)
    return k,{"repository":"owner/TaskManager","n":format(k.public_key().public_numbers().n,"x"),"e":65537}
def sign(k,raw):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    return k.sign(raw,padding.PKCS1v15(),hashes.SHA256())
def mock_download(raw,sig,version):
    def download(url,limit):
        if url.endswith("/releases/latest"):
            return u.jsonbytes({"tag_name":"v"+version,"draft":False,"prerelease":False,"assets":[{"name":"release.zip"},{"name":"release.zip.sig"}]})
        if url.endswith("/release.zip"): return raw
        if url.endswith("/release.zip.sig"): return sig
        raise AssertionError(url)
    return download
def tls_compatibility():
    import ssl, urllib.error
    from unittest.mock import patch
    def run(message,should_retry):
        contexts=[]
        def make_context():
            c=original()
            c.verify_flags |= ssl.VERIFY_X509_STRICT
            return c
        def build(*handlers):
            ctx=next(h._context for h in handlers if isinstance(h,urllib.request.HTTPSHandler))
            contexts.append(ctx)
            class Fake:
                def open(self,req,timeout):
                    if len(contexts)==1:
                        err=ssl.SSLCertVerificationError(1,message)
                        err.verify_message=message
                        raise urllib.error.URLError(err)
                    return io.BytesIO(b"verified")
            return Fake()
        with patch("ssl.create_default_context",side_effect=make_context),patch("urllib.request.build_opener",side_effect=build):
            if should_retry:
                assert u.download("https://api.github.com/test",100)==b"verified"
                assert len(contexts)==2
                assert not contexts[1].verify_flags & ssl.VERIFY_X509_STRICT
            else:
                try:u.download("https://api.github.com/test",100)
                except urllib.error.URLError:pass
                else:raise AssertionError("Untrusted certificate accepted")
                assert len(contexts)==1
            assert all(c.verify_mode==ssl.CERT_REQUIRED and c.check_hostname for c in contexts)
    original=ssl.create_default_context
    run("Missing Authority Key Identifier",True)
    run("certificate has expired",False)
    run("self-signed certificate",False)
    run("Hostname mismatch",False)
    with tempfile.TemporaryDirectory() as d:
        for phase in ("checking","installing","success","current","error"):
            u.set_status(d,phase,phase)
            assert u.status(d)["phase"]==phase
    print("PASS: targeted TLS compatibility, mandatory trust/hostname checks, update status phases")
def startup_schedule():
    import server
    from unittest.mock import patch, Mock
    with patch.dict(os.environ,{"TASK_MANAGER_SKIP_STARTUP_UPDATE":"0"}), \
         patch.object(server,"STOP_EVENT") as stop, \
         patch.object(server,"install_root",return_value=Path(".")), \
         patch.object(server,"launch_update_check") as launch, \
         patch.object(u,"config",return_value={"automatic":True}):
        stop.wait.return_value=False
        server.update_worker()
        stop.wait.assert_called_once_with(15)
        launch.assert_called_once_with()
        launch.reset_mock()
        with patch.dict(os.environ,{"TASK_MANAGER_SKIP_STARTUP_UPDATE":"1"}):
            server.update_worker()
        launch.assert_not_called()
        with patch.object(u,"config",return_value={"automatic":False}):
            server.update_worker()
        launch.assert_not_called()
    print("PASS: one startup check, no hourly check, opt-out, no restart loop")
def unit():
    with tempfile.TemporaryDirectory() as d:
        p=Path(d); k,t=key();u.atomic(p/"release-trust.json",u.jsonbytes(t))
        raw=release(NEXT); sig=sign(k,raw)
        assert u.inspect_release(raw)==NEXT
        u.verify_signature(raw,sig,t)
        reject(lambda:u.verify_signature(raw+b"x",sig,t))
        reject(lambda:u.verify_signature(raw,sig[:-1],t))
        _,wrong=key();reject(lambda:u.verify_signature(raw,sig,wrong))
        original=u.download
        try:
            u.download=mock_download(raw,sig,NEXT)
            assert u.newest(p,CURRENT)==(NEXT,raw)
            assert u.newest(p,NEXT) is None
            u.download=mock_download(raw,sig,BAD)
            reject(lambda:u.newest(p,CURRENT))
            u.download=mock_download(raw,b"x"*len(sig),NEXT)
            reject(lambda:u.newest(p,CURRENT))
        finally:u.download=original
        bad=io.BytesIO()
        with zipfile.ZipFile(bad,"w") as z:z.writestr("../escape.py","bad")
        reject(lambda:u.stage(p,bad.getvalue()))
        dest=u.stage(p,raw);assert u.stage(p,raw)==dest
        (dest/"app.js").write_text("corrupt", encoding="utf-8");reject(lambda:u.stage(p,raw))
        assert u.config(p)["automatic"];u.save_config(p,False);assert not u.config(p)["automatic"]
    print("PASS: RSA signature, tampering, wrong key, mock GitHub, downgrade, safe staging, opt-out")
def live():
    with tempfile.TemporaryDirectory() as d:
        p=Path(d);r=p/"install";r.mkdir();data=p/"data"
        for f in ("controller.pyw","updates.py"):shutil.copy2(HERE/f,r/f)
        k,t=key();u.atomic(r/"release-trust.json",u.jsonbytes(t))
        a=p/"release.zip";a.write_bytes(release(CURRENT))
        env=os.environ.copy();env["TASK_MANAGER_DATA"]=str(data);env["BROWSER"]="/bin/false";env["TASK_MANAGER_NO_UI"]="1"
        # Inject ONLY a test replacement for the network transport into the isolated controller.
        with (r/"updates.py").open("a",encoding="utf-8") as f:
            f.write("\ndef download(url,limit):\n    p=Path(__file__).resolve().parent/'mock'\n    return (p/('latest.json' if url.endswith('/releases/latest') else url.rsplit('/',1)[-1])).read_bytes()\n")
        def mock(v,broken=False):
            m=r/"mock";m.mkdir(exist_ok=True);raw=release(v,broken)
            (m/"release.zip").write_bytes(raw);(m/"release.zip.sig").write_bytes(sign(k,raw))
            (m/"latest.json").write_bytes(u.jsonbytes({"tag_name":"v"+v,"draft":False,"prerelease":False,"assets":[{"name":"release.zip"},{"name":"release.zip.sig"}]}))
        def run(*args,ok=True):
            x=subprocess.run([sys.executable,str(r/"controller.pyw"),*args],env=env,timeout=70,capture_output=True)
            if ok and x.returncode:raise AssertionError((r/"controller.log").read_text(encoding="utf-8"))
            if not ok:assert x.returncode
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def get(path,root=r,token=None):
            e=u.read_json(root/"endpoint.json")
            req=urllib.request.Request(f"http://127.0.0.1:{e['port']}"+path,headers={"X-TaskManager-Token":e["token"] if token is None else token})
            with opener.open(req,timeout=10) as x:return json.load(x)
        def post(path,body,v,root=r,token=None):
            e=u.read_json(root/"endpoint.json")
            req=urllib.request.Request(f"http://127.0.0.1:{e['port']}"+path,data=json.dumps(body).encode(),headers={"Content-Type":"application/json","X-TaskManager-Version":v,"X-TaskManager-Token":e["token"] if token is None else token})
            with opener.open(req,timeout=10) as x:return json.load(x)
        r2=p/"install2";r2.mkdir();data2=p/"data2"
        for f in ("controller.pyw","updates.py"): shutil.copy2(HERE/f,r2/f)
        u.atomic(r2/"release-trust.json",u.jsonbytes(t))
        u.save_config(r2,False)
        def run2(*args):
            env2=env.copy();env2["TASK_MANAGER_DATA"]=str(data2)
            x=subprocess.run([sys.executable,str(r2/"controller.pyw"),*args],env=env2,timeout=70,capture_output=True)
            if x.returncode: raise AssertionError((r2/"controller.log").read_text(encoding="utf-8"))
        def denied(fn):
            import urllib.error
            try: fn()
            except urllib.error.HTTPError as e: assert e.code==403,e
            else: raise AssertionError("Unauthenticated request accepted")
        try:
            u.save_config(r,False)
            run("--install",str(a))
            s=get("/api/state");assert s["version"]==CURRENT
            post("/api/action",dict(action="task_add",title="keep-me",category_id=s["categories"][0]["id"],planned=s["today"],priority="normal",notes="",deadline=None,reminder_at=None,view_day=s["today"],sync_revision=0),CURRENT)
            run2("--install",str(a))
            e1=u.read_json(r/"endpoint.json");e2=u.read_json(r2/"endpoint.json")
            assert e1["port"]!=e2["port"] and e1["token"]!=e2["token"]
            assert not get("/api/state",r2)["tasks"]
            denied(lambda:get("/api/state",r2,e1["token"]))
            denied(lambda:get("/api/backup",r2,""))
            denied(lambda:post("/api/shutdown",{},CURRENT,r2,e1["token"]))
            s2=get("/api/state",r2)
            post("/api/action",dict(action="task_add",title="other-account",category_id=s2["categories"][0]["id"],planned=s2["today"],priority="normal",notes="",deadline=None,reminder_at=None,view_day=s2["today"],sync_revision=0),CURRENT,r2)
            assert [t["title"] for t in get("/api/state",r)["tasks"]]==["keep-me"]
            assert [t["title"] for t in get("/api/state",r2)["tasks"]]==["other-account"]
            mock(NEXT);run("--check","--manual")
            assert get("/api/version",r2)["version"]==CURRENT
            assert get("/api/state",r2)["tasks"][0]["title"]=="other-account"
            assert get("/api/version")["version"]==NEXT
            assert any(t["title"]=="keep-me" for t in get("/api/state")["tasks"])
            assert list((data/"backups").glob("before-software-update-*.sqlite3"))
            run("--install",str(a),ok=False)
            mock(BAD,True);run("--check","--manual",ok=False)
            assert get("/api/version")["version"]==NEXT
            assert any(t["title"]=="keep-me" for t in get("/api/state")["tasks"])
            assert u.read_json(r/"current.json")["version"]==NEXT
            assert u.read_json(r/"failed-update.json")["version"]==BAD
            run2("--stop")
            assert get("/api/version")["version"]==NEXT
            print("PASS: two isolated local instances, token denial, independent stop/update, live local install, preservation, backup, downgrade, rollback")
        finally:
            try:run2("--stop")
            except Exception:pass
            try:run("--stop")
            except Exception:pass
if __name__=="__main__":
    tls_compatibility()
    startup_schedule()
    unit()
    if "--live" in sys.argv:live()
