"""2026-12-29 security-review fixes: CORS allowlist, signed-token
purpose, Activity-auth-required viewing, CSRF origin check,
removed-member revalidation, drive-root verification."""
import json, os, sys, tempfile, time
_TMP = tempfile.mkdtemp(prefix="pt-sec-")
os.environ["DATA_DIR"] = os.path.join(_TMP, "data")
os.environ["DISCORD_CLIENT_ID"] = "123456789012345678"
os.environ["DISCORD_CLIENT_SECRET"] = "test-secret"
os.environ["SESSION_SECRET"] = "test-session-secret"
os.environ["FRONTEND_ORIGINS"] = "https://example.github.io"
os.environ["DISCORD_REDIRECT_URI"] = \
    "https://api.example.com/api/project-tracker/auth/callback"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import app
import auth as auth_mod
import drive as drive_mod
import setup as setup_mod

fails = []
def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        fails.append(name)

slug, _ = app.register_circle("111111111111111111", "テストサーバー")

# CORS: only allowlisted origins get a credentialed grant.
evil = dict(setup_mod.cors_headers("https://evil.example"))
check("cors evil no grant", "Access-Control-Allow-Origin" not in evil)
good = dict(setup_mod.cors_headers("https://example.github.io"))
check("cors frontend echoed",
      good.get("Access-Control-Allow-Origin") == "https://example.github.io"
      and good.get("Access-Control-Allow-Credentials") == "true")
act = dict(setup_mod.cors_headers(
    "https://123456789012345678.discordsays.com"))
check("cors activity origin",
      act.get("Access-Control-Allow-Origin")
      == "https://123456789012345678.discordsays.com")
check("cors other discordsays refused",
      not setup_mod.origin_allowed("https://999.discordsays.com"))

# Signed tokens carry their purpose.
state = auth_mod.sign_payload(
    {"nonce": "x", "exp": int(time.time()) + 600}, typ="oauth_state")
check("state is not a session",
      auth_mod.auth_from_cookie(f"pt_session={state}") is None)
session = auth_mod.sign_payload(
    {"uid": "42", "guilds": ["111111111111111111"], "roles": {},
     "admin_guilds": [], "exp": int(time.time()) + 3600}, typ="session")
check("session verifies",
      (auth_mod.auth_from_cookie(f"pt_session={session}") or {})
      .get("uid") == "42")
file_token = auth_mod.sign_payload(
    {"kind": "file-open", "circle": slug, "file_id": "f1",
     "exp": int(time.time()) + 300})
check("file-open is not a session",
      auth_mod.auth_from_cookie(f"pt_session={file_token}") is None)
check("file-open verifies as file-open",
      auth_mod.verify_payload(file_token, "file-open") is not None)
legacy = auth_mod.sign_payload(
    {"uid": "42", "exp": int(time.time()) + 3600})
# sign_payload defaults typ=session for new tokens; a token with
# no typ at all (pre-fix) must not verify as a session.
body, sig = legacy.split(".", 1)
payload = json.loads(auth_mod._b64d(body))
del payload["typ"]
legacy = auth_mod.sign_payload(payload, typ="x").rsplit(".", 1)[0]
# (rebuild properly: sign the typ-less payload by hand)
import hashlib, hmac
raw = auth_mod._b64e(json.dumps(payload).encode())
legacy = raw + "." + auth_mod._b64e(hmac.new(
    auth_mod._session_key(), raw.encode(), hashlib.sha256).digest())
check("typ-less legacy token rejected",
      auth_mod.auth_from_cookie(f"pt_session={legacy}") is None)
# A stale shadow cookie sent first must not hide the fresh one.
check("shadow cookie does not hide session",
      (auth_mod.auth_from_cookie(
          f"pt_session={legacy}; pt_session={session}") or {})
      .get("uid") == "42")
check("shadow cookie after session also fine",
      (auth_mod.auth_from_cookie(
          f"pt_session={session}; pt_session={legacy}") or {})
      .get("uid") == "42")

