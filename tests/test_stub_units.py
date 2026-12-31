"""Stub unit tests: no real Discord/Bnder/Drive access."""
import json, os, sys, tempfile
_TMP = tempfile.mkdtemp(prefix="pt-stub-")
os.environ["DATA_DIR"] = os.path.join(_TMP, "data")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import app, discussions, reminders

fails = []
def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond: fails.append(name)

slug, _ = app.register_circle("111111111111111111", "テスト")
# routing table exists and unknown path 404s
check("routes table", len(app.ROUTES) >= 8)
code, _, obj = app.handle("GET", "/api/project-tracker/nope", {}, {})
check("unknown 404", code == 404)
# edit-download-link must route (2026-12-30: production backend
# lacked it while the edit page called it -> bare 404)
code, _, obj = app.handle(
    "POST", "/api/project-tracker/api/files/edit-download-link",
    {"circle": ["111111111111111111"]},
    {"x-edit-token": "bogus"}, b"{}")
check("edit-download-link route", code != 404
      or obj.get("error") != "not found")
code, _, obj = app.handle("GET", "/api/project-tracker/circles", {}, {})
check("circles route", code == 200 and "111111111111111111" in obj["circles"])
code, _, obj = app.handle("GET", "/api/project-tracker/dashboard",
                          {"circle": ["111111111111111111"], "fast": ["1"]}, {})
check("dashboard route", code == 200 and obj["no_waiting"] is False
      and "frontend_url" in obj)
# ticket CRUD via module API (no Bnder configured -> local only)
code, res = app.ticket_create(slug, {"title": "作業A", "project_id": "main", "start_date": "2026-12-29", "end_date": "2026-12-31"})
check("ticket create", code in (200, 201) and res["ticket"]["title"] == "作業A")
tid = res["ticket"]["id"]
code, res = app.ticket_update(slug, tid, {"title": "作業B"})
check("ticket update", res["ticket"]["title"] == "作業B")
dash = app.dashboard(slug, None, fast=True)
check("dashboard has ticket", any(t["title"] == "作業B" for t in dash["tickets"]))
code, res = app.ticket_delete(slug, tid, {"confirm": True})
check("ticket delete", code == 200)
# checkout lock acquire/conflict/release (stub Drive state)
import drive
lock, err, _resumed = drive._acquire_lock(slug, "file1", "file", "a.txt", "user1", "User One", [])
check("lock acquire", lock is not None and err is None)
lock2, err2, _r2 = drive._acquire_lock(slug, "file1", "file", "a.txt", "user2", "User Two", [])
check("lock conflict", lock2 is None and err2 is not None)
drive._release_lock(slug, "file1")
lock3, err3, _r3 = drive._acquire_lock(slug, "file1", "file", "a.txt", "user2", "User Two", [])
check("lock reacquire", lock3 is not None)
drive._release_lock(slug, "file1")
# forced-release notice wording
txt = drive._release_reason_text("admin_force", "管理者")
check("release reason", "強制解除" in txt)
# DM button re-press: applying the pending destination keeps
# it, so pressing the same button again after closing opens
# the same ticket (2026-12-30 user report).
reminders._record_launch_destination(
    "222222222222222222", slug, [{"dest": "ticket:7"}])
_d1 = reminders.consume_launch_destination("222222222222222222", True)
_d2 = reminders.consume_launch_destination("222222222222222222", True)
check("launch destination re-press",
      _d1 and _d2 and _d1["dest"] == _d2["dest"] == "ticket:7")
reminders.consume_launch_destination("222222222222222222", False)
check("launch destination cleared when known",
      reminders.consume_launch_destination(
          "222222222222222222", True) is None)
# Existing DM button whose pending record was consumed and
# deleted before records were kept: choices rebuild from the
# reminder history (2026-12-30 user report).
code, res = app.ticket_create(slug, {"title": "既存ボタン対象", "project_id": "main", "start_date": "2026-12-29", "end_date": "2026-12-31"})
_tid2 = res["ticket"]["id"]
reminders._log_dm(slug, [{"kind": "deadline",
                          "ref": f"{_tid2}:333333333333333333"}],
                  "333333333333333333", True, "")
_choices = reminders.resolve_launch_candidates(
    "333333333333333333")["choices"]
check("launch choices from history",
      any(c["dest"] == f"ticket:{_tid2}" for c in _choices))
# Already-open Activity navigation: a button press is recorded
# with source='press' (a DM send is 'dm' and must not hijack
# an open screen), comment/page destinations are accepted,
# and consume reports source + created_at for the poll.
check("press destination recorded",
      reminders.record_pressed_destination(
          "444444444444444444", "111111111111111111",
          "ticket:7:comment:3"))
_pd = reminders.consume_launch_destination(
    "444444444444444444", True)
check("press destination source",
      _pd and _pd["dest"] == "ticket:7:comment:3"
      and _pd["source"] == "press" and _pd["created_at"] > 0)
check("press page destination",
      reminders.record_pressed_destination(
          "444444444444444444", "111111111111111111",
          "page:files-board"))
reminders._record_launch_destination(
    "444444444444444444", slug, [{"dest": "board"}])
check("dm destination source",
      reminders.consume_launch_destination(
          "444444444444444444", True)["source"] == "dm")
_main_js = open(os.path.join(
    os.path.dirname(__file__), "..", "frontend",
    "main.js")).read()
check("open activity polls press destination",
      "pollLaunchDestination" in _main_js
      and "d.source==='press'" in _main_js)
# Circle switching (2026-12-30 user instruction): only a
# launch with no server context (DM / My Apps) may switch;
# a server launch (guild_id, SDK launch guild, or the
# server_launch reload marker) stays fixed. The header
# circle name keeps its look and only opens a dropdown
# when clicked; the list is /circles (member circles only).
_app_js_sw = open(os.path.join(
    os.path.dirname(__file__), "..", "frontend",
    "app.js"), encoding="utf-8").read()
_index_sw = open(os.path.join(
    os.path.dirname(__file__), "..", "frontend",
    "index.html"), encoding="utf-8").read()
check("circle switch only without server context",
      "let CIRCLE_SWITCHABLE = IN_DISCORD" in _app_js_sw
      and "!_digits(params.get('guild_id'))" in _app_js_sw
      and "!params.get('server_launch')" in _app_js_sw
      and "CIRCLE_SWITCHABLE=false" in _main_js
      and "u.searchParams.set('server_launch','1')" in _main_js)
check("circle name dropdown keeps its look",
      'id="circleMenu"' in _index_sw
      and "header .circle.switchable{cursor:pointer}" in _index_sw
      and "function toggleCircleMenu()" in _main_js
      and "API_BASE+'/circles'" in _main_js
      and "function switchCircle(gid)" in _main_js)
# Share-link clicks: a raw activities link clicked while the
# Activity is open records nothing, so share links carry a
# signed token; the public page records the click and the
# focused screen applies it (focus regain only, not interval).
_lt = reminders.make_launch_link_token(
    "111111111111111111", "ticket:15:comment:1")
check("launch link token issued", bool(_lt))
check("launch link bad dest rejected",
      reminders.make_launch_link_token(
          "111111111111111111", "ticket:15;rm") is None)
check("launch link click recorded",
      reminders.record_launch_link_click(_lt))
_lc = reminders.latest_launch_link_click("111111111111111111")
check("launch link click fresh",
      _lc and _lc["dest"] == "ticket:15:comment:1"
      and _lc["source"] == "link")
check("launch link click expires",
      reminders.latest_launch_link_click(
          "111111111111111111",
          now=_lc["created_at"] + 601) is None)
# Mobile share-link route (2026-12-30): the pinned button has
# no destination of its own, so its press binds the fresh
# link click to the pressing person and consumes the click;
# a plain board press with no fresh click records nothing
# (it must not overwrite a pending DM destination).
check("pinned press binds link click to presser",
      reminders.record_pressed_destination(
          "444444444444444444", "111111111111111111", "board"))
_pd2 = reminders.consume_launch_destination(
    "444444444444444444", True)
check("bound destination is the linked comment",
      _pd2 and _pd2["dest"] == "ticket:15:comment:1"
      and _pd2["source"] == "press")
check("link click consumed by binding",
      reminders.latest_launch_link_click(
          "111111111111111111") is None)
check("plain board press records nothing",
      not reminders.record_pressed_destination(
          "444444444444444444", "111111111111111111", "board"))
