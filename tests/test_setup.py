import json, os, sqlite3, subprocess, sys, time
import tempfile
_TMP=tempfile.mkdtemp(prefix="pt-test-")
os.environ["DATA_DIR"]=os.path.join(_TMP,"data")
sys.path.insert(0, os.path.join(os.path.dirname(__file__),"..","backend"))
import app
import discussions

fails=[]
def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond: fails.append(name)

check("empty seed", app.CIRCLE_IDS=={})
# register new circle
slug, created = app.register_circle("111111111111111111","テストサーバー")
check("register created", created and slug=="111111111111111111")
slug2, created2 = app.register_circle("111111111111111111","別名")
check("register idempotent + name kept", not created2 and app.CIRCLES[slug]["name"]=="テストサーバー")
check("new circle no bnder", app.bnder_api_key(slug)=="")
check("new circle drive unset", app.drive_root_id(slug)=="")
dash = app.dashboard(slug, None, fast=True)
check("dashboard new circle", dash["circle_name"]["name"]=="テストサーバー" and len(dash["projects"])==1)
check("circles payload includes new", "111111111111111111" in app.circles_payload()["circles"])

# --- setup interaction with real Ed25519 signature (openssl) ---
subprocess.run(["openssl","genpkey","-algorithm","ed25519","-out",os.path.join(_TMP,"key.pem")],check=True,capture_output=True)
pub_der = subprocess.run(["openssl","pkey","-in",os.path.join(_TMP,"key.pem"),"-pubout","-outform","DER"],check=True,capture_output=True).stdout
pub_hex = pub_der[-32:].hex()
os.environ["DISCORD_PUBLIC_KEY"]=pub_hex
def signed(payload):
    body=json.dumps(payload).encode(); ts=str(int(time.time()))
    open(os.path.join(_TMP,"msg.bin"),"wb").write(ts.encode()+body)
    sig=subprocess.run(["openssl","pkeyutl","-sign","-inkey",os.path.join(_TMP,"key.pem"),"-rawin","-in",os.path.join(_TMP,"msg.bin")],check=True,capture_output=True).stdout
    return {"x-signature-ed25519":sig.hex(),"x-signature-timestamp":ts}, body

calls=[]
def fake_get(path):
    calls.append(("GET",path))
    if path.startswith("/guilds/2222"): return 200,{"id":"222222222222222222","name":"新規サーバー"}
    if "pins" in path: return 200,{"items":[]}
    return 404,None
def fake_post(path,payload=None,file=None):
    calls.append(("POST",path,payload))
    return 200,{"id":"555000111"}
def fake_req(method,path,payload=None,file=None):
    calls.append((method,path,payload))
    return 204,None
discussions._discord_bot_get=fake_get; discussions._discord_bot_post=fake_post; discussions._discord_bot_request=fake_req

base={"id":"9001","type":2,"data":{"name":"project-tracker-setup"},
 "guild_id":"222222222222222222","channel_id":"333333333333333333",
 "member":{"permissions":"8","roles":[],"user":{"id":"42"}}}
h,b=signed(base); code,res=app.setup_interaction(h,b)
check("setup ok created+posted+pinned", code==200 and res["ok"] and res["created"] and res["posted"] and res["pinned"])
post=[c for c in calls if c[0]=="POST"][0]
check("embed+button", post[2]["embeds"][0]["title"].startswith("プロジェクト管理") and post[2]["components"][0]["components"][0]["custom_id"]=="launch-project-tracker:222222222222222222")
# replay same interaction id
h,b=signed(base); code,res=app.setup_interaction(h,b)
check("replay duplicate", res.get("duplicate") is True)
# re-run new interaction: edits existing message, no second post
calls.clear()
base2=dict(base,id="9002"); h,b=signed(base2); code,res=app.setup_interaction(h,b)
check("rerun edits not posts", res["ok"] and not res["created"] and not res["posted"] and any(c[0]=="PATCH" for c in calls) and not any(c[0]=="POST" for c in calls))
# non-admin rejected
base3=dict(base,id="9003",member={"permissions":"0","roles":[],"user":{"id":"43"}})
h,b=signed(base3); code,res=app.setup_interaction(h,b)
check("non-admin rejected", res["ok"] is False and res["error"]=="admin_required")
# bad signature
code,res=app.setup_interaction({"x-signature-ed25519":"00"*64,"x-signature-timestamp":str(int(time.time()))},b"{}")
check("bad sig 401", code==401)
# stale timestamp
old=dict(base,id="9004"); body=json.dumps(old).encode(); ts=str(int(time.time())-1000)
open(os.path.join(_TMP,"msg.bin"),"wb").write(ts.encode()+body)
sig=subprocess.run(["openssl","pkeyutl","-sign","-inkey",os.path.join(_TMP,"key.pem"),"-rawin","-in",os.path.join(_TMP,"msg.bin")],check=True,capture_output=True).stdout
code,res=app.setup_interaction({"x-signature-ed25519":sig.hex(),"x-signature-timestamp":ts},body)
check("stale ts 401", code==401)
# auto-register: admin member only
auth={"uid":"7","guilds":["444444444444444444"],"admin_guilds":[]}
check("auto-register non-admin refused", app.maybe_auto_register(auth,"444444444444444444") is None)
discussions._discord_bot_get=lambda p:(200,{"name":"自動登録サーバー"})
auth["admin_guilds"]=["444444444444444444"]
check("auto-register admin", app.maybe_auto_register(auth,"444444444444444444")=="444444444444444444")
print("FAILURES:",fails)
sys.exit(1 if fails else 0)
