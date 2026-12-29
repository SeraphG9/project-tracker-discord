"""Members, roles, org chart (sections / representative), roster."""
from core import *
import auth as auth_mod
import discussions as discussions_mod

def bnder_api_key(circle):
    """Bnder API keys are issued per Discord server (guild), so each
    server's key lives in its own DB (app_settings cfg_bnder_api_key,
    set by an admin in the admin settings tab; "" = explicitly
    unset). The legacy BNDER_API_KEYS env JSON map is only a
    fallback until _migrate_server_config has copied it in.
    The key never reaches the frontend."""
    cfg = _setting(circle, "cfg_bnder_api_key")
    if cfg is not None:
        return cfg.strip()
    raw = os.environ.get("BNDER_API_KEYS", "").strip()
    if not raw:
        return ""
    try:
        keys = json.loads(raw)
    except ValueError:
        return ""
    if not isinstance(keys, dict):
        return ""
    return str(keys.get(CIRCLE_IDS[circle]) or "").strip()

def bnder_configured(circle):
    """Whether Bnder is introduced for this server, as far as this
    app can tell: that server's API key is set. Without it there
    is no Task Manager notification to defer to, so Project
    Tracker covers Bnder's share itself (assignment, comment,
    deadline and milestone DMs; comments are kept locally)."""
    return bool(bnder_api_key(circle))

def _bnder_request(circle, method, path, body=None):
    """Bnder REST request with that server's API key.
    Returns (http_status, parsed_json_or_None). Auth: http bearer per
    official OpenAPI securitySchemes (Authorization: Bearer <api key>)."""
    key = bnder_api_key(circle)
    if not key:
        return 0, None
    header = os.environ.get("BNDER_AUTH_HEADER", "Authorization").strip()
    value = ("Bearer " + key) if header.lower() == "authorization" else key
    data = None
    headers = {header: value, "Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request("https://api.bnder.net" + path, data=data,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, None
    except Exception:
        return 0, None

def _bnder_get(circle, path):
    """Bnder REST GET; parsed JSON or None (unset key / any failure)."""
    code, data = _bnder_request(circle, "GET", path)
    return data if code == 200 else None

def bnder_members(circle):
    """Member roster from Bnder (GET /consumer/v1/guilds/{guildId}/members),
    cached in SQLite for 1h. Bnder already knows the members, so the roster
    is shown regardless of Discord login; login only identifies which of
    them the visitor is. Without that server's key in BNDER_API_KEYS
    (or on failure) falls back
    to the cached roster, then to assignment names."""
    con = db(circle)
    cached = rows(con, "SELECT member_id,name,username,fetched_at FROM bnder_members")
    fresh = cached and (time.time() - max(c["fetched_at"] or 0 for c in cached) < 3600)
    if not fresh and not DEFER_REFRESH and bnder_api_key(circle) \
            and not _attempt_recent(circle, "bnder_members_attempt_at", 600):
        _mark_attempt(circle, "bnder_members_attempt_at")
        data = _bnder_get(circle, f"/consumer/v1/guilds/{CIRCLE_IDS[circle]}/members")
        items = data if isinstance(data, list) else (data or {}).get("members") or []
        parsed = []
        for m in items if isinstance(items, list) else []:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or m.get("user_id") or m.get("discord_id") or "")
            name = (m.get("display_name") or m.get("name") or m.get("username")
                    or m.get("nick") or "")
            if mid and name:
                parsed.append((mid, str(name), str(m.get("username") or "")))
        if parsed:
            con.execute("DELETE FROM bnder_members")
            con.executemany(
                "INSERT OR REPLACE INTO bnder_members(member_id,name,username,fetched_at) VALUES(?,?,?,?)",
                [(mid, name, un, int(time.time())) for mid, name, un in parsed])
            con.commit()
            cached = [{"member_id": mid, "name": name, "username": un}
                      for mid, name, un in parsed]
    return cached

def team_role_id(circle):
    """Discord role that bounds the member list for this circle, if any.
    Per-server cfg_team_role_id wins; legacy env/seed are fallbacks."""
    cfg = _setting(circle, "cfg_team_role_id")
    if cfg is not None:
        return cfg.strip() or None
    raw = os.environ.get("TEAM_ROLE_IDS", "").strip()
    if raw:
        try:
            m = json.loads(raw)
            if isinstance(m, dict) and m.get(CIRCLE_IDS[circle]):
                return str(m[CIRCLE_IDS[circle]])
        except ValueError:
            pass
    return TEAM_ROLE_IDS.get(circle)

def member_role_setting(circle):
    """(role_id_or_None, explicitly_set) -- the Discord role whose
    holders count as members of this circle, as set by an admin
    on the members page (app_settings member_role_id). Until an
    admin sets it, the seed/env team role applies (the example circle's
    production team); circles with neither count every human
    member of the server. An admin clearing the setting stores
    an empty value: explicitly unset, everyone counts, even in
    a circle whose seed has a team role."""
    raw = _setting(circle, "member_role_id")
    if raw is None:
        return team_role_id(circle), False
    return (raw.strip() or None), True

def effective_member_role_id(circle):
    return member_role_setting(circle)[0]