_lt2 = reminders.make_launch_link_token(
    "111111111111111111", "ticket:16")
reminders.record_launch_link_click(_lt2)
check("link click handed out once",
      reminders.latest_launch_link_click(
          "111111111111111111", consume=True)["dest"]
          == "ticket:16"
      and reminders.latest_launch_link_click(
          "111111111111111111") is None)
check("launch link forged token rejected",
      not reminders.record_launch_link_click(_lt + "x"))
_ticket_js = open(os.path.join(
    os.path.dirname(__file__), "..", "frontend",
    "ticket.js")).read()
check("share link is signed public link",
      "/launch-destination/link-token" in _ticket_js
      and "shareLink({" not in _ticket_js)
check("link click applied on focus only",
      "pollLaunchDestination(true)" in _main_js
      and "pollLaunchDestination(false)" in _main_js
      and "/launch-destination/link-click'" in _main_js)
# Debug reports: stored per circle, tokens redacted, read
# back newest first (admin check itself is in routing).
import debuglog
code, _r = debuglog.debug_report(slug, "555", {"entries": [
    {"ts": 1, "type": "error",
     "message": "boom token=abc123", "stack": "s"}]})
code2, _rep = debuglog.debug_reports(slug)
check("debug report stored and redacted",
      code == 200 and code2 == 200
      and "abc123" not in json.dumps(_rep)
      and "[redacted]" in json.dumps(_rep))
code, _r = debuglog.debug_report(slug, "555", {"entries": []})
check("debug report empty refused", code == 400)
# DM due items empty for fresh circle
items = reminders._dm_due_items(slug, 0)
check("dm due empty", isinstance(items, (list, dict)))
# edit-upload-session route must not NameError on origin
# (module-split regression: origin lived only in handle()).
import drive_edit
drive_edit._edit_session = lambda tok: {"circle": slug, "uid": "u1"}
app.drive_mod.drive_root_id = lambda c: "root1"
seen = {}
def _fake_upload_session(circle, token, fields, origin=""):
    seen["origin"] = origin
    return 200, {"upload_url": "https://example.invalid/up",
                 "upload_id": "x"}
drive_edit.drive_edit_upload_session = _fake_upload_session
code, _, obj = app.handle(
    "POST", "/api/project-tracker/api/files/edit-upload-session",
    {"circle": ["111111111111111111"]},
    {"x-edit-token": "t", "origin": "https://example.github.io"},
    json.dumps({"size": 10}).encode())
check("edit-upload-session route", code == 200
      and seen.get("origin") == "https://example.github.io")
# check-in returns to the original folder: path codec round-trip
# (extracted from app.js) and the edit-page navigation wiring.
import re, subprocess
_app_js = open(os.path.join(os.path.dirname(__file__), "..",
                            "frontend", "app.js"),
               encoding="utf-8").read()
_m = re.search(r"function encodeFilePath.*?\n}\nfunction decodeFilePath.*?\n}\n",
               _app_js, re.S)
check("file path codec present", bool(_m))
if _m:
    _js = _m.group(0) + """
const path=[{id:'a/b',name:'脚本'},{id:'c',name:'第1話'}];
const enc=encodeFilePath(path);
console.log(JSON.stringify({
  roundTrip:decodeFilePath(enc),
  top:encodeFilePath([]),
  invalid:decodeFilePath('%E0%A4%A'),
  filtered:decodeFilePath(encodeURIComponent(
    JSON.stringify([{id:'x',name:'ok'},{name:'no-id'},null]))),
}));
"""
    _out = subprocess.run(["node", "-e", _js], capture_output=True,
                          text=True, timeout=10)
    _got = json.loads(_out.stdout or "{}")
    check("file path round-trip",
          _got.get("roundTrip") == [{"id": "a/b", "name": "脚本"},
                                    {"id": "c", "name": "第1話"}])
    check("file path top fallback",
          _got.get("top") == "" and _got.get("invalid") == [])
    check("file path filtered",
          _got.get("filtered") == [{"id": "x", "name": "ok"}])
_files_js = open(os.path.join(os.path.dirname(__file__), "..",
                              "frontend", "files.js"),
                 encoding="utf-8").read()
_edit_html = open(os.path.join(os.path.dirname(__file__), "..",
                               "frontend", "edit.html"),
                  encoding="utf-8").read()
check("checkout passes return path",
      "return_path='+encodeFilePath(FILE_PATH)" in _files_js)
check("check-in navigates to original folder",
      "location.href=filesUrl();" in _edit_html
      and "'#files'+path" in _edit_html)

# drive rows: whole row activates, inner buttons do not, keys work
_m = re.search(r"function activateDriveRow.*?\n}\nfunction driveRowKey.*?\n}\n",
               _files_js, re.S)
check("drive row handlers present", bool(_m))
if _m:
    _js = """
const calls=[];
const openFileFolder=(id,name)=>calls.push(['folder',id,name]);
const previewKind=(n,m)=>n.endsWith('.docx')?'docx':'';
const previewDriveFile=el=>calls.push(['preview',el.dataset.id]);
const openDriveFile=(e,el)=>calls.push(['open',el.dataset.id]);
""" + _m.group(0) + """
const row=(ds)=>({dataset:ds});
const folder=row({folder:'1',id:'f1',name:'旧チーム'});
const doc=row({folder:'',id:'d1',name:'脚本.docx',mime:''});
const bin=row({folder:'',id:'b1',name:'x.blend',mime:''});
activateDriveRow({target:folder},folder);
activateDriveRow({target:doc},doc);
activateDriveRow({target:bin},bin);
const btn={closest:sel=>'button'};
activateDriveRow({target:btn},doc);
let prevented=0;
driveRowKey({target:folder,key:'Enter',preventDefault:()=>prevented++},folder);
driveRowKey({target:folder,key:' ',preventDefault:()=>prevented++},folder);
driveRowKey({target:folder,key:'Tab',preventDefault:()=>prevented++},folder);
console.log(JSON.stringify({calls,prevented}));
"""
    _out = subprocess.run(["node", "-e", _js], capture_output=True,
                          text=True, timeout=10)
    _got = json.loads(_out.stdout or "{}")
    check("drive row click actions",
          _got.get("calls") == [["folder", "f1", "旧チーム"],
                                ["preview", "d1"], ["open", "b1"],
                                ["folder", "f1", "旧チーム"],
                                ["folder", "f1", "旧チーム"]])
    check("drive row keys prevent scroll", _got.get("prevented") == 2)
check("drive row markup keyboard",
      'class="row drive-row" tabindex="0" role="button"' in _files_js
      and 'onkeydown="driveRowKey(event,this)"' in _files_js)

# edit page: check-in/cancel confirmation dialogs (ja/en),
# unreflected-changes wording, cancel skips final reflection
# but otherwise ends like check-in (edit-end + return folder).
for _needle in ("confirmCheckinUnreflected:'未反映の変更があります",
                "confirmCancel:'編集をやめて、チェックアウトを解除しますか？未反映の変更はDriveへ送られません。反映済みの変更は残ります。'",
                "confirmCheckinUnreflected:'Some changes are not reflected yet",
                "confirmCancel:'Stop editing and release the checkout? Unreflected changes will not be sent to Drive. Changes already reflected stay.'",
                "cancelBtn.onclick=()=>finish(true)",
                "btn.onclick=()=>finish(false)",
                "uploadQueue.length=0",
                "await api('edit-end')",
                "cancel?'cancelled':'checkedIn'"):
    check("edit dialog wiring: " + _needle[:40], _needle in _edit_html)
check("cancel notice in file list",
      "FILE_NOTICE==='cancelled'?t.cancelledEdit" in _files_js)

# edit page: pickers are never offered or tried inside the
# Discord Activity (always refused there); it goes straight
# to download + drop-once-and-watch via
# getAsFileSystemHandle. A plain browser keeps the picker,
# and a SecurityError there (some other cross-origin iframe)
# still falls back to drop-once-and-watch.
for _needle in ("const hasFsa=!IN_DISCORD\n    &&typeof window.showSaveFilePicker==='function';",
                "const hasDir=!IN_DISCORD\n    &&typeof window.showDirectoryPicker==='function';",
                "||/\\.discordsays\\.com$/.test(location.hostname);",
                "e.name==='SecurityError'",
                "setupSingleDrop();",
                "setupFolderDrop();",
                "getAsFileSystemHandle",
                "watchDroppedFolder(dirHandle)",
                "dropWatch:'選択したファイルの監視を始めました",
                "dropWatch:'Watching of the selected file"):
    check("edit drop-watch wiring: " + _needle[:40],
          _needle in _edit_html)
