"""Tickets and projects CRUD (local side; Bnder push via bnder.py)."""
from core import *
import bnder as bnder_mod
import dashboard as dashboard_mod
import discussions as discussions_mod
import members as members_mod
import reminders as reminders_mod

def _ticket_payload(con, tid, circle=None):
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return None
    return dashboard_mod._public_ticket(
        dict(row),
        rows(con, "SELECT * FROM assignments WHERE ticket_id=?", (tid,)),
        circle)

def _push_body(circle, fields):
    body = {}
    if fields.get("title") is not None:
        body["text"] = str(fields["title"])[:1250]
    if fields.get("description") is not None:
        body["description"] = str(fields["description"])[:2000]
    if fields.get("status") is not None:
        body["status"] = bnder_mod.INDEX_BY_STATUS.get(str(fields["status"]), 0)
    if "start_date" in fields:
        body["start_date"] = bnder_mod._date_to_iso(fields.get("start_date"))
    if "end_date" in fields:
        body["deadline"] = bnder_mod._date_to_iso(fields.get("end_date"), end=True)
    # Assignees are app-only (主担当/副担当); never sent to Bnder.
    if fields.get("effort") is not None:
        body["effort"] = float(fields["effort"])
    if fields.get("priority") is not None:
        body["priority"] = int(fields["priority"])
    return body

def _assignee_fields(fields):
    """(main_id_or_None, [sub_ids]) from create/update fields.
    Legacy assignee_ids: first is main, the rest are subs."""
    if "main_assignee_id" in fields or "sub_assignee_ids" in fields:
        main = fields.get("main_assignee_id") or None
        subs = [str(x) for x in fields.get("sub_assignee_ids") or []]
    elif fields.get("assignee_ids") is not None:
        ids = [str(x) for x in fields["assignee_ids"]]
        main, subs = (ids[0] if ids else None), ids[1:]
    else:
        return None
    subs = [x for x in dict.fromkeys(subs) if x and x != str(main or "")]
    return (str(main) if main else None), subs

def _set_local_assignees(con, circle, tid, main_id, sub_ids, actor_id=None):
    """App-only 主担当/副担当. Preserve local assignment attributes
    across edits. Assigning yourself is agreement; assigning someone
    else is a pending request (agreement unknown) until they say
    otherwise. Never synced to Bnder."""
    names = bnder_mod._member_name_by_id(circle)
    existing = {}
    for a in rows(con, "SELECT * FROM assignments WHERE ticket_id=?",
                  (tid,)):
        if a.get("discord_id"):
            # Agreement etc. carry over whichever of the person's
            # accounts the assignment was made with.
            existing.setdefault(canonical_id(a["discord_id"]), a)
    con.execute("DELETE FROM assignments WHERE ticket_id=?", (tid,))
    wanted, seen_people, new_assignees = [], set(), []
    for uid, role in ([(main_id, "main")] if main_id else []) \
            + [(uid, "sub") for uid in sub_ids or []]:
        uid = canonical_id(uid)
        if not uid or uid in seen_people:
            continue
        seen_people.add(uid)
        wanted.append((uid, role))
    now = int(time.time())
    for uid, role in wanted:
        old = existing.get(uid) or {}
        if old:
            agreement = old.get("agreement") or "unknown"
            request = old.get("request_status") or "unknown"
        elif actor_id and uid == canonical_id(actor_id):
            agreement, request = "agreed", "answered"
        else:
            agreement, request = "unknown", "requested"
        assigned_at = old.get("assigned_at") or now
        con.execute(
            "INSERT INTO assignments(ticket_id,member,scope,request_status,"
            "agreement,capacity,discord_id,role,assigned_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (tid, names.get(uid, uid), old.get("scope") or "", request,
             agreement, old.get("capacity") or "", uid, role,
             assigned_at))
        if not old:
            new_assignees.append({"discord_id": uid, "role": role,
                                  "assigned_at": assigned_at})
    return new_assignees

def _valid_parent(con, tid, parent_id):
    """App-only parent/child. Returns (parent_id_or_None, error).
    Rejects self-parenting, missing/deleted parents, and cycles."""
    if parent_id in (None, "", 0):
        return None, None
    try:
        pid = int(parent_id)
    except (TypeError, ValueError):
        return None, "parent_id must be a ticket id"
    if tid is not None and pid == tid:
        return None, "a ticket cannot be its own parent"
    seen = set()
    cur = pid
    while cur is not None:
        if cur in seen:
            return None, "parent chain already contains a cycle"
        seen.add(cur)
        if tid is not None and cur == tid:
            return None, "parent would create a cycle"
        row = con.execute(
            "SELECT parent_id,status FROM tickets WHERE id=?",
            (cur,)).fetchone()
        if row is None or row["status"] == "deleted":
            return None, "parent ticket not found"
        cur = row["parent_id"]
    return pid, None