def _fetch_guild_members(circle):
    """All guild members via the bot, or None on failure."""
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        return None
    guild = CIRCLE_IDS[circle]
    fetched, after = [], "0"
    while True:
        req = urllib.request.Request(
            f"{DISCORD_API}/guilds/{guild}/members?limit=1000&after={after}",
            headers={"Authorization": "Bot " + token,
                     "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                batch = json.loads(r.read())
        except Exception:
            return None
        if not batch:
            break
        fetched.extend(batch)
        after = batch[-1]["user"]["id"]
        if len(batch) < 1000:
            break
    return fetched

def bot_member_ids(circle, candidate_ids=None):
    """Discord user IDs of bots among the candidates, cached.
    Bots are never members of the circle: Bnder's member list
    includes its own Task Manager bot, which showed up in the
    roster of circles without a team role (2026-12-28 user
    report). Our own bot is excluded even before any fetch.
    The guild member list needs the Server Members intent this
    bot does not have (fetch fails, verified 2026-12-28), so
    each candidate is checked with GET /users/{id} instead and
    the bot flag cached per ID for a week."""
    ids = set()
    own = os.environ.get("DISCORD_CLIENT_ID", "").strip()
    if own:
        ids.add(own)
    flags = {}
    try:
        raw = json.loads(_setting(circle, "bot_user_flags") or "null")
        if isinstance(raw, dict):
            flags = raw
    except ValueError:
        flags = {}
    now = int(time.time())
    changed = False
    for uid in candidate_ids or []:
        uid = str(uid or "")
        if not uid or uid in ids:
            continue
        hit = flags.get(uid)
        if isinstance(hit, list) and len(hit) == 2:
            # [bool, at] = known for a week; [None, at] = lookup
            # failed, retry after an hour instead of every load.
            if hit[0] is None and now - (hit[1] or 0) < 3600:
                continue
            if hit[0] is not None and now - (hit[1] or 0) < 7 * 86400:
                if hit[0]:
                    ids.add(uid)
                continue
        if DEFER_REFRESH or not os.environ.get(
                "DISCORD_BOT_TOKEN", "").strip():
            continue
        code, user = discussions_mod._discord_bot_get(f"/users/{uid}")
        if code == 200 and isinstance(user, dict):
            flags[uid] = [bool(user.get("bot")), now]
            changed = True
            if user.get("bot"):
                ids.add(uid)
        else:
            flags[uid] = [None, now]
            changed = True
    for uid, hit in flags.items():
        if isinstance(hit, list) and hit and hit[0]:
            ids.add(str(uid))
    if changed:
        _set_setting(circle, "bot_user_flags",
                     json.dumps(flags))
    return ids

def discord_guild_members(circle):
    """All human members of the Discord server, from Discord itself.
    Needs a bot token in DISCORD_BOT_TOKEN (server .env only) for a bot
    in that server with the Server Members intent enabled in the
    Developer Portal (Bot tab -> Privileged Gateway Intents); without
    the intent the member list is 403 Missing Access (verified
    2026-12-28: the Project Tracker bot has no privileged intents).
    Results cache 5min in SQLite (a 1h cache hid a person who had
    just joined the other circle from the member list, 2026-12-28). Freshness
    is judged by the last full-list fetch, not by the newest row:
    individual linked-account fetches upsert single rows and must
    not extend the whole list's freshness. On failure returns the
    cache, possibly empty. Bnder's member list is NOT the server
    roster: it only carries people Bnder knows (the other circle: 11 humans of
    17 server members, a member missing), so the roster must come from
    Discord where it can.
    """
    con = db(circle)
    cached = rows(con, "SELECT member_id,name,username,roles,fetched_at,"
                       "avatar_url FROM discord_members")
    try:
        full_at = int(_setting(circle, "discord_members_fetched_at") or 0)
    except (TypeError, ValueError):
        full_at = 0
    if not full_at and cached:
        full_at = max(c["fetched_at"] or 0 for c in cached)
    fresh = bool(cached) and (time.time() - full_at < 300)
    if DEFER_REFRESH or _attempt_recent(
            circle, "discord_members_attempt_at", 300):
        fresh = True
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not fresh and token:
        _mark_attempt(circle, "discord_members_attempt_at")
        fetched = _fetch_guild_members(circle)
        if fetched:
            con.execute("DELETE FROM discord_members")
            for m in fetched:
                u = m.get("user") or {}
                if not u.get("id") or u.get("bot"):
                    continue
                avatar = u.get("avatar")
                con.execute(
                    "INSERT OR REPLACE INTO discord_members"
                    "(member_id,name,username,roles,fetched_at,avatar_url)"
                    " VALUES(?,?,?,?,?,?)",
                    (str(u["id"]),
                     m.get("nick") or u.get("global_name") or u.get("username") or "",
                     u.get("username") or "",
                     json.dumps(m.get("roles") or []), int(time.time()),
                     (f"https://cdn.discordapp.com/avatars/{u['id']}/"
                      f"{avatar}.png?size=64") if avatar else None))
            con.commit()
            _set_setting(circle, "discord_members_fetched_at",
                         str(int(time.time())))
            cached = rows(con, "SELECT member_id,name,username,roles,"
                               "fetched_at,avatar_url FROM discord_members")
    return cached

def discord_team_members(circle):
    """Members holding the team role, from Discord itself. Without a
    fetchable roster, returns [] -- the caller then falls back to
    people already known to the app, never to everyone in the server.
    Bnder's member list carries no roles."""
    role = effective_member_role_id(circle)
    if not role:
        return None
    team = []
    for c in discord_guild_members(circle):
        try:
            roles = json.loads(c.get("roles") or "[]")
        except ValueError:
            roles = []
        if role in [str(x) for x in roles]:
            team.append({"name": c["name"], "discord_id": c["member_id"]})
    return team

def _member_key(entry):
    return str(entry["discord_id"]) if entry.get("discord_id") \
        else "name:" + entry["name"]

def manager_role_id(circle):
    """Discord マネージャー role allowed to create/edit sections, if
    the circle has one configured. Without one, server
    administrators may create/edit sections instead. Env
    Per-server cfg_manager_role_id wins; legacy env/seed fall back."""
    cfg = _setting(circle, "cfg_manager_role_id")
    if cfg is not None:
        return cfg.strip() or None
    raw = os.environ.get("MANAGER_ROLE_IDS", "").strip()
    if raw:
        try:
            m = json.loads(raw)
            if isinstance(m, dict) and m.get(CIRCLE_IDS[circle]):
                return str(m[CIRCLE_IDS[circle]])
        except ValueError:
            pass
    return MANAGER_ROLE_IDS.get(circle)

def admin_role_id(circle):
    """Discord 管理者 role allowed to change which forum チームで相談
    pulls from, if the circle has one configured. Server
    administrators may always change it too, whether or not such
    a role is configured. Env
    Per-server cfg_admin_role_id wins; legacy env/seed fall back."""
    cfg = _setting(circle, "cfg_admin_role_id")
    if cfg is not None:
        return cfg.strip() or None
    raw = os.environ.get("ADMIN_ROLE_IDS", "").strip()
    if raw:
        try:
            m = json.loads(raw)
            if isinstance(m, dict) and m.get(CIRCLE_IDS[circle]):
                return str(m[CIRCLE_IDS[circle]])
        except ValueError:
            pass
    return ADMIN_ROLE_IDS.get(circle)

def member_org(circle, con=None):
    """{member_key: {role, section_ids, section_roles}} -- each
    person's sections (several are allowed) and their role within
    each, as set in this app (org chart: section -> section leader
    -> members). role is the general role shown while in no section.
    App-side only; never synced to Bnder or Discord. Keyed by
    Discord user ID where known."""
    con = con or db(circle)
    org = {}
    for r in con.execute("SELECT member_key,role FROM member_roles"):
        org[r[0]] = {"role": r[1] or "", "section_ids": [],
                     "section_roles": {}}
    for r in con.execute(
            "SELECT member_key,section_id,role FROM member_sections"
            " ORDER BY section_id"):
        info = org.setdefault(r[0], {"role": "", "section_ids": [],
                                     "section_roles": {}})
        info["section_ids"].append(r[1])
        info["section_roles"][r[1]] = r[2] or ""
    return org

def sections_payload(circle):
    """[{id, name, leader: {name, discord_id} | None, parent_id}]
    in creation order. One leader per section; leader is None
    until one is set in the section editor, and the chart shows
    no leader row at all then. leaders (a list of at most one) is
    kept for older cached frontends."""
    con = db(circle)
    out = []
    links = identity_links()
    for r in rows(con, "SELECT * FROM sections"
                      " ORDER BY sort_order,id"):
        leader = None
        if r["leader_key"]:
            lid, lname = canonical_person(
                r["leader_discord_id"], r["leader_name"], links)
            leader = {"name": lname, "discord_id": lid or None}
        out.append({"id": r["id"], "name": r["name"],
                    "leaders": [leader] if leader else [],
                    "leader": leader,
                    "parent_id": r["parent_id"] if "parent_id" in r.keys()
                    else None,
                    "in_task_filter": bool(
                        r["in_task_filter"]
                        if "in_task_filter" in r.keys()
                        and r["in_task_filter"] is not None else 1),
                    "sort_order": (r["sort_order"]
                                   if "sort_order" in r.keys()
                                   and r["sort_order"] is not None
                                   else 0),
                    "discord_role_id": (r["discord_role_id"]
                                        if "discord_role_id" in r.keys()
                                        else None)})
    return out

def representative_payload(circle):
    """{name, discord_id} | None -- the person shown under the
    circle name. Just a slot in the chart, no special powers."""
    con = db(circle)
    r = con.execute("SELECT * FROM org_representative WHERE id=1").fetchone()
    if not r or not r["member_key"]:
        return None
    rid, rname = canonical_person(r["discord_id"], r["name"])
    return {"name": rname, "discord_id": rid or None}

def set_representative(circle, fields, actor_id=None):
    """Set / clear the circle representative (manager only, checked
    by the route). Empty discord_id and name clears the slot."""
    discord_id = str(fields.get("discord_id") or "").strip()
    name = str(fields.get("name") or "").strip()
    entry = None
    if discord_id or name:
        entry = _roster_entry(circle, discord_id, name)
        if entry is None:
            return 404, {"error": "member not found"}
    con = db(circle)
    con.execute(
        "INSERT OR REPLACE INTO org_representative"
        "(id,member_key,discord_id,name,updated_by,updated_at)"
        " VALUES(1,?,?,?,?,?)",
        (_member_key(entry) if entry else None,
         entry.get("discord_id") if entry else None,
         entry["name"] if entry else None,
         str(actor_id or ""), int(time.time())))
    con.commit()
    return 200, {"ok": True,
                 "representative": ({"name": entry["name"],
                                     "discord_id": entry.get("discord_id")}
                                    if entry else None)}

def _roster_entry(circle, discord_id, name):
    # A subaccount ID resolves to the same person as its main
    # account; names never do (subaccounts often use another
    # name, and names are not unique).
    wanted = canonical_id(discord_id) if discord_id else ""
    return next((e for e in member_roster(circle)
                 if (wanted
                     and str(e.get("discord_id") or "") == wanted)
                 or (not discord_id and name and e["name"] == name)), None)

def _set_memberships(con, entry, assignments, actor_id):
    """Replace one member's section memberships. assignments is
    [(section_id, role_in_section)]; empty = in no section. Rows
    under any linked account of the person are cleared too, or a
    subaccount's old membership would resurrect a removed one."""
    key = _member_key(entry)
    keys = linked_account_ids(entry.get("discord_id")) \
        if entry.get("discord_id") else [key]
    for k in keys:
        con.execute("DELETE FROM member_sections WHERE member_key=?", (k,))
    for section_id, role in assignments:
        con.execute(
            "INSERT OR REPLACE INTO member_sections"
            "(member_key,section_id,discord_id,name,role,updated_by,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (key, section_id, entry.get("discord_id"), entry["name"],
             role, str(actor_id or ""), int(time.time())))

def set_member_role(circle, fields, actor_id=None):
    """Set / clear one member's general role (shown while they are
    in no section). Empty role clears it."""
    discord_id = str(fields.get("discord_id") or "").strip()
    name = str(fields.get("name") or "").strip()
    role = re.sub(r"\s+", " ", str(fields.get("role") or "")).strip()[:60]
    if not discord_id and not name:
        return 400, {"error": "member is required"}
    entry = _roster_entry(circle, discord_id, name)
    if entry is None:
        return 404, {"error": "member not found"}
    con = db(circle)
    key = _member_key(entry)
    # Clear every linked account's row first: a subaccount's old
    # role must not resurface when the person's role is cleared.
    for k in (linked_account_ids(entry.get("discord_id"))
              if entry.get("discord_id") else [key]):
        con.execute("DELETE FROM member_roles WHERE member_key=?", (k,))
    if role:
        con.execute(
            "INSERT OR REPLACE INTO member_roles"
            "(member_key,discord_id,name,role,updated_by,updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (key, entry.get("discord_id"), entry["name"], role,
             str(actor_id or ""), int(time.time())))
    con.commit()
    return 200, {"ok": True, "name": entry["name"],
                 "discord_id": entry.get("discord_id"), "role": role}