# edit page download: in-window navigation to the signed
# attachment URL blanked the edit page without downloading
# (2026-12-30 user report), so the Activity hands the URL to
# the device browser via the SDK and says where it lands.
check("edit download via sdk, no in-window navigation",
      "location.href=data.url;" not in _edit_html
      and "sdk.commands.openExternalLink({url})" in _edit_html
      and "ダウンロードフォルダ" in _edit_html)
# edit page steps are the UI in order (download, select the
# downloaded file to watch it, edit, check in); the drop box
# must not say "edited file" -- selection starts watching.
check("edit steps order and wording",
      _edit_html.index('id="step1Text"')
      < _edit_html.index('id="drop"')
      < _edit_html.index('id="step3Text"')
      < _edit_html.index('id="endActions"')
      and "stepSelect:'「ファイルをここへドロップ、またはクリックして選択」で、1のファイルを選択します。'" in _edit_html
      and "stepEdit:'2で選択したファイルを端末で開いて、編集を行います。'" in _edit_html
      and "編集したファイルをここへ" not in _edit_html
      and "Drop the edited file" not in _edit_html)
check("edit pickers excluded in Activity",
      "const hasFsa=typeof window.showSaveFilePicker" not in _edit_html
      and "const hasDir=typeof window.showDirectoryPicker"
      not in _edit_html)

# Existing-button startup: explicit picker choice is marked
# so the reload does not re-enter DM-launch resolution and
# show the picker again; no pending record falls back to
# history choices even with a stale circle on the URL.
_main_js = open(os.path.join(os.path.dirname(__file__), "..",
                             "frontend", "main.js"),
                encoding="utf-8").read()
_ticket_js = open(os.path.join(os.path.dirname(__file__), "..",
    "frontend", "ticket.js"), encoding="utf-8").read()
_people_js = open(os.path.join(os.path.dirname(__file__), "..",
                               "frontend", "people.js"),
                  encoding="utf-8").read()
for _needle in ("u.searchParams.set('launch_choice','1')",
                "!params.get('launch_choice')",
                "const resolved=await resolveLaunchChoices();",
                "launchApi('/launch-destination/resolve',{})"):
    check("launch startup wiring: " + _needle[:40],
          _needle in _main_js)
# Downloads on every route: Activity via SDK, plain browser
# via attachment anchor (window.open after an awaited fetch
# is popup-blocked), and where the file lands is stated.
check("browser download anchor, no popup",
      _people_js.count("window.open(url,'_blank','noopener')") == 1
      and _edit_html.count("window.open(url,'_blank','noopener')") == 1
      and "a.href=url;a.rel='noopener';" in _people_js
      and "a.href=url;a.rel='noopener';" in _edit_html)
check("download destination stated",
      "downloadStarted" in _files_js
      and "downloadSaved" in _edit_html
      and "zipSaved" in _edit_html
      and "confirmLink" in _edit_html)

# openExternalLink timeout (2026-12-30): the edit page cut
# the wait to 15s when the SDK handshake had not answered,
# timing out while Discord's confirmation modal was still
# being read, and showed the raw English error. Both pages
# now wait for the modal, show the link fallback after 10s
# while the attempt continues, and never display the raw
# SDK error.
check("external link waits for modal, early fallback",
      "ready?120000:15000" not in _edit_html
      and _edit_html.count("120000") >= 1
      and "showLinkFallback(url,T.externalWaiting),10000" in _edit_html
      and "externalOpenWaiting),10000" in _people_js
      and "hideLinkFallback()" in _edit_html
      and "hideExternalLinkFallback()" in _people_js)
# SDK source origin (2026-12-30 root cause): the SDK reads
# document.referrer as its RPC target origin. After in-frame
# navigation that is our own discordsays page, so handshake
# and openExternalLink postMessages are addressed to our own
# origin and silently dropped (timeout, no modal, PC+mobile).
# Both pages must correct an own-origin sourceOrigin to '*'
# and re-handshake; index must not pass a referrer onward.
check("sdk source origin corrected after in-frame navigation",
      "function fixSdkSourceOrigin(sdk)" in _people_js
      and "function fixSdkSourceOrigin(sdk)" in _edit_html
      and _people_js.count("fixSdkSourceOrigin(sdk);") >= 1
      and _edit_html.count("fixSdkSourceOrigin(sdk);") >= 1
      and "sdk.sourceOrigin='*';" in _people_js
      and "sdk.sourceOrigin='*';" in _edit_html
      and "sdk.handshake()" in _people_js
      and "sdk.handshake()" in _edit_html)
_index_html = open(os.path.join(os.path.dirname(__file__), "..",
                                "frontend", "index.html"),
                   encoding="utf-8").read()
check("index sends no referrer onward",
      '<meta name="referrer" content="no-referrer">' in _index_html)
check("raw sdk error not shown",
      "showLinkFallback(url,\n      String" not in _edit_html
      and "showExternalLinkFallback(url,\n      String" not in _people_js
      and "$('confirmDetail').textContent='';" in _edit_html)

# Copy-link button (2026-12-30): copy helpers must live in
# the topmost open dialog (#confirmDlg for the external-link
# fallback), not #detail/body behind the modal; the edit
# page must fall back to copying its selected field and say
# when copying failed instead of looking dead.
check("copy inside top dialog, edit page fallback",
      "function topDialog()" in _ticket_js
      and "dialog#detail[open]" not in _ticket_js
      and "input.confirm-field" in _ticket_js
      and "document.execCommand('copy')" in _edit_html
      and "T.copyFailed" in _edit_html
      and "T.copied" in _edit_html)

# Long explanations in the edit page's steps form (2026-12-30
# user instruction): folded *Note text is one point per line,
# procedure lines numbered, rendered as steps/bullets -- never
# one dense paragraph; help operation sections are numbered;
# procedure dialogs put their controls inside the steps.
_board_js = open(os.path.join(os.path.dirname(__file__), "..",
                              "frontend", "board.js"),
                 encoding="utf-8").read()
_i18n_js = open(os.path.join(os.path.dirname(__file__), "..",
                             "frontend", "i18n.js"),
                encoding="utf-8").read()
check("folded notes render as steps/bullets, notes are per-line",
      "function detailHtml(detail)" in _board_js
      and "help-steps" in _board_js
      and "identityNote:'1. " in _i18n_js
      and "driveRootNote:'1. " in _i18n_js
      and "dmReminderNote:'Task Manager" in _i18n_js
      and "\\n" in _i18n_js)
check("help operations numbered, dialog controls in steps",
      "help-steps" in _ticket_js
      and _people_js.count('class="form-steps"') >= 6
      and ".form-steps" in _index_html)

# Comment attachments (2026-12-30): stored server-side, listed on
# the comment, downloadable, removed with the comment.
import base64 as _b64
import comments as _comments
code, res = app.ticket_create(slug, {"title": "添付対象", "project_id": "main", "start_date": "2026-12-30", "end_date": "2026-12-31"})
_atid = res["ticket"]["id"] if isinstance(res.get("ticket"), dict) else res.get("id")
code, res = _comments.ticket_comment_create(
    slug, _atid,
    {"text": "", "attachments": [{"name": "a.txt", "mime": "text/plain",
     "data_b64": _b64.b64encode("hello".encode()).decode()}]},
    actor_id="111", actor_name="User One")
_atts = (res.get("comments") or [{}])[-1].get("attachments") or []
check("comment attachment stored+listed", code == 201 and len(_atts) == 1
      and _atts[0]["name"] == "a.txt" and _atts[0]["size"] == 5)
code, _hdrs, _data = _comments.comment_attachment_download(
    slug, _atid, _atts[0]["id"])
check("comment attachment download",
      code == 200 and b"".join(_data) == b"hello")
# Nitro limits (2026-12-30): 1GB per file, 10 files, chunked.
check("attachment limits are Nitro",
      _comments.ATTACH_MAX_BYTES == 1024 * 1024 * 1024
      and _comments.ATTACH_MAX_FILES == 10)
code, res = _comments.comment_attachment_upload_start(
    slug, _atid, {"name": "big.bin",
                  "size": 1024 * 1024 * 1024 + 1}, actor_id="111")