def _valid_section(con, section_id):
    """A ticket's own section (app-only). Only task-filter sections
    may classify work: org-only sections (a Blender parent, an
    advisors subsection) have no tasks of their own. Returns
    (section_id_or_None, error)."""
    if section_id in (None, "", 0):
        return None, None
    try:
        sid = int(section_id)
    except (TypeError, ValueError):
        return None, "section_id must be a section id"
    row = con.execute(
        "SELECT in_task_filter FROM sections WHERE id=?",
        (sid,)).fetchone()
    if row is None:
        return None, "section not found"
    if row[0] is not None and not row[0]:
        return None, "section does not classify tasks"
    return sid, None

def _valid_project(con, project_id):
    """A ticket's project, set in the ticket popup. Projects are
    the app-side hierarchy (seed projects have no Bnder
    counterpart); a project created here is also created in Bnder
    when possible and then carries bnder_project_id, in which case
    assigning a ticket to it moves the Bnder task there too.
    Returns (project_id_or_None, project_row_or_None, error)."""
    if project_id in (None, ""):
        return None, None, None
    pid = str(project_id)
    row = con.execute("SELECT * FROM projects WHERE id=?",
                      (pid,)).fetchone()
    if row is None:
        return None, None, "project not found"
    return pid, dict(row), None

def _project_fields(fields):
    name = re.sub(r"\s+", " ", str(fields.get("name") or "")).strip()
    if not name:
        return None, (400, {"error": "name is required"})
    if len(name) > 32:
        # Bnder project names cap at 32; keep app names inside it so
        # a project can always be mirrored/renamed over there.
        return None, (400, {"error": "name must be 32 characters or fewer (Bnder limit)"})
    deadline = str(fields.get("deadline") or "").strip() or None
    if deadline:
        try:
            datetime.strptime(deadline, "%Y-%m-%d")
        except ValueError:
            return None, (400, {"error": "deadline must be YYYY-MM-DD"})
    return (name, deadline), None

def _project_payload(row):
    return {"id": row["id"], "name": row["name"], "kind": row["kind"],
            "purpose": row["purpose"] or "", "deadline": row["deadline"],
            "bnder_project_id": row.get("bnder_project_id")}

def project_create(circle, fields, actor_id=None):
    """Create a project from the ticket popup. Mirrored to Bnder
    when a key is configured; if Bnder refuses (project limit,
    permission), the project is still created app-only and the
    response carries a warning instead of failing outright --
    the app hierarchy is the primary classification."""
    parsed, err = _project_fields(fields)
    if err:
        return err
    name, deadline = parsed
    con = db(circle)
    if con.execute("SELECT 1 FROM projects WHERE lower(name)=lower(?)",
                   (name,)).fetchone():
        return 409, {"error": "a project with this name already exists"}
    bnder_id, warning = None, None
    if members_mod.bnder_api_key(circle):
        guild = CIRCLE_IDS[circle]
        code, data = members_mod._bnder_request(
            circle, "POST", f"/consumer/v1/guilds/{guild}/projects",
            {"name": name})
        if code in (200, 201) and isinstance(data, dict) and data.get("id"):
            bnder_id = str(data["id"])
        else:
            warning = ("Bnderにプロジェクトを作成できませんでした"
                       f"（HTTP {code}）。このアプリ上だけのプロジェクトとして作成しました。")
    pid = ("bnder-" + bnder_id) if bnder_id else (
        "proj-" + secrets.token_hex(6))
    con.execute(
        "INSERT INTO projects(id,name,kind,purpose,deadline,bnder_project_id)"
        " VALUES(?,?,?,?,?,?)",
        (pid, name, "normal", str(fields.get("purpose") or ""), deadline,
         bnder_id))
    con.commit()
    row = con.execute("SELECT * FROM projects WHERE id=?",
                      (pid,)).fetchone()
    return 201, {"ok": True, "project": _project_payload(dict(row)),
                 "warning": warning}

