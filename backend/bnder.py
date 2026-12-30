"""Bnder Task Manager sync: pull/push tickets, milestones, comments."""
from core import *
import auth as auth_mod
import discussions as discussions_mod
import members as members_mod

JST = timezone(timedelta(hours=9))
STATUS_BY_INDEX = ["todo", "in_progress", "done"]
INDEX_BY_STATUS = {"todo": 0, "open": 0, "in_progress": 1, "done": 2}

def _iso_to_jst_date(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(JST).date().isoformat()
    except ValueError:
        return str(value)[:10] or None

def _date_to_iso(date, end=False):
    if not date:
        return ""
    return f"{date}T{'23:59:00' if end else '00:00:00'}+09:00"

def _norm_title(text):
    return re.sub(r"[\s　、。・「」（）()/\-〜~:：!！?？]", "", str(text or "")).lower()

def _member_name_by_id(circle):
    names = {}
    for m in members_mod.bnder_members(circle):
        names[str(m["member_id"])] = m["name"]
    # Discord server names (cached member list) are the names
    # people actually see in this server.
    con = db(circle)
    for r in con.execute("SELECT member_id,name FROM discord_members"):
        if r[1]:
            names[str(r[0])] = r[1]
    # Assignment names (the representative, ren, ...) win over Bnder display names so
    # the personal dashboard keeps matching the names used in assignments.
    for uid, name in auth_mod.member_map().items():
        names[str(uid)] = name
    # A linked subaccount is the same person as its main account:
    # mentions and assignments to either account show the main
    # account's name (its local name where known).
    for alias, row in identity_links().items():
        primary = str(row.get("primary_id") or "")
        pname = names.get(primary) or row.get("primary_name")
        if pname:
            names[primary] = pname
            names[alias] = pname
    return names

def _apply_bnder_task(con, circle, task, project, names):
    """Upsert one Bnder task into tickets. Matching: bnder_task_id first,
    then a unique exact-normalized-title unlinked seed ticket (link, do not
    duplicate), otherwise a new ticket under the Bnder project.
    Agreement state is local-only and never overwritten by Bnder."""
    btid = str(task["id"])
    row = con.execute("SELECT * FROM tickets WHERE bnder_task_id=?",
                      (btid,)).fetchone()
    linked = False
    if row is None:
        cands = [r for r in con.execute(
            "SELECT * FROM tickets WHERE bnder_task_id IS NULL")
            if _norm_title(r["title"]) == _norm_title(task.get("text"))]
        if len(cands) == 1:
            row = cands[0]
            linked = True
    status_idx = int(task.get("status") or 0)
    columns = project.get("columns") or STATUS_BY_INDEX
    done_cols = set(project.get("done_tasks_columns") or ["done_tasks"])
    if 0 <= status_idx < len(columns) and columns[status_idx] in done_cols:
        status = "done"
    else:
        status = STATUS_BY_INDEX[min(status_idx, 1)]
    if task.get("in_bin"):
        status = "deleted"
    start = _iso_to_jst_date(task.get("start_date"))
    end = _iso_to_jst_date(task.get("deadline"))
    now = datetime.now(JST).isoformat(timespec="seconds")
    if row is None:
        pid = "bnder-" + str(project["id"])
        con.execute(
            "INSERT OR IGNORE INTO projects(id,name,kind,purpose,deadline,bnder_project_id)"
            " VALUES(?,?,?,?,?,?)",
            (pid, "Bnder: " + str(project.get("name") or project["id"]),
             "normal", "Bnderから同期したタスク", None, str(project["id"])))
        cur = con.execute(
            "INSERT INTO tickets(title,start_date,end_date,project_id,area,"
            "deliverable,agreement,reason,request_now,status,bnder_task_id,"
            "effort,source,bnder_project_id,description,priority,synced_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task.get("text") or "(無題)", start, end, pid, "", "",
             "unknown", "", 0, status, btid,
             task.get("effort"), "bnder", str(project["id"]),
             task.get("description"), task.get("priority"), now))
        tid = cur.lastrowid
        created = True
    else:
        tid = row["id"]
        created = False
        # Project classification: an app-only project (seed hierarchy,
        # no Bnder counterpart) is kept as set in the ticket popup,
        # wherever the task lives in Bnder. But a ticket classified
        # under a Bnder-linked project follows the task when it is
        # moved to another Bnder project over there.
        pid = row["project_id"]
        cur_proj = con.execute(
            "SELECT bnder_project_id FROM projects WHERE id=?",
            (pid,)).fetchone() if pid else None
        if (cur_proj and cur_proj["bnder_project_id"]
                and str(cur_proj["bnder_project_id"]) != str(project["id"])):
            pid = "bnder-" + str(project["id"])
            con.execute(
                "INSERT OR IGNORE INTO projects(id,name,kind,purpose,"
                "deadline,bnder_project_id) VALUES(?,?,?,?,?,?)",
                (pid, "Bnder: " + str(project.get("name") or project["id"]),
                 "normal", "Bnderから同期したタスク", None,
                 str(project["id"])))
        con.execute(
            "UPDATE tickets SET title=?,start_date=?,end_date=?,status=?,"
            "project_id=?,bnder_task_id=?,effort=?,bnder_project_id=?,"
            "description=?,priority=?,synced_at=? WHERE id=?",
            (task.get("text") or row["title"],
             start if start is not None else row["start_date"],
             end if end is not None else row["end_date"],
             status, pid, btid,
             task.get("effort") if task.get("effort") is not None else row["effort"],
             str(project["id"]), task.get("description"),
             task.get("priority"), now, tid))
    # Assignees (主担当/副担当) live only in this app and are never
    # synced to Bnder (free plan cannot hold multiple assignees), so a
    # pull must not delete them. Bnder assignees not known locally are
    # added (main if the ticket has no main yet, otherwise sub);
    # agreement is unknown, never assumed agreed. Unassigned stays
    # unassigned; nobody is invented.
    existing = {}
    has_main = False
    for a in rows(con, "SELECT * FROM assignments WHERE ticket_id=?", (tid,)):
        if a.get("discord_id"):
            existing[str(a["discord_id"])] = a
            # The same person under their other account counts
            # as already assigned.
            existing.setdefault(canonical_id(a["discord_id"]), a)
        existing.setdefault("name:" + a["member"], a)
        if (a.get("role") or "main") == "main":
            has_main = True
    for uid in task.get("assigned_user_ids") or []:
        uid = str(uid)
        name = names.get(uid, uid)
        if uid in existing or canonical_id(uid) in existing \
                or ("name:" + name) in existing:
            continue
        con.execute(
            "INSERT INTO assignments(ticket_id,member,scope,request_status,"
            "agreement,capacity,discord_id,role,assigned_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (tid, name, "", "unknown", "unknown", "", uid,
             "sub" if has_main else "main", int(time.time())))
        has_main = True
    return tid, created, linked