check("comment attachment too large refused", code == 400)
_payload = bytes(range(256)) * 9000  # ~2.3MB, crosses 1MiB blocks
code, _sess = _comments.comment_attachment_upload_start(
    slug, _atid, {"name": "chunked.bin", "size": len(_payload)},
    actor_id="111")
_uid = _sess["upload_id"]
code, _r = _comments.comment_attachment_upload_chunk(
    slug, _atid, _uid, 5, _payload[:10], actor_id="111")
check("attachment chunk wrong offset refused", code == 400)
_off = 0
while _off < len(_payload):
    _part = _payload[_off:_off + 700000]
    code, _r = _comments.comment_attachment_upload_chunk(
        slug, _atid, _uid, _off, _part, actor_id="111")
    _off = _r["received"]
code, _r = _comments.comment_attachment_upload_finish(
    slug, _atid, _uid, actor_id="111")
code, res = _comments.ticket_comment_create(
    slug, _atid, {"text": "", "attachment_uploads": [_uid]},
    actor_id="111", actor_name="User One")
_catts = (res.get("comments") or [{}])[-1].get("attachments") or []
code2, _h, _data = _comments.comment_attachment_download(
    slug, _atid, _catts[0]["id"]) if _catts else (0, [], [])
check("chunked attachment roundtrip",
      code == 201 and code2 == 200
      and b"".join(_data) == _payload
      and _catts[0]["size"] == len(_payload))
check("attachment picks accumulate in frontend",
      "COMMENT_ATTACH_FILES.push(file)" in _ticket_js
      and "addCommentFiles(this)" in _ticket_js
      and "input.value=''" in _ticket_js)
_cid = res.get("comments")
code, res = _comments.ticket_comments(slug, _atid)
_local_cid = next(c["id"] for c in res["comments"]
                  if any(a["id"] == _atts[0]["id"]
                         for a in c.get("attachments") or []))
code, res = _comments.ticket_comment_modify(
    slug, _atid, {"comment_id": _local_cid, "confirm": True},
    actor_id="111", delete=True)
code2, _h, _d = _comments.comment_attachment_download(
    slug, _atid, _atts[0]["id"])
check("comment delete removes attachment", code == 200 and code2 == 404)
# Attachment hardening + replace/delete/save-to-drive
# (2026-12-30): encrypted at rest, author-only replace,
# author/admin delete, copy into the shared drive.
import drive as _drive
code, res = _comments.ticket_comment_create(
    slug, _atid,
    {"text": "x", "attachments": [{"name": "../evil.html",
     "mime": "text/html",
     "data_b64": _b64.b64encode(b"<script>secret</script>").decode()}]},
    actor_id="111", actor_name="User One")
_a2 = res["comments"][-1]["attachments"][0]
check("attachment filename sanitized", _a2["name"] == "evil.html")
_con = app.db(slug)
_row = _con.execute("SELECT * FROM comment_attachments WHERE id=?",
                    (_a2["id"],)).fetchone()
_stored = open(os.path.join(app.DATA, "comment-attachments", slug,
                            _row["stored_name"]), "rb").read()
check("attachment encrypted at rest",
      b"secret" not in _stored and _stored.startswith(b"PTA2")
      and str(_row["filename"]).startswith("enc:v1:"))
code, _hdrs, _data = _comments.comment_attachment_download(
    slug, _atid, _a2["id"])
check("attachment download forced octet-stream",
      code == 200 and b"".join(_data) == b"<script>secret</script>"
      and dict(_hdrs).get("Content-Type")
      == "application/octet-stream"
      and dict(_hdrs).get("X-Content-Type-Options") == "nosniff")
code, _r = _comments.comment_attachment_modify(
    slug, _atid, _a2["id"],
    {"attachment": {"name": "v2.txt",
     "data_b64": _b64.b64encode(b"version2").decode()}},
    actor_id="222", action="replace")
check("attachment replace by other refused", code == 403)
code, _r = _comments.comment_attachment_modify(
    slug, _atid, _a2["id"],
    {"attachment": {"name": "v2.txt",
     "data_b64": _b64.b64encode(b"version2").decode()}},
    actor_id="999", is_admin=True, action="replace")
check("attachment replace by admin refused", code == 403)
_old_stored = _row["stored_name"]
code, res = _comments.comment_attachment_modify(
    slug, _atid, _a2["id"],
    {"attachment": {"name": "v2.txt",
     "data_b64": _b64.b64encode(b"version2").decode()}},
    actor_id="111", action="replace")
code2, _h, _data = _comments.comment_attachment_download(
    slug, _atid, _a2["id"])
check("attachment replaced in place",
      code == 200 and code2 == 200 and b"".join(_data) == b"version2"
      and not os.path.exists(os.path.join(
          app.DATA, "comment-attachments", slug, _old_stored)))
_saved = {}
def _fake_upload(circle, fields, actor=None):
    _saved.update(fields)
    return 200, {"id": "drive-file-1"}
_orig_upload = _drive.drive_upload
_drive.drive_upload = _fake_upload
try:
    code, res = _comments.comment_attachment_save_to_drive(
        slug, _atid, _a2["id"], {"parent_id": "folder-9"},
        actor_id="222")
finally:
    _drive.drive_upload = _orig_upload
check("attachment saved to drive",
      code == 200 and res.get("saved") is True
      and _saved.get("parent_id") == "folder-9"
      and _saved.get("name") == "v2.txt"
      and _b64.b64decode(_saved.get("content_base64") or "")
      == b"version2")
code, _r = _comments.comment_attachment_modify(
    slug, _atid, _a2["id"], {"confirm": True},
    actor_id="222", action="delete")
check("attachment delete by other refused", code == 403)
code, res = _comments.comment_attachment_modify(
    slug, _atid, _a2["id"], {"confirm": True},
    actor_id="999", is_admin=True, action="delete")
code2, _h, _d = _comments.comment_attachment_download(
    slug, _atid, _a2["id"])
check("attachment deleted by admin",
      code == 200 and code2 == 404
      and res["comments"][-1]["attachments"] == [])
check("destination picker common",
      "function pickDriveFolder" in open(os.path.join(
          os.path.dirname(__file__), "..", "frontend",
          "files.js")).read()
      and "pickDriveFolder({title:t.moveFile" in open(os.path.join(
          os.path.dirname(__file__), "..", "frontend",
          "files.js")).read()
      and "saveAttachmentToDrive" in _ticket_js)
# Folder clicks must navigate, not cancel: the picker dialog
# re-renders on navigation and shrinks, so a bounding-rect
# backdrop check saw the bubbling folder click as outside and
# closed the picker (2026-12-30 user report). Backdrop clicks
# target the dialog element itself.
_files_js = open(os.path.join(
    os.path.dirname(__file__), "..", "frontend",
    "files.js")).read()
_picker = _files_js.split("function pickDriveFolder")[1].split(
    "async function moveDriveFile")[0]
check("picker folder click navigates until confirm",
      "ev.target===d" in _picker
      and "getBoundingClientRect" not in _picker
      and "destConfirm" in _picker
      and "このフォルダで決定" in _i18n_js)
# Comment attachment names preview like the file tab
# (2026-12-30 user instruction), with an explicit Download
# button beside them; formats only Drive conversion could
# render keep downloading.
check("attachment name previews, download button separate",
      'onclick="openCommentAttachment(this)"' in _ticket_js
      and 'onclick="downloadCommentAttachment(${a.id})">'
          '${T[LANG].downloadFile}</button>' in _ticket_js
      and "function openFilePreview" in _files_js
      and "previewDriveFile" in _files_js
      and "previewCommentAttachment" in _files_js)
_m = re.search(
    r"function attachmentPreviewKind.*?\n}\n"
    r"const ATTACHMENT_BLOB_TYPES=.*?\};\n"
    r"function openCommentAttachment.*?\n}\n",
    _files_js, re.S)