def set_member_section(circle, fields, actor_id=None):
    """Set one member's section assignments: several sections are
    allowed, each with its own role. Accepts assignments=
    [{section_id, role}, ...]; the older single section_id/role
    pair is still understood. Permission (manager, or the person
    themself) is checked by the route."""
    discord_id = str(fields.get("discord_id") or "").strip()
    name = str(fields.get("name") or "").strip()
    if not discord_id and not name:
        return 400, {"error": "member is required"}
    entry = _roster_entry(circle, discord_id, name)
    if entry is None:
        return 404, {"error": "member not found"}
    raw = fields.get("assignments")
    if raw is None:
        raw = ([{"section_id": fields.get("section_id"),
                 "role": fields.get("role")}]
               if fields.get("section_id") else [])
    if not isinstance(raw, list):
        return 400, {"error": "assignments must be a list"}
    assignments, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            return 400, {"error": "assignments must be objects"}
        try:
            section_id = int(item.get("section_id") or 0)
        except (TypeError, ValueError):
            return 400, {"error": "section_id must be a number"}
        if not section_id or section_id in seen:
            continue
        seen.add(section_id)
        role = re.sub(r"\s+", " ",
                      str(item.get("role") or "")).strip()[:60]
        assignments.append((section_id, role))
    con = db(circle)
    for section_id, _ in assignments:
        if not con.execute("SELECT 1 FROM sections WHERE id=?",
                           (section_id,)).fetchone():
            return 404, {"error": "section not found"}
    _set_memberships(con, entry, assignments, actor_id)
    con.commit()
    return 200, {"ok": True, "name": entry["name"],
                 "discord_id": entry.get("discord_id"),
                 "assignments": [{"section_id": sid, "role": role}
                                 for sid, role in assignments]}

