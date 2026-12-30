"""Ticket comments (local + Bnder)."""
from core import *
import bnder as bnder_mod
import members as members_mod
import reminders as reminders_mod
import tickets as tickets_mod


# --- Comment attachments (2026-12-30 user instruction) ---
# Stored on this server under DATA/comment-attachments/<circle>/
# (outside the docroot, like the DBs), not in the shared drive:
# a server may have no shared drive configured, and comments must
# work either way. Bnder's comment API takes text only, so where
# Bnder is linked the comment text is reflected there and the
# attachment itself stays in this app (stated in the help).
ATTACH_MAX_FILES = 5
ATTACH_MAX_BYTES = 10 * 1024 * 1024
ATTACH_MAX_TOTAL = 20 * 1024 * 1024

def _attach_dir(circle):
    return os.path.join(DATA, "comment-attachments", circle)

def _parse_attachments(fields):
    """Validate the attachments list from the request JSON.
    Returns (list of (filename, mime, bytes), error or None)."""
    raw = fields.get("attachments") or []
    if not isinstance(raw, list):
        return None, "attachments must be a list"
    if len(raw) > ATTACH_MAX_FILES:
        return None, "too many attachments"
    out, total = [], 0
    for a in raw:
        if not isinstance(a, dict):
            return None, "bad attachment"
        name = os.path.basename(str(a.get("name") or "").strip())[:200]
        if not name:
            return None, "attachment name is required"
        try:
            data = base64.b64decode(str(a.get("data_b64") or ""),
                                    validate=True)
        except (ValueError, TypeError):
            return None, "bad attachment data"
        if not data or len(data) > ATTACH_MAX_BYTES:
            return None, "attachment too large"
        total += len(data)
        if total > ATTACH_MAX_TOTAL:
            return None, "attachments too large"
        mime = str(a.get("mime") or "application/octet-stream")[:100]
        out.append((name, mime, data))
    return out, None

def _store_attachments(circle, con, tid, comment_ref, files):
    if not files:
        return
    os.makedirs(_attach_dir(circle), exist_ok=True)
    for name, mime, data in files:
        stored = secrets.token_hex(16)
        with open(os.path.join(_attach_dir(circle), stored), "wb") as f:
            f.write(data)
        con.execute(
            "INSERT INTO comment_attachments(ticket_id,comment_ref,"
            "filename,mime,size,stored_name,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (tid, comment_ref, name, mime, len(data), stored,
             int(time.time())))
    con.commit()

def _attachments_by_ref(con, tid):
    out = {}
    for r in rows(con, "SELECT * FROM comment_attachments"
                       " WHERE ticket_id=? ORDER BY id", (tid,)):
        out.setdefault(r["comment_ref"], []).append({
            "id": r["id"], "name": r["filename"],
            "mime": r["mime"], "size": r["size"]})
    return out

def _delete_attachments(circle, con, tid, comment_ref):
    for r in rows(con, "SELECT * FROM comment_attachments"
                       " WHERE ticket_id=? AND comment_ref=?",
                  (tid, comment_ref)):
        try:
            os.remove(os.path.join(_attach_dir(circle),
                                   r["stored_name"]))
        except OSError:
            pass
    con.execute("DELETE FROM comment_attachments"
                " WHERE ticket_id=? AND comment_ref=?",
                (tid, comment_ref))

def comment_attachment_download(circle, tid, aid):
    con = db(circle)
    r = con.execute("SELECT * FROM comment_attachments"
                    " WHERE id=? AND ticket_id=?", (aid, tid)).fetchone()
    if r is None:
        return 404, [], {"error": "attachment not found"}
    path = os.path.join(_attach_dir(circle), r["stored_name"])
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return 404, [], {"error": "attachment not found"}
    name = r["filename"] or "file"
    headers = [
        ("Content-Type", r["mime"] or "application/octet-stream"),
        ("Content-Disposition",
         "attachment; filename*=UTF-8''" + quote(name)),
        ("Content-Security-Policy", "sandbox"),
        ("X-Content-Type-Options", "nosniff"),
        ("Cache-Control", "private, no-store"),
    ]
    return 200, headers, data

