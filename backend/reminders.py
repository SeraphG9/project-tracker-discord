"""DM reminders: due-item extraction, payloads, sending."""
from core import *
import bnder as bnder_mod
import dashboard as dashboard_mod
import discussions as discussions_mod
import members as members_mod
import auth as auth_mod

def dm_reminders_enabled(circle):
    """Per-server switch (app_settings dm_reminders: '0' = off).
    Unset = on, as asked for; an admin turns it off in 管理者設定."""
    return _setting(circle, "dm_reminders") != "0"

def dm_reminder_setting_payload(circle):
    return {"enabled": dm_reminders_enabled(circle)}

def set_dm_reminder_setting(circle, fields, actor=None):
    enabled = fields.get("enabled")
    if not isinstance(enabled, bool):
        return 400, {"error": "enabled must be true or false"}
    _set_setting(circle, "dm_reminders", "1" if enabled else "0", actor)
    return 200, {"ok": True, "enabled": enabled}

def _frontend_url(circle, hash_part):
    base = os.environ.get(
        "FRONTEND_URL",
        "https://example.github.io/project-tracker/").strip()
    if not base.endswith("/"):
        base += "/"
    return f"{base}?circle={CIRCLE_IDS[circle]}#{hash_part}"

def _dm_button_label(prefix, title):
    label = f"{prefix}: {title}"
    return label if len(label) <= 80 else label[:79] + "…"

def _dm_components(circle, items):
    """One launch button per item, one per row (Discord allows
    5 rows). Component buttons, not link buttons: pressing one
    sends an interaction, the endpoint answers LAUNCH_ACTIVITY,
    and the Activity opens on that ticket / 担当依頼中 page.
    No browser URL is exposed or rewriteable. A deadline item
    also carries 「3日延ばす」「1週間延ばす」 in the same row:
    pressing one extends that ticket's deadline (assignee
    only; enforced on the origin)."""
    rows = []
    for i, it in enumerate(items[:5]):
        comps = [{
            "type": 2, "style": 1, "label": it["button_label"],
            "custom_id": "launch-project-tracker:%s:%s:%d" % (
                CIRCLE_IDS[circle], it["dest"], i)}]
        kinds = {it["kind"]} | {k for k, _ in it.get("also") or []}
        if "deadline" in kinds and it.get("ticket_id"):
            for days, label in ((3, "3日延ばす"), (7, "1週間延ばす")):
                comps.append({
                    "type": 2, "style": 2, "label": label,
                    "custom_id": "extend-deadline:%s:%d:%d" % (
                        CIRCLE_IDS[circle], it["ticket_id"], days)})
        rows.append({"type": 1, "components": comps})
    return rows

def _record_launch_destination(discord_id, circle, items, now=None,
                               source="dm"):
    """Pending destinations for the DM just sent: every item's
    destination, in DM order (2026-12-29: collapsing several
    items to "board" lost the ticket the button pointed at, so
    the frontend now gets the full list and lets the person
    pick when Discord did not hand over which button was
    pressed). Replaced by the next DM to that person; a button
    press recorded at press time (see discord_interactions)
    replaces it with that button's single destination."""
    dests = []
    for it in items:
        if it["dest"] not in dests:
            dests.append(it["dest"])
    con = _identity_db()
    con.execute(
        "INSERT INTO launch_destinations(discord_id,circle,dest,"
        "created_at,source) VALUES(?,?,?,?,?) "
        "ON CONFLICT(discord_id) DO "
        "UPDATE SET circle=excluded.circle,dest=excluded.dest,"
        "created_at=excluded.created_at,source=excluded.source",
        (str(discord_id), circle, json.dumps(dests),
         int(now or time.time()), source))
    con.commit()
    con.close()

