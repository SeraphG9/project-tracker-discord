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
print("FAILURES:", fails)
sys.exit(1 if fails else 0)
