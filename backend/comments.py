"""Ticket comments (local + Bnder)."""
from core import *
import bnder as bnder_mod
import members as members_mod
import reminders as reminders_mod
import tickets as tickets_mod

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
    if not text:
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
        {"text": text[:4000]})
    if code not in (200, 201) or not isinstance(data, dict):
        return 502, {"error": "bnder comment failed", "http": code,
                     "detail": data}
    for c in data.get("comments") or []:
        cid = str(c.get("id") or "")
        if cid and cid not in before_ids:
            con.execute(
                "INSERT OR REPLACE INTO comment_authors"
                "(bnder_comment_id,discord_id,name) VALUES(?,?,?)",
                (cid, str(actor_id or ""), actor_name or ""))
    con.commit()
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

__all__ = ['_bnder_task', '_comment_payload', '_comment_time', '_local_comment_payload', 'ticket_comment_create', 'ticket_comment_modify', 'ticket_comments']