check("attachment preview handlers present", bool(_m))
if _m:
    _js = """
const calls=[];
const previewKind=(n,m)=>{
  const ext=(n.split('.').pop()||'').toLowerCase();
  return {png:'image',pdf:'pdf',txt:'text',docx:'docx',
    doc:'docx',xlsx:'xlsx',ods:'xlsx',pptx:'pptx',ppt:'pptx',
    blend:'',exe:''}[ext]||'';};
const downloadCommentAttachment=id=>calls.push(['dl',id]);
const previewCommentAttachment=btn=>calls.push(['pv',btn.dataset.id]);
""" + _m.group(0) + """
for(const [id,name] of [['1','a.png'],['2','b.pdf'],['3','c.txt'],
    ['4','d.docx'],['5','e.doc'],['6','f.xlsx'],['7','g.ods'],
    ['8','h.pptx'],['9','i.ppt'],['10','j.blend'],['11','k.exe']])
  openCommentAttachment({dataset:{id,name}});
console.log(JSON.stringify(calls));
"""
    _out = subprocess.run(["node", "-e", _js], capture_output=True,
                          text=True, timeout=10)
    _got = json.loads(_out.stdout or "[]")
    check("attachment click preview vs download",
          _got == [["pv", "1"], ["pv", "2"], ["pv", "3"],
                   ["pv", "4"], ["dl", "5"], ["pv", "6"],
                   ["pv", "7"], ["pv", "8"], ["dl", "9"],
                   ["dl", "10"], ["dl", "11"]])
# .pptx simplified view: slide text extracted from the zip
# (deflated entries, as Office writes them).
import io as _io, zipfile as _zipfile, base64 as _b64mod
_buf = _io.BytesIO()
with _zipfile.ZipFile(_buf, "w", _zipfile.ZIP_DEFLATED) as _z:
    _z.writestr("ppt/slides/slide1.xml",
                "<p:sld><a:p><a:r><a:t>題名 &amp; 副題</a:t></a:r>"
                "</a:p><a:p><a:r><a:t>本文</a:t></a:r></a:p></p:sld>")
    _z.writestr("ppt/slides/slide2.xml",
                "<p:sld><a:p><a:r><a:t>2枚目</a:t></a:r></a:p></p:sld>")
_m = re.search(
    r"async function unzipEntry.*?\n}\n"
    r"const xmlUnescape=.*?\n"
    r"async function pptxSlideTexts.*?\n}\n",
    _files_js, re.S)
check("pptx extraction present", bool(_m))
if _m:
    _js = _m.group(0) + """
(async()=>{
  const buf=Buffer.from(process.argv[1],'base64');
  const slides=await pptxSlideTexts(
    buf.buffer.slice(buf.byteOffset,
                     buf.byteOffset+buf.byteLength));
  console.log(JSON.stringify(slides));
})();
"""
    _out = subprocess.run(
        ["node", "-e", _js,
         _b64mod.b64encode(_buf.getvalue()).decode()],
        capture_output=True, text=True, timeout=10)
    _got = json.loads(_out.stdout or "[]")
    check("pptx slide texts", _got == ["題名 & 副題\n本文", "2枚目"])
check("deploy stamps frontend version",
      "Stamp frontend version" in open(os.path.join(
          os.path.dirname(__file__), "..", ".github",
          "workflows", "deploy.yml")).read())
check("save button label plain",
      "save:'保存'" in _i18n_js and "save:'Save'" in _i18n_js
      and "保存してBnderへ反映" not in _i18n_js)

# The frontend scripts share one global scope (plain scripts, no
# modules): a top-level name declared in two files is a
# SyntaxError that kills the later file entirely, silently
# (2026-12-30: fmtSize in ticket.js + files.js killed files.js,
# so Save to Drive and the file tab did nothing).
import re as _re
_declared = {}
_dupes = []
for _f in ("config.js", "app.js", "i18n.js", "board.js",
           "ticket.js", "people.js", "files.js", "main.js"):
    _src = open(os.path.join(os.path.dirname(__file__), "..",
                             "frontend", _f)).read()
    for _m in _re.finditer(
            r"^(?:async\s+)?(?:function|const|let|class)\s+"
            r"([A-Za-z_$][\w$]*)", _src, _re.M):
        _name = _m.group(1)
        if _name in _declared and _declared[_name] != _f:
            _dupes.append("%s (%s, %s)"
                          % (_name, _declared[_name], _f))
        _declared.setdefault(_name, _f)
check("no duplicate top-level frontend declarations %s" % _dupes,
      not _dupes)

# Shared-link destination survives the browser -> Discord
# redirect (2026-12-30: the guidance screen's launch link
# carried only the circle, so the linked ticket never opened,
# and the screen waited for a press instead of redirecting).
_main_js = open(os.path.join(os.path.dirname(__file__), "..",
                             "frontend", "main.js")).read()
_app_js = open(os.path.join(os.path.dirname(__file__), "..",
                            "frontend", "app.js")).read()
check("launch url carries ticket destination",
      "':ticket:'+ticketId" in _main_js
      and "':comment:'+HASH_COMMENT" in _main_js
      and "':page:'+SCOPE+'-'+PAGE" in _main_js)
check("launch destination parses comment and page forms",
      "ticket:(\\d+)(?::comment:(\\d+)" in _app_js
      and "page:(team|mine|files|admin)" in _app_js)
check("browser auto-redirects to Discord launch",
      "location.replace(url)" in _main_js
      and "pt-discord-redirect" in _main_js)
# Mobile browsers only hand discord.com links to the app on a
# real tap; a script redirect lands in the web client, which
# cannot start the Activity (2026-12-30 esora report). Mobile
# must wait for the button tap instead of auto-redirecting.
check("mobile browser waits for tap, no auto-redirect",
      "mobileBrowser" in _main_js
      and "Android|iPhone|iPad|iPod" in _main_js
      and _main_js.index("mobileBrowser")
          < _main_js.index("location.replace(url)"))
# Mobile Discord does not start the Activity from an
# activities link (it opens the bot DM and nothing happens,
# 2026-12-30 esora report): the guidance button must go to
# the pinned launch-button message instead, and the freshly
# launched screen must apply the recorded link destination.
check("mobile guidance goes to pinned launch message",
      "AUTH.launch_message_url" in _main_js
      and "openInDiscordHintMobile" in _main_js
      and "pollLaunchDestination(false,true)" in _main_js)
# The startup destination check must run for a pinned-button
# launch, whose custom_id names only the circle (_launchDest
# is null there); requiring _launchDest made it never run.
check("startup destination check runs without launch dest",
      "AUTH.authenticated&&!_launchDest" in _main_js
      and "sendBeacon" in _main_js)
_worker_js = open(os.path.join(
    os.path.dirname(__file__), "..", "deploy",
    "interactions-worker.js")).read()
check("worker forwards pinned press for link binding",
      'dest: launch[2] || "board"' in _worker_js)
app._registry_set_setup_message(
    "111111111111111111", "222222222222222222",
    "333333333333333333")
check("launch message url from registry",
      app.launch_message_url(slug)
      == "https://discord.com/channels/111111111111111111"
         "/222222222222222222/333333333333333333"
      and app.auth_payload(None, slug)["launch_message_url"]
          == app.launch_message_url(slug))

_people_js = open(os.path.join(os.path.dirname(__file__), "..",
                               "frontend", "people.js")).read()
_board_js = open(os.path.join(os.path.dirname(__file__), "..",
                              "frontend", "board.js")).read()
_index_html = open(os.path.join(os.path.dirname(__file__), "..",
                                "frontend", "index.html")).read()
check("member filter team only",
      "const showMember=SCOPE!=='mine';" in _people_js
      and "ticketFor(t,meId(),meName())&&passesFilter" in _board_js)
check("timeline sticky paint stays in its row",
      "inset:-16px" not in _index_html
      and ".g-row{display:grid" in _index_html
      and "min-height:32px" in _index_html)

# Server invite link: bot-created, 7-day expiry, unlimited
# uses, refreshed before lapse with the old code deleted;
# manual link is only a fallback (2026-12-30).
import time as _time
_calls = []
def _fake_post(path, payload=None, file=None):
    _calls.append(("POST", path, payload))
    return 200, {"code": "newcode%d" % len(_calls)}
def _fake_req(method, path, payload=None, file=None):
    _calls.append((method, path, payload))
    return 200, {}
discussions._discord_bot_post = _fake_post
discussions._discord_bot_request = _fake_req
discussions._invite_channel_candidates = lambda c: ["999"]
discussions._set_setting(slug, "invite_auto", json.dumps(
    {"code": "oldcode", "channel_id": "999",
     "expires_at": int(_time.time()) + 3600}))
discussions._set_setting(slug, "invite_attempt_at", "0")
_url = discussions.refresh_invite(slug)
check("invite refreshed before expiry",
      _url.startswith("https://discord.gg/newcode"))