def upsert_section(circle, fields, actor_id=None, section_id=None):
    """Create (section_id None) or edit a section: name, parent
    section and its one leader (leader_discord_id/leader_name; a
    leaders list from an older frontend is read as its first
    entry only). Manager role only (checked by the route). The
    leader is also made a member of the section, keeping any
    role they already have there and their other sections."""
    name = re.sub(r"\s+", " ", str(fields.get("name") or "")).strip()[:60]
    if not name:
        return 400, {"error": "section name is required"}
    con = db(circle)
    if section_id and not con.execute(
            "SELECT 1 FROM sections WHERE id=?", (section_id,)).fetchone():
        return 404, {"error": "section not found"}
    dup = con.execute(
        "SELECT id FROM sections WHERE lower(name)=lower(?)", (name,)).fetchone()
    if dup and dup[0] != section_id:
        return 400, {"error": "a section with this name already exists"}
    # Subsection: parent_id points at another section, nested as
    # deep as needed (上下関係). The only bar is a cycle: a section
    # cannot sit under itself or under one of its own subsections.
    try:
        parent_id = int(fields.get("parent_id") or 0) or None
    except (TypeError, ValueError):
        return 400, {"error": "parent_id must be a number"}
    if parent_id:
        if parent_id == section_id:
            return 400, {"error": "a section cannot be its own parent"}
        if not con.execute("SELECT 1 FROM sections WHERE id=?",
                           (parent_id,)).fetchone():
            return 404, {"error": "parent section not found"}
        cur, seen = parent_id, set()
        while cur and cur not in seen:
            if cur == section_id:
                return 400, {
                    "error": "a section cannot sit under its own"
                             " subsection"}
            seen.add(cur)
            row = con.execute(
                "SELECT parent_id FROM sections WHERE id=?",
                (cur,)).fetchone()
            cur = row[0] if row else None
    raw_leaders = fields.get("leaders")
    if raw_leaders is None:
        lid = str(fields.get("leader_discord_id") or "").strip()
        lname = str(fields.get("leader_name") or "").strip()
        raw_leaders = ([{"discord_id": lid, "name": lname}]
                       if lid or lname else [])
    if not isinstance(raw_leaders, list):
        return 400, {"error": "leaders must be a list"}
    # One leader only: extra entries from an older frontend are
    # dropped here (those people stay members of the section).
    raw_leaders = raw_leaders[:1]
    leaders, seen_keys = [], set()
    for item in raw_leaders:
        if not isinstance(item, dict):
            return 400, {"error": "leaders must be objects"}
        lid = str(item.get("discord_id") or "").strip()
        lname = str(item.get("name") or "").strip()
        if not lid and not lname:
            continue
        entry = _roster_entry(circle, lid, lname)
        if entry is None:
            return 404, {"error": "leader not found"}
        if _member_key(entry) in seen_keys:
            continue
        seen_keys.add(_member_key(entry))
        leaders.append(entry)
    leader = leaders[0] if leaders else None
    if "in_task_filter" in fields:
        in_task_filter = 1 if fields.get("in_task_filter") else 0
    elif section_id:
        row = con.execute(
            "SELECT in_task_filter FROM sections WHERE id=?",
            (section_id,)).fetchone()
        in_task_filter = (1 if row is None or row[0] is None
                          else int(bool(row[0])))
    else:
        in_task_filter = 1
    # Sibling order: keep it when staying under the same parent;
    # a section moved to a new parent (or newly created) goes to
    # the end of its new siblings; dragging reorders it.
    if "sort_order" in fields and fields.get("sort_order") is not None:
        try:
            sort_order = int(fields["sort_order"])
        except (TypeError, ValueError):
            return 400, {"error": "sort_order must be a number"}
    else:
        cur = (con.execute(
            "SELECT parent_id,sort_order FROM sections WHERE id=?",
            (section_id,)).fetchone() if section_id else None)
        if cur is not None and (cur[0] or None) == parent_id:
            sort_order = cur[1] or 0
        else:
            row = con.execute(
                "SELECT MAX(sort_order) FROM sections"
                " WHERE parent_id IS ?" if parent_id is None else
                "SELECT MAX(sort_order) FROM sections"
                " WHERE parent_id=?",
                (parent_id,)).fetchone()
            sort_order = (row[0] or 0) + 1
    values = (name,
              _member_key(leader) if leader else None,
              leader.get("discord_id") if leader else None,
              leader["name"] if leader else None,
              str(actor_id or ""), int(time.time()), parent_id)
    if section_id:
        con.execute(
            "UPDATE sections SET name=?,leader_key=?,leader_discord_id=?,"
            "leader_name=?,updated_by=?,updated_at=?,parent_id=?,"
            "in_task_filter=?,sort_order=? WHERE id=?",
            values + (in_task_filter, sort_order, section_id))
    else:
        section_id = con.execute(
            "INSERT INTO sections"
            "(name,leader_key,leader_discord_id,leader_name,"
            "updated_by,updated_at,parent_id,in_task_filter,sort_order)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            values + (in_task_filter, sort_order)).lastrowid
    con.execute("DELETE FROM section_leaders WHERE section_id=?",
                (section_id,))
    current = member_org(circle, con)
    for entry in leaders:
        con.execute(
            "INSERT OR IGNORE INTO section_leaders"
            "(section_id,member_key,discord_id,name,updated_by,updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (section_id, _member_key(entry), entry.get("discord_id"),
             entry["name"], str(actor_id or ""), int(time.time())))
        if section_id not in current.get(
                _member_key(entry), {}).get("section_ids", []):
            con.execute(
                "INSERT OR IGNORE INTO member_sections"
                "(member_key,section_id,discord_id,name,role,"
                "updated_by,updated_at) VALUES(?,?,?,?,?,?,?)",
                (_member_key(entry), section_id,
                 entry.get("discord_id"), entry["name"], "",
                 str(actor_id or ""), int(time.time())))
    con.commit()
    return 200, {"ok": True, "id": section_id, "name": name,
                 "parent_id": parent_id,
                 "in_task_filter": bool(in_task_filter),
                 "sort_order": sort_order,
                 "leaders": [{"name": e["name"],
                              "discord_id": e.get("discord_id")}
                             for e in leaders],
                 "leader": ({"name": leader["name"],
                             "discord_id": leader.get("discord_id")}
                            if leader else None)}