# Among several valid session variants the newest wins.
newer = auth_mod.sign_payload(
    {"uid": "43", "guilds": [], "roles": {}, "admin_guilds": [],
     "iat": int(time.time()) + 10,
     "exp": int(time.time()) + 7200}, typ="session")
check("newest session variant wins",
      (auth_mod.auth_from_cookie(
          f"pt_session={session}; pt_session={newer}") or {})
      .get("uid") == "43"
      and (auth_mod.auth_from_cookie(
          f"pt_session={newer}; pt_session={session}") or {})
      .get("uid") == "43")

# Anonymous viewing is closed.
code, _h, _o = app.handle(
    "GET", "/api/dashboard", {"circle": ["111111111111111111"]}, {})
check("anon dashboard 401", code == 401)
code, _h, _o = app.handle("GET", "/api/circles", {}, {})
check("anon circles 401", code == 401)
code, _h, obj = app.handle(
    "GET", "/api/circles", {},
    {"cookie": f"pt_session={session}"})
check("member circles filtered",
      code == 200 and list(obj["circles"]) == ["111111111111111111"])
code, _h, _o = app.handle(
    "GET", "/api/dashboard", {"circle": ["111111111111111111"]},
    {"cookie": f"pt_session={session}"})
check("member dashboard 200", code == 200)
# Session header fallback: the Activity cookie is not retained
# in every Discord client ("session-cookie: not retained",
# 2026-12-29), so the same signed session also travels as
# X-PT-Session from sessionStorage.
code, _h, _o = app.handle(
    "GET", "/api/dashboard", {"circle": ["111111111111111111"]},
    {"x-pt-session": session})
check("session header dashboard 200", code == 200)
code, _h, _o = app.handle(
    "GET", "/api/dashboard", {"circle": ["111111111111111111"]},
    {"x-pt-session": state})
check("oauth state header refused", code == 401)
check("cors allows session header",
      "X-PT-Session" in good.get("Access-Control-Allow-Headers", ""))
outsider = auth_mod.sign_payload(
    {"uid": "99", "guilds": [], "roles": {}, "admin_guilds": [],
     "exp": int(time.time()) + 3600}, typ="session")
code, _h, _o = app.handle(
    "GET", "/api/dashboard", {"circle": ["111111111111111111"]},
    {"cookie": f"pt_session={outsider}"})
check("non-member dashboard 403", code == 403)

# Browser login abolished.
code, _h, _o = app.handle("GET", "/auth/login", {}, {})
check("browser login 410", code == 410)
code, _h, _o = app.handle("GET", "/auth/callback", {}, {})
check("browser callback 410", code == 410)

# CSRF: cross-site POST with a session cookie is refused.
code, _h, _o = app.handle(
    "POST", "/api/tickets", {"circle": ["111111111111111111"]},
    {"cookie": f"pt_session={session}",
     "origin": "https://evil.example"},
    b'{"title":"x"}')
check("csrf origin 403", code == 403)

# Removed member: Discord answered 404 recently -> not a member,
# whatever the session says.
app._set_setting(slug, "person_member_miss_42", str(int(time.time())))
payload = auth_mod.auth_payload(
    auth_mod.verify_payload(session, "session"), slug)
check("removed member loses access",
      payload["is_member_of_circle"] is False
      and payload["is_admin"] is False
      and payload["is_manager"] is False)
app._set_setting(slug, "person_member_miss_42", "0")

# Drive root: new root needs verification-file proof.
code, obj = drive_mod.set_drive_setting(
    slug, {"root_id": "0AAhIFSleDu7wUk9PVA", "knowledge_base_url": ""},
    actor="42")
check("drive verify required",
      code == 409 and obj.get("verify_name", "")
      .startswith("project-tracker-verify-"))
check("drive not saved yet", drive_mod.drive_root_id(slug) == "")
def _boom(*args, **kwargs):
    raise RuntimeError("boom")