# ---------------------------------------------------------- milestones
# One row per project on the Gantt, milestones side by side along it.
# Clicking the line adds one (date from the click position); clicking
# a milestone edits it. Both write through to Bnder
# (POST/PUT /consumer/v1/guilds/{guild}/projects/{project}/milestones,
# official OpenAPI: MilestoneDto name<=32 + due_date ISO 8601).
# Seed milestones not yet in Bnder are created there on first save,
# like unlinked tickets.
def _milestone_fields(fields):
    name = re.sub(r"\s+", " ", str(fields.get("name") or "")).strip()
    date = str(fields.get("date") or "").strip()
    if not name:
        return None, (400, {"error": "name is required"})
    if len(name) > 32:
        return None, (400, {"error": "name must be 32 characters or fewer (Bnder limit)"})
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return None, (400, {"error": "date must be YYYY-MM-DD"})
    return (name, date), None

def _bnder_milestone_write(circle, method, bnder_project, milestone_id,
                           name, date):
    """Create/update in Bnder. Returns (bnder_id, error_tuple)."""
    if not members_mod.bnder_api_key(circle):
        return None, None
    guild = CIRCLE_IDS[circle]
    path = f"/consumer/v1/guilds/{guild}/projects/{bnder_project}/milestones"
    if milestone_id:
        path += f"/{milestone_id}"
    code, data = members_mod._bnder_request(circle, method, path,
                                {"name": name,
                                 "due_date": _date_to_iso(date, end=True)})
    if code not in (200, 201) or not isinstance(data, dict):
        return None, (502, {"error": "bnder milestone failed",
                            "http": code, "detail": data})
    return str(data.get("id") or milestone_id or ""), None