def record_pressed_destination(discord_id, guild_id, dest, now=None):
    """A launch button was pressed: record exactly that
    button's destination for the pressing person, so the
    Activity lands on it even when Discord does not propagate
    the custom_id into the launch URL and the DM is old or
    listed several items. Returns True when recorded.

    The pinned server button carries no destination of its
    own (dest "board"/empty). That press is the second half
    of the mobile share-link route -- guidance tap, pinned
    message, Launch button -- and the interaction is the
    first moment the pressing person is known, so a fresh
    share-link click for this circle is bound to that person
    here and consumed, instead of leaving the destination
    floating per-circle for whichever screen asks first
    (2026-12-30 user instruction: the linked ticket/comment
    must simply be open when the screen opens). With no
    fresh click, nothing is recorded: a plain board press
    must not overwrite a pending DM destination."""
    circle = resolve_circle(str(guild_id or ""))
    uid = canonical_id(discord_id or "")
    if not circle or not uid:
        return False
    if dest in (None, "", "board"):
        click = latest_launch_link_click(
            CIRCLE_IDS[circle], now=now, consume=True)
        if not click:
            return False
        dest = click["dest"]
    if not re.match(
            r"^(waiting|timeline|board"
            r"|ticket:\d+(?::comment:\d+)?"
            r"|page:(?:team|mine|files|admin)"
            r"-(?:board|waiting|timeline|work|people"
            r"|decisions))$", dest or ""):
        return False
    _record_launch_destination(uid, circle, [{"dest": dest}], now,
                               source="press")
    return True

_DEST_RE = re.compile(
    r"^(waiting|timeline|board"
    r"|ticket:\d+(?::comment:\d+)?"
    r"|page:(?:team|mine|files|admin)"
    r"-(?:board|waiting|timeline|work|people"
    r"|decisions))$")

def make_launch_link_token(guild_id, dest):
    """Signed token for a shareable ticket/page link. The link
    itself is the public page (circle + hash + this token):
    opening it records the click server-side, then redirects
    into the Activity, so an already-open screen can navigate
    to the destination (a raw activities link cannot: Discord
    only focuses the existing frame and tells nobody)."""
    circle = resolve_circle(str(guild_id or ""))
    if not circle or not _DEST_RE.match(dest or ""):
        return None
    return auth_mod.sign_payload(
        {"guild_id": CIRCLE_IDS[circle], "dest": dest,
         "exp": int(time.time()) + 180 * 86400},
        typ="launch-link")

def record_launch_link_click(token, now=None):
    payload = auth_mod.verify_payload(token or "", typ="launch-link")
    if not payload:
        return False
    circle = resolve_circle(str(payload.get("guild_id") or ""))
    dest = payload.get("dest") or ""
    if not circle or not _DEST_RE.match(dest):
        return False
    con = _identity_db()
    con.execute(
        "INSERT INTO launch_link_clicks(circle,dest,created_at) "
        "VALUES(?,?,?) ON CONFLICT(circle) DO UPDATE SET "
        "dest=excluded.dest,created_at=excluded.created_at",
        (circle, dest, int(now or time.time())))
    con.commit()
    con.close()
    return True

# Guidance tap -> Discord app -> pinned message -> Launch
# button -> Activity load takes a while for someone not used
# to it; two minutes lost the destination on the way
# (2026-12-30). Ten minutes, but the click is consumed by
# whoever applies/binds it first, so it cannot keep
# hijacking later launches.
LINK_CLICK_TTL = 600

def latest_launch_link_click(guild_id, now=None, consume=False):
    """Latest share-link click for a circle, only while fresh:
    an open screen applies it solely when it regains focus
    right after the click (the redirect focuses it), so other
    members looking at the same circle are not hijacked.
    consume=True deletes it as it is handed out: one click,
    one landing."""
    circle = resolve_circle(str(guild_id or ""))
    if not circle:
        return None
    con = _identity_db()
    row = con.execute(
        "SELECT dest,created_at FROM launch_link_clicks "
        "WHERE circle=?", (circle,)).fetchone()
    if row is None:
        con.close()
        return None
    created = int(row["created_at"] or 0)
    if int(now or time.time()) - created > LINK_CLICK_TTL:
        con.close()
        return None
    if consume:
        con.execute("DELETE FROM launch_link_clicks "
                    "WHERE circle=? AND created_at=?",
                    (circle, created))
        con.commit()
    con.close()
    return {"guild_id": CIRCLE_IDS[circle], "dest": row["dest"],
            "created_at": created, "source": "link"}

# A reminder button may be pressed long after the DM arrived;
# 7 days lost late presses (2026-12-29 user report).
LAUNCH_DESTINATION_TTL = 30 * 86400