def project_update(circle, pid, fields, actor_id=None):
    """Rename / re-date a project from the ticket popup. A
    Bnder-linked project is renamed in Bnder too; if that fails
    the local rename still applies and a warning is returned."""
    parsed, err = _project_fields(fields)
    if err:
        return err
    name, deadline = parsed
    con = db(circle)
    row = con.execute("SELECT * FROM projects WHERE id=?",
                      (pid,)).fetchone()
    if row is None:
        return 404, {"error": "project not found"}
    if con.execute("SELECT 1 FROM projects WHERE lower(name)=lower(?)"
                   " AND id<>?", (name, pid)).fetchone():
        return 409, {"error": "a project with this name already exists"}
    warning = None
    if row["bnder_project_id"] and members_mod.bnder_api_key(circle) \
            and name != row["name"]:
        guild = CIRCLE_IDS[circle]
        code, data = members_mod._bnder_request(
            circle, "PUT",
            f"/consumer/v1/guilds/{guild}/projects/{row['bnder_project_id']}",
            {"name": name})
        if code not in (200, 201):
            warning = ("Bnder側のプロジェクト名を変更できませんでした"
                       f"（HTTP {code}）。このアプリ上の名前だけ変更しました。")
    con.execute("UPDATE projects SET name=?,deadline=? WHERE id=?",
                (name, deadline, pid))
    con.commit()
    row = con.execute("SELECT * FROM projects WHERE id=?",
                      (pid,)).fetchone()
    return 200, {"ok": True, "project": _project_payload(dict(row)),
                 "warning": warning}

def ticket_create(circle, fields, actor_id=None, minimal=False):
    """Dashboard -> Bnder create (idempotency_key prevents doubles on
    retry), mirrored locally with the returned bnder_task_id."""
    guild = CIRCLE_IDS[circle]
    title = str(fields.get("title") or "").strip()
    if not title:
        return 400, {"error": "title is required"}
    con = db(circle)
    parent_id, perr = _valid_parent(con, None, fields.get("parent_id"))
    if perr:
        return 400, {"error": perr}
    section_id, serr = _valid_section(con, fields.get("section_id"))
    if serr:
        return 400, {"error": serr}
    # Project picked in the ticket popup. A Bnder-linked project
    # also decides where the Bnder task is created; an app-only
    # project is classification only and the task goes to default.
    pid, proj, prerr = _valid_project(con, fields.get("project_id"))
    if prerr:
        return 400, {"error": prerr}
    # Required on ticket creation: title, start date, end date,
    # project. A ticket is period-managed work under a project;
    # without dates or a project it cannot be placed on the
    # timeline or filtered. Assignee stays optional (unassigned
    # is a real state, never forced), as do section, parent and
    # description. Editing an existing ticket is not blocked by
    # legacy missing dates/project.
    # minimal=True is the /assign slash command (2026-12-30):
    # title and assignee only, because launching the Activity
    # just to file a ticket is the friction being removed.
    # Project and dates stay empty -- never invented, since an
    # unstated deadline must not appear -- and are filled in
    # later in the Tracker; the board already shows such
    # tickets as 期限不明.
    if not pid and not minimal:
        return 400, {"error": "project_id is required",
                     "detail": "プロジェクトは必須項目です。"}
    for key, label in (("start_date", "開始日"), ("end_date", "終了日")):
        value = str(fields.get(key) or "").strip()
        if not value:
            if minimal:
                continue
            return 400, {"error": f"{key} is required",
                         "detail": f"{label}は必須項目です。"}
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return 400, {"error": f"{key} must be YYYY-MM-DD",
                         "detail": f"{label}の形式が正しくありません。"}
    if fields.get("start_date") and fields.get("end_date") \
            and str(fields["end_date"]) < str(fields["start_date"]):
        return 400, {"error": "end_date is before start_date",
                     "detail": "終了日が開始日より前になっています。"}
    idem = "pt-" + circle + "-" + secrets.token_hex(12)
    body = _push_body(circle, fields)
    body.setdefault("text", title)
    body["idempotency_key"] = idem
    project_id = str(fields.get("bnder_project_id")
                     or (proj or {}).get("bnder_project_id") or "default")
    bnder_task = None
    if members_mod.bnder_api_key(circle):
        code, data = members_mod._bnder_request(
            circle, "POST",
            f"/consumer/v1/guilds/{guild}/projects/{project_id}/tasks", body)
        if code not in (200, 201) or not isinstance(data, dict) or not data.get("id"):
            return 502, {"error": "bnder create failed", "http": code,
                         "detail": data}
        bnder_task = data
    if pid and not con.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
        con.execute("INSERT INTO projects(id,name,kind,purpose,deadline,"
                    "bnder_project_id) VALUES(?,?,?,?,?,?)",
                    (pid, "Bnder: " + project_id, "normal",
                     "Bnderから同期したタスク", None, project_id))
    cur = con.execute(
        "INSERT INTO tickets(title,start_date,end_date,project_id,area,"
        "deliverable,agreement,reason,request_now,status,bnder_task_id,"
        "effort,source,bnder_project_id,description,priority,"
        "idempotency_key,synced_at,parent_id,section_id)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (title, fields.get("start_date"), fields.get("end_date"), pid,
         fields.get("area") or "", fields.get("deliverable") or "",
         fields.get("agreement") or "unknown",
         "",
         int(bool(fields.get("request_now"))),
         fields.get("status") or "todo",
         str(bnder_task["id"]) if bnder_task else None,
         fields.get("effort"),
         "slash-command" if minimal else "dashboard", project_id,
         fields.get("description"), fields.get("priority"), idem,
         datetime.now(bnder_mod.JST).isoformat(timespec="seconds"), parent_id,
         section_id))
    tid = cur.lastrowid
    af = _assignee_fields(fields)
    new_assignees = []
    if af is not None:
        con.commit()
        new_assignees = _set_local_assignees(
            con, circle, tid, af[0], af[1], actor_id)
    if fields.get("waiting_id"):
        con.execute("UPDATE reminders SET done=1,ticket_id=? WHERE id=?",
                    (tid, int(fields["waiting_id"])))
    discussions_mod.reconcile_waiting(con)
    con.commit()
    reminders_mod.notify_new_assignees(circle, tid, new_assignees, actor_id)
    return 201, {"ok": True, "ticket": _ticket_payload(con, tid, circle),
                 "bnder_task_id": str(bnder_task["id"]) if bnder_task else None}