check("invite is 7 days, unlimited uses",
      _calls[0][2] == {"max_age": 7 * 24 * 3600, "max_uses": 0,
                       "unique": True})
check("old invite deleted at refresh",
      ("DELETE", "/invites/oldcode", None) in _calls)
_n = len(_calls)
check("fresh invite not recreated",
      discussions.refresh_invite(slug) == _url
      and len(_calls) == _n)
check("dashboard carries invite_url",
      app.dashboard(slug, None, fast=True)["invite_url"] == _url)
_code, _res = discussions.set_invite_url(
    slug, {"invite_url": "https://example.com/x"})
check("manual invite validated", _code == 400)
_code, _res = discussions.set_invite_url(
    slug, {"invite_url": "https://discord.gg/manual1"})
check("manual invite stored as fallback",
      _code == 200
      and _res["invite_setting"]["manual_url"]
      == "https://discord.gg/manual1"
      and discussions.invite_url(slug) == _url)
check("header invite box present",
      'id="inviteBox"' in _index_html
      and "function renderInvite" in _board_js
      and "copyInvite" in _board_js)
# A failed attempt (e.g. before the bot was granted Create
# Instant Invite) must not hide the link for long: retry is
# blocked only briefly, then creation runs again.
discussions._set_setting(slug, "invite_auto", json.dumps(
    {"code": "expiredcode", "channel_id": "999",
     "expires_at": int(_time.time()) - 60}))
discussions._set_setting(slug, "invite_attempt_at",
                         str(int(_time.time())))
_n = len(_calls)
check("invite retry blocked only briefly",
      discussions.refresh_invite(slug)
      == "https://discord.gg/manual1"
      and len(_calls) == _n
      and discussions.INVITE_RETRY_SECONDS <= 300)
discussions._set_setting(
    slug, "invite_attempt_at",
    str(int(_time.time()) - discussions.INVITE_RETRY_SECONDS - 1))
check("invite retried after short guard",
      discussions.refresh_invite(slug).startswith(
          "https://discord.gg/newcode"))



# Delta reflection (2026-12-30): only changed blocks travel
# from the device; the server reassembles against the Drive
# content. Conflicts must never apply a delta: Drive changed
# first -> 409 drive_changed; wrong device baseline -> 409
# delta_base_mismatch (page falls back to a whole upload);
# a retry after a lost response -> already_applied.
import hashlib as _hashlib, io as _io
import drive as _drive2
drive_edit._edit_session = lambda tok: drive_edit._edit_sessions_locked(
    lambda s: s.get(drive_edit._edit_token_key(tok)))
code, _, obj = app.handle(
    "POST", "/api/project-tracker/api/files/edit-delta-begin",
    {"circle": ["111111111111111111"]},
    {"x-edit-token": "bogus"}, b"{}")
check("edit-delta-begin route", code == 401)
_BLK = 65536
def _root(data, blk=_BLK):
    hashes = [_hashlib.sha256(data[i:i + blk]).digest()
              for i in range(0, len(data), blk)]
    return drive_edit._delta_root(len(data), blk, hashes)
_base = b"A" * _BLK + b"B" * _BLK + b"C" * 1000
_new = b"A" * _BLK + b"X" * _BLK + b"C" * 1000 + b"D" * 500
_current = {"id": "file1", "name": "big.blend",
            "mimeType": "application/octet-stream",
            "size": str(len(_base)), "version": "1",
            "modifiedTime": "t1",
            "md5Checksum": _hashlib.md5(_base).hexdigest(),
            "parents": ["root1"], "driveId": "root1"}
_drive_content = {"data": _base}
_upload_calls = []
def _fake_in_root(circle, file_id):
    return True, dict(_current)
def _fake_delta_upload_session(circle, fields, origin="", uid=""):
    _upload_calls.append(dict(fields))
    if fields.get("expected_version") \
            and fields["expected_version"] != _current["version"]:
        return 409, {"error": "drive file changed"}
    # Read-only lift bumps the version, like Drive.
    _current["version"] = str(int(_current["version"]) + 1)
    return 200, {"upload_url": "https://upload.example/session",
                 "upload_id": "up1"}
class _FakeResp:
    def __init__(self, status, body=b"", headers=None):
        self.status = status
        self._body = _io.BytesIO(body)
        self.headers = headers or {}
    def read(self, n=-1):
        return self._body.read(n)
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
_received = {"data": bytearray(), "end": 0}
_downloads = {"n": 0}
def _fake_urlopen(req, timeout=None):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    if "alt=media" in url:
        _downloads["n"] += 1
        return _FakeResp(200, _drive_content["data"])
    rng = req.headers.get("Content-range") or \
        req.headers.get("Content-Range") or ""
    size = int(rng.rsplit("/", 1)[1])
    if rng.startswith("bytes */"):
        if _received["end"] >= size:
            return _FakeResp(200, json.dumps(
                {"id": "file1", "version": _current["version"]}).encode())
        return _FakeResp(308, b"", {"Range": "bytes=0-%d"
                                    % (_received["end"] - 1)})
    start = int(rng.split(" ")[1].split("-")[0])
    data = req.data or b""
    buf = _received["data"]
    if len(buf) < start + len(data):
        buf.extend(b"\0" * (start + len(data) - len(buf)))
    buf[start:start + len(data)] = data
    _received["end"] = max(_received["end"], start + len(data))
    if _received["end"] < size:
        return _FakeResp(308, b"", {"Range": "bytes=0-%d"
                                    % (_received["end"] - 1)})
    _drive_content["data"] = bytes(buf[:size])
    _current["version"] = str(int(_current["version"]) + 1)
    _current["size"] = str(size)
    _current["md5Checksum"] = _hashlib.md5(
        _drive_content["data"]).hexdigest()
    return _FakeResp(200, json.dumps(
        {"id": "file1", "version": _current["version"],
         "modifiedTime": "t2", "size": str(size)}).encode())
_orig_in_root = _drive2._drive_in_root
_orig_check_lock = _drive2._check_lock
_orig_token = _drive2._drive_access_token
_orig_sess = _drive2.drive_upload_session
_orig_ensure = drive_edit._ensure_session_lock
_orig_urlopen = drive_edit.urllib.request.urlopen
_drive2._drive_in_root = _fake_in_root
_drive2._check_lock = lambda *a, **k: None
_drive2._drive_access_token = lambda: "token"
_drive2.drive_upload_session = _fake_delta_upload_session
drive_edit._ensure_session_lock = lambda circle, entry: ({}, None)
drive_edit.urllib.request.urlopen = _fake_urlopen
def _set_session(expected_version, expected_modified="t1"):
    drive_edit._edit_sessions_locked(lambda s: s.__setitem__(
        drive_edit._edit_token_key("delta-token"),
        {"circle": slug, "kind": "file", "file_id": "file1",
         "uid": "u1", "exp": int(_time.time()) + 3600,
         "expected_version": expected_version,
         "expected_modified": expected_modified,
         "name": "big.blend",
         "mime": "application/octet-stream"}))
def _manifest(base, new, changed, blk=_BLK):
    return {"block_size": blk, "base_size": len(base),
            "base_root": _root(base, blk), "new_size": len(new),
            "new_root": _root(new, blk), "changed": changed,
            "literal_bytes": sum(
                drive_edit._delta_block_len(len(new), blk, i)
                for i in changed),
            "mime_type": "application/octet-stream"}
def _literals(new, changed, blk=_BLK):
    return b"".join(new[i * blk:(i + 1) * blk] for i in changed)