def consume_launch_destination(discord_id, apply):
    """Pending DM destination for a person. apply=True only for
    a launch from a DM context with no destination in the
    launch custom_id; a launch that already knows its
    destination just clears the pending one so it cannot
    hijack a later launch.

    Applying does NOT delete the record (2026-12-30 user
    report): the same DM button pressed again after closing
    the Activity must open the same ticket again, and Discord
    still does not hand over the custom_id, so a deleted
    record left the second press with no circle and no ticket.
    The record is replaced by the next DM / recorded press and
    expires after LAUNCH_DESTINATION_TTL."""
    uid = canonical_id(discord_id or "")
    if not uid:
        return None
    con = _identity_db()
    row = con.execute(
        "SELECT circle,dest,created_at,source "
        "FROM launch_destinations"
        " WHERE discord_id=?", (uid,)).fetchone()
    expired = row is not None and (
        int(time.time()) - int(row["created_at"] or 0)
        > LAUNCH_DESTINATION_TTL or row["circle"] not in CIRCLES)
    if row is not None and (not apply or expired):
        con.execute("DELETE FROM launch_destinations"
                    " WHERE discord_id=?", (uid,))
        con.commit()
    con.close()
    if not apply or row is None or expired:
        return None
    # dest holds a JSON list of destinations (DM order); rows
    # written before 2026-12-29 hold one plain destination.
    try:
        dests = json.loads(row["dest"] or "[]")
        if not isinstance(dests, list):
            dests = [row["dest"]]
    except ValueError:
        dests = [row["dest"]]
    dests = [d for d in dests
             if re.match(
                 r"^(waiting|timeline|board"
                 r"|ticket:\d+(?::comment:\d+)?"
                 r"|page:(?:team|mine|files|admin)"
                 r"-(?:board|waiting|timeline|work|people"
                 r"|decisions))$", str(d or ""))]
    if not dests:
        dests = ["board"]
    return {"guild_id": CIRCLE_IDS[row["circle"]],
            "dest": dests[0], "dests": dests,
            "created_at": int(row["created_at"] or 0),
            "source": row["source"] or "dm"}

def resolve_launch_candidates(discord_id):
    """Destinations an old DM button could mean, rebuilt from
    this person's own reminder history across every circle.

    Discord does not hand the pressed button's custom_id to the
    Activity, and the pending destination recorded at DM send
    time has expired or been replaced by a newer DM, so a
    button in an older DM arrived with no circle and
    no ticket at all (2026-12-29 user report, build
    202612290910: 「サークルを指定してください」 dead end).
    The dm_reminders log still knows what was sent to this
    person, so offer those items (newest first) plus their
    open assigned tickets as pickable choices. Only the
    person's own items are returned."""
    ids = linked_account_ids(discord_id or "")
    if not ids:
        return {"choices": [], "circles": dashboard_mod.circles_payload()["circles"]}
    marks = ",".join("?" * len(ids))
    choices, fallback, seen = [], [], set()
    circles = [LOCKED_CIRCLE] if LOCKED_CIRCLE else list(CIRCLES)
    for circle in circles:
        con = db(circle)
        try:
            sent = rows(con,
                "SELECT kind,ref,MAX(sent_at) AS last FROM dm_reminders"
                f" WHERE discord_id IN ({marks}) AND ok=1"
                " GROUP BY kind,ref ORDER BY last DESC LIMIT 30",
                tuple(ids))
            for r in sent:
                kind, ref = r["kind"], str(r["ref"] or "")
                dest, title = None, ""
                m = re.match(r"^(\d+)(?::|$)", ref)
                if kind == "waiting" and m:
                    w = con.execute(
                        "SELECT title FROM reminders WHERE id=?",
                        (int(m.group(1)),)).fetchone()
                    dest = "waiting"
                    title = w["title"] if w else ""
                elif kind == "milestone":
                    dest = "timeline"
                    if m:
                        ms = con.execute(
                            "SELECT name FROM milestones WHERE id=?",
                            (int(m.group(1)),)).fetchone()
                        title = ms["name"] if ms else ""
                elif m:
                    # pending / deadline / assigned / comment refs
                    # all start with the ticket id.
                    t = con.execute(
                        "SELECT title,status FROM tickets WHERE id=?",
                        (int(m.group(1)),)).fetchone()
                    if not t or t["status"] in ("done", "deleted"):
                        continue
                    dest = "ticket:" + m.group(1)
                    title = t["title"]
                if not dest:
                    continue
                key = (circle, dest)
                if key in seen:
                    continue
                seen.add(key)
                choices.append({
                    "guild_id": CIRCLE_IDS[circle],
                    "circle_name": CIRCLES[circle].get("name") or circle,
                    "circle_name_en": CIRCLES[circle].get("name_en") or "",
                    "dest": dest, "title": title,
                    "sent_at": int(r["last"] or 0)})
            # Fallback: open tickets assigned to this person, in
            # case the reminder log has nothing (e.g. the DM was
            # sent before logging existed).
            for t in rows(con,
                    "SELECT DISTINCT t.id,t.title FROM assignments a"
                    " JOIN tickets t ON t.id=a.ticket_id"
                    f" WHERE a.discord_id IN ({marks})"
                    " AND t.status NOT IN ('done','deleted')"
                    " ORDER BY t.end_date IS NULL, t.end_date LIMIT 20",
                    tuple(ids)):
                key = (circle, "ticket:" + str(t["id"]))
                if key in seen:
                    continue
                seen.add(key)
                fallback.append({
                    "guild_id": CIRCLE_IDS[circle],
                    "circle_name": CIRCLES[circle].get("name") or circle,
                    "circle_name_en": CIRCLES[circle].get("name_en") or "",
                    "dest": key[1], "title": t["title"],
                    "sent_at": 0})
        finally:
            con.close()
    if not choices:
        choices = fallback
    choices.sort(key=lambda c: -c["sent_at"])
    return {"choices": choices[:20],
            "circles": dashboard_mod.circles_payload()["circles"]}

