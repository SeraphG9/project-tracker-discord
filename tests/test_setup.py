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
# bot not installed in the server: launching there must not
# register a phantom circle named by its numeric ID
discussions._discord_bot_get=lambda p:(403,{"message":"Missing Access"})
auth2={"uid":"7","guilds":["555555555555555555"],
       "admin_guilds":["555555555555555555"]}
check("auto-register bot absent refused",
      app.maybe_auto_register(auth2,"555555555555555555") is None
      and app.resolve_circle("555555555555555555") is None)
# --- /assign and /discuss slash commands ---
def cmd_payload(iid,name,options,guild="222222222222222222",roles=None):
    return {"id":iid,"type":2,
     "data":{"name":name,"options":[{"name":k,"value":v} for k,v in options]},
     "guild_id":guild,"channel_id":"333333333333333333",
     "member":{"permissions":"0","roles":roles or [],
               "user":{"id":"42","username":"actor"}}}
# unregistered server gets guidance, creates nothing
h,b=signed(cmd_payload("9101","assign",[("title","未登録")],guild="999999999999999999"))
code,res=app.command_interaction(h,b)
check("assign unregistered guidance", res["ok"] is False and res["error"]=="not_registered")
# assign: title + assignee only, no project/dates invented
h,b=signed(cmd_payload("9102","assign",[("title","スラッシュチケット"),("assignee","777")]))
code,res=app.command_interaction(h,b)
check("assign ok + link", res["ok"] and "チケットを作成しました" in res["detail"] and "circle=222222222222222222" in res["detail"])
dash=app.dashboard("222222222222222222",None,fast=True)
t=[x for x in dash["tickets"] if x["title"]=="スラッシュチケット"]
check("assign ticket minimal fields", len(t)==1 and not t[0].get("start_date") and not t[0].get("end_date"))
# replay does not create a second ticket
h,b=signed(cmd_payload("9102","assign",[("title","スラッシュチケット"),("assignee","777")]))
code,res=app.command_interaction(h,b)
dash=app.dashboard("222222222222222222",None,fast=True)
check("assign replay duplicate", res.get("duplicate") is True and len([x for x in dash["tickets"] if x["title"]=="スラッシュチケット"])==1)
# discuss: invite user + role expands from the member cache
os.environ["DISCORD_BOT_TOKEN"]="test-token"
con=app.db("222222222222222222")
con.execute("INSERT OR REPLACE INTO discord_members(member_id,name,username,roles,fetched_at) VALUES(?,?,?,?,?)",
            ("888","ロール保持者","holder",json.dumps(["555"]),int(time.time())))
con.commit()
app._set_setting("222222222222222222","discussion_forum_id","666")
calls.clear()
def fake_get2(path):
    calls.append(("GET",path))
    if path=="/channels/666": return 200,{"id":"666","type":15,"name":"議論","available_tags":[],"flags":0}
    return 404,None
def fake_post2(path,payload=None,file=None):
    calls.append(("POST",path,payload))
    return 201,{"id":"121212"}
discussions._discord_bot_get=fake_get2; discussions._discord_bot_post=fake_post2
discussions._discord_bot_request=fake_req
h,b=signed(cmd_payload("9103","discuss",
    [("title","議題タイトル"),("body","本文です"),("invite","<@777> <@&555>")]))
code,res=app.command_interaction(h,b)
check("discuss ok + url", res["ok"] and "channels/222222222222222222/121212" in res["detail"])
puts=[c[1] for c in calls if c[0]=="PUT"]
check("discuss invites actor+user+role holder",
      puts==["/channels/121212/thread-members/42",
             "/channels/121212/thread-members/777",
             "/channels/121212/thread-members/888"])
starter=[c[2] for c in calls if c[0]=="POST"][0]["message"]
check("discuss starter mentions invitees",
      "招待: <@777> <@&555>" in starter["content"]
      and starter["allowed_mentions"]=={"users":["777"],"roles":["555"]})
# --- DM deadline extend button ---
code,res=app.ticket_create("222222222222222222",
  {"title":"延長ボタン対象","project_id":"main",
   "start_date":"2026-12-29","end_date":"2099-12-31",
   "main_assignee_id":"42"})
_etid=res["ticket"]["id"]
def extend_payload(iid,user="42",days=3):
    return {"id":iid,"type":3,
     "data":{"custom_id":f"extend-deadline:222222222222222222:{_etid}:{days}"},
     "user":{"id":user}}
h,b=signed(extend_payload("9201"))
code,res=app.deadline_extend_interaction(h,b)
check("extend interaction ok", res["ok"] and res["end_date"]=="2100-01-03"
      and res["detail"]=="期限を 2100-01-03 に延ばしました。")
# replay same interaction id does not extend twice
h,b=signed(extend_payload("9201"))
code,res=app.deadline_extend_interaction(h,b)
_dash=app.dashboard("222222222222222222",None,fast=True)
_t=[x for x in _dash["tickets"] if x["id"]==_etid][0]
check("extend replay duplicate", res.get("duplicate") is True
      and _t["end_date"]=="2100-01-03")
# non-assignee press is refused
h,b=signed(extend_payload("9202",user="43"))
code,res=app.deadline_extend_interaction(h,b)
check("extend interaction non-assignee refused",
      res["ok"] is False and res["error"]=="not_assignee")
print("FAILURES:",fails)
sys.exit(1 if fails else 0)
