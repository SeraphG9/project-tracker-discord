"""Dashboard payload assembly (fast first paint + background sync)."""
from core import *
import core
import auth as auth_mod
import bnder as bnder_mod
import discussions as discussions_mod
import drive as drive_mod
import members as members_mod
import reminders as reminders_mod

def _public_ticket(t, assignees, circle=None, names=None):
    """Enumeration only: no internal memos, no mechanical statuses.
    pending=True means assigned-but-not-agreed (担当依頼中).
    Assignees are shown as people, not accounts: a linked
    subaccount folds into its main account, and a ticket
    assigned to both accounts shows the person once (main role
    and agreement win)."""
    links = identity_links()
    if names is None and circle:
        names = bnder_mod._member_name_by_id(circle)
    names = names or {}
    people, order = {}, []
    for a in assignees:
        cid, cname = canonical_person(
            a.get("discord_id"), a.get("member"), links)
        key = cid or ("name:" + str(a.get("member") or ""))
        entry = {"member": names.get(cid) or cname or a.get("member"),
                 "discord_id": cid or None,
                 "role": a.get("role") or "main",
                 "pending": a.get("agreement") != "agreed"}
        cur = people.get(key)
        if cur is None:
            people[key] = entry
            order.append(key)
        else:
            if entry["role"] == "main":
                cur["role"] = "main"
            cur["pending"] = cur["pending"] and entry["pending"]
    return {
        "id": t["id"], "title": t["title"],
        "start_date": t["start_date"], "end_date": t["end_date"],
        "project_id": t["project_id"], "area": t["area"] or "",
        "deliverable": t["deliverable"] or "",
        "status": "todo" if t["status"] == "open" else t["status"],
        "bnder_task_id": t["bnder_task_id"],
        "parent_id": t.get("parent_id"),
        "section_id": t.get("section_id"),
        "description": t.get("description") or "",
        "assignees": [people[k] for k in order],
    }

def dashboard(circle, auth=None, fast=False):
    if fast:
        # No Bnder pull, no Discord fetches: DB + caches only.
        # The frontend renders this at once and refreshes behind
        # it via /api/refresh (refresh_all).
        core.DEFER_REFRESH = True
        try:
            return _dashboard_body(circle, auth, {"status": "deferred"})
        finally:
            core.DEFER_REFRESH = False
    sync = bnder_mod.maybe_pull(circle)
    return _dashboard_body(circle, auth, sync)