def milestone_create(circle, fields, actor_id=None):
    parsed, err = _milestone_fields(fields)
    if err:
        return err
    name, date = parsed
    con = db(circle)
    pid = str(fields.get("project_id") or "")
    proj = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    if proj is None:
        return 404, {"error": "project not found"}
    bnder_project = proj["bnder_project_id"] or "default"
    bnder_id, err = _bnder_milestone_write(
        circle, "POST", bnder_project, None, name, date)
    if err:
        return err
    cur = con.execute(
        "INSERT INTO milestones(name,date,project_id,bnder_milestone_id,"
        "bnder_project_id) VALUES(?,?,?,?,?)",
        (name, date, pid, bnder_id, bnder_project if bnder_id else None))
    con.commit()
    return 200, {"ok": True, "id": cur.lastrowid, "name": name,
                 "date": date, "project_id": pid,
                 "bnder_milestone_id": bnder_id}

def milestone_update(circle, milestone_id, fields, actor_id=None):
    parsed, err = _milestone_fields(fields)
    if err:
        return err
    name, date = parsed
    con = db(circle)
    row = con.execute("SELECT * FROM milestones WHERE id=?",
                      (milestone_id,)).fetchone()
    if row is None:
        return 404, {"error": "milestone not found"}
    proj = con.execute("SELECT * FROM projects WHERE id=?",
                       (row["project_id"],)).fetchone()
    bnder_project = (row["bnder_project_id"]
                     or (proj["bnder_project_id"] if proj else None)
                     or "default")
    if row["bnder_milestone_id"]:
        bnder_id, err = _bnder_milestone_write(
            circle, "PUT", bnder_project, row["bnder_milestone_id"],
            name, date)
    else:
        # Not in Bnder yet (seed): create there on first save.
        bnder_id, err = _bnder_milestone_write(
            circle, "POST", bnder_project, None, name, date)
    if err:
        return err
    con.execute(
        "UPDATE milestones SET name=?,date=?,bnder_milestone_id=?,"
        "bnder_project_id=? WHERE id=?",
        (name, date, bnder_id or row["bnder_milestone_id"],
         bnder_project if bnder_id else row["bnder_project_id"],
         milestone_id))
    con.commit()
    return 200, {"ok": True, "id": milestone_id, "name": name,
                 "date": date, "project_id": row["project_id"],
                 "bnder_milestone_id": bnder_id or row["bnder_milestone_id"]}

def _fetch_milestones(circle, project):
    """Milestone list for one Bnder project, or None when it could
    not be read (then local linked rows are left alone)."""
    guild = CIRCLE_IDS[circle]
    items, after = [], None
    while True:
        qs = "?limit=100" + (f"&after_cursor={after}" if after else "")
        code, data = members_mod._bnder_request(
            circle, "GET",
            f"/consumer/v1/guilds/{guild}/projects/{project['id']}/milestones{qs}")
        if code != 200 or not isinstance(data, dict):
            return None
        batch = data.get("milestones") or []
        items.extend(batch)
        after = data.get("next_cursor")
        if not after or not batch:
            break
    return items