def ticket_update(circle, tid, fields, actor_id=None):
    """Dashboard -> Bnder update. Unlinked seed tickets are created in
    Bnder on first save (explicit user action, never automatic mass-push)."""
    guild = CIRCLE_IDS[circle]
    con = db(circle)
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    parent_id, perr = (None, None)
    if "parent_id" in fields:
        parent_id, perr = _valid_parent(con, tid, fields.get("parent_id"))
        if perr:
            return 400, {"error": perr}
    section_id, serr = (None, None)
    if "section_id" in fields:
        section_id, serr = _valid_section(con, fields.get("section_id"))
        if serr:
            return 400, {"error": serr}
    pid, proj, prerr = (None, None, None)
    if "project_id" in fields:
        pid, proj, prerr = _valid_project(con, fields.get("project_id"))
        if prerr:
            return 400, {"error": prerr}
    if "title" in fields and not str(fields.get("title") or "").strip():
        return 400, {"error": "title is required",
                     "detail": "タイトルは必須項目です。"}
    new_start = fields.get("start_date", row["start_date"])
    new_end = fields.get("end_date", row["end_date"])
    if new_start and new_end and str(new_end) < str(new_start):
        return 400, {"error": "end_date is before start_date",
                     "detail": "終了日が開始日より前になっています。"}
    project_id = str(row["bnder_project_id"] or "default")
    # Assigning a Bnder-linked project moves the Bnder task there
    # (UpdateTaskDto.project_id). An app-only project (or unsetting)
    # is classification only: the task stays where it is in Bnder.
    target_bnder_project = str((proj or {}).get("bnder_project_id")
                               or project_id)
    bnder_move = bool(row["bnder_task_id"]
                      and target_bnder_project != project_id)
    bnder_result = None
    # Parent/child, the ticket's section, and an app-only project
    # change are app-only: a change to only those (drag & drop,
    # section/project picker) must not push to Bnder or create an
    # unlinked ticket there.
    if members_mod.bnder_api_key(circle) and (bnder_move or set(fields) - {
            "parent_id", "section_id", "project_id",
            "main_assignee_id", "sub_assignee_ids", "assignee_ids"}):
        body = _push_body(circle, fields)
        if row["bnder_task_id"]:
            if bnder_move:
                body["project_id"] = target_bnder_project
            code, data = members_mod._bnder_request(
                circle, "PUT",
                f"/consumer/v1/guilds/{guild}/projects/{project_id}"
                f"/tasks/{row['bnder_task_id']}", body)
            if code != 200:
                return 502, {"error": "bnder update failed", "http": code,
                             "detail": data}
            bnder_result = data
        else:
            # First save creates the task in Bnder: straight into
            # the selected Bnder-linked project, if one was picked.
            project_id = target_bnder_project
            body.setdefault("text", fields.get("title") or row["title"])
            if "deadline" not in body and row["end_date"]:
                body["deadline"] = bnder_mod._date_to_iso(row["end_date"], end=True)
            if "start_date" not in body and row["start_date"]:
                body["start_date"] = bnder_mod._date_to_iso(row["start_date"])
            idem = row["idempotency_key"] or (
                "pt-" + circle + "-" + secrets.token_hex(12))
            body["idempotency_key"] = idem
            code, data = members_mod._bnder_request(
                circle, "POST",
                f"/consumer/v1/guilds/{guild}/projects/{project_id}/tasks",
                body)
            if code not in (200, 201) or not isinstance(data, dict) or not data.get("id"):
                return 502, {"error": "bnder create failed", "http": code,
                             "detail": data}
            bnder_result = data
            con.execute("UPDATE tickets SET bnder_task_id=?,"
                        "bnder_project_id=?,idempotency_key=? WHERE id=?",
                        (str(data["id"]), project_id, idem, tid))
    sets, args = [], []
    for col in ("title", "start_date", "end_date", "status", "agreement",
                "description", "effort", "priority", "area", "deliverable"):
        if col in fields:
            sets.append(col + "=?")
            args.append(fields[col])
    if "request_now" in fields:
        sets.append("request_now=?")
        args.append(int(bool(fields["request_now"])))
    if "parent_id" in fields:  # app-only; never sent to Bnder
        sets.append("parent_id=?")
        args.append(parent_id)
    if "section_id" in fields:  # app-only; never sent to Bnder
        sets.append("section_id=?")
        args.append(section_id)
    if "project_id" in fields:
        sets.append("project_id=?")
        args.append(pid)
        if bnder_move and bnder_result is not None:
            sets.append("bnder_project_id=?")
            args.append(target_bnder_project)
    sets.append("synced_at=?")
    args.append(datetime.now(bnder_mod.JST).isoformat(timespec="seconds"))
    con.execute(f"UPDATE tickets SET {','.join(sets)} WHERE id=?",
                (*args, tid))
    af = _assignee_fields(fields)
    new_assignees = []
    if af is not None:
        con.commit()
        new_assignees = _set_local_assignees(
            con, circle, tid, af[0], af[1], actor_id)
    discussions_mod.reconcile_waiting(con)
    con.commit()
    reminders_mod.notify_new_assignees(circle, tid, new_assignees, actor_id)
    return 200, {"ok": True, "ticket": _ticket_payload(con, tid, circle),
                 "bnder": bnder_result}