def comment_attachment_link(circle, tid, aid, actor=None):
    """5-minute signed URL, same shape as the drive open-link:
    the device browser has no session cookie."""
    import auth as auth_mod
    con = db(circle)
    r = con.execute("SELECT id FROM comment_attachments"
                    " WHERE id=? AND ticket_id=?", (aid, tid)).fetchone()
    if r is None:
        return 404, {"error": "attachment not found"}
    token = auth_mod.sign_payload(
        {"kind": "comment-attachment", "circle": circle,
         "ticket_id": tid, "attachment_id": aid,
         "uid": str(actor or ""), "exp": int(time.time()) + 300})
    base = auth_mod.redirect_uri().rsplit("/auth/callback", 1)[0]
    url = (base + "/api/tickets/" + str(tid)
           + "/comments/attachments/" + str(aid)
           + "?circle=" + quote(CIRCLE_IDS[circle])
           + "&token=" + quote(token))
    return 200, {"url": url}

def _attachment_token_ok(circle, tid, aid, token):
    import auth as auth_mod
    payload = auth_mod.verify_payload(token or "",
                                      "comment-attachment")
    return bool(payload
                and payload.get("kind") == "comment-attachment"
                and payload.get("circle") == circle
                and payload.get("ticket_id") == tid
                and payload.get("attachment_id") == aid)

def _comment_time(value):
    try:
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0

def _local_comment_payload(circle, con, tid):
    names = bnder_mod._member_name_by_id(circle)
    out = []
    for c in rows(con, "SELECT * FROM ticket_comments WHERE ticket_id=?"
                       " ORDER BY created_at,id", (tid,)):
        author_id, author_name = canonical_person(
            c.get("discord_id"), c.get("name"))
        created = datetime.fromtimestamp(
            int(c.get("created_at") or 0), bnder_mod.JST).isoformat(
                timespec="seconds")
        out.append({
            "id": "local-" + str(c["id"]),
            "text": c.get("text") or "",
            "author_id": author_id,
            "author_name": names.get(author_id) or author_name
                           or author_id,
            "created_at": created,
        })
    return out

def _comment_payload(circle, con, task, tid=None):
    names = bnder_mod._member_name_by_id(circle)
    local = {r["bnder_comment_id"]: r for r in
             rows(con, "SELECT * FROM comment_authors")}
    out = _local_comment_payload(circle, con, tid) if tid else []
    for c in (task or {}).get("comments") or []:
        cid = str(c.get("id") or "")
        mine = local.get(cid)
        raw_author = (mine or {}).get("discord_id") \
            or str(c.get("author_id") or "")
        author_id, author_name = canonical_person(
            raw_author, (mine or {}).get("name"))
        out.append({
            "id": cid,
            "text": c.get("text") or "",
            "author_id": author_id,
            "author_name": names.get(author_id) or author_name
                           or author_id,
            "created_at": c.get("created_at"),
        })
    atts = _attachments_by_ref(con, tid) if tid else {}
    for c in out:
        c["attachments"] = atts.get(c["id"], [])
    out.sort(key=lambda c: _comment_time(c["created_at"]))
    for i, c in enumerate(out, 1):
        c["number"] = i
    return out

def _bnder_task(circle, row):
    guild = CIRCLE_IDS[circle]
    project_id = str(row["bnder_project_id"] or "default")
    code, data = members_mod._bnder_request(
        circle, "GET",
        f"/consumer/v1/guilds/{guild}/projects/{project_id}"
        f"/tasks/{row['bnder_task_id']}")
    return code, data, project_id

def ticket_comments(circle, tid):
    con = db(circle)
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    if not members_mod.bnder_configured(circle):
        return 200, {"linked": False, "local": True,
                     "bnder_configured": False,
                     "comments": _comment_payload(circle, con, None, tid)}
    if not row["bnder_task_id"]:
        return 200, {"linked": False, "local": False,
                     "bnder_configured": True,
                     "comments": _comment_payload(circle, con, None, tid)}
    code, data, _pid = _bnder_task(circle, row)
    if code != 200 or not isinstance(data, dict):
        return 502, {"error": "bnder comments failed", "http": code}
    return 200, {"linked": True, "local": False,
                 "bnder_configured": True,
                 "comments": _comment_payload(circle, con, data, tid)}