def _dm_last_attempt(con, kind, ref, discord_id):
    row = con.execute(
        "SELECT MAX(sent_at) FROM dm_reminders"
        " WHERE kind=? AND ref=? AND discord_id=?",
        (kind, str(ref), str(discord_id))).fetchone()
    return row[0] if row else None

def _dm_attempts(con, kind, ref, discord_id):
    row = con.execute(
        "SELECT COUNT(*) FROM dm_reminders"
        " WHERE kind=? AND ref=? AND discord_id=?",
        (kind, str(ref), str(discord_id))).fetchone()
    return row[0] if row else 0

def _dm_due_items(circle, now=None):
    """Items due a DM now, grouped by person (canonical ID).
    Returns {discord_id: [item, ...]}; item: kind/ref/title/line.
    Pure selection -- sending and logging are separate, so a dry
    run shows exactly who would get what."""
    now = int(now or time.time())
    today = datetime.fromtimestamp(now, bnder_mod.JST).date()
    con = db(circle)
    links = identity_links()
    by_person = {}

    def add(kind, ref, discord_id, line, button_label, dest,
            merge_line=None, ticket_id=None):
        uid = canonical_id(discord_id, links)
        if not uid:
            return
        items = by_person.setdefault(uid, [])
        # One line per person per ticket: assignment-pending and
        # a deadline for the same ticket are the same nag, so
        # they merge into one line (both kinds are still logged,
        # keeping each cadence). Without this the same ticket
        # appeared twice in one DM.
        for it in items:
            if it["dest"] == dest and it["kind"] != kind and \
                    {it["kind"], kind} <= {"pending", "deadline"}:
                if merge_line:
                    it["line"] = merge_line
                if ticket_id:
                    it["ticket_id"] = ticket_id
                it.setdefault("also", []).append((kind, str(ref)))
                return
        items.append(
            {"kind": kind, "ref": str(ref), "line": line,
             "button_label": button_label, "dest": dest,
             "ticket_id": ticket_id})

    if circle not in discussions_mod.DM_REMINDER_NO_WAITING:
        # 担当依頼中: asked, no answer yet, no ticket. 14 days
        # from when the item arose, then every 14 days.
        for w in rows(con, "SELECT * FROM reminders WHERE done=0"
                           " AND state IN (?,?) AND discord_id IS NOT NULL"
                           " AND discord_id!=''", discussions_mod.WAITING_STATES):
            uid = canonical_id(w["discord_id"], links)
            if _dm_attempts(con, "waiting", w["id"], uid) \
                    >= discussions_mod.DM_AUTO_MAX_ATTEMPTS:
                continue
            since = w.get("created_at") or now
            last = _dm_last_attempt(con, "waiting", w["id"], uid)
            if last:
                if now - last < discussions_mod.DM_PENDING_EVERY_DAYS * 86400:
                    continue
            elif now - since < discussions_mod.DM_PENDING_AFTER_DAYS * 86400:
                continue
            add("waiting", w["id"], uid,
                f"・担当のお願いへの返事待ち: {w['title']}",
                _dm_button_label("担当依頼中を開く", w["title"]),
                "waiting")
        # Assignment-pending on a ticket: agreement not yet given.
        for a in rows(con,
                      "SELECT a.*,t.title,t.end_date FROM assignments a"
                      " JOIN tickets t ON t.id=a.ticket_id"
                      " WHERE a.agreement!='agreed'"
                      " AND a.discord_id IS NOT NULL AND a.discord_id!=''"
                      " AND t.status NOT IN ('done','deleted')"):
            uid = canonical_id(a["discord_id"], links)
            ref = f"{a['ticket_id']}:{uid}"
            if _dm_attempts(con, "pending", ref, uid) \
                    >= discussions_mod.DM_AUTO_MAX_ATTEMPTS:
                continue
            since = a.get("assigned_at") or now
            last = _dm_last_attempt(con, "pending", ref, uid)
            if last:
                if now - last < discussions_mod.DM_PENDING_EVERY_DAYS * 86400:
                    continue
            elif now - since < discussions_mod.DM_PENDING_AFTER_DAYS * 86400:
                continue
            due = f"（期限 {a['end_date']}）" if a.get("end_date") else ""
            add("pending", ref, uid,
                f"・担当のお願いへの返事待ち: {a['title']}{due}",
                _dm_button_label("チケットを開く", a["title"]),
                "ticket:" + str(a["ticket_id"]))
    # Deadlines Bnder cannot see: sub assignees (app-only), and
    # the main assignee of a ticket not yet in Bnder. A linked
    # ticket's main assignee is Bnder's job -- not sent here --
    # unless Bnder is not introduced for this server at all, in
    # which case every assignee's deadline is covered here.
    for a in rows(con,
                  "SELECT a.*,t.title,t.end_date,t.bnder_task_id"
                  " FROM assignments a JOIN tickets t ON t.id=a.ticket_id"
                  " WHERE a.discord_id IS NOT NULL AND a.discord_id!=''"
                  " AND t.status NOT IN ('done','deleted')"
                  " AND t.end_date IS NOT NULL AND t.end_date!=''"):
        role = a.get("role") or "main"
        if members_mod.bnder_configured(circle) and role == "main" \
                and a.get("bnder_task_id"):
            continue
        try:
            end = datetime.strptime(a["end_date"], "%Y-%m-%d").date()
        except ValueError:
            continue
        days = (end - today).days
        if days > 1 or days < -discussions_mod.DM_OVERDUE_MAX_DAYS:
            continue
        uid = canonical_id(a["discord_id"], links)
        ref = f"{a['ticket_id']}:{uid}"
        last = _dm_last_attempt(con, "deadline", ref, uid)
        if last:
            last_day = datetime.fromtimestamp(last, bnder_mod.JST).date()
            if last_day >= today:
                continue
            if days < 0 and (today - last_day).days < discussions_mod.DM_OVERDUE_EVERY_DAYS:
                continue
        when = ("明日が期限" if days == 1 else
                "今日が期限" if days == 0 else
                f"期限を{-days}日過ぎています")
        role_label = "副担当" if role == "sub" else "主担当"
        add("deadline", ref, uid,
            f"・{when}（{a['end_date']}、{role_label}）: {a['title']}",
            _dm_button_label("チケットを開く", a["title"]),
            "ticket:" + str(a["ticket_id"]),
            merge_line=f"・{when}（{a['end_date']}、{role_label}）で、"
                       f"担当のお願いへの返事待ち: {a['title']}",
            ticket_id=a["ticket_id"])
    if not members_mod.bnder_configured(circle):
        # Milestones are Bnder's share (6 hours before, to the
        # project manager, when undone tasks remain). With no
        # Bnder, the daily run covers the day before and the day
        # itself; the representative stands in for the project
        # manager, else the undone tickets' main assignees.
        rep = members_mod.representative_payload(circle) or {}
        for m in rows(con,
                      "SELECT m.*,p.name AS project_name FROM milestones m"
                      " LEFT JOIN projects p ON p.id=m.project_id"
                      " WHERE m.date IS NOT NULL AND m.date!=''"):
            try:
                mdate = datetime.strptime(m["date"], "%Y-%m-%d").date()
            except ValueError:
                continue
            days = (mdate - today).days
            if days not in (0, 1):
                continue
            undone = rows(con,
                          "SELECT id FROM tickets WHERE project_id=?"
                          " AND status NOT IN ('done','deleted')",
                          (m["project_id"],))
            if not undone:
                continue
            if rep.get("discord_id"):
                recipients = [rep["discord_id"]]
            else:
                recipients = [a["discord_id"] for a in rows(
                    con,
                    "SELECT a.discord_id FROM assignments a"
                    " JOIN tickets t ON t.id=a.ticket_id"
                    " WHERE t.project_id=?"
                    " AND t.status NOT IN ('done','deleted')"
                    " AND COALESCE(a.role,'main')='main'"
                    " AND a.discord_id IS NOT NULL AND a.discord_id!=''",
                    (m["project_id"],))]
            when = "明日がマイルストーン" if days == 1 else "今日がマイルストーン"
            proj = f"、{m['project_name']}" if m.get("project_name") else ""
            for uid in dict.fromkeys(
                    canonical_id(r, links) for r in recipients):
                if not uid:
                    continue
                ref = f"{m['id']}:{m['date']}"
                last = _dm_last_attempt(con, "milestone", ref, uid)
                if last and datetime.fromtimestamp(last, bnder_mod.JST).date() >= today:
                    continue
                add("milestone", ref, uid,
                    f"・{when}（{m['date']}{proj}）: {m['name']}",
                    _dm_button_label("タイムラインを開く", m["name"]),
                    "timeline")
    return by_person

