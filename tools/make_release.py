"""Build signed release from a GitHub Actions secret; never write private key to disk."""
import base64, json, os, pathlib, shutil, sys, zipfile, xml.etree.ElementTree as ET
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import updates
out=ROOT/"dist"
out.mkdir(exist_ok=True)
xml=ET.fromstring(base64.b64decode(os.environ["RELEASE_SIGNING_KEY"],validate=True))
def num(k): return int.from_bytes(base64.b64decode(xml.findtext(k),validate=True),"big")
pub=rsa.RSAPublicNumbers(num("Exponent"),num("Modulus"))
key=rsa.RSAPrivateNumbers(num("P"),num("Q"),num("D"),num("DP"),num("DQ"),num("InverseQ"),pub).private_key()
trust={"repository":os.environ["GITHUB_REPOSITORY"],"n":format(pub.n,"x"),"e":pub.e}
with zipfile.ZipFile(out/"release.zip","w",zipfile.ZIP_DEFLATED) as z:
    for f in sorted(updates.FILES): z.write(ROOT/f,f)
raw=(out/"release.zip").read_bytes()
v=updates.inspect_release(raw)
sig=key.sign(raw,padding.PKCS1v15(),hashes.SHA256())
updates.verify_signature(raw,sig,trust)
(out/"release.zip.sig").write_bytes(sig)
(out/"release-trust.json").write_bytes(updates.jsonbytes(trust))
for f in ("controller.pyw","updates.py","install.ps1","Start Task Manager.vbs","Stop Task Manager.vbs","Enable Start at Login.vbs","Disable Start at Login.vbs","Task Manager.url"):
    shutil.copy2(ROOT/f,out/f)
print("Verified release",v)