try:
    _set_session("1")
    _man = _manifest(_base, _new, [1, 2])
    code, _beg = drive_edit.drive_edit_delta_begin(
        slug, "delta-token", _man)
    check("delta begin", code == 200 and _beg["phase"] == "receiving"
          and _beg["literal_bytes"] == _BLK + 1500)
    _did = _beg["delta_id"]
    _lit = _literals(_new, [1, 2])
    code, _r = drive_edit.drive_edit_delta_chunk(
        slug, "delta-token",
        {"delta_id": [_did], "offset": ["0"]}, _lit[:1000])
    check("delta chunk partial", code == 200
          and _r["received"] == 1000)
    code, _r = drive_edit.drive_edit_delta_chunk(
        slug, "delta-token",
        {"delta_id": [_did], "offset": ["0"]}, _lit[:1000])
    check("delta chunk resend idempotent", code == 200
          and _r["received"] == 1000)
    code, _r = drive_edit.drive_edit_delta_chunk(
        slug, "delta-token",
        {"delta_id": [_did], "offset": ["0"]}, b"Z" * 1000)
    check("delta chunk splice refused", code == 409
          and _r["error"] == "delta_chunk_conflict")
    code, _r = drive_edit.drive_edit_delta_chunk(
        slug, "delta-token",
        {"delta_id": [_did], "offset": ["1000"]}, _lit[1000:])
    check("delta chunk complete", code == 200 and _r["done"])
    _step = {}
    for _ in range(10):
        code, _step = drive_edit.drive_edit_delta_step(
            slug, "delta-token", {"delta_id": _did})
        if _step.get("done"):
            break
    check("delta applied whole content",
          code == 200 and _step.get("done")
          and _drive_content["data"] == _new)
    check("delta uploaded via one session",
          len(_upload_calls) == 1
          and _upload_calls[0]["size"] == len(_new))
    # Retry after a lost response: already applied, not a
    # conflict with someone else's change.
    drive_edit.drive_edit_synced(
        slug, "delta-token",
        {"version": _step["file"]["version"],
         "modifiedTime": "t2", "file_id": "file1"})
    code, _beg2 = drive_edit.drive_edit_delta_begin(
        slug, "delta-token", _man)
    check("delta retry already applied",
          code == 200 and _beg2.get("already_applied") is True)
    # Second save reuses the retained baseline copy: no
    # server-side baseline download leg.
    _set_session(_current["version"], "t2")
    _new2 = b"A" * _BLK + b"Y" * _BLK + b"C" * 1000 + b"D" * 500
    _dl_before = _downloads["n"]
    _received["data"] = bytearray(); _received["end"] = 0
    code, _beg5 = drive_edit.drive_edit_delta_begin(
        slug, "delta-token", _manifest(_new, _new2, [1]))
    _did5 = _beg5["delta_id"]
    drive_edit.drive_edit_delta_chunk(
        slug, "delta-token",
        {"delta_id": [_did5], "offset": ["0"]},
        _literals(_new2, [1]))
    _step = {}
    for _ in range(10):
        code, _step = drive_edit.drive_edit_delta_step(
            slug, "delta-token", {"delta_id": _did5})
        if _step.get("done"):
            break
    check("delta second save uses retained baseline",
          code == 200 and _step.get("done")
          and _drive_content["data"] == _new2
          and _downloads["n"] == _dl_before)
    # Drive changed first: refuse, apply nothing.
    _set_session("1")
    _before = _drive_content["data"]
    _new2 = b"A" * _BLK + b"Y" * _BLK + b"C" * 1000
    code, _r = drive_edit.drive_edit_delta_begin(
        slug, "delta-token", _manifest(_base, _new2, [1]))
    check("delta conflict at begin", code == 409
          and _r["error"] == "drive_changed"
          and _drive_content["data"] == _before)
    # Wrong device baseline, version still matching: the page
    # falls back to a whole upload.
    _current["version"] = "10"
    _current["size"] = str(len(_base))
    _drive_content["data"] = _base
    _current["md5Checksum"] = _hashlib.md5(_base).hexdigest()
    _set_session("10")
    _wrong = b"Q" * len(_base)
    _man_wrong = _manifest(_wrong, _new, [0, 1, 2])
    code, _beg3 = drive_edit.drive_edit_delta_begin(
        slug, "delta-token", _man_wrong)
    _did3 = _beg3["delta_id"]
    drive_edit.drive_edit_delta_chunk(
        slug, "delta-token",
        {"delta_id": [_did3], "offset": ["0"]},
        _literals(_new, [0, 1, 2]))
    code, _r = drive_edit.drive_edit_delta_step(
        slug, "delta-token", {"delta_id": _did3})
    check("delta base mismatch falls back", code == 409
          and _r["error"] == "delta_base_mismatch"
          and _drive_content["data"] == _base)
    # Changed between assembly and final upload: refuse
    # before read-only is lifted.
    _set_session("10")
    code, _beg4 = drive_edit.drive_edit_delta_begin(
        slug, "delta-token", _manifest(_base, _new, [1, 2]))
    _did4 = _beg4["delta_id"]
    drive_edit.drive_edit_delta_chunk(
        slug, "delta-token",
        {"delta_id": [_did4], "offset": ["0"]}, _lit)
    drive_edit.drive_edit_delta_step(
        slug, "delta-token", {"delta_id": _did4})  # download
    drive_edit.drive_edit_delta_step(
        slug, "delta-token", {"delta_id": _did4})  # assemble
    _calls_before = len(_upload_calls)
    _current["version"] = "777"
    code, _r = drive_edit.drive_edit_delta_step(
        slug, "delta-token", {"delta_id": _did4})
    check("delta conflict before upload", code == 409
          and _r["error"] == "drive_changed"
          and len(_upload_calls) == _calls_before
          and _drive_content["data"] == _base)
    # Small files diff too: the page scales the block size
    # down (here 16 bytes on a 64-byte file), so one changed
    # block is all that travels.
    _small_base = b"0123456789abcdef" * 4
    _small_new = _small_base[:16] + b"X" * 16 + _small_base[32:]
    _current["version"] = "20"
    _current["size"] = str(len(_small_base))
    _drive_content["data"] = _small_base
    _current["md5Checksum"] = _hashlib.md5(
        _small_base).hexdigest()
    _received["data"] = bytearray(); _received["end"] = 0
    _set_session("20")
    code, _beg6 = drive_edit.drive_edit_delta_begin(
        slug, "delta-token",
        _manifest(_small_base, _small_new, [1], blk=16))
    check("delta small file begin",
          code == 200 and _beg6["literal_bytes"] == 16)
    _did6 = _beg6["delta_id"]
    drive_edit.drive_edit_delta_chunk(
        slug, "delta-token",
        {"delta_id": [_did6], "offset": ["0"]},
        _literals(_small_new, [1], blk=16))
    _step = {}
    for _ in range(10):
        code, _step = drive_edit.drive_edit_delta_step(
            slug, "delta-token", {"delta_id": _did6})
        if _step.get("done"):
            break
    check("delta small file applied",
          code == 200 and _step.get("done")
          and _drive_content["data"] == _small_new)
    # An empty file is a valid delta baseline/result too.
    _current["version"] = "21"
    _current["size"] = "0"
    _drive_content["data"] = b""
    _current["md5Checksum"] = _hashlib.md5(b"").hexdigest()
    _set_session("21")
    code, _beg7 = drive_edit.drive_edit_delta_begin(
        slug, "delta-token", _manifest(b"", b"", [], blk=16))
    _did7 = _beg7.get("delta_id", "")
    _step = {}
    for _ in range(10):
        code, _step = drive_edit.drive_edit_delta_step(
            slug, "delta-token", {"delta_id": _did7})
        if _step.get("done"):
            break
    check("delta empty file",
          code == 200 and _step.get("done")
          and _drive_content["data"] == b"")
finally:
    _drive2._drive_in_root = _orig_in_root
    _drive2._check_lock = _orig_check_lock
    _drive2._drive_access_token = _orig_token
    _drive2.drive_upload_session = _orig_sess
    drive_edit._ensure_session_lock = _orig_ensure
    drive_edit.urllib.request.urlopen = _orig_urlopen
check("delta frontend wiring",
      "edit-delta-begin" in _edit_html
      and "edit-delta-chunk" in _edit_html
      and "edit-delta-step" in _edit_html
      and "DELTA_MIN" not in _edit_html
      and "function deltaBlockSize" in _edit_html
      and "baselinePromise(file,false,block)" in _edit_html
      and "baselinePromise" in _edit_html
      and "'delta_base_mismatch'" in _edit_html
      and "drive_changed" not in _edit_html.split(
          "DELTA_FALLBACK_CODES")[1].split("]);")[0])
check("delta help wording",
      "変わった部分だけを送信します" in _ticket_js
      and "only the changed parts" in _ticket_js
      and "差分を適用せず" in _ticket_js
      and "4MB以上のファイルは" not in _ticket_js
      and "For files of 4MB or more" not in _ticket_js)