def move_section(circle, section_id, fields):
    """Drag moves for a section (manager only, checked by the
    route). One of:
    - {"insert_under_id": B}: put this section between B and B's
      subsections -- it becomes B's child and B's other direct
      subsections become its children (an intermediate section,
      e.g. アドバイザー between Blender and モデリング/アニメーション).
      Dropping it on the band between B and its subsections does
      this in one drag; it also works when the section already
      sits under B alongside the sections it goes over.
    - {"insert_under_root": true}: put this section directly
      under the representative -- it becomes the one top-level
      section and the other top-level sections become its
      children (an intermediate section at the root, e.g.
      マネジメント directly under the representative). Dropping it on the
      representative box or the band under it does this.
    - {"before_id": T} / {"after_id": T}: reorder by dragging to
      the left/right edge of T's section box -- this section
      becomes T's sibling just before/after T.
    - {"direction": -1|1}: swap with the previous/next sibling
      (kept for older frontends; the ◀ ▶ buttons are gone).
    Nesting alongside another section's subsections stays the
    plain parent change in upsert_section."""
    con = db(circle)
    row = con.execute("SELECT parent_id FROM sections WHERE id=?",
                      (section_id,)).fetchone()
    if row is None:
        return 404, {"error": "section not found"}

    def parent_of(sid):
        r = con.execute("SELECT parent_id FROM sections WHERE id=?",
                        (sid,)).fetchone()
        return r[0] if r else None

    def is_descendant(sid, ancestor):
        # True when sid sits under ancestor (any depth).
        cur, seen = parent_of(sid), set()
        while cur and cur not in seen:
            if cur == ancestor:
                return True
            seen.add(cur)
            cur = parent_of(cur)
        return False

    def renumber(parent_id):
        sibs = [r[0] for r in con.execute(
            "SELECT id FROM sections WHERE parent_id IS ?"
            " ORDER BY sort_order,id" if parent_id is None else
            "SELECT id FROM sections WHERE parent_id=?"
            " ORDER BY sort_order,id", (parent_id,))]
        for i, sid in enumerate(sibs):
            con.execute("UPDATE sections SET sort_order=? WHERE id=?",
                        (i + 1, sid))
        return sibs

    def as_int(key):
        try:
            return int(fields.get(key) or 0) or None
        except (TypeError, ValueError):
            return None

    if fields.get("insert_under_root"):
        adopted = [r[0] for r in con.execute(
            "SELECT id FROM sections WHERE parent_id IS NULL"
            " ORDER BY sort_order,id") if r[0] != section_id]
        if row[0] is None and not adopted:
            return 200, {"ok": True, "id": section_id,
                         "moved": False, "adopted": []}
        # Detach to the root first, then the other top-level
        # sections move under it, keeping their order. When the
        # section was deeper inside one of the adopted subtrees
        # it has already left that subtree, so no cycle forms.
        con.execute("UPDATE sections SET parent_id=NULL WHERE id=?",
                    (section_id,))
        for sid in adopted:
            con.execute("UPDATE sections SET parent_id=? WHERE id=?",
                        (section_id, sid))
        renumber(None)
        renumber(section_id)
        con.commit()
        return 200, {"ok": True, "id": section_id, "moved": True,
                     "parent_id": None, "adopted": adopted}

    insert_under = as_int("insert_under_id")
    if insert_under:
        if insert_under == section_id or is_descendant(
                insert_under, section_id):
            return 400, {"error": "a section cannot sit under"
                                  " itself or its own subsection"}
        if not con.execute("SELECT 1 FROM sections WHERE id=?",
                           (insert_under,)).fetchone():
            return 404, {"error": "parent section not found"}
        adopted = [r[0] for r in con.execute(
            "SELECT id FROM sections WHERE parent_id=?"
            " ORDER BY sort_order,id", (insert_under,))
            if r[0] != section_id]
        if row[0] == insert_under and not adopted:
            return 200, {"ok": True, "id": section_id,
                         "moved": False, "adopted": []}
        # The section goes under B first (keeping its place among
        # B's children when it already sat there), then B's other
        # subsections move under it, keeping their order. When the
        # section was deeper inside one of the adopted subtrees it
        # has already left that subtree, so no cycle forms.
        con.execute("UPDATE sections SET parent_id=? WHERE id=?",
                    (insert_under, section_id))
        for sid in adopted:
            con.execute("UPDATE sections SET parent_id=? WHERE id=?",
                        (section_id, sid))
        renumber(insert_under)
        renumber(section_id)
        con.commit()
        return 200, {"ok": True, "id": section_id, "moved": True,
                     "parent_id": insert_under, "adopted": adopted}

    before_id, after_id = as_int("before_id"), as_int("after_id")
    target = before_id or after_id
    if target:
        if target == section_id or is_descendant(target, section_id):
            return 400, {"error": "a section cannot be ordered"
                                  " against itself or its own"
                                  " subsection"}
        if not con.execute("SELECT 1 FROM sections WHERE id=?",
                           (target,)).fetchone():
            return 404, {"error": "section not found"}
        parent_id = parent_of(target)
        con.execute("UPDATE sections SET parent_id=? WHERE id=?",
                    (parent_id, section_id))
        sibs = [r[0] for r in con.execute(
            "SELECT id FROM sections WHERE parent_id IS ?"
            " ORDER BY sort_order,id" if parent_id is None else
            "SELECT id FROM sections WHERE parent_id=?"
            " ORDER BY sort_order,id", (parent_id,))]
        sibs.remove(section_id)
        at = sibs.index(target) + (1 if after_id else 0)
        sibs.insert(at, section_id)
        for i, sid in enumerate(sibs):
            con.execute("UPDATE sections SET sort_order=? WHERE id=?",
                        (i + 1, sid))
        con.commit()
        return 200, {"ok": True, "id": section_id, "moved": True,
                     "parent_id": parent_id, "order": sibs}

    try:
        direction = int(fields.get("direction") or 0)
    except (TypeError, ValueError):
        direction = 0
    if direction not in (-1, 1):
        return 400, {"error": "direction must be -1 or 1"}
    parent_id = row[0]
    sibs = [r[0] for r in con.execute(
        "SELECT id FROM sections WHERE parent_id IS ?"
        " ORDER BY sort_order,id" if parent_id is None else
        "SELECT id FROM sections WHERE parent_id=?"
        " ORDER BY sort_order,id", (parent_id,))]
    idx = sibs.index(section_id)
    swap = idx + direction
    if swap < 0 or swap >= len(sibs):
        return 200, {"ok": True, "id": section_id, "moved": False}
    sibs[idx], sibs[swap] = sibs[swap], sibs[idx]
    for i, sid in enumerate(sibs):
        con.execute("UPDATE sections SET sort_order=? WHERE id=?",
                    (i + 1, sid))
    con.commit()
    return 200, {"ok": True, "id": section_id, "moved": True,
                 "order": sibs}