def _dashboard_body(circle, auth, sync):
    con = db(circle)
    discussions_mod.reconcile_waiting(con)
    tickets = rows(con, "SELECT * FROM tickets WHERE status!='deleted'"
                        " ORDER BY COALESCE(end_date,'9999'),id")
    assigns = rows(con, "SELECT * FROM assignments")
    by_ticket = {}
    for a in assigns: by_ticket.setdefault(a["ticket_id"], []).append(a)
    roster = members_mod.member_roster(circle)
    names = bnder_mod._member_name_by_id(circle)
    for e in roster:
        if e.get("discord_id"):
            names[str(e["discord_id"])] = e["name"]
    links = identity_links()
    def _waiting(w):
        wid, wname = canonical_person(
            w.get("discord_id"), w.get("member") or "", links)
        return {"id": w["id"], "title": w["title"],
                "member": (names.get(wid) or wname) if wid
                          else (w.get("member") or ""),
                "discord_id": wid or None,
                "last_reminded_at": w.get("last_reminded_at")}
    auth_info = auth_mod.auth_payload(auth, circle)
    return {
        "circle": CIRCLE_IDS[circle], "circle_slug": circle, "circle_name": CIRCLES[circle],
        "no_waiting": circle in discussions_mod.DM_REMINDER_NO_WAITING,
        "frontend_url": os.environ.get(
            "FRONTEND_URL",
            "https://example.github.io/project-tracker/"),
        "projects": [{"id": p["id"], "name": p["name"], "kind": p["kind"],
                      "purpose": p["purpose"] or "",
                      "deadline": p["deadline"],
                      "bnder_project_id": p.get("bnder_project_id")}
                     for p in rows(con, "SELECT * FROM projects")],
        "milestones": [{"id": m["id"], "name": m["name"], "date": m["date"],
                        "project_id": m["project_id"],
                        "bnder_milestone_id": m["bnder_milestone_id"]}
                       for m in rows(con, "SELECT * FROM milestones ORDER BY date")],
        "tickets": [_public_ticket(t, by_ticket.get(t["id"], []),
                                   circle, names) for t in tickets],
        # Reminders are the bot's job, not this page's. Only assignment-
        # pending items appear, as a board column, enumeration only.
        "waiting": [_waiting(w)
                    for w in rows(con, "SELECT * FROM reminders WHERE done=0"
                                       " AND state IN (?,?) ORDER BY id",
                                  discussions_mod.WAITING_STATES)],
        # チームで相談: the server's Discord threads, grouped by the
        # app-side state (open / resolved / rejected). The old seed
        # decisions table is kept in the DB but no longer displayed.
        "discussions": discussions_mod.discussion_payload(circle),
        "mention_names": discussions_mod.mention_names(circle),
        "discussion_forum": discussions_mod.discussion_forum_payload(circle),
        # Roles pickable as topic invitees (everyone/managed
        # excluded); names only, no member lists.
        "invite_roles": [
            {"id": r["id"], "name": r["name"]}
            for r in sorted(
                discussions_mod.guild_role_list(circle),
                key=lambda r: -int(r.get("position") or 0))
            if r["id"] != CIRCLE_IDS[circle] and not r.get("managed")],
        "discussion_forums": discussions_mod.discussion_forums(circle),
        "calendar_events": [{"id": e["id"], "title": e["title"],
                             "start_date": e["start_date"], "end_date": e["end_date"]}
                            for e in rows(con, "SELECT * FROM calendar_events"
                                               " ORDER BY start_date")],
        "members": [e["name"] for e in roster],
        "member_roster": roster,
        "bot_member_ids": sorted(members_mod.bot_member_ids(circle)),
        # Org chart: representative under the circle name, sections
        # each with its one leader; members carry section_id +
        # role-within-section on the roster entries.
        "representative": members_mod.representative_payload(circle),
        "sections": members_mod.sections_payload(circle),
        "locked_circle": CIRCLE_IDS[LOCKED_CIRCLE] if LOCKED_CIRCLE else None,
        # The member-role setting is admin-only, in the payload as
        # well as on screen: non-admins never receive it.
        **({"member_role_setting": discussions_mod.member_role_payload(circle),
            "role_import": discussions_mod.role_import_payload(circle),
            "drive_setting": drive_mod.drive_setting_payload(circle),
            "dm_reminder_setting": reminders_mod.dm_reminder_setting_payload(circle),
            "bnder_setting": {"configured": bool(members_mod.bnder_api_key(circle))},
            "identity_links": discussions_mod.identity_payload(circle),
            "invite_setting": discussions_mod.invite_setting_payload(circle)}
           if auth_info.get("is_admin") else {}),
        # Server invite link for the header copy box (members
        # only, like the rest of this payload). Cache/manual
        # only; refresh_invite runs on the background refresh.
        "invite_url": discussions_mod.invite_url(circle),
        "auth": auth_info,
        "files": drive_mod.files_payload(circle),
        "logo": drive_mod.logo_payload(circle),
        "bnder_sync": sync,
        "bnder_configured": bool(members_mod.bnder_api_key(circle)),
    }

def circles_payload(auth=None):
    """Circle list keyed by numeric guild ID, limited to the
    servers the logged-in person belongs to (all of them only
    when login is disabled, i.e. a local/no-Discord deployment)."""
    guilds = None
    if auth is not None:
        guilds = {str(g) for g in auth.get("guilds") or []}
        # A linked main account's servers count for the person;
        # the session only carries the logged-in account's list,
        # so also keep circles whose roster knows the person.
        person = canonical_id(auth.get("uid") or "")
        if person:
            for slug in CIRCLES:
                for e in members_mod.member_roster(slug):
                    if str(e.get("discord_id") or "") == person:
                        guilds.add(CIRCLE_IDS[slug])
                        break
    items = {CIRCLE_IDS[slug]: dict(info, slug=slug)
             for slug, info in CIRCLES.items()
             if guilds is None or CIRCLE_IDS[slug] in guilds}
    return {"circles": items,
            "locked": CIRCLE_IDS[LOCKED_CIRCLE] if LOCKED_CIRCLE else None}

__all__ = ['_dashboard_body', '_public_ticket', 'circles_payload', 'dashboard']