def _dm_message(circle, items, part=None):
    name = CIRCLES[circle].get("name") or circle
    kinds = {it["kind"] for it in items}
    notice = kinds <= {"assigned", "comment", "milestone"}
    head = (f"Project Tracker（{name}）からの"
            f"{'お知らせ' if notice else 'リマインド'}です。")
    if part:
        head += f"（{part}）"
    lines = [head]
    # The "only what Task Manager cannot cover" line is only
    # true where Bnder is introduced; without Bnder this app
    # covers that share too, so the line goes away entirely
    # (2026-12-28 user instruction).
    if members_mod.bnder_configured(circle):
        lines.append("Task Managerでまかなえない分だけをお知らせしています。")
    lines += ["下のボタンからActivityで開けます。", ""]
    lines += [it["line"] for it in items]
    if kinds & {"waiting", "pending", "deadline", "assigned"}:
        lines += ["",
                  "担当のお願いは、引き受けられない場合もその旨を"
                  "返してもらえると助かります。期限の調整の相談も歓迎です。"
                  "体調や生活を優先してください。"]
    else:
        lines += ["", "体調や生活を優先してください。"]
    return "\n".join(lines)[:1900]

def _dm_payloads(circle, items):
    """(content, components) per DM message: 5 launch buttons
    fit one message, so only a longer list is chunked."""
    chunks = [items[i:i + 5] for i in range(0, len(items), 5)] or [[]]
    return [(_dm_message(circle, chunk,
                          f"{n + 1}/{len(chunks)}"
                          if len(chunks) > 1 else None),
             _dm_components(circle, chunk))
            for n, chunk in enumerate(chunks)]

