"""Launch the per-user controller, or an isolated standalone server."""
import os, sys, subprocess, webbrowser, json, urllib.request
from pathlib import Path
import server
import updates
def run():
    root=Path(os.environ.get("TASK_MANAGER_INSTALL_ROOT",Path(os.environ.get("LOCALAPPDATA",Path.home()))/"TaskManager"))
    if (root/"controller.pyw").is_file():
        subprocess.Popen([sys.executable,str(root/"controller.pyw")]+sys.argv[1:],creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        return
    e=updates.read_json(server.DATA/"endpoint.json",{}) or {}
    if e:
        try:
            url=f"http://127.0.0.1:{int(e['port'])}"
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            headers={"X-TaskManager-Token":e["token"]}
            with opener.open(urllib.request.Request(url+"/api/version",headers=headers),timeout=2) as r:
                v=json.load(r)["version"]
            if "--stop" in sys.argv:
                headers.update({"Content-Type":"application/json","X-TaskManager-Version":v})
                with opener.open(urllib.request.Request(url+"/api/shutdown",data=b"{}",headers=headers),timeout=5): pass
            elif "--background" not in sys.argv: webbrowser.open(url+"/#access="+e["token"])
            return
        except (OSError,ValueError,KeyError): pass
    if "--stop" in sys.argv: return
    sys.argv=[str(server.BASE/"server.py")]+(["--no-browser"] if "--background" in sys.argv else [])
    server.main()
if __name__=="__main__":
    run()
