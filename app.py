import os, json, time, hmac, hashlib, secrets, threading, tempfile, subprocess
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit
from datetime import date
from html import escape

PORT=int(os.environ.get("PORT","8080"))
PASSWORD=os.environ.get("APP_PASSWORD","")
LOCAL=os.environ.get("LOCAL_DEV")=="1"
DATA=Path(os.environ.get("DATA_DIR","/data"))
FILE=DATA/"tax-eye.json"
HTML=Path(__file__).with_name("index.html").read_bytes()
LOCK=threading.RLock()
ATTEMPTS=[]
MAX=2_000_000

def initial():
    return {"revision":0,"items":[],"payments":[],"plan":{"start":"2027-01","end":"2027-12","monthly":0}}
def read():
    if not FILE.exists(): return initial()
    return json.loads(FILE.read_text())
def write(data):
    DATA.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(dir=DATA)
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(data,f,separators=(",",":")); f.flush(); os.fsync(f.fileno())
        os.replace(name,FILE)
    finally:
        if os.path.exists(name): os.unlink(name)
def string(v,n=250):
    if not isinstance(v,str) or len(v)>n: raise ValueError("Invalid text field")
    return v
def money(v,nullable=False):
    if v is None and nullable: return None
    if type(v) is not int or not 0<=v<=10**12: raise ValueError("Invalid amount")
    return v
def day(v,optional=True):
    string(v,10)
    if not v and optional:return v
    date.fromisoformat(v)
    if len(v)!=10:raise ValueError("Invalid date")
    return v
def choice(v,values):
    if v not in values:raise ValueError("Invalid selection")
    return v
def validate(d):
    if not isinstance(d,dict) or not isinstance(d.get("items"),list) or not isinstance(d.get("payments"),list):raise ValueError("Invalid backup or record")
    if len(d["items"])>3000 or len(d["payments"])>10000:raise ValueError("Too many records")
    items=[];ids=set()
    for x in d["items"]:
        i=string(x["id"],80)
        if not i or i in ids:raise ValueError("Duplicate record")
        ids.add(i)
        item={"id":i,"agency":choice(x["agency"],["IRS","NYS"]),"entity":choice(x["entity"],["Business","Personal","Other"]),"type":string(x["type"],120),"period":string(x["period"],100),"balance":money(x["balance"],True),"asOf":day(x["asOf"]),"verification":choice(x["verification"],["Unverified","Estimated","Verified"]),"filing":choice(x["filing"],["Unknown","Not filed","Filed","Reported received","Not applicable"]),"due":day(x["due"]),"notes":string(x["notes"],2000),"source":string(x["source"],250)}
        item["referenceAmount"]=money(x.get("referenceAmount"),True)
        import_groups={"ny-business-sales":("NYS","Business"),"ny-legacy-sales":("NYS","Personal"),"ny-personal":("NYS","Personal"),"ny-business-other":("NYS","Business"),"irs-personal":("IRS","Personal"),"irs-business":("IRS","Business")}
        item["importGroup"]=choice(x.get("importGroup",""),["",*import_groups])
        if item["importGroup"] and (item["agency"],item["entity"])!=import_groups[item["importGroup"]]:
            raise ValueError("Imported account identity mismatch")
        item["importKind"]=choice(x.get("importKind",""),["","Account total","Assessment reference","Filing history","Payment ledger"])
        for field,limit in [("importKey",250),("sourceHash",64),("sourceLine",600),("importFileName",160)]:
            item[field]=string(x.get(field,""),limit)
        item["importedOn"]=day(x.get("importedOn",""))
        if item["importKind"]=="Account total" and (not item["importGroup"] or item["balance"] is None or not item["asOf"] or not item["sourceLine"] or not item["sourceHash"]):
            raise ValueError("Account total requires a dated source")
        for field,limit in [("accountName",100),("accountHint",100),("formNumber",50),("noticeRef",120),("filingRef",120),("planStatus",80),("nextAction",500),("jurisdiction",120),("evidence",500),("overlapNote",500)]:
            item[field]=string(x.get(field,""),limit)
        for field in ("filedOn","reviewOn"):
            item[field]=day(x.get(field,""))
        for field in ("principal","penalty","interest","installment"):
            item[field]=money(x.get(field),True)
        item["accountConfidence"]=choice(x.get("accountConfidence","Needs verification"),["Needs verification","Confirmed"])
        item["priority"]=choice(x.get("priority","Auto"),["Auto","High","Normal","Low"])
        item["recordKind"]=choice(x.get("recordKind",""),["","Return / period","Bill / assessment","Installment agreement","Account review","Historical reference","Account snapshot"])
        if not item["type"].strip() or not item["period"].strip():raise ValueError("Type and period required")
        if item["balance"] is not None and not item["asOf"]:raise ValueError("Balance date required")
        if item["balance"] is None and item["verification"]=="Verified":raise ValueError("Verified balance required")
        if item["verification"]=="Verified" and not item["source"].strip():raise ValueError("Verification source required")
        items.append(item)
    payments=[];pids=set()
    for x in d["payments"]:
        i=string(x["id"],80)
        if not i or i in pids or x["item"] not in ids:raise ValueError("Invalid payment reference")
        pids.add(i)
        p={"id":i,"item":x["item"],"amount":money(x["amount"]),"date":day(x["date"],False),"status":choice(x["status"],["Pending","Confirmed","Reversed","Unverified"]),"reference":string(x["reference"],250)}
        if type(x.get("deduct",True)) is not bool:raise ValueError("Invalid payment deduction flag")
        p["deduct"]=x.get("deduct",True)
        for field,limit in [("importKey",250),("sourceHash",64),("sourceLine",600),("importFileName",160)]:
            p[field]=string(x.get(field,""),limit)
        p["importedOn"]=day(x.get("importedOn",""))
        if p["amount"]<=0:raise ValueError("Payment must be positive")
        payments.append(p)
    p=d["plan"]
    start=string(p["start"],7);end=string(p["end"],7)
    s=date.fromisoformat(start+"-01");e=date.fromisoformat(end+"-01")
    months=(e.year-s.year)*12+e.month-s.month+1
    if not 1<=months<=120:raise ValueError("Choose a plan of 1 to 120 months")
    return {"items":items,"payments":payments,"plan":{"start":start,"end":end,"monthly":money(p["monthly"])}}