_real_request = drive_mod._drive_request
drive_mod._drive_request = _boom
try:
    drive_mod._drive_delete_files(["verify-file-1"])
    _delete_tolerated = True
except Exception:
    _delete_tolerated = False
drive_mod._drive_request = _real_request
check("verify file delete failure tolerated", _delete_tolerated)
drive_mod._drive_root_name_ids = lambda root, name: ["verify-file-1"]
_deleted = []
drive_mod._drive_delete_files = _deleted.extend
code, obj = drive_mod.set_drive_setting(
    slug, {"root_id": "0AAhIFSleDu7wUk9PVA", "knowledge_base_url": ""},
    actor="42")
check("drive saved after proof",
      code == 200 and drive_mod.drive_root_id(slug)
      == "0AAhIFSleDu7wUk9PVA")
check("verify file deleted after proof",
      _deleted == ["verify-file-1"])
code, obj = drive_mod.set_drive_setting(
    slug, {"root_id": "0AAhIFSleDu7wUk9PVA",
           "knowledge_base_url": "https://example.com/kb/"}, actor="42")
check("same root needs no proof", code == 200)

# Activity session restore: authorize cannot run twice in one
# Activity instance ("Already authenticated"), so the frontend
# re-issues the cookie from the access token it already holds.
# The token must belong to this application with the Activity
# scopes; another app's token must not mint a session.
def _fake_discord(app_id, scopes):
    def fake(path, token):
        if path == "/oauth2/@me":
            return {"application": {"id": app_id}, "scopes": scopes}
        if path == "/users/@me":
            return {"id": "42", "username": "tester"}
        if path == "/users/@me/guilds":
            return [{"id": "111111111111111111", "owner": True,
                     "permissions": "8"}]
        if path.endswith("/member"):
            return {"roles": []}
        raise AssertionError(path)
    return fake
auth_mod._discord_json = _fake_discord(
    "123456789012345678",
    ["identify", "guilds", "guilds.members.read"])
code, headers, obj = app.handle(
    "POST", "/auth/activity-session",
    {"circle": ["111111111111111111"]},
    {"origin": "https://123456789012345678.discordsays.com"},
    b'{"access_token":"held-token"}')
check("activity session restore 200",
      code == 200 and obj.get("authenticated") is True
      and "access_token" not in obj
      and (auth_mod.auth_from_request(
          "", obj.get("session_token") or "") or {}).get("uid")
          == "42")
restored = [v for k, v in headers if k == "Set-Cookie"
            and v.startswith("pt_session=") and "Max-Age=0" not in v]
check("activity session restore sets cookie",
      len(restored) == 1 and "Partitioned" in restored[0]
      # Exactly one Set-Cookie in total: deletion cookies for
      # shadow variants alongside the fresh one broke the fresh
      # cookie through the Activity proxy (2026-12-29).
      and len([v for k, v in headers if k == "Set-Cookie"]) == 1
      and (auth_mod.auth_from_cookie(
          restored[0].split(";")[0]) or {}).get("uid") == "42")
auth_mod._discord_json = _fake_discord(
    "999999999999999999",
    ["identify", "guilds", "guilds.members.read"])
code, _h, _o = app.handle(
    "POST", "/auth/activity-session", {},
    {"origin": "https://123456789012345678.discordsays.com"},
    b'{"access_token":"other-app-token"}')
check("other app token refused", code == 401)
auth_mod._discord_json = _fake_discord(
    "123456789012345678", ["identify"])
code, _h, _o = app.handle(
    "POST", "/auth/activity-session", {},
    {"origin": "https://123456789012345678.discordsays.com"},
    b'{"access_token":"narrow-token"}')
check("missing scopes refused", code == 401)
code, _h, _o = app.handle(
    "POST", "/auth/activity-session", {},
    {"origin": "https://123456789012345678.discordsays.com"}, b"{}")
check("missing token 400", code == 400)

# CGI forwards the launch-record secret header.
cgi = open(os.path.join(os.path.dirname(__file__), "..",
                        "deploy", "project-tracker.cgi")).read()