def ticket_comment_create(circle, tid, fields, actor_id=None, actor_name=None):
    text = str(fields.get("text") or "").strip()
    files, err = _parse_attachments(fields)
    if err:
        return 400, {"error": err}
    if not text and not files:
        return 400, {"error": "text is required"}
    con = db(circle)
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    if not members_mod.bnder_configured(circle):
        # No Bnder to hold the comment: keep it here and send
        # the comment DM Bnder would have sent, to the ticket's
        # assignees and the people who commented before.
        recipients = [a["discord_id"] for a in rows(
            con, "SELECT discord_id FROM assignments WHERE ticket_id=?"
                 " AND discord_id IS NOT NULL AND discord_id!=''",
            (tid,))]
        recipients += [c["discord_id"] for c in rows(
            con, "SELECT DISTINCT discord_id FROM ticket_comments"
                 " WHERE ticket_id=? AND discord_id IS NOT NULL"
                 " AND discord_id!=''", (tid,))]
        cur = con.execute(
            "INSERT INTO ticket_comments(ticket_id,discord_id,name,text,"
            "created_at) VALUES(?,?,?,?,?)",
            (tid, str(actor_id or ""), actor_name or "", text[:4000],
             int(time.time())))
        con.commit()
        _store_attachments(circle, con, tid,
                           "local-" + str(cur.lastrowid), files)
        reminders_mod.notify_new_comment(circle, tid, cur.lastrowid, actor_id,
                           actor_name, recipients)
        return 201, {"linked": False, "local": True,
                     "bnder_configured": False,
                     "comments": _comment_payload(circle, con, None, tid)}
    if not row["bnder_task_id"]:
        # Explicit user action, same as saving: an unlinked ticket is
        # created in Bnder first, then the comment lands on it.
        code, obj = tickets_mod.ticket_update(circle, tid, {"title": row["title"]},
                                  actor_id)
        if code != 200:
            return code, obj
        con = db(circle)
        row = con.execute("SELECT * FROM tickets WHERE id=?",
                          (tid,)).fetchone()
    code, before, project_id = _bnder_task(circle, row)
    before_ids = {str(c.get("id")) for c in (before or {}).get("comments") or []} \
        if code == 200 and isinstance(before, dict) else set()
    guild = CIRCLE_IDS[circle]
    code, data = members_mod._bnder_request(
        circle, "POST",
        f"/consumer/v1/guilds/{guild}/projects/{project_id}"
        f"/tasks/{row['bnder_task_id']}/comments",
        {"text": (text or " / ".join(n for n, _m, _d in files))[:4000]})
    if code not in (200, 201) or not isinstance(data, dict):
        return 502, {"error": "bnder comment failed", "http": code,
                     "detail": data}
    new_cid = ""
    for c in data.get("comments") or []:
        cid = str(c.get("id") or "")
        if cid and cid not in before_ids:
            new_cid = cid
            con.execute(
                "INSERT OR REPLACE INTO comment_authors"
                "(bnder_comment_id,discord_id,name) VALUES(?,?,?)",
                (cid, str(actor_id or ""), actor_name or ""))
    con.commit()
    if files and new_cid:
        _store_attachments(circle, con, tid, new_cid, files)
    return 201, {"linked": True, "local": False,
                 "bnder_configured": True,
                 "comments": _comment_payload(circle, con, data, tid)}