def send_dm(discord_id, content, components=None):
    """One DM as the Project Tracker bot. Returns (ok, detail).
    A closed DM (403) is a normal outcome, not an error to retry
    daily; the caller logs the attempt either way."""
    if not os.environ.get("DISCORD_BOT_TOKEN", "").strip():
        return False, "DISCORD_BOT_TOKEN not set"
    code, chan = discussions_mod._discord_bot_post(
        "/users/@me/channels", {"recipient_id": str(discord_id)})
    if code not in (200, 201) or not isinstance(chan, dict) \
            or not chan.get("id"):
        return False, f"open DM failed: HTTP {code}"
    payload = {"content": content,
               "allowed_mentions": {"parse": []}}
    if components:
        payload["components"] = components
    code, msg = discussions_mod._discord_bot_post(
        f"/channels/{chan['id']}/messages", payload)
    if code not in (200, 201):
        detail = ""
        if isinstance(msg, dict):
            detail = str(msg.get("message") or "")
        return False, f"send DM failed: HTTP {code} {detail}".strip()
    return True, "sent"

def _log_dm(circle, items, discord_id, ok, detail, now=None):
    con = db(circle)
    now = int(now or time.time())
    for it in items:
        # A merged pending+deadline line logs both kinds, so
        # neither cadence re-fires early.
        for kind, ref in [(it["kind"], it["ref"])] + \
                list(it.get("also") or []):
            con.execute(
                "INSERT INTO dm_reminders(kind,ref,discord_id,sent_at,ok,detail)"
                " VALUES(?,?,?,?,?,?)",
                (kind, ref, str(discord_id), now,
                 1 if ok else 0, detail))
        if it["kind"] == "waiting":
            con.execute(
                "UPDATE reminders SET last_reminded_at=?,"
                "remind_count=COALESCE(remind_count,0)+1 WHERE id=?",
                (now, int(it["ref"])))
    con.commit()