def delete_section(circle, section_id):
    """Delete a section (manager only, checked by the route). Its
    members lose that membership; nobody is deleted."""
    con = db(circle)
    if not con.execute("SELECT 1 FROM sections WHERE id=?",
                       (section_id,)).fetchone():
        return 404, {"error": "section not found"}
    con.execute("DELETE FROM member_sections WHERE section_id=?",
                (section_id,))
    con.execute("DELETE FROM section_leaders WHERE section_id=?",
                (section_id,))
    con.execute("UPDATE member_roles SET section_id=NULL WHERE section_id=?",
                (section_id,))
    con.execute("UPDATE tickets SET section_id=NULL WHERE section_id=?",
                (section_id,))
    # Subsections of a deleted section move up to the deleted
    # section's own parent, keeping the rest of the hierarchy;
    # they and their members are not deleted with the parent.
    parent = con.execute("SELECT parent_id FROM sections WHERE id=?",
                         (section_id,)).fetchone()
    con.execute("UPDATE sections SET parent_id=? WHERE parent_id=?",
                (parent[0] if parent else None, section_id))
    con.execute("DELETE FROM sections WHERE id=?", (section_id,))
    con.commit()
    return 200, {"ok": True, "id": section_id}

def _known_people(circle, raw=False):
    """People already known to the app, keyed by Discord ID (or name
    when no ID is known): ticket assignees, registered member IDs,
    section members/leaders, the representative, and
    assignment-pending addressees with a Discord ID. A linked
    subaccount is folded into its main account, unless raw (the
    identity-link candidates, where both accounts must be
    choosable)."""
    con = db(circle)
    seen = {}
    links = {} if raw else identity_links()
    def _add(name, discord_id):
        if not name:
            return
        if discord_id and not raw:
            discord_id, name = canonical_person(discord_id, name, links)
        key = str(discord_id) if discord_id else ("name:" + name)
        seen.setdefault(key, {"name": name,
                              "discord_id": str(discord_id) if discord_id else None})
    for r in con.execute("SELECT member,discord_id FROM assignments"):
        _add(r[0], r[1])
    for uid, name in auth_mod.member_map().items():
        _add(name, uid)
    for r in con.execute("SELECT name,discord_id FROM member_sections"):
        _add(r[0], r[1])
    for r in con.execute("SELECT name,discord_id FROM member_roles"):
        _add(r[0], r[1])
    for r in con.execute(
            "SELECT leader_name,leader_discord_id FROM sections"
            " WHERE leader_key IS NOT NULL"):
        _add(r[0], r[1])
    for r in con.execute(
            "SELECT name,discord_id FROM org_representative"
            " WHERE member_key IS NOT NULL"):
        _add(r[0], r[1])
    # Assignment-pending addressees identified by Discord ID
    # (a single person, not a "A / B / C" enumeration).
    for r in con.execute(
            "SELECT member,discord_id FROM reminders"
            " WHERE discord_id IS NOT NULL AND discord_id<>''"):
        _add(r[0], r[1])
    return seen