def sig(v):return hmac.new(PASSWORD.encode(),v.encode(),hashlib.sha256).hexdigest()
def token():
    v=str(int(time.time())+43200)+"."+secrets.token_hex(24)
    return v+"."+sig(v)
def authenticated(cookie):
    if not PASSWORD or len(PASSWORD)<16:return False
    try:
        c=SimpleCookie();c.load(cookie or "");v=c["taxeye"].value
        body,mac=v.rsplit(".",1)
        return int(body.split(".")[0])>time.time() and hmac.compare_digest(sig(body),mac)
    except (KeyError,ValueError,TypeError):return False
def login(error=""):
    return ("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Tax-Eye • Private access</title><style>
    *{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;font:16px system-ui;background:radial-gradient(ellipse at 15% 15%,#17463f,#101e25 50%,#0b141c);color:#f5faf8;padding:24px}main{width:min(440px,100%);background:#142a30;border:1px solid #36504f;border-radius:24px;padding:40px;box-shadow:0 28px 80px #0006}.logo{display:inline-grid;place-items:center;width:48px;height:48px;background:#9be8c9;color:#113d31;border-radius:14px;font-size:23px;font-weight:800}h1{font-size:34px;margin:16px 0 6px}p{line-height:1.55;color:#b1c8c5}label{display:block;margin:25px 0 7px;font-weight:600}input,button{width:100%;font:inherit;padding:14px;border-radius:10px}input{background:#0d1c22;border:1px solid #49615f;color:white}button{margin-top:15px;background:#a5ebcb;color:#133a30;font-weight:800;border:0;cursor:pointer}.error{color:#ffc5bd}small{display:block;margin-top:22px;color:#9db7b2}</style><main><span class="logo">◎</span><h1>Tax-Eye.</h1><p>Your private tax command center.<br>One clear view of what you owe and where you're going.</p><form method="post" action="/login"><label for="pw">Access password</label><input id="pw" name="password" type="password" autocomplete="current-password" required autofocus><button>Open dashboard →</button></form><p class="error">"""+escape(error)+"""</p><small>Private workspace · No tax agency credentials needed</small></main></html>""").encode()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def send(self,status,body=b"",ctype="text/plain; charset=utf-8",extra=None):
        self.send_response(status)
        self.send_header("Content-Type",ctype);self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store");self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY");self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("Permissions-Policy","camera=(), microphone=(), geolocation=()")
        if not LOCAL:self.send_header("Strict-Transport-Security","max-age=31536000")
        for k,v in (extra or {}).items():self.send_header(k,v)
        self.end_headers()
        if body:self.wfile.write(body)
    def j(self,status,d):self.send(status,json.dumps(d).encode(),"application/json; charset=utf-8")
    def is_auth(self):return authenticated(self.headers.get("Cookie"))
    def configured(self):return len(PASSWORD)>=16
    def get_body(self,limit=MAX):
        n=int(self.headers.get("Content-Length","0"))
        if not 0<n<=limit:raise ValueError("Invalid request size")
        return self.rfile.read(n)
    def do_GET(self):
        p=urlsplit(self.path).path
        if p=="/health":
            try:
                ready=self.configured() and DATA.is_dir() and os.access(DATA,os.W_OK)
                if ready:
                    with LOCK: read()
            except Exception:ready=False
            return self.j(200 if ready else 503,{"status":"ok" if ready else "not ready"})
        if not self.configured():return self.send(503,b"Tax-Eye locked. Configure APP_PASSWORD in Railway.")
        if p=="/":
            return self.send(200,HTML if self.is_auth() else login(),"text/html; charset=utf-8")
        if p=="/api/state":
            if not self.is_auth():return self.j(401,{"error":"Sign in required"})
            try:
                with LOCK:d=read()
                return self.j(200,d)
            except Exception:return self.j(500,{"error":"Could not load records. No changes made."})
        self.send(404,b"Not found")
    def do_POST(self):
        p=urlsplit(self.path).path
        if not self.configured():return self.send(503,b"Not configured")
        cookieflags="; Path=/; HttpOnly; SameSite=Strict"+("" if LOCAL else "; Secure")
        if p=="/logout":
            return self.send(303,extra={"Location":"/","Set-Cookie":"taxeye=; Max-Age=0"+cookieflags})
        if p=="/api/extract":
            if not self.is_auth():return self.j(401,{"error":"Sign in required"})
            if self.headers.get("X-Tax-Eye")!="1" or self.headers.get("Content-Type","").split(";")[0]!="application/pdf":return self.j(403,{"error":"Invalid request"})
            try:
                raw=self.get_body(8_000_000)
                if not raw.startswith(b"%PDF-"):return self.j(400,{"error":"Choose a valid PDF file."})
                with tempfile.TemporaryDirectory(prefix="taxeye-import-") as tmp:
                    path=Path(tmp)/"statement.pdf";path.write_bytes(raw)
                    info=subprocess.run(["pdfinfo",str(path)],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=8,check=True)
                    pages=next((int(line.split(b":",1)[1].strip()) for line in info.stdout.splitlines() if line.startswith(b"Pages:")),0)
                    if not 1<=pages<=40:return self.j(400,{"error":"Import a PDF with 1–40 pages at a time. Split larger statements locally."})
                    dest=Path(tmp)/"statement.txt"
                    subprocess.run(["pdftotext","-layout","-enc","UTF-8",str(path),str(dest)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=12,check=True)
                    if not dest.exists() or dest.stat().st_size>700_000:return self.j(400,{"error":"Extracted text exceeds the import limit."})
                    content=dest.read_text(encoding="utf-8",errors="replace").strip()
                    if not content:return self.j(422,{"error":"This PDF has no selectable text. Copy the relevant rows from the portal or use a text-based PDF."})
                return self.j(200,{"text":content,"pages":pages,"sha256":hashlib.sha256(raw).hexdigest()})
            except (ValueError,subprocess.SubprocessError,OSError,StopIteration):
                return self.j(422,{"error":"Could not read this PDF. Try an unlocked, text-based statement or paste the portal table."})
        if p!="/login":return self.send(404)
        try:
            pw=parse_qs(self.get_body(4096).decode()).get("password",[""])[0]
        except Exception:return self.send(400,b"Invalid request")
        with LOCK:
            now=time.monotonic();ATTEMPTS[:]=[t for t in ATTEMPTS if now-t<60]
            if len(ATTEMPTS)>=10:return self.send(429,login("Too many attempts. Try again in a minute."),"text/html; charset=utf-8")
            if not hmac.compare_digest(pw.encode(),PASSWORD.encode()):
                ATTEMPTS.append(now);return self.send(401,login("Incorrect password."),"text/html; charset=utf-8")
        return self.send(303,extra={"Location":"/","Set-Cookie":"taxeye="+token()+"; Max-Age=43200"+cookieflags})
    def do_PUT(self):
        if urlsplit(self.path).path!="/api/state":return self.send(404)
        if not self.is_auth():return self.j(401,{"error":"Sign in required"})
        if self.headers.get("X-Tax-Eye")!="1" or self.headers.get("Content-Type","").split(";")[0]!="application/json":return self.j(403,{"error":"Invalid request"})
        try:
            raw=json.loads(self.get_body());d=validate(raw)
            with LOCK:
                old=read()
                if raw.get("revision")!=old["revision"]:return self.j(409,{"error":"Records changed in another tab. Reload before editing."})
                d["revision"]=old["revision"]+1;d["appliedImports"]=old.get("appliedImports",[]);write(d)
            return self.j(200,d)
        except (ValueError,KeyError,TypeError,OverflowError):return self.j(400,{"error":"Invalid record. Review amounts, dates, and required fields."})
        except Exception:return self.j(500,{"error":"Could not save. Existing data was not intentionally overwritten."})

if __name__=="__main__":
    if LOCAL:DATA.mkdir(parents=True,exist_ok=True)
    # One-time private initialization. Never overwrite an existing workspace.
    raw=os.environ.get("INITIAL_RECORDS","")
    if raw:
        with LOCK:
            old=read()
            if old["revision"]==0 and not old["items"] and not old["payments"]:
                seeded=validate(json.loads(raw))
                seeded["revision"]=1
                write(seeded)
                assert read()==seeded
                print("Initial workspace records saved and read back successfully.",flush=True)
    # Private, idempotent enrichment of the existing workspace, never shipped in source.
    raw_patch=os.environ.get("PRIVATE_ENRICHMENT","")
    if raw_patch:
        with LOCK:
            patch=json.loads(raw_patch)
            old=read()
            tag=string(patch["id"],120)
            applied=old.get("appliedImports",[])
            if tag not in applied:
                if old["revision"]==0 or not old["items"]:
                    raise RuntimeError("Existing workspace required before enrichment")
                current={i["id"]:i for i in old["items"]}
                for key,fields in patch.get("updates",{}).items():
                    if key in current:
                        for field,value in fields.items():
                            existing=current[key].get(field)
                            if existing is None or existing=="" or (field=="priority" and existing=="Auto"):
                                current[key][field]=value
                # Conditional corrections respect any subsequent user edits.
                for key,changes in patch.get("replaceIf",{}).items():
                    if key in current:
                        record=current[key]
                        for change in changes:
                            if all(record.get(k)==v for k,v in change.get("where",{}).items()) and record.get(change["field"])==change["expected"]:
                                record[change["field"]]=change["value"]
                for item in patch.get("add",[]):
                    if item["id"] not in current:
                        old["items"].append(item)
                        current[item["id"]]=item
                existing_payments={p["id"] for p in old["payments"]}
                for payment in patch.get("addPayments",[]):
                    if payment["id"] not in existing_payments and payment["item"] in current:
                        old["payments"].append(payment)
                        existing_payments.add(payment["id"])
                result=validate(old)
                result["revision"]=old["revision"]+1
                result["appliedImports"]=applied+[tag]
                write(result)
                assert read()==result
                print("Private historical enrichment saved and read back successfully.",flush=True)
    ThreadingHTTPServer(("0.0.0.0",PORT),Handler).serve_forever()