def _send_dm_items(circle, discord_id, items, now=None):
    """Send one person's DM items now and log the attempt.
    Returns True when Discord accepted it. A closed DM is a
    normal outcome; the caller never fails its own operation
    because a notification could not be delivered."""
    ok, detail = True, "sent"
    for content, components in _dm_payloads(circle, items):
        sent, detail = send_dm(discord_id, content, components)
        if not sent:
            ok = False
            break
    if ok:
        _record_launch_destination(discord_id, circle, items, now)
    _log_dm(circle, items, discord_id, ok, detail, now)
    return ok

def notify_new_assignees(circle, tid, new_assignees, actor_id=None):
    """Bnder notifies at assignment time; where Bnder is not
    introduced, Project Tracker does. Only people newly put on
    the ticket, never the assigner themselves, and never for
    assignments that already existed (no retroactive DM when a
    server drops Bnder or this feature arrives). The 14-day
    assignment-pending reminder still counts from assignment."""
    if members_mod.bnder_configured(circle) or not new_assignees \
            or not dm_reminders_enabled(circle):
        return
    con = db(circle)
    row = con.execute("SELECT title,end_date FROM tickets WHERE id=?",
                      (tid,)).fetchone()
    if row is None:
        return
    actor = canonical_id(actor_id or "")
    for a in new_assignees:
        uid = canonical_id(a.get("discord_id") or "")
        if not uid or uid == actor:
            continue
        role_label = "副担当" if a.get("role") == "sub" else "主担当"
        due = f"、期限 {row['end_date']}" if row["end_date"] else ""
        _send_dm_items(circle, uid, [{
            "kind": "assigned",
            "ref": f"{tid}:{uid}:{a.get('assigned_at') or ''}",
            "line": f"・担当をお願いしています（{role_label}{due}）"
                    f": {row['title']}",
            "button_label": _dm_button_label("チケットを開く",
                                             row["title"]),
            "dest": "ticket:" + str(tid)}])

def notify_new_comment(circle, tid, comment_id, actor_id, actor_name,
                       recipients):
    """Bnder notifies assignees and previous commenters about a
    new comment; where Bnder is not introduced, Project Tracker
    does. The comment body is not copied into the DM."""
    if members_mod.bnder_configured(circle) or not dm_reminders_enabled(circle):
        return
    con = db(circle)
    row = con.execute("SELECT title FROM tickets WHERE id=?",
                      (tid,)).fetchone()
    if row is None:
        return
    actor = canonical_id(actor_id or "")
    by = f"（{actor_name}）" if actor_name else ""
    for uid in dict.fromkeys(canonical_id(r or "") for r in recipients):
        if not uid or uid == actor:
            continue
        _send_dm_items(circle, uid, [{
            "kind": "comment",
            "ref": f"{comment_id}:{uid}",
            "line": f"・コメントが付きました{by}: {row['title']}",
            "button_label": _dm_button_label("チケットを開く",
                                             row["title"]),
            "dest": "ticket:" + str(tid)}])