def member_roster(circle):
    """[{name, discord_id, role}] selectable members.
    When a member role is set (admin setting, or the seed team
    role until then -- KFT's production team): only its holders.
    When the role roster cannot be fetched yet (no bot token /
    members intent), people already known to the app are listed --
    never the whole server. (a member was missing under the old
    assignees-only fallback: team-role holder, but no ticket.)
    With no member role set: the Discord server's human members
    are the roster.
    Bnder's member list alone undercounts (the other circle: 11 of 17 server
    members, a member missing -- Bnder only knows people who have touched
    it), so it is only the fallback while the Discord list cannot be
    fetched (Server Members intent off), unioned with people already
    known to the app. When the Discord list is available, people who
    left the server drop out; name-only assignment entries stay.
    Everyone is listed the same way: having no open ticket right now
    does not move a person into an "other" bucket."""
    role = effective_member_role_id(circle)
    if role:
        # A fetched server list with no holders is a real empty
        # roster, not a fetch failure: only fall back to people
        # already known when Discord's list is unavailable.
        if discord_guild_members(circle):
            entries = discord_team_members(circle) or []
        else:
            entries = list(_known_people(circle).values())
    else:
        discord = discord_guild_members(circle)
        roster = {}
        if discord:
            for m in discord:
                roster[str(m["member_id"])] = {
                    "name": m["name"], "discord_id": str(m["member_id"])}
            for key, e in _known_people(circle).items():
                # Keep name-only entries; ID entries not in the server
                # are people who left, and drop out.
                if not e.get("discord_id"):
                    roster.setdefault(key, e)
        else:
            for m in bnder_members(circle):
                roster[str(m["member_id"])] = {
                    "name": m["name"], "discord_id": str(m["member_id"])}
            for key, e in _known_people(circle).items():
                roster.setdefault(key, e)
        entries = list(roster.values())
    bots = bot_member_ids(
        circle, [e.get("discord_id") for e in entries])
    entries = [e for e in entries
               if str(e.get("discord_id") or "") not in bots]
    # Fold linked subaccounts into the main account: one person,
    # one roster entry, however many of their accounts are in
    # this server (or hold the member role). The main account's
    # local name wins; with only the subaccount here, the name
    # recorded when linking is shown.
    links = identity_links()
    merged = {}
    for e in entries:
        cid, cname = canonical_person(
            e.get("discord_id"), e.get("name"), links)
        if cid and cid in bots:
            continue
        key = cid or ("name:" + e["name"])
        cur = merged.get(key)
        if cur is None:
            merged[key] = {"name": cname or e["name"],
                           "discord_id": cid or None,
                           "_from_main": bool(cid) and
                           str(e.get("discord_id") or "") == cid}
        elif cid and str(e.get("discord_id") or "") == cid \
                and not cur["_from_main"]:
            cur["name"] = e["name"]
            cur["_from_main"] = True
    entries = list(merged.values())
    org = member_org(circle)
    for e in entries:
        e.pop("_from_main", None)
        # Org info from every account of the person, main first:
        # memberships union, the main account's role wins.
        keys = linked_account_ids(e["discord_id"], links) \
            if e.get("discord_id") else [_member_key(e)]
        infos = [org.get(k, {}) for k in keys]
        e["role"] = next((i.get("role") for i in infos
                          if i.get("role")), "") or ""
        section_ids = []
        for info in infos:
            for sid in info.get("section_ids") or []:
                if sid not in section_ids:
                    section_ids.append(sid)
        e["section_ids"] = sorted(section_ids)
        section_roles = {}
        for info in reversed(infos):
            section_roles.update(info.get("section_roles") or {})
        e["section_roles"] = section_roles
        e["section_id"] = e["section_ids"][0] if e["section_ids"] else None
    return sorted(entries, key=lambda e: e["name"])