check("cgi launch secret header",
      "HTTP_X_LAUNCH_RECORD_SECRET" in cgi
      and "x-launch-record-secret" in cgi)
check("cgi session header",
      "HTTP_X_PT_SESSION" in cgi and "x-pt-session" in cgi)

# Comment attachments (2026-12-30): encrypted at rest, tamper
# detected, signed link scoped to one attachment, legacy
# plaintext rows migrated, stored_name cannot traverse.
import base64 as _b64
import comments as comments_mod
code, res = app.ticket_create(
    slug, {"title": "sec", "project_id": "main",
           "start_date": "2026-12-30", "end_date": "2026-12-31"})
_stid = res["ticket"]["id"]
code, res = comments_mod.ticket_comment_create(
    slug, _stid,
    {"text": "", "attachments": [{"name": "a.html",
     "mime": "text/html",
     "data_b64": _b64.b64encode(b"<b>topsecret</b>").decode()}]},
    actor_id="42", actor_name="User")
_said = res["comments"][-1]["attachments"][0]["id"]
_con = app.db(slug)
_srow = _con.execute(
    "SELECT * FROM comment_attachments WHERE id=?",
    (_said,)).fetchone()
_spath = os.path.join(app.DATA, "comment-attachments", slug,
                      _srow["stored_name"])
_blob = open(_spath, "rb").read()
check("attachment ciphertext at rest",
      b"topsecret" not in _blob and _blob.startswith(b"PTA2")
      and oct(os.stat(_spath).st_mode)[-3:] == "600")
code, _hdrs, _data = comments_mod.comment_attachment_download(
    slug, _stid, _said)
check("attachment served as download only",
      code == 200 and b"".join(_data) == b"<b>topsecret</b>"
      and dict(_hdrs).get("Content-Type")
      == "application/octet-stream"
      and "attachment" in dict(_hdrs).get(
          "Content-Disposition", ""))
_tampered = bytearray(_blob); _tampered[25] ^= 1
open(_spath, "wb").write(bytes(_tampered))
code, _h, _d = comments_mod.comment_attachment_download(
    slug, _stid, _said)
check("tampered attachment refused", code == 404)
open(_spath, "wb").write(_blob)
code, _link = comments_mod.comment_attachment_link(
    slug, _stid, _said, actor="42")
_token = (_link.get("url") or "").split("token=")[-1]
from urllib.parse import unquote as _unq
check("attachment link token scoped",
      comments_mod._attachment_token_ok(
          slug, _stid, _said, _unq(_token))
      and not comments_mod._attachment_token_ok(
          slug, _stid, _said + 1, _unq(_token))
      and auth_mod.auth_from_cookie(
          "pt_session=" + _unq(_token)) is None)
# Legacy plaintext row migrates on listing.
_con.execute(
    "INSERT INTO comment_attachments(ticket_id,comment_ref,"
    "filename,mime,size,stored_name,created_at)"
    " VALUES(?,?,?,?,?,?,?)",
    (_stid, "local-999", "old.txt", "text/plain", 3,
     "a" * 32, int(time.time())))
_con.commit()
os.makedirs(os.path.dirname(_spath), exist_ok=True)
open(os.path.join(os.path.dirname(_spath), "a" * 32),
     "wb").write(b"old")
comments_mod.ticket_comments(slug, _stid)
_lrow = _con.execute(
    "SELECT * FROM comment_attachments WHERE stored_name=?",
    ("a" * 32,)).fetchone()
check("legacy attachment migrated to ciphertext",
      open(os.path.join(os.path.dirname(_spath), "a" * 32),
           "rb").read().startswith(b"PTA1")
      and str(_lrow["filename"]).startswith("enc:v1:"))
_con.execute(
    "UPDATE comment_attachments SET stored_name=? WHERE id=?",
    ("../../etc/passwd", _said))
_con.commit()
code, _h, _d = comments_mod.comment_attachment_download(
    slug, _stid, _said)
check("stored_name traversal refused", code == 404)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