def ticket_delete(circle, tid, fields):
    """Delete in Bnder first (when linked), then locally. Caller must
    pass confirm=true; the frontend confirms with the user."""
    if not fields.get("confirm"):
        return 400, {"error": "confirm=true is required"}
    guild = CIRCLE_IDS[circle]
    con = db(circle)
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    if row["bnder_task_id"] and members_mod.bnder_api_key(circle):
        project_id = str(row["bnder_project_id"] or "default")
        # Bnder requires the task to be in the bin before permanent deletion.
        members_mod._bnder_request(
            circle, "PUT",
            f"/consumer/v1/guilds/{guild}/projects/{project_id}"
            f"/tasks/{row['bnder_task_id']}", {"in_bin": True})
        code, data = members_mod._bnder_request(
            circle, "DELETE",
            f"/consumer/v1/guilds/{guild}/projects/{project_id}"
            f"/tasks/{row['bnder_task_id']}")
        if code not in (200, 204, 404):
            return 502, {"error": "bnder delete failed", "http": code,
                         "detail": data}
    con.execute("UPDATE tickets SET parent_id=NULL WHERE parent_id=?", (tid,))
    con.execute("DELETE FROM assignments WHERE ticket_id=?", (tid,))
    con.execute("DELETE FROM tickets WHERE id=?", (tid,))
    con.commit()
    return 200, {"ok": True, "deleted_ticket_id": tid,
                 "deleted_bnder_task_id": row["bnder_task_id"]}



# ---------------------------------------------------------------- comments
# Bnder task comments (official API): GET single task returns comments[];
# POST .../tasks/{taskId}/comments {text} adds one and returns the task.
# Comments posted through the API key would all look like the key owner in
# Bnder, so who actually wrote it (Discord login) is kept locally and
# shown here; the Bnder text itself stays clean.
# Where Bnder is not introduced there is nowhere else for comments
# to live, so they are kept in this app (ticket_comments) and the
# comment DM is sent from here too. Local comments stay visible
# if Bnder is introduced later, merged in time order.

__all__ = ['_assignee_fields', '_project_fields', '_project_payload', '_push_body', '_set_local_assignees', '_ticket_payload', '_valid_parent', '_valid_project', '_valid_section', 'project_create', 'project_update', 'ticket_create', 'ticket_delete', 'ticket_update']