# ---------------------------------------------------------- team discussion
# 「チームで相談」 is based on Discord threads, not on items picked
# out of conversation: only threads of one chosen forum channel are
# topics (default: the creation channel below). Which forum is
# pulled from is a setting holders of the Discord 管理者 role and
# server administrators may change.
# State (open / resolved / rejected) lives only in this app; the thread
# itself stays in Discord and is linked from the title. Threads under
# channels holding credentials/accounts are never listed.
DISCUSSION_STATES = ("open", "resolved", "rejected")
DISCUSSION_EXCLUDE_PARENTS = ("ログイン情報", "アカウントまとめ")

__all__ = ['DISCUSSION_EXCLUDE_PARENTS', 'DISCUSSION_STATES', '_bnder_get', '_bnder_request', '_fetch_guild_members', '_known_people', '_member_key', '_roster_entry', '_set_memberships', 'admin_role_id', 'bnder_api_key', 'bnder_configured', 'bnder_members', 'bot_member_ids', 'delete_section', 'discord_guild_members', 'discord_team_members', 'effective_member_role_id', 'manager_role_id', 'member_org', 'member_role_setting', 'member_roster', 'move_section', 'representative_payload', 'sections_payload', 'set_member_role', 'set_member_section', 'set_representative', 'team_role_id', 'upsert_section']
