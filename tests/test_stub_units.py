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

# Return URL: the API-host copy of the edit page (plain browser,
# folder ZIP route) must go back to the frontend public URL,
# never a relative index.html on the API domain. The frontend
# copy (Activity / Pages) stays relative.
_m = re.search(r"let FRONTEND_URL='';\nfunction filesUrl\(\).*?\n}\n",
               _edit_html, re.S)
check("filesUrl present", bool(_m))
if _m:
    _js = """
function run(pathname, search, cfg, frontendUrl){
  globalThis.location={pathname, search};
  globalThis.window={PROJECT_TRACKER_CONFIG:cfg};
  globalThis.params=new URLSearchParams(search);
  globalThis.CIRCLE='542689951549095957';
  globalThis.RETURN_PATH=[{id:'f1',name:'2_ストーリー'}];
  FRONTEND_URL=frontendUrl;
  return filesUrl();
}
""" + _m.group(0) + """
const apiHost=run('/project-tracker-edit.html','?circle=542689951549095957',
  {}, 'https://seraphg9.github.io/project-tracker/');
const apiHostCfg=run('/project-tracker-edit.html','',
  {frontendUrl:'https://seraphg9.github.io/project-tracker/'}, '');
const pages=run('/project-tracker/edit.html','?circle=542689951549095957',
  {frontendUrl:'https://seraphg9.github.io/project-tracker/'},
  'https://seraphg9.github.io/project-tracker/');
const activity=run('/project-tracker-edit.html',
  '?frame_id=1&circle=542689951549095957', {},
  'https://seraphg9.github.io/project-tracker/');
console.log(JSON.stringify({apiHost,apiHostCfg,pages,activity}));
"""
    _out = subprocess.run(["node", "-e", _js], capture_output=True,
                          text=True, timeout=10)
    _got = json.loads(_out.stdout or "{}")
    check("api-host edit page returns to frontend",
          _got.get("apiHost", "").startswith(
              "https://seraphg9.github.io/project-tracker/?circle=")
          and "#files/" in _got.get("apiHost", ""))
    check("api-host edit page returns via config frontend",
          _got.get("apiHostCfg", "").startswith(
              "https://seraphg9.github.io/project-tracker/?circle="))
    check("frontend edit page stays relative",
          _got.get("pages", "").startswith("index.html?circle="))
    check("activity edit page stays relative",
          _got.get("activity", "").startswith("index.html?frame_id=1"))
check("edit-info reports frontend_url",
      open(os.path.join(os.path.dirname(__file__), "..",
                        "backend", "drive_edit.py"),
           encoding="utf-8").read().count('"frontend_url"') >= 2)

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

# edit page: pickers are attempted in the Activity too; a
# SecurityError (cross-origin iframe) falls back to
# drop-once-and-watch via getAsFileSystemHandle.
for _needle in ("typeof window.showSaveFilePicker==='function';",
                "typeof window.showDirectoryPicker==='function';",
                "e.name==='SecurityError'",
                "setupSingleDrop();",
                "setupFolderDrop();",
                "getAsFileSystemHandle",
                "watchDroppedFolder(dirHandle)",
                "dropWatch:'監視を始めました",
                "dropWatch:'Watching started"):
    check("edit drop-watch wiring: " + _needle[:40],
          _needle in _edit_html)
check("edit pickers not excluded in Activity",
      "showSaveFilePicker==='function'\n    &&!params.has('frame_id')"
      not in _edit_html
      and "showDirectoryPicker==='function'\n    &&!params.has('frame_id')"
      not in _edit_html)

# Activity iframe is sandboxed without allow-modals /
# allow-downloads: native confirm()/alert() silently do
# nothing (dead Cancel button) and blob-anchor downloads
# never start. Guard both regressions.
_frontend = os.path.join(os.path.dirname(__file__), "..", "frontend")
_native = []
for _name in os.listdir(_frontend):
    if _name.endswith((".js", ".html")) and "bundle" not in _name:
        _src = open(os.path.join(_frontend, _name),
                    encoding="utf-8").read()
        _src = re.sub(r"//[^\n]*", "", _src)
        if re.search(r"(?<![\w.])(confirm|alert|prompt)\(", _src):
            _native.append(_name)
check("no native confirm/alert/prompt in frontend", not _native)
check("edit page in-page confirm dialog",
      "function showConfirm(message,okLabel)" in _edit_html
      and "await showConfirm(T.confirmCancel,T.cancel)" in _edit_html)
check("edit download via signed link in Activity",
      "api('edit-download-link')" in _edit_html
      and "openExternalLink" in _edit_html)
# edit-download-link route: signed URL bound to session file
drive_edit._edit_session = lambda tok: {
    "circle": slug, "kind": "file", "file_id": "file9", "uid": "u1"}
code, obj = drive_edit.drive_edit_download_link(slug, "t")
check("edit-download-link signed url", code == 200
      and "download=1" in obj["url"] and "file_id=file9" in obj["url"]
      and "token=" in obj["url"])
drive_edit._edit_session = lambda tok: {
    "circle": slug, "kind": "folder", "file_id": "dir1", "uid": "u1"}
code, obj = drive_edit.drive_edit_download_link(slug, "t")
check("edit-download-link folder refused", code == 400)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