def run_dm_reminders(circle, dry_run=False, now=None):
    """Send every due DM for one circle (one DM per person).
    Called daily by deploy/dm-reminders.py on the server; the
    page itself never sends on load."""
    if not dm_reminders_enabled(circle):
        return {"circle": circle, "enabled": False, "people": 0,
                "items": 0, "sent": 0, "failed": 0, "detail": []}
    by_person = _dm_due_items(circle, now)
    result = {"circle": circle, "enabled": True,
              "people": len(by_person),
              "items": sum(len(v) for v in by_person.values()),
              "sent": 0, "failed": 0, "detail": []}
    for uid, items in sorted(by_person.items()):
        if dry_run:
            result["detail"].append(
                {"discord_id": uid, "items": len(items),
                 "message": "\n---\n".join(
                     c for c, _ in _dm_payloads(circle, items)),
                 "components": [comp for _, comp in
                                _dm_payloads(circle, items)]})
            continue
        ok, detail = True, "sent"
        for content, components in _dm_payloads(circle, items):
            sent, detail = send_dm(uid, content, components)
            if not sent:
                ok = False
                break
        if ok:
            _record_launch_destination(uid, circle, items, now)
        _log_dm(circle, items, uid, ok, detail, now)
        result["sent" if ok else "failed"] += 1
        result["detail"].append(
            {"discord_id": uid, "items": len(items),
             "ok": ok, "detail": detail})
    return result

def waiting_remind(circle, wid, actor_id=None):
    """Manual DM for one 担当依頼中 item, from its page row.
    Same switch and a 1-day guard as the automatic sends, so a
    row cannot be used to nag someone repeatedly."""
    if circle in discussions_mod.DM_REMINDER_NO_WAITING:
        return 404, {"error": "waiting item not found"}
    if not dm_reminders_enabled(circle):
        return 403, {"error": "dm_reminders_disabled",
                     "detail": "このサーバーではDMリマインドが無効になっています（管理者設定）。"}
    con = db(circle)
    row = con.execute(
        "SELECT * FROM reminders WHERE id=? AND done=0 AND state IN (?,?)",
        (wid, *discussions_mod.WAITING_STATES)).fetchone()
    if row is None:
        return 404, {"error": "waiting item not found"}
    w = dict(row)
    uid = canonical_id(w.get("discord_id") or "")
    if not uid:
        return 400, {"error": "no_discord_id",
                     "detail": "対象のDiscordアカウントが分からないため、DMを送れません。"}
    if actor_id and uid == canonical_id(actor_id):
        return 400, {"error": "self",
                     "detail": "自分宛ての項目にはDMを送りません。"}
    now = int(time.time())
    last = _dm_last_attempt(con, "waiting", wid, uid)
    if last and now - last < discussions_mod.DM_MANUAL_GUARD_SECONDS:
        when = datetime.fromtimestamp(last, bnder_mod.JST).strftime("%m/%d %H:%M")
        return 429, {"error": "already_reminded",
                     "detail": f"直近（{when}）にDMを送っています。"
                               "重ねて送らないよう、1日空けてください。"}
    items = [{"kind": "waiting", "ref": str(wid),
              "line": f"・担当のお願いへの返事待ち: {w['title']}",
              "button_label": _dm_button_label(
                  "担当依頼中を開く", w["title"]),
              "dest": "waiting"}]
    content, components = _dm_payloads(circle, items)[0]
    ok, detail = send_dm(uid, content, components)
    if ok:
        _record_launch_destination(uid, circle, items, now)
    _log_dm(circle, items, uid, ok, detail, now)
    if not ok:
        return 502, {"error": "dm_failed",
                     "detail": "DMを送れませんでした（相手がDMを受け付けていない可能性があります）。"}
    return 200, {"ok": True, "reminded_waiting_id": wid,
                 "last_reminded_at": now}

__all__ = ['LAUNCH_DESTINATION_TTL', '_dm_attempts', '_dm_button_label', '_dm_components', '_dm_due_items', '_dm_last_attempt', '_dm_message', '_dm_payloads', '_frontend_url', '_log_dm', '_record_launch_destination', '_send_dm_items', 'consume_launch_destination', 'latest_launch_link_click', 'make_launch_link_token', 'dm_reminder_setting_payload', 'dm_reminders_enabled', 'notify_new_assignees', 'notify_new_comment', 'record_launch_link_click', 'record_pressed_destination', 'resolve_launch_candidates', 'run_dm_reminders', 'send_dm', 'set_dm_reminder_setting', 'waiting_remind']