def ticket_comment_modify(circle, tid, fields, actor_id=None,
                          is_admin=False, delete=False):
    """Edit/delete one comment (2026-12-29 user report: a posted
    comment could not be edited or deleted). Editing is the
    author's own; deleting is the author's or an admin's. Local
    comments live in ticket_comments; Bnder comments go through
    the official API (PATCH/DELETE .../comments with comment_id,
    verified in the OpenAPI spec 2026-12-29). A Bnder comment with
    no local author record was posted outside this app, so only an
    admin may touch it here."""
    cid = str(fields.get("comment_id") or "").strip()
    if not cid:
        return 400, {"error": "comment_id is required"}
    text = str(fields.get("text") or "").strip()
    if not delete and not text:
        return 400, {"error": "text is required"}
    if delete and not fields.get("confirm"):
        return 400, {"error": "confirm=true is required"}
    con = db(circle)
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    actor = canonical_id(actor_id or "")
    if cid.startswith("local-"):
        try:
            local_id = int(cid[len("local-"):])
        except ValueError:
            return 400, {"error": "bad comment_id"}
        c = con.execute(
            "SELECT * FROM ticket_comments WHERE id=? AND ticket_id=?",
            (local_id, tid)).fetchone()
        if c is None:
            return 404, {"error": "comment not found"}
        author = canonical_id(c["discord_id"] or "")
        if not author or author != actor:
            if not (delete and is_admin):
                return 403, {"error": "not_your_comment"}
        if delete:
            _delete_attachments(circle, con, tid, cid)
            con.execute("DELETE FROM ticket_comments WHERE id=?",
                        (local_id,))
        else:
            con.execute("UPDATE ticket_comments SET text=? WHERE id=?",
                        (text[:4000], local_id))
        con.commit()
        return 200, {"linked": bool(row["bnder_task_id"]),
                     "local": True,
                     "bnder_configured": members_mod.bnder_configured(circle),
                     "comments": _comment_payload(circle, con, None, tid)
                     if not row["bnder_task_id"] else None}
    # Bnder comment.
    if not members_mod.bnder_configured(circle) or not row["bnder_task_id"]:
        return 404, {"error": "comment not found"}
    rec = con.execute(
        "SELECT * FROM comment_authors WHERE bnder_comment_id=?",
        (cid,)).fetchone()
    author = canonical_id((rec["discord_id"] if rec else "") or "")
    if not author or author != actor:
        if not (delete and is_admin):
            return 403, {"error": "not_your_comment"}
    guild = CIRCLE_IDS[circle]
    project_id = str(row["bnder_project_id"] or "default")
    path = (f"/consumer/v1/guilds/{guild}/projects/{project_id}"
            f"/tasks/{row['bnder_task_id']}/comments")
    if delete:
        code, data = members_mod._bnder_request(circle, "DELETE", path,
                                    {"comment_id": cid})
    else:
        code, data = members_mod._bnder_request(circle, "PATCH", path,
                                    {"comment_id": cid,
                                     "text": text[:4000]})
    if code not in (200, 201, 204) or not isinstance(data, dict):
        return 502, {"error": "bnder comment update failed",
                     "http": code, "detail": data}
    if delete:
        _delete_attachments(circle, con, tid, cid)
        con.execute("DELETE FROM comment_authors"
                    " WHERE bnder_comment_id=?", (cid,))
        con.commit()
    return 200, {"linked": True, "local": False,
                 "bnder_configured": True,
                 "comments": _comment_payload(circle, con, data, tid)}

# ---------------------------------------------------------------- shared-drive files
# File tab (2026-12-28): each circle's own Google shared drive
# (set per server by an admin; unset = file button disabled), operated
# from this app so members need no Google login. The backend acts
# with a Google service account (key file outside the docroot,
# GOOGLE_SERVICE_ACCOUNT_FILE or data/google-service-account.json;
# the service account must be a member of the shared drive with
# content-manager access). Operations are member-only: Discord
# Activity auto-auth makes that invisible in Discord, while a
# fully login-free write/delete endpoint on a public URL would let
# anyone on the internet trash production files. Delete is trash
# (Google Drive behaviour), never permanent deletion.

__all__ = ['ATTACH_MAX_BYTES', 'ATTACH_MAX_FILES', 'ATTACH_MAX_TOTAL', '_attachment_token_ok', '_attachments_by_ref', '_bnder_task', '_comment_payload', '_comment_time', '_delete_attachments', '_local_comment_payload', '_parse_attachments', '_store_attachments', 'comment_attachment_download', 'comment_attachment_link', 'ticket_comment_create', 'ticket_comment_modify', 'ticket_comments']