def _apply_milestones(con, project, items, before):
    """Apply fetched milestones. `before` is the pre-fetch snapshot
    ({bnder_milestone_id: (id, name, date)}, {local ids}): a row
    created, edited or deleted locally while the fetch was in
    flight is newer than the fetched copy and is left alone."""
    snap, snap_ids = before
    seen = set()
    for m in items:
        mid = str(m.get("id") or "")
        if not mid:
            continue
        seen.add(mid)
        date = _iso_to_jst_date(m.get("due_date"))
        row = con.execute(
            "SELECT id,name,date FROM milestones WHERE bnder_milestone_id=?",
            (mid,)).fetchone()
        if row and (mid not in snap
                    or snap[mid] != (row["id"], row["name"], row["date"])):
            continue  # created/edited locally during the fetch
        if not row and mid in snap:
            continue  # deleted locally during the fetch
        if row:
            con.execute(
                "UPDATE milestones SET name=?,date=?,bnder_project_id=?"
                " WHERE id=?",
                (m.get("name") or "", date, str(project["id"]), row["id"]))
        else:
            pid = "bnder-" + str(project["id"])
            con.execute(
                "INSERT OR IGNORE INTO projects(id,name,kind,purpose,"
                "deadline,bnder_project_id) VALUES(?,?,?,?,?,?)",
                (pid, "Bnder: " + str(project.get("name") or project["id"]),
                 "normal", "Bnderから同期したタスク", None,
                 str(project["id"])))
            con.execute(
                "INSERT INTO milestones(name,date,project_id,"
                "bnder_milestone_id,bnder_project_id) VALUES(?,?,?,?,?)",
                (m.get("name") or "", date, pid, mid, str(project["id"])))
    for r in con.execute(
            "SELECT id,bnder_milestone_id,name,date FROM milestones"
            " WHERE bnder_milestone_id IS NOT NULL AND bnder_project_id=?",
            (str(project["id"]),)):
        if r["bnder_milestone_id"] in seen:
            continue
        # Only sweep rows that already existed, unchanged, before
        # the fetch: one created locally during it is not "vanished".
        if snap.get(r["bnder_milestone_id"]) == (r["id"], r["name"],
                                                 r["date"]):
            con.execute("DELETE FROM milestones WHERE id=?", (r["id"],))
    return len(seen)

def bnder_pull(circle):
    """Bnder -> dashboard. Fetches every project + task and upserts.
    Tasks that vanished from Bnder are marked deleted, not silently kept."""
    guild = CIRCLE_IDS[circle]
    if not members_mod.bnder_api_key(circle):
        return {"status": "not_configured",
                "detail": f"BNDER_API_KEYS に {guild} のキーが未設定。"}
    code, data = members_mod._bnder_request(circle, "GET",
                                 f"/consumer/v1/guilds/{guild}/projects")
    if code != 200 or not isinstance(data, dict):
        return {"status": "error", "detail": f"projects HTTP {code}"}
    names = _member_name_by_id(circle)
    con = db(circle)
    # Snapshot local state before fetching (the fetch takes
    # seconds, and the board is already usable behind it): a
    # ticket created, edited or deleted locally while the fetch
    # is in flight is newer than the fetched copy, so the apply
    # phase below must not overwrite, resurrect, duplicate or
    # sweep it away as "vanished".
    def _snap(row):
        return (row["id"], row["title"], row["start_date"],
                row["end_date"], row["status"], row["description"],
                row["project_id"], row["parent_id"], row["section_id"],
                row["synced_at"])
    before = {r["bnder_task_id"]: _snap(r) for r in con.execute(
        "SELECT * FROM tickets WHERE bnder_task_id IS NOT NULL")}
    ms_before = ({r["bnder_milestone_id"]:
                  (r["id"], r["name"], r["date"])
                  for r in con.execute(
                      "SELECT id,name,date,bnder_milestone_id"
                      " FROM milestones"
                      " WHERE bnder_milestone_id IS NOT NULL")},
                 {r["id"] for r in con.execute("SELECT id FROM milestones")})
    fetched = []
    for project in data.get("projects") or []:
        if project.get("in_bin"):
            continue
        tasks, after = [], None
        while True:
            qs = "?limit=100" + (f"&after_task_id={after}" if after else "")
            code, tdata = members_mod._bnder_request(
                circle, "GET",
                f"/consumer/v1/guilds/{guild}/projects/{project['id']}/tasks{qs}")
            if code != 200 or not isinstance(tdata, dict):
                return {"status": "error",
                        "detail": f"tasks HTTP {code} project={project['id']}"}
            batch = tdata.get("tasks") or []
            tasks.extend(batch)
            if len(batch) < 100:
                break
            after = batch[-1]["id"]
        fetched.append((project, tasks,
                        _fetch_milestones(circle, project)))
    # Apply under the write lock: a local save either committed
    # before this point (the snapshot check sees it and skips
    # that ticket) or waits for the commit and then applies on
    # top of the synced state. It can never interleave.
    con.execute("BEGIN IMMEDIATE")
    try:
        seen, created, linked, updated, skipped = set(), 0, 0, 0, 0
        for project, tasks, milestones in fetched:
            for task in tasks:
                btid = str(task["id"])
                seen.add(btid)
                row = con.execute(
                    "SELECT * FROM tickets WHERE bnder_task_id=?",
                    (btid,)).fetchone()
                if row is not None and (btid not in before
                                        or before[btid] != _snap(row)):
                    skipped += 1  # created/edited locally mid-fetch
                    continue
                if row is None and btid in before:
                    skipped += 1  # deleted locally mid-fetch
                    continue
                _tid, was_created, was_linked = _apply_bnder_task(
                    con, circle, task, project, names)
                created += int(was_created)
                linked += int(was_linked)
                updated += int(not was_created and not was_linked)
            if milestones is not None:
                _apply_milestones(con, project, milestones, ms_before)
        vanished = 0
        for r in con.execute(
                "SELECT * FROM tickets WHERE bnder_task_id IS NOT NULL"
                " AND status!='deleted'"):
            if r["bnder_task_id"] in seen:
                continue
            # Only sweep rows that already existed, unchanged,
            # before the fetch.
            if before.get(r["bnder_task_id"]) != _snap(r):
                continue
            con.execute("UPDATE tickets SET status='deleted' WHERE id=?",
                        (r["id"],))
            con.execute("UPDATE tickets SET parent_id=NULL WHERE parent_id=?",
                        (r["id"],))
            vanished += 1
        detail = {"bnder_tasks": len(seen), "created": created,
                  "linked": linked, "updated": updated,
                  "vanished": vanished, "skipped_local_newer": skipped,
                  "waiting_completed": discussions_mod.reconcile_waiting(con)}
        con.execute("INSERT INTO sync_runs(started,kind,status,detail)"
                    " VALUES(datetime('now'),'bnder_pull','ok',?)",
                    (json.dumps(detail),))
        con.commit()
    except Exception:
        con.rollback()
        raise
    return {"status": "ok", **detail}