# Bnder comment attribution (2026-12-30 user report): Bnder's
# comment API has no author field, so a comment posted with the
# shared API key shows the key owner there while Project Tracker
# shows the real poster (esora). The poster is written at the
# head of the text sent to Bnder and stripped again here;
# existing mismatched comments are repaired on read.
import copy as _copy
import members as _members
code, res = app.ticket_create(
    slug, {"title": "帰属対象", "project_id": "main",
           "start_date": "2026-12-30", "end_date": "2026-12-31"})
_btid = res["ticket"]["id"]
_con = app.db(slug)
_con.execute("UPDATE tickets SET bnder_task_id='task1',"
             "bnder_project_id='default' WHERE id=?", (_btid,))
_con.execute("INSERT OR REPLACE INTO comment_authors"
             "(bnder_comment_id,discord_id,name) VALUES(?,?,?)",
             ("c1", "222222222222222222", "esora"))
_con.commit()
_owner = "999999999999999999"
_bnder_state = {"comments": [
    {"id": "c1", "text": "既存のコメント", "author_id": _owner,
     "created_at": "2026-12-30T10:00:00+09:00"},
    {"id": "c3",
     "text": "【誰か｜Project Trackerから投稿】\n記録の無いコメント",
     "author_id": _owner,
     "created_at": "2026-12-30T10:01:00+09:00"}]}
_bnder_calls = []
def _fake_bnder(circle, method, path, body=None):
    _bnder_calls.append((method, path, body))
    if path.endswith("/members"):
        return 200, []
    if method == "POST" and path.endswith("/comments"):
        _bnder_state["comments"].append(
            {"id": "c-other", "text": "他人のコメント",
             "author_id": "333333333333333333",
             "created_at": "2026-12-30T10:02:00+09:00"})
        _bnder_state["comments"].append(
            {"id": "c2", "text": body["text"],
             "author_id": _owner,
             "created_at": "2026-12-30T10:03:00+09:00"})
        return 201, _copy.deepcopy(_bnder_state)
    if method == "PATCH" and path.endswith("/comments"):
        for _c in _bnder_state["comments"]:
            if _c["id"] == body["comment_id"]:
                _c["text"] = body["text"]
        return 200, _copy.deepcopy(_bnder_state)
    return 200, _copy.deepcopy(_bnder_state)
_orig_bnder_request = _members._bnder_request
_members._bnder_request = _fake_bnder
_comments._set_setting(slug, "cfg_bnder_api_key", "stub-key")
try:
    code, res = _comments.ticket_comments(slug, _btid)
    _by_id = {c["id"]: c for c in res["comments"]}
    check("existing comment attribution repaired in Bnder",
          _bnder_state["comments"][0]["text"]
          == "【esora｜Project Trackerから投稿】\n既存のコメント")
    check("repaired comment shows real author, plain text here",
          code == 200 and _by_id["c1"]["author_name"] == "esora"
          and _by_id["c1"]["author_id"] == "222222222222222222"
          and _by_id["c1"]["text"] == "既存のコメント")
    check("attribution without local record is not key owner",
          _by_id["c3"]["author_name"] == "誰か"
          and _by_id["c3"]["author_id"] == ""
          and _by_id["c3"]["text"] == "記録の無いコメント")
    code, res = _comments.ticket_comment_create(
        slug, _btid, {"text": "新しいコメント"},
        actor_id="222222222222222222", actor_name="esora")
    _posted = [b for m, _p, b in _bnder_calls if m == "POST"][-1]
    _by_id = {c["id"]: c for c in res["comments"]}
    check("new comment carries poster to Bnder",
          _posted["text"]
          == "【esora｜Project Trackerから投稿】\n新しいコメント")
    check("new comment shows real author, plain text here",
          code == 201 and _by_id["c2"]["author_name"] == "esora"
          and _by_id["c2"]["text"] == "新しいコメント")
    check("concurrent comment is not claimed as actor's",
          _con.execute("SELECT discord_id FROM comment_authors"
                       " WHERE bnder_comment_id='c-other'")
          .fetchone() is None
          and _by_id["c-other"]["author_id"]
          == "333333333333333333")
    code, res = _comments.ticket_comment_modify(
        slug, _btid, {"comment_id": "c2", "text": "直したコメント"},
        actor_id="222222222222222222")
    check("edit keeps attribution in Bnder",
          code == 200
          and _bnder_state["comments"][-1]["text"]
          == "【esora｜Project Trackerから投稿】\n直したコメント")
finally:
    _members._bnder_request = _orig_bnder_request
    _comments._set_setting(slug, "cfg_bnder_api_key", "")

# DM deadline extend buttons: same row as the launch button,
# only on deadline items, rows capped at Discord's 5.
_rows = reminders._dm_components(slug, [
    {"kind": "deadline", "ref": "9:1", "line": "x",
     "button_label": "チケットを開く: A", "dest": "ticket:9",
     "ticket_id": 9},
    {"kind": "waiting", "ref": "1", "line": "y",
     "button_label": "担当依頼中を開く: B", "dest": "waiting"},
    {"kind": "pending", "ref": "10:1", "line": "z",
     "button_label": "チケットを開く: C", "dest": "ticket:10",
     "ticket_id": 10,
     "also": [("deadline", "10:1")]}] + [
    {"kind": "deadline", "ref": f"{n}:1", "line": "w",
     "button_label": "チケットを開く: D", "dest": f"ticket:{n}",
     "ticket_id": n} for n in range(20, 25)])
check("extend buttons on deadline row",
      [c["custom_id"] for c in _rows[0]["components"]] == [
          "launch-project-tracker:111111111111111111:ticket:9:0",
          "extend-deadline:111111111111111111:9:3",
          "extend-deadline:111111111111111111:9:7"]
      and [c["label"] for c in _rows[0]["components"][1:]]
          == ["3日延ばす", "1週間延ばす"])
check("no extend buttons on waiting row",
      len(_rows[1]["components"]) == 1)
check("extend buttons on merged pending+deadline row",
      any(c["custom_id"].startswith("extend-deadline:")
          for c in _rows[2]["components"]))
check("dm rows capped at 5", len(_rows) == 5)
# Extension math: from the deadline, or from today if overdue.
from datetime import date as _date
check("extend from future deadline",
      app._extended_end_date("2027-01-10", 3, _date(2027, 1, 1))
      == "2027-01-13")
check("extend overdue from today",
      app._extended_end_date("2026-12-20", 7, _date(2027, 1, 1))
      == "2027-01-08")
# extend_deadline: assignee only (linked subaccount counts),
# done / no-deadline tickets are left alone.
code, res = app.ticket_create(
    slug, {"title": "延長対象", "project_id": "main",
           "start_date": "2026-12-29", "end_date": "2026-12-31",
           "main_assignee_id": "555555555555555555"})
_etid = res["ticket"]["id"]
_res = app.extend_deadline(slug, _etid, 3, "666666666666666666",
                           today=_date(2026, 12, 31))
check("extend refused for non-assignee",
      _res["ok"] is False and _res["error"] == "not_assignee")
_res = app.extend_deadline(slug, _etid, 3, "555555555555555555",
                           today=_date(2026, 12, 31))
check("extend by assignee",
      _res["ok"] and _res["end_date"] == "2027-01-03"
      and _res["detail"] == "期限を 2027-01-03 に延ばしました。")
_icon = app._identity_db()
_icon.execute(
    "INSERT OR REPLACE INTO identity_links"
    "(alias_id,primary_id) VALUES(?,?)",
    ("777777777777777777", "555555555555555555"))
_icon.commit(); _icon.close()
_res = app.extend_deadline(slug, _etid, 7, "777777777777777777",
                           today=_date(2026, 12, 31))
check("extend by linked subaccount",
      _res["ok"] and _res["end_date"] == "2027-01-10")
app.ticket_update(slug, _etid, {"status": "done"})
_res = app.extend_deadline(slug, _etid, 3, "555555555555555555",
                           today=_date(2026, 12, 31))
check("extend refused when done",
      _res["ok"] is False and _res["error"] == "ticket_done")
code, res = app.ticket_create(
    slug, {"title": "期限なし", "main_assignee_id": "555555555555555555"},
    minimal=True)
_res = app.extend_deadline(slug, res["ticket"]["id"], 3,
                           "555555555555555555",
                           today=_date(2026, 12, 31))
check("extend refused without deadline",
      _res["ok"] is False and _res["error"] == "no_deadline")


print("FAILURES:", fails)
sys.exit(1 if fails else 0)