def bnder_sync(circle):
    """Backward-compatible entry: now a real pull sync."""
    return bnder_pull(circle)

def refresh_all(circle, force=False):
    """Everything the fast dashboard deferred, in one background
    call: Bnder pull (throttled to once a minute unless forced),
    Discord roster/roles/owner, discussion threads and forum
    tags, bot flags via the roster. Each piece keeps its own
    cache TTL and negative cache, so a call with everything
    fresh is cheap."""
    out = {"bnder_sync": maybe_pull(circle, max_age=0 if force else 60)}
    for fn in (lambda: members_mod.discord_guild_members(circle),
               lambda: members_mod.bnder_members(circle),
               lambda: discussions_mod.refresh_discussion_threads(circle),
               lambda: discussions_mod.discussion_forum_payload(circle),
               lambda: discussions_mod.guild_role_names(circle),
               lambda: discussions_mod.guild_role_list(circle),
               lambda: discussions_mod.guild_owner_id(circle),
               lambda: members_mod.member_roster(circle),
               lambda: discussions_mod.refresh_invite(circle)):
        try:
            fn()
        except Exception:
            pass
    out["status"] = "ok"
    return out

def _last_pull_age(con):
    row = con.execute(
        "SELECT started FROM sync_runs WHERE kind='bnder_pull' AND status='ok'"
        " ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    try:
        started = datetime.fromisoformat(row["started"]).replace(
            tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - started).total_seconds()
    except ValueError:
        return None

def maybe_pull(circle, max_age=300):
    """Dashboard loads pull from Bnder at most every max_age seconds."""
    if not members_mod.bnder_api_key(circle):
        return {"status": "not_configured"}
    age = _last_pull_age(db(circle))
    if age is not None and age < max_age:
        return {"status": "cached", "age_seconds": int(age)}
    return bnder_pull(circle)

__all__ = ['INDEX_BY_STATUS', 'JST', 'STATUS_BY_INDEX', '_apply_bnder_task', '_apply_milestones', '_bnder_milestone_write', '_date_to_iso', '_fetch_milestones', '_iso_to_jst_date', '_last_pull_age', '_member_name_by_id', '_milestone_fields', '_norm_title', 'bnder_pull', 'bnder_sync', 'maybe_pull', 'milestone_create', 'milestone_update', 'refresh_all']
