#!/usr/bin/env python3
"""project-tracker backend. Python stdlib only, SQLite per circle.

Isolation: one DB file per circle (data/<circle>.db). Production recommendation
is 1 deployment = 1 circle = 1 DB = 1 set of credentials (set CIRCLE env to
lock the process to a single circle; other circles then return 403).
Secrets come from environment only (or a .env file outside the docroot);
never commit them.

Discord login (optional): set DISCORD_CLIENT_ID + DISCORD_CLIENT_SECRET
(+ SESSION_SECRET) to enable OAuth2 login (identify + guilds scopes).
When unset, login is disabled and viewing works exactly as before.
"""
import base64, hashlib, hmac, json, os, re, secrets, sqlite3, sys, time
import urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode, quote, unquote
from seed import (CIRCLES, GUILD_IDS, CIRCLE_IDS, MEMBER_DISCORD_IDS, PROJECTS,
                  MILESTONES, TICKETS, REMINDERS, DECISIONS, CALENDAR_EVENTS,
                  WAITING_MEMBERS, TEAM_ROLE_IDS, MANAGER_ROLE_IDS, ADMIN_ROLE_IDS,
                  DISCUSSION_PARENT_CHANNELS, DISCUSSION_FORUMS)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def _load_env_file():
    """Load KEY=VALUE pairs from $PROJECT_TRACKER_ENV or <ROOT>/.env.
    Existing environment variables win. The file must live outside the
    docroot (on the hosting provider: ~/project-tracker/.env, chmod 600)."""
    path = os.environ.get("PROJECT_TRACKER_ENV", os.path.join(ROOT, ".env"))
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass

_load_env_file()
DATA = os.environ.get("DATA_DIR", os.path.join(ROOT, "data"))
DISCORD_API = "https://discord.com/api"

# --- Configuration split (2026-12-29) -------------------------------------
# App-level configuration lives in .env / the environment and is shared
# by every server: DISCORD_BOT_TOKEN, DISCORD_CLIENT_ID/SECRET,
# DISCORD_PUBLIC_KEY, SESSION_SECRET, the Google service-account key
# file, CORS / frontend origins, DATA_DIR, PORT, CIRCLE lock.
# Per-server configuration lives with the server it belongs to:
#   - identity (guild ID, slug, circle name, setup message) in
#     data/registry.db, one row per Discord server;
#   - everything else (Bnder API key, team/manager/admin role IDs,
#     discussion forum, shared drive, knowledge-base URL, DM reminder
#     switch, member-counting role, logo) in that circle's own DB
#     (app_settings; cfg_* keys for values that used to come from
#     per-guild JSON maps in .env / seed.py -- see
#     _migrate_server_config, which copies the legacy values in once
#     and never overwrites a value an admin has set).
# The /project-tracker-setup slash command generates the per-server
# side automatically (register_circle); app-level secrets are never
# written per server and never sent to the frontend.
_REGISTRY_CACHE = {}

def _registry_db():
    os.makedirs(DATA, exist_ok=True)
    con = sqlite3.connect(os.path.join(DATA, "registry.db"), timeout=15)
    con.execute("PRAGMA busy_timeout=15000")
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE IF NOT EXISTS circles("
        "guild_id TEXT PRIMARY KEY,slug TEXT UNIQUE,name TEXT,"
        "name_en TEXT,setup_channel_id TEXT,setup_message_id TEXT,"
        "created_at INTEGER,updated_at INTEGER)")
    # Processed setup interactions, so a replayed signed payload
    # cannot re-run setup (the Worker forwards the raw signed
    # interaction; see setup_interaction).
    con.execute(
        "CREATE TABLE IF NOT EXISTS setup_interactions("
        "interaction_id TEXT PRIMARY KEY,guild_id TEXT,at INTEGER)")
    if not con.execute("SELECT 1 FROM circles LIMIT 1").fetchone():
        # Migration: the three circles that used to be hardcoded in
        # seed.py become registry rows, names unchanged.
        now = int(time.time())
        for gid, slug in GUILD_IDS.items():
            info = CIRCLES.get(slug) or {}
            con.execute(
                "INSERT OR IGNORE INTO circles"
                "(guild_id,slug,name,name_en,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?)",
                (gid, slug, info.get("name") or slug,
                 info.get("name_en") or "", now, now))
    con.commit()
    return con

def _load_registry(force=False):
    """Fold registry rows into CIRCLES / GUILD_IDS / CIRCLE_IDS.
    Reloaded when registry.db changes, so a circle registered by
    the setup command in another CGI process appears here."""
    path = os.path.join(DATA, "registry.db")
    try:
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    if not force and stamp and _REGISTRY_CACHE.get("stamp") == stamp:
        return
    try:
        con = _registry_db()
        rows_ = [dict(r) for r in con.execute("SELECT * FROM circles")]
        con.close()
    except Exception:
        return
    for r in rows_:
        slug, gid = r["slug"], str(r["guild_id"])
        CIRCLES[slug] = {"name": r["name"] or slug,
                         "name_en": r["name_en"] or ""}
        GUILD_IDS[gid] = slug
        CIRCLE_IDS[slug] = gid
    try:
        st = os.stat(path)
        _REGISTRY_CACHE["stamp"] = (st.st_mtime_ns, st.st_size)
    except OSError:
        _REGISTRY_CACHE.pop("stamp", None)

def register_circle(guild_id, name=None):
    """Register a Discord server as a circle (setup command).
    Existing circles keep their name and settings; only the
    setup message location is refreshed by the caller.
    Returns (slug, created)."""
    guild_id = str(guild_id or "").strip()
    if not guild_id.isdigit():
        raise ValueError("guild_id must be numeric")
    _load_registry(force=True)
    con = _registry_db()
    row = con.execute("SELECT * FROM circles WHERE guild_id=?",
                      (guild_id,)).fetchone()
    created = row is None
    if created:
        # New circles use the guild ID itself as the slug (and DB
        # filename): unique, stable, no naming step needed.
        slug = guild_id
        now = int(time.time())
        con.execute(
            "INSERT INTO circles"
            "(guild_id,slug,name,name_en,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (guild_id, slug, (name or "").strip() or guild_id, "",
             now, now))
        con.commit()
    else:
        slug = row["slug"]
    con.close()
    _load_registry(force=True)
    # Create the circle DB (schema + default project) and stamp
    # the per-server defaults. Existing settings are untouched.
    db(slug).close()
    if _setting(slug, "setup_done_at") is None:
        _set_setting(slug, "setup_done_at", str(int(time.time())))
    return slug, created

def _registry_row(guild_id):
    _load_registry()
    try:
        con = _registry_db()
        row = con.execute("SELECT * FROM circles WHERE guild_id=?",
                          (str(guild_id),)).fetchone()
        con.close()
        return dict(row) if row else None
    except Exception:
        return None

def _registry_set_setup_message(guild_id, channel_id, message_id):
    try:
        con = _registry_db()
        con.execute(
            "UPDATE circles SET setup_channel_id=?,setup_message_id=?,"
            "updated_at=? WHERE guild_id=?",
            (str(channel_id or ""), str(message_id or ""),
             int(time.time()), str(guild_id)))
        con.commit()
        con.close()
    except Exception:
        pass

_load_registry()

# Fast dashboard mode: serve every external-source cache as-is
# (even stale/empty) and never call Bnder/Discord while building
# the payload. The frontend renders that immediately, then calls
# /api/refresh in the background, which does the real fetching
# (refresh_all) and reloads. Write endpoints never set this, so
# permission checks there still see fresh-enough data.
DEFER_REFRESH = False

def _attempt_recent(circle, key, max_age):
    """Negative cache: a failed/empty external fetch is not retried
    on every dashboard load (an empty forum or a member list the
    bot cannot read used to cost ~1-5s on every single load)."""
    try:
        return time.time() - int(_setting(circle, key) or 0) < max_age
    except (TypeError, ValueError):
        return False

def _mark_attempt(circle, key):
    try:
        _set_setting(circle, key, str(int(time.time())))
    except Exception:
        pass

def resolve_circle(value):
    """Accept the numeric Discord guild ID (canonical) or the internal slug
    (backward-compatible alias). Returns the internal slug or None.
    The guild ID is an identifier only, not authentication."""
    if value is None: return None
    value = str(value).strip()
    _load_registry()
    if value in GUILD_IDS: return GUILD_IDS[value]
    if value in CIRCLES: return value
    return None

# CIRCLE env may be a numeric guild ID or a slug; normalize to slug internally.
LOCKED_CIRCLE = resolve_circle(os.environ.get("CIRCLE"))
PORT = int(os.environ.get("PORT", "8765"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,name TEXT,kind TEXT,purpose TEXT,deadline TEXT,bnder_project_id TEXT);
CREATE TABLE IF NOT EXISTS milestones(id INTEGER PRIMARY KEY,name TEXT,date TEXT,project_id TEXT,bnder_milestone_id TEXT);
CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY,title TEXT,start_date TEXT,end_date TEXT,project_id TEXT,area TEXT,deliverable TEXT,agreement TEXT,reason TEXT,request_now INTEGER DEFAULT 0,status TEXT DEFAULT 'open',bnder_task_id TEXT,effort REAL);
CREATE TABLE IF NOT EXISTS assignments(id INTEGER PRIMARY KEY,ticket_id INTEGER,member TEXT,scope TEXT,request_status TEXT,agreement TEXT,capacity TEXT);
CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY,title TEXT,note TEXT,state TEXT,member TEXT,discord_id TEXT,done INTEGER DEFAULT 0,ticket_id INTEGER);
CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY,title TEXT);
CREATE TABLE IF NOT EXISTS calendar_events(id INTEGER PRIMARY KEY,title TEXT,start_date TEXT,end_date TEXT,source TEXT DEFAULT 'seed');
CREATE TABLE IF NOT EXISTS sync_mappings(id INTEGER PRIMARY KEY,ticket_id INTEGER,calendar_id TEXT,event_id TEXT,etag TEXT,direction TEXT,last_synced TEXT,hash TEXT,tombstone INTEGER DEFAULT 0,UNIQUE(ticket_id,calendar_id));
CREATE TABLE IF NOT EXISTS sync_runs(id INTEGER PRIMARY KEY,started TEXT,kind TEXT,status TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY,at TEXT,actor TEXT,action TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS bnder_members(member_id TEXT PRIMARY KEY,name TEXT,username TEXT,fetched_at INTEGER);
CREATE TABLE IF NOT EXISTS discord_members(member_id TEXT PRIMARY KEY,name TEXT,username TEXT,roles TEXT,fetched_at INTEGER,avatar_url TEXT);
CREATE TABLE IF NOT EXISTS comment_authors(bnder_comment_id TEXT PRIMARY KEY,discord_id TEXT,name TEXT);
CREATE TABLE IF NOT EXISTS ticket_comments(id INTEGER PRIMARY KEY,ticket_id INTEGER,discord_id TEXT,name TEXT,text TEXT,created_at INTEGER);
CREATE TABLE IF NOT EXISTS discussion_threads(thread_id TEXT PRIMARY KEY,title TEXT,parent_id TEXT,parent_name TEXT,archived INTEGER DEFAULT 0,last_message_id TEXT,state TEXT DEFAULT 'open',fetched_at INTEGER,description TEXT,image_url TEXT);
CREATE TABLE IF NOT EXISTS member_roles(member_key TEXT PRIMARY KEY,discord_id TEXT,name TEXT,role TEXT,updated_by TEXT,updated_at INTEGER);
CREATE TABLE IF NOT EXISTS sections(id INTEGER PRIMARY KEY,name TEXT,leader_key TEXT,leader_discord_id TEXT,leader_name TEXT,updated_by TEXT,updated_at INTEGER);
CREATE TABLE IF NOT EXISTS member_sections(member_key TEXT,section_id INTEGER,discord_id TEXT,name TEXT,role TEXT,updated_by TEXT,updated_at INTEGER,PRIMARY KEY(member_key,section_id));
CREATE TABLE IF NOT EXISTS section_leaders(section_id INTEGER,member_key TEXT,discord_id TEXT,name TEXT,updated_by TEXT,updated_at INTEGER,PRIMARY KEY(section_id,member_key));
CREATE TABLE IF NOT EXISTS org_representative(id INTEGER PRIMARY KEY CHECK(id=1),member_key TEXT,discord_id TEXT,name TEXT,updated_by TEXT,updated_at INTEGER);
CREATE TABLE IF NOT EXISTS app_settings(key TEXT PRIMARY KEY,value TEXT,updated_by TEXT,updated_at INTEGER);
CREATE TABLE IF NOT EXISTS dm_reminders(id INTEGER PRIMARY KEY,kind TEXT,ref TEXT,discord_id TEXT,sent_at INTEGER,ok INTEGER,detail TEXT);
"""

def db(circle):
    if circle not in CIRCLES: raise KeyError(circle)
    os.makedirs(DATA, exist_ok=True)
    con = sqlite3.connect(os.path.join(DATA, circle + ".db"), timeout=15)
    con.execute("PRAGMA busy_timeout=15000")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    # Migrations for Bnder two-way sync (added 2026-12-28).
    cols = {r[1] for r in con.execute("PRAGMA table_info(tickets)")}
    for col, ddl in [("source", "TEXT DEFAULT 'seed'"),
                     ("bnder_project_id", "TEXT"),
                     ("description", "TEXT"),
                     ("priority", "INTEGER"),
                     ("idempotency_key", "TEXT"),
                     ("synced_at", "TEXT"),
                     # Parent/child lives only in this app: Bnder
                     # gates it behind a premium plan, so it is
                     # never pushed to or pulled from Bnder.
                     ("parent_id", "INTEGER"),
                     # A ticket's own section (2026-12-28): the
                     # section filter classifies the work itself,
                     # not its assignees -- a person in several
                     # sections must not pull their other sections'
                     # work into a section view. App-only, like
                     # parent_id; never synced to Bnder.
                     ("section_id", "INTEGER")]:
        if col not in cols:
            con.execute(f"ALTER TABLE tickets ADD COLUMN {col} {ddl}")
    acols = {r[1] for r in con.execute("PRAGMA table_info(assignments)")}
    if "discord_id" not in acols:
        con.execute("ALTER TABLE assignments ADD COLUMN discord_id TEXT")
    if "role" not in acols:
        # 主担当/副担当 live only in this app: Bnder's free plan cannot
        # hold multiple assignees, so they are never synced to Bnder.
        con.execute("ALTER TABLE assignments ADD COLUMN role TEXT")
        seen_tickets = set()
        for r in con.execute("SELECT id,ticket_id FROM assignments ORDER BY id"):
            role = "sub" if r[1] in seen_tickets else "main"
            seen_tickets.add(r[1])
            con.execute("UPDATE assignments SET role=? WHERE id=?",
                        (role, r[0]))
    dcols = {r[1] for r in con.execute("PRAGMA table_info(discussion_threads)")}
    for col in ("description", "image_url"):
        if col not in dcols:
            con.execute(f"ALTER TABLE discussion_threads ADD COLUMN {col} TEXT")
    # Org chart: section -> section leader -> members. A member's
    # section and their role within that section live on the
    # member_roles row (section_id added 2026-12-28); sections and
    # their leaders live in the sections table. App-side only.
    mscols = {r[1] for r in con.execute("PRAGMA table_info(milestones)")}
    if "bnder_project_id" not in mscols:
        con.execute("ALTER TABLE milestones ADD COLUMN bnder_project_id TEXT")
    mrcols = {r[1] for r in con.execute("PRAGMA table_info(member_roles)")}
    if "section_id" not in mrcols:
        con.execute("ALTER TABLE member_roles ADD COLUMN section_id INTEGER")
    # A member may belong to several sections (2026-12-28): move the
    # single section_id into member_sections, one row per section,
    # carrying the role-within-section with it.
    con.execute(
        "INSERT OR IGNORE INTO member_sections"
        "(member_key,section_id,discord_id,name,role,updated_by,updated_at)"
        " SELECT member_key,section_id,discord_id,name,role,updated_by,"
        "updated_at FROM member_roles WHERE section_id IS NOT NULL")
    # One leader per section (2026-12-28, replacing the brief
    # several-leaders version the same day): several people over a
    # section are expressed by nesting subsections, each with its
    # own leader. Existing extra leaders are not lost -- they stay
    # members of the section (their member_sections rows are kept);
    # only the first leader remains leader. sections.leader_* is
    # the single source; section_leaders is kept in step with it
    # for older readers.
    con.execute(
        "INSERT OR IGNORE INTO section_leaders"
        "(section_id,member_key,discord_id,name,updated_by,updated_at)"
        " SELECT id,leader_key,leader_discord_id,leader_name,"
        "updated_by,updated_at FROM sections WHERE leader_key IS NOT NULL")
    for (sid,) in con.execute(
            "SELECT section_id FROM section_leaders"
            " GROUP BY section_id HAVING COUNT(*)>1").fetchall():
        keep = con.execute(
            "SELECT member_key,discord_id,name FROM section_leaders"
            " WHERE section_id=? ORDER BY rowid LIMIT 1",
            (sid,)).fetchone()
        con.execute(
            "DELETE FROM section_leaders WHERE section_id=?"
            " AND member_key<>?", (sid, keep[0]))
        con.execute(
            "UPDATE sections SET leader_key=?,leader_discord_id=?,"
            "leader_name=? WHERE id=?",
            (keep[0], keep[1], keep[2], sid))
    if not con.execute("SELECT 1 FROM org_representative WHERE id=1").fetchone():
        con.execute(
            "INSERT INTO org_representative(id,updated_at) VALUES(1,?)",
            (int(time.time()),))
    # Subsections (2026-12-28): a section may sit under another
    # section (e.g. Blender: advisors vs hands-on), nested as deep
    # as needed so the chart can show who is over whom.
    seccols = {r[1] for r in con.execute("PRAGMA table_info(sections)")}
    if "parent_id" not in seccols:
        con.execute("ALTER TABLE sections ADD COLUMN parent_id INTEGER")
    # Org-only sections (2026-12-28): a parent section such as
    # Blender, or an advisors subsection, groups people in the
    # chart but no work of its own arises, so it stays out of the
    # task filter chips and the ticket section picker. The work
    # sections under it (モデリング / アニメーション) are the
    # filterable ones, shown plain, without tree marks.
    if "in_task_filter" not in seccols:
        con.execute("ALTER TABLE sections ADD COLUMN"
                    " in_task_filter INTEGER DEFAULT 1")
    # Sibling order (2026-12-28): sections can be reordered among
    # their siblings (dragging in the chart) and moved under another
    # section, e.g. アドバイザー as an intermediate section between
    # Blender and モデリング/アニメーション. Existing rows keep
    # creation order until first reordered.
    if "sort_order" not in seccols:
        con.execute("ALTER TABLE sections ADD COLUMN"
                    " sort_order INTEGER DEFAULT 0")
    # Sections imported from a Discord role (2026-12-28): the role
    # name becomes the section name (roles are often named like
    # sections, e.g. 脚本が得意なフレンズ), and the role ID is kept
    # so re-importing links to the same section instead of making
    # a duplicate, and a renamed role renames its section.
    if "discord_role_id" not in seccols:
        con.execute("ALTER TABLE sections ADD COLUMN"
                    " discord_role_id TEXT")
    dmcols = {r[1] for r in con.execute("PRAGMA table_info(discord_members)")}
    if "avatar_url" not in dmcols:
        # The main account's avatar, so opening the Activity with a
        # linked subaccount still shows the person, not the account.
        con.execute("ALTER TABLE discord_members ADD COLUMN avatar_url TEXT")
    rcols = {r[1] for r in con.execute("PRAGMA table_info(reminders)")}
    for col, ddl in [("member", "TEXT"), ("discord_id", "TEXT"),
                     ("done", "INTEGER DEFAULT 0"), ("ticket_id", "INTEGER"),
                     # DM reminders (2026-12-28): when the item arose
                     # and when a DM last went out, so the bot does
                     # not nag daily. Existing rows start counting
                     # from the migration, not from an unknown past.
                     ("created_at", "INTEGER"),
                     ("last_reminded_at", "INTEGER"),
                     ("remind_count", "INTEGER DEFAULT 0")]:
        if col not in rcols:
            con.execute(f"ALTER TABLE reminders ADD COLUMN {col} {ddl}")
    con.execute("UPDATE reminders SET created_at=? WHERE created_at IS NULL",
                (int(time.time()),))
    if "assigned_at" not in acols:
        # When this person was put on the ticket (DM reminders for
        # assignment-pending count from here; existing rows from
        # the migration).
        con.execute("ALTER TABLE assignments ADD COLUMN assigned_at INTEGER")
    con.execute("UPDATE assignments SET assigned_at=? WHERE assigned_at IS NULL",
                (int(time.time()),))
    _migrate(con)
    _migrate_server_config(con, circle)
    con.commit()
    if con.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0:
        seed(con, circle)
    return con

_CONFIG_MIGRATED = set()

def _legacy_env_map(name):
    try:
        data = json.loads(os.environ.get(name, "") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}

def _migrate_server_config(con, circle):
    """Copy per-server values that used to live in app-level places
    (per-guild JSON maps in .env, seed.py role/forum tables, the
    drive default) into this circle's own DB, once. A key that is
    already present -- including an explicitly cleared "" -- is
    never overwritten, so admin changes win and behaviour for the
    existing three servers is unchanged. After migration the
    per-server value is the source; the env maps remain only as a
    fallback for a circle whose DB has not been opened yet."""
    if circle in _CONFIG_MIGRATED:
        return
    _CONFIG_MIGRATED.add(circle)
    guild = CIRCLE_IDS.get(circle) or ""
    def env_map(name):
        m = _legacy_env_map(name)
        return str(m.get(guild) or m.get(circle) or "")
    legacy = {
        "cfg_bnder_api_key": env_map("BNDER_API_KEYS"),
        "cfg_team_role_id": env_map("TEAM_ROLE_IDS")
            or TEAM_ROLE_IDS.get(circle) or "",
        "cfg_manager_role_id": env_map("MANAGER_ROLE_IDS")
            or MANAGER_ROLE_IDS.get(circle) or "",
        "cfg_admin_role_id": env_map("ADMIN_ROLE_IDS")
            or ADMIN_ROLE_IDS.get(circle) or "",
        "cfg_discussion_parent_channel":
            env_map("DISCUSSION_PARENT_CHANNELS")
            or DISCUSSION_PARENT_CHANNELS.get(circle) or "",
        "drive_root_id": env_map("DRIVE_FOLDER_IDS")
            or DRIVE_DEFAULT_ROOTS.get(circle) or "",
        "knowledge_base_url": env_map("KNOWLEDGE_BASE_URLS")
            or os.environ.get("KNOWLEDGE_BASE_URL", ""),
    }
    for key, value in legacy.items():
        value = str(value or "").strip()
        if not value:
            continue
        con.execute(
            "INSERT OR IGNORE INTO app_settings"
            "(key,value,updated_by,updated_at) VALUES(?,?,?,?)",
            (key, value, "config-migration", int(time.time())))

def _migrate(con):
    """Idempotent cleanups (2026-12-28 user decisions):
    - internal memos are not written: reminder notes / ticket reasons
      are cleared (who a pending request is with is kept as plain
      enumeration in reminders.member / discord_id first);
    - Bnder-imported agreement was misclassified as opinion_not_obtained:
      it is unknown until a person says otherwise;
    - assignment discord_id backfilled once from the known ID map, after
      which matching is by Discord user ID only;
    - status vocabulary unified to todo / in_progress / done;
    - no completed-at is kept (not needed; ask in conversation)."""
    inv = {name: uid for uid, name in MEMBER_DISCORD_IDS.items()}
    for r in con.execute("SELECT id,member FROM assignments"
                         " WHERE discord_id IS NULL OR discord_id=''"):
        if r[1] in inv:
            con.execute("UPDATE assignments SET discord_id=? WHERE id=?",
                        (inv[r[1]], r[0]))
    roster_names = {}
    try:
        for mid, name, un in con.execute(
                "SELECT member_id,name,username FROM bnder_members"):
            roster_names[name] = mid
            if un:
                roster_names[un] = mid
    except Exception:
        pass
    for r in con.execute("SELECT id,title,note,member,discord_id FROM reminders"):
        member, did = r[3], r[4]
        if not member and r[1] in WAITING_MEMBERS:
            member, did = WAITING_MEMBERS[r[1]]
        if not member and r[2]:
            hits = [n for n in list(inv) + list(roster_names) if n in r[2]]
            if hits:
                member = " / ".join(hits)
                if len(hits) == 1:
                    did = did or inv.get(hits[0]) or roster_names.get(hits[0])
        if member and not did and " / " not in member:
            did = inv.get(member) or roster_names.get(member)
        if member != r[3] or did != r[4]:
            con.execute("UPDATE reminders SET member=?,discord_id=? WHERE id=?",
                        (member or "", did, r[0]))
    con.execute("UPDATE reminders SET note='' WHERE note IS NOT NULL AND note!=''")
    con.execute("UPDATE tickets SET reason='' WHERE reason IS NOT NULL AND reason!=''")
    con.execute("UPDATE tickets SET status='todo' WHERE status='open'")
    con.execute("UPDATE tickets SET agreement='unknown'"
                " WHERE bnder_task_id IS NOT NULL AND agreement='opinion_not_obtained'")
    con.execute("UPDATE assignments SET agreement='unknown',request_status='unknown'"
                " WHERE agreement='opinion_not_obtained' AND ticket_id IN"
                " (SELECT id FROM tickets WHERE bnder_task_id IS NOT NULL)")

def _default_projects(circle):
    """A server registered by the setup command starts with one
    project, so the first ticket can be created at once (ticket
    creation requires a project)."""
    return [{"id": "main", "name": "メイン", "kind": "normal",
             "purpose": "", "deadline": None}]

def seed(con, circle):
    for p in PROJECTS.get(circle) or _default_projects(circle):
        con.execute("INSERT INTO projects(id,name,kind,purpose,deadline) VALUES(?,?,?,?,?)",
                    (p["id"], p["name"], p["kind"], p["purpose"], p["deadline"]))
    for name, date, pid in MILESTONES.get(circle) or []:
        con.execute("INSERT INTO milestones(name,date,project_id) VALUES(?,?,?)", (name, date, pid))
    for t in TICKETS.get(circle) or []:
        cur = con.execute("INSERT INTO tickets(title,start_date,end_date,project_id,area,deliverable,agreement,reason,request_now,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (t[0], t[1], t[2], t[3], t[4], t[5], t[7], "", int(t[9]), "todo"))
        if t[6]:  # assignee only when actually decided; unassigned stays unassigned
            inv = {name: uid for uid, name in MEMBER_DISCORD_IDS.items()}
            con.execute("INSERT INTO assignments(ticket_id,member,scope,request_status,agreement,capacity,discord_id,assigned_at) VALUES(?,?,?,?,?,?,?,?)",
                        (cur.lastrowid, t[6], "", "answered" if t[7] == "agreed" else "requested", t[7], "", inv.get(t[6]), int(time.time())))
    for title, _note, state in REMINDERS.get(circle) or []:
        member, did = WAITING_MEMBERS.get(title, ("", None))
        con.execute("INSERT INTO reminders(title,note,state,member,discord_id,done,created_at) VALUES(?,?,?,?,?,0,?)",
                    (title, "", state, member, did, int(time.time())))
    for title in DECISIONS.get(circle) or []:
        con.execute("INSERT INTO decisions(title) VALUES(?)", (title,))
    for title, s, e in CALENDAR_EVENTS.get(circle) or []:
        con.execute("INSERT INTO calendar_events(title,start_date,end_date) VALUES(?,?,?)", (title, s, e))
    con.commit()

def rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args)]

# Same-person account links (2026-12-28): a subaccount often sits
# in the same servers as the main account, under a different name,
# so the two cannot be told apart by name or username -- an admin
# links them by hand, choosing both accounts. The link is global
# across circles (the same subaccount is in the other circle and the example circle
# alike), so it lives in its own small DB beside the per-circle
# ones instead of in one circle's DB. Everywhere a person is
# shown or counted -- org chart, roster, assignee candidates,
# assignments, assignment-pending, workload, mentions, comments,
# the logged-in person -- the subaccount is folded into the main
# account and never appears as a second person. Raw assignment
# rows keep the account they were made with (Bnder may know the
# subaccount), so unlinking restores the separate display; org
# memberships are folded into the main account when linking and
# stay there after unlinking.
_IDENTITY_CACHE = {}

def _identity_db_path():
    return os.path.join(DATA, "identity.db")

def _identity_db():
    os.makedirs(DATA, exist_ok=True)
    con = sqlite3.connect(_identity_db_path())
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE IF NOT EXISTS identity_links("
        "alias_id TEXT PRIMARY KEY,primary_id TEXT,alias_name TEXT,"
        "primary_name TEXT,updated_by TEXT,updated_at INTEGER)")
    # Where a DM reminder button should land, recorded when the
    # DM is sent (see DM reminders). Consumed once by a launch
    # from a DM context when Discord does not hand the button's
    # custom_id to the Activity.
    con.execute(
        "CREATE TABLE IF NOT EXISTS launch_destinations("
        "discord_id TEXT PRIMARY KEY,circle TEXT,dest TEXT,"
        "created_at INTEGER)")
    con.commit()
    return con

def identity_links():
    """{alias_id: {alias_id, primary_id, alias_name, primary_name}}."""
    path = _identity_db_path()
    try:
        st = os.stat(path)
        stamp = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    if stamp and _IDENTITY_CACHE.get("stamp") == stamp:
        return _IDENTITY_CACHE["links"]
    try:
        con = _identity_db()
        links = {str(r["alias_id"]): dict(r) for r in
                 con.execute("SELECT * FROM identity_links")}
        con.close()
    except Exception:
        links = {}
    if stamp:
        _IDENTITY_CACHE.clear()
        _IDENTITY_CACHE.update({"stamp": stamp, "links": links})
    return links

def canonical_id(discord_id, links=None):
    """The main account's Discord ID for an account ID (itself
    when not linked as a subaccount). Chains are refused when
    linking; following them here is only defensive."""
    uid = str(discord_id or "")
    if not uid:
        return uid
    links = identity_links() if links is None else links
    seen = set()
    while uid in links and uid not in seen:
        seen.add(uid)
        uid = str(links[uid].get("primary_id") or uid)
    return uid

def linked_account_ids(discord_id, links=None):
    """Every account ID of the same person: main + subaccounts."""
    links = identity_links() if links is None else links
    primary = canonical_id(discord_id, links)
    if not primary:
        return []
    return [primary] + [alias for alias, row in links.items()
                        if canonical_id(alias, links) == primary]

def canonical_person(discord_id, name=None, links=None):
    """(canonical_id, canonical_name_or_None) for an account.
    The name is the main account's name as recorded when linking;
    a caller with a fresher local name for the main account
    should prefer that."""
    links = identity_links() if links is None else links
    uid = str(discord_id or "")
    primary = canonical_id(uid, links)
    if primary != uid:
        return primary, (links.get(uid) or {}).get("primary_name") or name
    return primary, name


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
                     "User-Agent": "project-tracker (https://example.com)"})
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
        code, user = _discord_bot_get(f"/users/{uid}")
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
    for uid, name in member_map().items():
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

def _discord_bot_get(path):
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        return 0, None
    req = urllib.request.Request(
        DISCORD_API + path,
        headers={"Authorization": "Bot " + token,
                 "User-Agent": "project-tracker (https://example.com)"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None

def _discord_bot_request(method, path, payload=None, file=None):
    """Write as the bot (POST/PATCH). file=(filename, bytes,
    content_type) switches to multipart/form-data with payload_json,
    as Discord requires for attachments. Returns
    (http_status, parsed_json_or_None)."""
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        return 0, None
    headers = {"Authorization": "Bot " + token,
               "User-Agent": "project-tracker (https://example.com)"}
    if file:
        boundary = "pt-" + secrets.token_hex(12)
        parts = []
        if payload is not None:
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="payload_json"\r\nContent-Type: application/json'
                f"\r\n\r\n{json.dumps(payload, ensure_ascii=False)}\r\n"
                .encode())
        fname, raw, ctype = file
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="files[0]"; filename="{fname}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n".encode()
            + raw + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    else:
        data = json.dumps(payload or {}, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(DISCORD_API + path, data=data,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, None
    except Exception:
        return 0, None

def _discord_bot_post(path, payload=None, file=None):
    return _discord_bot_request("POST", path, payload, file)

def _thread_starter_message(thread_id):
    """The thread's first message dict, or None. Forum threads:
    the starter message id equals the thread id."""
    code, msg = _discord_bot_get(f"/channels/{thread_id}/messages/{thread_id}")
    if code != 200 or not isinstance(msg, dict):
        code, msgs = _discord_bot_get(f"/channels/{thread_id}/messages?limit=100")
        msg = msgs[-1] if code == 200 and msgs else None
    return msg if isinstance(msg, dict) else None

def _thread_starter(thread_id):
    """(description, image_url) from the thread's first message.
    Forum threads: the starter message id equals the thread id.
    Attachment URLs are Discord CDN links; they are refreshed on sync
    for threads whose starter was never cached."""
    msg = _thread_starter_message(thread_id)
    if not msg:
        return "", ""
    image = ""
    for a in msg.get("attachments") or []:
        if str(a.get("content_type") or "").startswith("image/"):
            image = a.get("url") or ""
            break
    return (msg.get("content") or "")[:4000], image

def discussion_parent_channel(circle):
    """Channel new topics are created in. Per-server
    cfg_discussion_parent_channel wins; legacy env/seed fall back."""
    cfg = _setting(circle, "cfg_discussion_parent_channel")
    if cfg is not None:
        return cfg.strip() or None
    raw = os.environ.get("DISCUSSION_PARENT_CHANNELS", "").strip()
    if raw:
        try:
            m = json.loads(raw)
            if isinstance(m, dict) and m.get(CIRCLE_IDS[circle]):
                return str(m[CIRCLE_IDS[circle]])
        except ValueError:
            pass
    return DISCUSSION_PARENT_CHANNELS.get(circle)

def _setting(circle, key):
    row = db(circle).execute(
        "SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else None

def _set_setting(circle, key, value, actor=None):
    con = db(circle)
    con.execute(
        "INSERT INTO app_settings(key,value,updated_by,updated_at)"
        " VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET"
        " value=excluded.value,updated_by=excluded.updated_by,"
        " updated_at=excluded.updated_at",
        (key, value, str(actor or ""), int(time.time())))
    con.commit()

def discussion_forum_id(circle):
    """Forum channel チームで相談 pulls topics from: the admin-set
    setting, or the default creation channel until one is set."""
    return _setting(circle, "discussion_forum_id") \
        or discussion_parent_channel(circle)

def discussion_forums(circle):
    """Candidate forums for the setting: the list last seen on
    Discord (stored by the sync), else the seed list. The current
    selection is always included."""
    forums = None
    raw = _setting(circle, "discussion_forums")
    if raw:
        try:
            forums = json.loads(raw)
        except ValueError:
            forums = None
    if not isinstance(forums, list) or not forums:
        forums = [dict(f) for f in DISCUSSION_FORUMS.get(circle) or []]
    out, seen = [], set()
    for f in forums:
        fid = str((f or {}).get("id") or "")
        name = str((f or {}).get("name") or "")
        if not fid or fid in seen:
            continue
        if any(x in name for x in DISCUSSION_EXCLUDE_PARENTS):
            continue
        seen.add(fid)
        out.append({"id": fid, "name": name})
    current = discussion_forum_id(circle)
    if current and current not in seen:
        row = db(circle).execute(
            "SELECT parent_name FROM discussion_threads"
            " WHERE parent_id=? LIMIT 1", (current,)).fetchone()
        out.insert(0, {"id": current,
                       "name": (row[0] if row else "") or current})
    return out

def discussion_forum_tag_info(circle, current):
    """{tags, require_tag} for the chosen forum, cached 1h.
    A forum with REQUIRE_TAG (flags bit 4, e.g. the example circle
    制作議論) refuses thread creation without an applied tag,
    so the topic form needs the tag list up front. Moderated
    tags are left out: the bot cannot apply them."""
    empty = {"tags": [], "require_tag": False}
    if not current:
        return empty
    key = f"discussion_forum_tags_{current}"
    cached = None
    try:
        cached = json.loads(_setting(circle, key) or "null")
    except ValueError:
        cached = None
    if isinstance(cached, dict) and isinstance(cached.get("tags"), list):
        if time.time() - (cached.get("fetched_at") or 0) < 3600:
            return {"tags": cached["tags"],
                    "require_tag": bool(cached.get("require_tag"))}
    if not DEFER_REFRESH and os.environ.get(
            "DISCORD_BOT_TOKEN", "").strip() and not _attempt_recent(
            circle, f"discussion_forum_tags_attempt_{current}", 3600):
        _mark_attempt(circle, f"discussion_forum_tags_attempt_{current}")
        code, channel = _discord_bot_get(f"/channels/{current}")
        if code == 200 and isinstance(channel, dict):
            info = {"tags": [{"id": str(t["id"]), "name": t.get("name") or ""}
                             for t in channel.get("available_tags") or []
                             if t.get("id") and not t.get("moderated")],
                    "require_tag": bool((channel.get("flags") or 0) & 16),
                    "fetched_at": int(time.time())}
            _set_setting(circle, key, json.dumps(info, ensure_ascii=False))
            return {"tags": info["tags"],
                    "require_tag": info["require_tag"]}
    if isinstance(cached, dict) and isinstance(cached.get("tags"), list):
        return {"tags": cached["tags"],
                "require_tag": bool(cached.get("require_tag"))}
    return empty

def discussion_forum_payload(circle):
    current = discussion_forum_id(circle)
    name = next((f["name"] for f in discussion_forums(circle)
                 if f["id"] == current), current or "")
    info = discussion_forum_tag_info(circle, current)
    return {"id": current, "name": name,
            "tags": info["tags"], "require_tag": info["require_tag"]}

def set_discussion_forum(circle, fields, actor=None):
    forum_id = str(fields.get("forum_id") or "").strip()
    if forum_id not in [f["id"] for f in discussion_forums(circle)]:
        return 400, {"error": "unknown forum",
                     "detail": "そのフォーラムは候補にありません。"}
    _set_setting(circle, "discussion_forum_id", forum_id, actor)
    # Force the next payload to re-sync from the newly chosen forum.
    con = db(circle)
    con.execute("UPDATE discussion_threads SET fetched_at=0")
    con.commit()
    return 200, {"ok": True, "forum": discussion_forum_payload(circle)}


def _discord_create_detail(code, body):
    """User-facing reason for a failed thread creation. A 403 is
    almost always the bot's permissions on that forum (the bot
    joined with a narrow permission set; forum overwrites can
    still shut it out), so name the permissions to grant."""
    msg = ""
    if isinstance(body, dict):
        msg = str(body.get("message") or "")
        # Nested field errors (e.g. a missing required tag) carry
        # the actual reason; surface the first few.
        found = []
        def walk(node):
            if isinstance(node, dict):
                for err in node.get("_errors") or []:
                    if isinstance(err, dict) and err.get("message"):
                        found.append(str(err["message"]))
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(body.get("errors"))
        if found:
            msg = (msg + ": " if msg else "") + "; ".join(found[:3])
    if code in (401, 403):
        return ("Discordがスレッド作成を拒否しました"
                f"（{code} {msg}）。議題を作成するフォーラムの権限で"
                "Project TrackerのBotのロールに「チャンネルを見る」"
                "「公開スレッドの作成」「スレッドでメッセージを送信」"
                "「ファイルを添付」「埋め込みリンク」を許可してください。")
    return f"Discordへのスレッド作成に失敗しました（{code} {msg}）。"

def _topic_image_file(fields):
    """(file_tuple_or_None, error_response_or_None) from the
    optional image field of a topic create/update payload."""
    image = fields.get("image") or {}
    if not image.get("data_base64"):
        return None, None
    try:
        raw = base64.b64decode(image["data_base64"], validate=True)
    except Exception:
        return None, (400, {"error": "image data is invalid"})
    if len(raw) > 8 * 1024 * 1024:
        return None, (400, {"error": "image is too large (max 8MB)"})
    fname = re.sub(r"[^A-Za-z0-9._-]", "_",
                   str(image.get("name") or "image.png"))[:80]
    ctype = str(image.get("content_type") or "image/png")
    if not ctype.startswith("image/"):
        return None, (400, {"error": "only image files are accepted"})
    return (fname, raw, ctype), None

def discussion_create(circle, fields, actor_name=None):
    """Create a real Discord thread as the bot (Message Helper holds
    CREATE_PUBLIC_THREADS in every circle server). The bot token must
    be in the server .env as DISCORD_BOT_TOKEN; without it this cannot
    run, and says so instead of pretending.
    The logged-in user's own OAuth token cannot do this instead:
    Discord's OAuth2 scope list has no channel/message write scope
    (identify, guilds, guilds.members.read, guilds.join, ...), and
    thread creation is a bot-permission route. Checked 2026-12-28
    against the official OAuth2 documentation."""
    title = str(fields.get("title") or "").strip()[:100]
    description = str(fields.get("description") or "").strip()[:2000]
    # Required on topic creation: title and description (image is
    # optional). A title-only thread gives nobody anything to
    # discuss from.
    if not title:
        return 400, {"error": "title is required",
                     "detail": "スレッドタイトルは必須項目です。"}
    if not description:
        return 400, {"error": "description is required",
                     "detail": "説明は必須項目です。議題の内容を書いてください。"}
    if not os.environ.get("DISCORD_BOT_TOKEN", "").strip():
        return 503, {"error": "bot_not_configured",
                     "detail": "サーバーの .env に DISCORD_BOT_TOKEN が未設定のため、"
                               "スレッドを作成できません。"}
    parent = discussion_forum_id(circle)
    if not parent:
        return 503, {"error": "no_parent_channel",
                     "detail": "議題を作成するチャンネルが未設定です。"}
    file, image_error = _topic_image_file(fields)
    if image_error:
        return image_error
    content = description
    if actor_name:
        content = (content + "\n\n" if content else "") \
            + f"— {actor_name}（project-trackerから作成）"
    code, channel = _discord_bot_get(f"/channels/{parent}")
    if code != 200 or not isinstance(channel, dict):
        # The usual cause (2026-12-28, the example circle 制作議論): the
        # forum denies @everyone View Channel and the Project
        # Tracker bot's role has no allow overwrite there, so the
        # bot cannot even see the forum. Say exactly that instead
        # of a bare 502.
        return 502, {"error": "parent channel fetch failed", "http": code,
                     "detail": "Project TrackerのBotが議題を作成する"
                               "フォーラムを見られていません（Discord "
                               f"{code}）。そのフォーラムの権限でBotの"
                               "ロールに「チャンネルを見る」「公開スレッドの作成」"
                               "「スレッドでメッセージを送信」を許可してください。"}
    if channel.get("type") in (15, 16):  # forum: thread + starter message
        tag_id = str(fields.get("tag_id") or "").strip()
        available = {str(t["id"]): t
                     for t in channel.get("available_tags") or []
                     if t.get("id")}
        if (channel.get("flags") or 0) & 16 and not tag_id:
            return 400, {"error": "tag is required",
                         "detail": "このフォーラムはタグが必須です。"
                                   "議題作成でタグを選んでください。"}
        if tag_id and tag_id not in available:
            return 400, {"error": "unknown tag",
                         "detail": "選んだタグがこのフォーラムにありません。"}
        if tag_id and available[tag_id].get("moderated"):
            return 400, {"error": "moderated tag",
                         "detail": "そのタグはモデレーターだけが付けられます。"}
        message = {"content": content or title}
        if file:
            message["attachments"] = [{"id": 0, "filename": file[0]}]
        payload = {"name": title, "message": message}
        if tag_id:
            payload["applied_tags"] = [tag_id]
        code, thread = _discord_bot_post(f"/channels/{parent}/threads",
                                         payload, file)
        if code not in (200, 201) or not isinstance(thread, dict):
            return 502, {"error": "discord thread create failed",
                         "http": code,
                         "detail": _discord_create_detail(code, thread)}
    else:  # text channel: thread first, then the starter message
        code, thread = _discord_bot_post(
            f"/channels/{parent}/threads",
            {"name": title, "type": 11, "auto_archive_duration": 10080})
        if code not in (200, 201) or not isinstance(thread, dict):
            return 502, {"error": "discord thread create failed",
                         "http": code,
                         "detail": _discord_create_detail(code, thread)}
        starter = {"content": content or title}
        if file:
            starter["attachments"] = [{"id": 0, "filename": file[0]}]
        code, _msg = _discord_bot_post(
            f"/channels/{thread['id']}/messages", starter, file)
        if code not in (200, 201):
            return 502, {"error": "discord starter message failed",
                         "http": code,
                         "detail": _discord_create_detail(code, _msg)}
    tid = str(thread["id"])
    con = db(circle)
    con.execute(
        "INSERT INTO discussion_threads(thread_id,title,parent_id,"
        "parent_name,archived,last_message_id,state,fetched_at,"
        "description,image_url) VALUES(?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(thread_id) DO UPDATE SET title=excluded.title,"
        "description=excluded.description,fetched_at=excluded.fetched_at",
        (tid, title, parent, channel.get("name") or "", 0, tid, "open",
         int(time.time()), description, ""))
    con.commit()
    guild = CIRCLE_IDS[circle]
    return 201, {"ok": True, "thread_id": tid,
                 "url": f"https://discord.com/channels/{guild}/{tid}"}

_TOPIC_SIGNATURE = re.compile(
    r"\n\n— .*（project-trackerから作成）$")

def discussion_update(circle, thread_id, fields):
    """Edit a forum topic's title, description and image in
    Discord itself (2026-12-28: the launch-button message says
    フォーラムの作成・編集も可能, so editing must actually work).
    Title is the thread name (PATCH /channels/{id}); description
    and image live on the starter message. Discord only lets an
    author edit their own message, so description/image edits
    work on topics this app's bot created; for topics a person
    started in Discord, only the title can change from here and
    the error says so instead of pretending. The creator
    signature the app appends at creation is preserved."""
    thread_id = str(thread_id)
    title = str(fields.get("title") or "").strip()[:100]
    description = str(fields.get("description") or "").strip()[:2000]
    if not title:
        return 400, {"error": "title is required",
                     "detail": "スレッドタイトルは必須項目です。"}
    if not description:
        return 400, {"error": "description is required",
                     "detail": "説明は必須項目です。議題の内容を書いてください。"}
    if not os.environ.get("DISCORD_BOT_TOKEN", "").strip():
        return 503, {"error": "bot_not_configured",
                     "detail": "サーバーの .env に DISCORD_BOT_TOKEN が未設定のため、"
                               "議題を編集できません。"}
    file, image_error = _topic_image_file(fields)
    if image_error:
        return image_error
    remove_image = bool(fields.get("remove_image")) and not file
    con = db(circle)
    row = con.execute(
        "SELECT * FROM discussion_threads WHERE thread_id=?",
        (thread_id,)).fetchone()
    forum = discussion_forum_id(circle)
    if not row or str(row["parent_id"] or "") != str(forum or ""):
        return 404, {"error": "thread not found",
                     "detail": "その議題はこのサーバーのフォーラムに見つかりませんでした。"}
    code, channel = _discord_bot_get(f"/channels/{thread_id}")
    if code != 200 or not isinstance(channel, dict) \
            or str(channel.get("parent_id") or "") != str(forum or ""):
        return 502, {"error": "thread fetch failed", "http": code,
                     "detail": "Project TrackerのBotがその議題のスレッドを"
                               f"見られていません（Discord {code}）。フォーラムの権限で"
                               "Botのロールに「チャンネルを見る」を許可してください。"}
    starter = _thread_starter_message(thread_id)
    if not starter:
        return 502, {"error": "starter fetch failed",
                     "detail": "議題の最初のメッセージを取得できませんでした。"}
    content = starter.get("content") or ""
    sig = _TOPIC_SIGNATURE.search(content)
    signature = sig.group(0) if sig else ""
    current_description = content[:sig.start()] if sig else content
    attachments = starter.get("attachments") or []
    first_image = next(
        (a for a in attachments
         if str(a.get("content_type") or "").startswith("image/")), None)
    message_changed = (description != current_description.strip()
                       or bool(file)
                       or (remove_image and first_image is not None))
    author_id = str((starter.get("author") or {}).get("id") or "")
    bot_id = os.environ.get("DISCORD_CLIENT_ID", "").strip()
    if message_changed and bot_id and author_id != bot_id:
        return 403, {"error": "starter not editable",
                     "detail": "この議題の説明と画像は、Discordで投稿した本人しか"
                               "編集できません（Discordの仕様で、Botは他人のメッセージを"
                               "編集できません）。このアプリから作成した議題は説明・画像も"
                               "編集できます。タイトルだけなら、説明と画像を変えずに"
                               "保存すれば変更できます。"}
    image_url = row["image_url"] or ""
    if message_changed:
        payload = {"content": description + signature}
        if file or (remove_image and first_image is not None):
            # API v10: attachments lists everything that stays,
            # retained by snowflake plus the new upload as id 0.
            keep = [{"id": str(a["id"])} for a in attachments
                    if a is not first_image and a.get("id")]
            if file:
                keep.append({"id": 0, "filename": file[0]})
            payload["attachments"] = keep
        code, msg = _discord_bot_request(
            "PATCH",
            f"/channels/{thread_id}/messages/{starter['id']}",
            payload, file)
        if code != 200 or not isinstance(msg, dict):
            return 502, {"error": "discord message edit failed",
                         "http": code,
                         "detail": _discord_create_detail(code, msg)}
        image_url = ""
        for a in msg.get("attachments") or []:
            if str(a.get("content_type") or "").startswith("image/"):
                image_url = a.get("url") or ""
                break
    if title != (channel.get("name") or ""):
        code, thread = _discord_bot_request(
            "PATCH", f"/channels/{thread_id}", {"name": title})
        if code != 200 or not isinstance(thread, dict):
            return 502, {"error": "discord thread rename failed",
                         "http": code,
                         "detail": "議題のタイトル変更に失敗しました"
                                   f"（{code}）。フォーラムの権限でProject Trackerの"
                                   "Botのロールに「スレッドの管理」を許可してください。"
                                   + ("説明・画像の変更は反映済みです。"
                                      if message_changed else "")}
    con.execute(
        "UPDATE discussion_threads SET title=?,description=?,"
        "image_url=? WHERE thread_id=?",
        (title, description, image_url, thread_id))
    con.commit()
    return 200, {"ok": True, "thread_id": thread_id, "title": title,
                 "description": description, "image_url": image_url}

def refresh_discussion_threads(circle, max_age=3600):
    """Sync the thread list from Discord when a bot token is configured
    (same DISCORD_BOT_TOKEN as the team-role roster; the bot needs to
    see the channels). Without a token, or on failure, the cached list
    is served as-is. State is preserved across syncs; threads deleted
    in Discord are pruned only after a fully successful fetch."""
    con = db(circle)
    forum = discussion_forum_id(circle)
    cached = rows(con, "SELECT thread_id,parent_id,fetched_at"
                       " FROM discussion_threads")
    mine = [c for c in cached if str(c["parent_id"] or "") == str(forum)]
    fresh = mine and (time.time()
                      - max(c["fetched_at"] or 0 for c in mine) < max_age)
    # An empty forum has no cached rows, so freshness alone never
    # held and every load refetched (~1s). The attempt stamp is
    # the negative cache; DEFER_REFRESH serves the cache as-is.
    if fresh or DEFER_REFRESH or _attempt_recent(
            circle, "discussion_refresh_attempt_at", max_age) \
            or not os.environ.get("DISCORD_BOT_TOKEN", "").strip():
        return
    _mark_attempt(circle, "discussion_refresh_attempt_at")
    guild = CIRCLE_IDS[circle]
    code, channels = _discord_bot_get(f"/guilds/{guild}/channels")
    if code != 200 or not isinstance(channels, list):
        return
    code, active = _discord_bot_get(f"/guilds/{guild}/threads/active")
    if code != 200 or not isinstance(active, dict):
        return
    parents = {str(c["id"]): c.get("name") or "" for c in channels}
    # Remember the forum list for the admin setting's candidates.
    _set_setting(circle, "discussion_forums", json.dumps(
        [{"id": str(c["id"]), "name": c.get("name") or ""}
         for c in channels if c.get("type") in (15, 16)],
        ensure_ascii=False))
    threads = {}
    for t in active.get("threads") or []:
        threads[str(t["id"])] = t
    complete = True
    for c in channels:
        if str(c["id"]) != str(forum):
            continue
        if any(x in (c.get("name") or "")
               for x in DISCUSSION_EXCLUDE_PARENTS):
            continue
        for kind in ("public", "private"):
            before = None
            while True:
                qs = "?limit=100" + (f"&before={before}" if before else "")
                code, data = _discord_bot_get(
                    f"/channels/{c['id']}/threads/archived/{kind}{qs}")
                if code in (403, 404):
                    break  # cannot see them; not a fetch failure
                if code != 200 or not isinstance(data, dict):
                    complete = False
                    break
                batch = data.get("threads") or []
                for t in batch:
                    threads.setdefault(str(t["id"]), t)
                if not data.get("has_more") or not batch:
                    break
                before = (batch[-1].get("thread_metadata") or {}).get(
                    "archive_timestamp")
                if not before:
                    break
    now = int(time.time())
    seen = set()
    for tid, t in threads.items():
        if str(t.get("parent_id") or "") != str(forum):
            continue
        parent_name = parents.get(str(t.get("parent_id") or ""), "")
        if any(x in parent_name for x in DISCUSSION_EXCLUDE_PARENTS):
            continue
        seen.add(tid)
        md = t.get("thread_metadata") or {}
        con.execute(
            "INSERT INTO discussion_threads(thread_id,title,parent_id,"
            "parent_name,archived,last_message_id,state,fetched_at)"
            " VALUES(?,?,?,?,?,?,?,?)"
            " ON CONFLICT(thread_id) DO UPDATE SET title=excluded.title,"
            "parent_id=excluded.parent_id,parent_name=excluded.parent_name,"
            "archived=excluded.archived,"
            "last_message_id=excluded.last_message_id,"
            "fetched_at=excluded.fetched_at",
            (tid, t.get("name") or "", str(t.get("parent_id") or ""),
             parent_name, int(bool(md.get("archived"))),
             str(t.get("last_message_id") or ""), "open", now))
    # Description/image are editable now (in this app and in
    # Discord), so refresh them from the starter message on every
    # sync instead of caching the first version forever. The
    # creator signature is stripped so the edit form shows the
    # description itself. A failed fetch keeps the cached values.
    for tid in seen:
        starter = _thread_starter_message(tid)
        if not starter:
            continue
        desc = _TOPIC_SIGNATURE.sub(
            "", starter.get("content") or "")[:4000]
        image = ""
        for a in starter.get("attachments") or []:
            if str(a.get("content_type") or "").startswith("image/"):
                image = a.get("url") or ""
                break
        con.execute("UPDATE discussion_threads SET description=?,"
                    "image_url=? WHERE thread_id=?", (desc, image, tid))
    if complete:
        for row in mine:
            if row["thread_id"] not in seen:
                con.execute("DELETE FROM discussion_threads"
                            " WHERE thread_id=?", (row["thread_id"],))
    con.commit()

def guild_role_names(circle):
    """{role_id: name} for the server's Discord roles, from the
    bot (GET /guilds/{id}/roles), cached 1h in app_settings.
    Without a token or on failure the cache (possibly empty) is
    served."""
    roles = {}
    raw = _setting(circle, "guild_role_names")
    cached_at = 0
    if raw:
        try:
            data = json.loads(raw)
            roles = {str(k): str(v) for k, v in
                     (data.get("roles") or {}).items()}
            cached_at = int(data.get("at") or 0)
        except (ValueError, TypeError, AttributeError):
            roles = {}
    if not DEFER_REFRESH and time.time() - cached_at >= 3600:
        code, data = _discord_bot_get(
            f"/guilds/{CIRCLE_IDS[circle]}/roles")
        fresh = {}
        if code == 200 and isinstance(data, list):
            fresh = {str(r["id"]): str(r.get("name") or "")
                     for r in data if isinstance(r, dict) and r.get("id")}
        if fresh:
            roles = fresh
        # Stamp even on failure/empty: negative cache for the TTL.
        _set_setting(circle, "guild_role_names", json.dumps(
            {"at": int(time.time()), "roles": roles},
            ensure_ascii=False))
    return roles

def member_role_payload(circle):
    """Admin-only setting: which Discord role's holders count as
    members. Only sent to admins (see dashboard); everyone else
    just sees the resulting roster. Candidates exclude @everyone
    (its id is the guild id; choosing it would mean everyone,
    which the unset choice already says)."""
    role_id, explicitly_set = member_role_setting(circle)
    names = guild_role_names(circle)
    roles = [{"id": rid, "name": name or rid}
             for rid, name in names.items()
             if rid != CIRCLE_IDS[circle]]
    if role_id and role_id not in [r["id"] for r in roles]:
        roles.append({"id": role_id, "name": names.get(role_id) or role_id})
    roles.sort(key=lambda r: r["name"])
    return {"role_id": role_id,
            "role_name": names.get(role_id) if role_id else None,
            "explicitly_set": explicitly_set,
            "roles": roles}

def set_member_role_setting(circle, fields, actor=None):
    """Set / clear the member role (admin only, checked by the
    route). Empty role_id = unset: every human member of the
    server counts. A set role must be one of the server's roles
    as last seen by the bot."""
    role_id = str(fields.get("role_id") or "").strip()
    if role_id:
        if not role_id.isdigit() or role_id == CIRCLE_IDS[circle] \
                or role_id not in guild_role_names(circle):
            return 400, {"error": "unknown role",
                         "detail": "そのロールは候補にありません。"}
    _set_setting(circle, "member_role_id", role_id, actor)
    return 200, {"ok": True,
                 "member_role_setting": member_role_payload(circle)}


def guild_role_list(circle):
    """[{id, name, position, managed}] for the server's Discord
    roles, from the bot (GET /guilds/{id}/roles), cached 1h in
    app_settings. Position is Discord's own ordering (higher =
    higher in the role list). Without a token or on failure the
    cache (possibly empty) is served, falling back to the
    id->name cache guild_role_names keeps."""
    roles, cached_at = [], 0
    raw = _setting(circle, "guild_roles")
    if raw:
        try:
            data = json.loads(raw)
            roles = [r for r in (data.get("roles") or [])
                     if isinstance(r, dict) and r.get("id")]
            cached_at = int(data.get("at") or 0)
        except (ValueError, TypeError, AttributeError):
            roles, cached_at = [], 0
    # A cache from before permissions were kept cannot answer
    # "does this role carry Administrator", so refresh it too.
    if not DEFER_REFRESH and (time.time() - cached_at >= 3600 or (
            roles and any("permissions" not in r for r in roles))):
        code, data = _discord_bot_get(
            f"/guilds/{CIRCLE_IDS[circle]}/roles")
        if code == 200 and isinstance(data, list):
            fresh = [{"id": str(r["id"]),
                      "name": str(r.get("name") or ""),
                      "position": int(r.get("position") or 0),
                      "managed": bool(r.get("managed")),
                      "permissions": str(r.get("permissions") or "0")}
                     for r in data
                     if isinstance(r, dict) and r.get("id")]
            if fresh:
                roles = fresh
            _set_setting(circle, "guild_roles", json.dumps(
                {"at": int(time.time()), "roles": roles},
                ensure_ascii=False))
    if not roles:
        roles = [{"id": rid, "name": name, "position": 0,
                  "managed": False, "permissions": "0"}
                 for rid, name in guild_role_names(circle).items()]
    return roles

def guild_owner_id(circle):
    """The server owner's Discord ID, from the bot
    (GET /guilds/{id}), cached 1h in app_settings. None when the
    bot cannot answer. Needed so a linked subaccount of the
    owner is recognised as the same person (server administrator)
    as the main account, which the subaccount's own session
    cannot show."""
    raw = _setting(circle, "guild_owner")
    owner, cached_at = None, 0
    if raw:
        try:
            data = json.loads(raw)
            owner = str(data.get("owner_id") or "") or None
            cached_at = int(data.get("at") or 0)
        except (ValueError, TypeError, AttributeError):
            owner, cached_at = None, 0
    if not DEFER_REFRESH and time.time() - cached_at >= 3600:
        code, data = _discord_bot_get(f"/guilds/{CIRCLE_IDS[circle]}")
        if code == 200 and isinstance(data, dict) and data.get("owner_id"):
            owner = str(data["owner_id"])
        _set_setting(circle, "guild_owner", json.dumps(
            {"at": int(time.time()), "owner_id": owner}))
    return owner

def _person_is_server_admin(circle, account_ids, role_ids):
    """Server administrator judged on the person, not the account
    that happened to log in: any linked account owning the server,
    or any role held by any linked account (the @everyone role
    included) carrying the Administrator permission (0x8), counts.
    Returns (is_admin, checked) -- checked False when the bot
    could not answer, so callers keep the session-based judgement
    and its refresh flag."""
    owner = guild_owner_id(circle)
    if owner and owner in [str(x) for x in account_ids]:
        return True, True
    roles = guild_role_list(circle)
    if not roles and owner is None:
        return False, False
    held = {str(x) for x in role_ids or []}
    held.add(CIRCLE_IDS[circle])  # @everyone
    for r in roles:
        if r["id"] in held:
            try:
                if int(r.get("permissions") or 0) & 0x8:
                    return True, True
            except (TypeError, ValueError):
                pass
    return False, bool(roles or owner)

def _fetch_person_member_rows(circle, account_ids, person_rows):
    """Fill person_rows for linked accounts missing/stale in the
    guild-member cache by fetching each account individually via
    the bot (GET /guilds/{id}/members/{user_id}). The full member
    list needs the Server Members intent and can be empty/stale;
    without this, a subaccount of an admin-role holder did not
    inherit admin/manager/team roles held only by the main
    account, so 管理者設定 stayed hidden and admin operations
    were refused. Fresh rows are upserted into discord_members;
    a 404 (not in this server) is remembered for 1h so the
    dashboard does not refetch on every load."""
    if DEFER_REFRESH:
        return
    now = int(time.time())
    for aid in account_ids:
        aid = str(aid)
        row = person_rows.get(aid)
        if row is not None and now - (row.get("fetched_at") or 0) < 3600:
            continue
        miss_key = f"person_member_miss_{aid}"
        try:
            if now - int(_setting(circle, miss_key) or 0) < 3600:
                continue
        except (TypeError, ValueError):
            pass
        code, m = _discord_bot_get(
            f"/guilds/{CIRCLE_IDS[circle]}/members/{aid}")
        if code == 404:
            _set_setting(circle, miss_key, str(now))
            person_rows.pop(aid, None)
            continue
        if code != 200 or not isinstance(m, dict):
            continue
        u = m.get("user") or {}
        if not u.get("id") or u.get("bot"):
            continue
        avatar = u.get("avatar")
        fresh = {
            "member_id": str(u["id"]),
            "name": m.get("nick") or u.get("global_name")
                    or u.get("username") or "",
            "username": u.get("username") or "",
            "roles": json.dumps(m.get("roles") or []),
            "fetched_at": now,
            "avatar_url": (f"https://cdn.discordapp.com/avatars/"
                           f"{u['id']}/{avatar}.png?size=64")
                          if avatar else None}
        person_rows[aid] = fresh
        con = db(circle)
        con.execute(
            "INSERT OR REPLACE INTO discord_members"
            "(member_id,name,username,roles,fetched_at,avatar_url)"
            " VALUES(?,?,?,?,?,?)",
            (fresh["member_id"], fresh["name"], fresh["username"],
             fresh["roles"], fresh["fetched_at"], fresh["avatar_url"]))
        con.commit()
    return person_rows

def _role_holders(circle):
    """{role_id: [{name, discord_id}]} from the cached Discord
    member list (human members only; bots never enter it)."""
    holders = {}
    links = identity_links()
    names = {}
    for m in discord_guild_members(circle):
        names[str(m["member_id"])] = m["name"]
    for m in discord_guild_members(circle):
        try:
            roles = json.loads(m.get("roles") or "[]")
        except ValueError:
            roles = []
        # Holders are people, not accounts: a role held by a
        # subaccount (or by both accounts) counts once, as the
        # main account.
        cid, cname = canonical_person(
            m["member_id"], m["name"], links)
        entry = {"name": names.get(cid) or cname,
                 "discord_id": cid}
        for rid in roles:
            lst = holders.setdefault(str(rid), [])
            if not any(e["discord_id"] == cid for e in lst):
                lst.append(entry)
    return holders

def role_import_payload(circle):
    """Admin-only candidates for importing Discord roles as
    sections: every role except @everyone, in Discord's role
    order, with how many human members hold it and whether a
    section already carries it (linked by role ID, or an
    unlinked section of the same name that importing would
    adopt). Only sent to admins (see dashboard)."""
    con = db(circle)
    holders = _role_holders(circle)
    by_role, by_name = {}, {}
    for r in rows(con, "SELECT id,name,discord_role_id FROM sections"):
        if r.get("discord_role_id"):
            by_role[str(r["discord_role_id"])] = r
        by_name.setdefault((r["name"] or "").lower(), r)
    out = []
    for role in guild_role_list(circle):
        if role["id"] == CIRCLE_IDS[circle]:
            continue
        existing = by_role.get(role["id"]) or by_name.get(
            role["name"].lower())
        out.append({
            "id": role["id"], "name": role["name"],
            "position": role.get("position") or 0,
            "managed": bool(role.get("managed")),
            "member_count": len(holders.get(role["id"], [])),
            "section_id": existing["id"] if existing else None,
            "section_name": existing["name"] if existing else None,
            "linked": bool(existing
                           and str(existing.get("discord_role_id") or "")
                           == role["id"])})
    out.sort(key=lambda r: (-r["position"], r["name"]))
    return {"roles": out}

def import_roles_as_sections(circle, fields, actor=None):
    """Import the chosen Discord roles as sections (admin only,
    checked by the route). The role name becomes the section
    name. A section already linked to the role is reused (and
    renamed if the role was renamed, unless that name is taken);
    an unlinked section of the same name is adopted and linked;
    otherwise a new top-level section is created. Holders of the
    role become members of the section (include_members, default
    on) without losing their role-within-section or other
    sections; people are only removed again when sync_members is
    explicitly on. Nothing is written back to Discord."""
    raw_ids = fields.get("role_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return 400, {"error": "role_ids is required",
                     "detail": "インポートするロールを選んでください。"}
    role_ids, seen = [], set()
    for rid in raw_ids:
        rid = str(rid or "").strip()
        if rid and rid not in seen:
            seen.add(rid)
            role_ids.append(rid)
    if not role_ids:
        return 400, {"error": "role_ids is required",
                     "detail": "インポートするロールを選んでください。"}
    roles = {r["id"]: r for r in guild_role_list(circle)}
    for rid in role_ids:
        if rid == CIRCLE_IDS[circle] or rid not in roles:
            return 400, {"error": "unknown role",
                         "detail": "そのロールは候補にありません。"}
    include_members = fields.get("include_members", True)
    include_members = True if include_members is None \
        else bool(include_members)
    sync_members = bool(fields.get("sync_members")) and include_members
    holders = _role_holders(circle)
    if include_members and not discord_guild_members(circle):
        return 502, {
            "error": "discord_members_unavailable",
            "detail": ("Discordのメンバー一覧を取得できないため、"
                       "ロール保持者をセクションに入れられません。"
                       "Botの参加とServer Members intentを確認してください。")}
    con = db(circle)
    now = int(time.time())
    results = []
    for rid in role_ids:
        name = re.sub(r"\s+", " ", roles[rid]["name"]).strip()[:60] \
            or rid
        row = con.execute(
            "SELECT id,name FROM sections WHERE discord_role_id=?",
            (rid,)).fetchone()
        created = adopted = renamed = False
        if row is None:
            row = con.execute(
                "SELECT id,name FROM sections"
                " WHERE lower(name)=lower(?)"
                " AND (discord_role_id IS NULL OR discord_role_id='')",
                (name,)).fetchone()
            if row is not None:
                adopted = True
                con.execute(
                    "UPDATE sections SET discord_role_id=?,"
                    "updated_by=?,updated_at=? WHERE id=?",
                    (rid, str(actor or ""), now, row[0]))
        if row is None:
            sort_order = (con.execute(
                "SELECT MAX(sort_order) FROM sections"
                " WHERE parent_id IS NULL").fetchone()[0] or 0) + 1
            section_id = con.execute(
                "INSERT INTO sections"
                "(name,leader_key,leader_discord_id,leader_name,"
                "updated_by,updated_at,parent_id,in_task_filter,"
                "sort_order,discord_role_id)"
                " VALUES(?,NULL,NULL,NULL,?,?,NULL,1,?,?)",
                (name, str(actor or ""), now, sort_order,
                 rid)).lastrowid
            created = True
        else:
            section_id = row[0]
            if row[1] != name and not con.execute(
                    "SELECT 1 FROM sections WHERE lower(name)=lower(?)"
                    " AND id<>?", (name, section_id)).fetchone():
                con.execute(
                    "UPDATE sections SET name=?,updated_by=?,"
                    "updated_at=? WHERE id=?",
                    (name, str(actor or ""), now, section_id))
                renamed = True
            else:
                name = row[1]
        added = removed = 0
        member_count = len(holders.get(rid, []))
        if include_members:
            current = {r[0] for r in con.execute(
                "SELECT member_key FROM member_sections"
                " WHERE section_id=?", (section_id,))}
            holder_keys = set()
            for e in holders.get(rid, []):
                key = _member_key(e)
                holder_keys.add(key)
                if key not in current:
                    con.execute(
                        "INSERT OR IGNORE INTO member_sections"
                        "(member_key,section_id,discord_id,name,role,"
                        "updated_by,updated_at) VALUES(?,?,?,?,?,?,?)",
                        (key, section_id, e.get("discord_id"),
                         e["name"], "", str(actor or ""), now))
                    added += 1
            if sync_members:
                # Only people identified by Discord ID are removed:
                # a name-only entry cannot be told apart from a
                # holder, so it stays.
                for key in current - holder_keys:
                    if str(key).isdigit():
                        con.execute(
                            "DELETE FROM member_sections"
                            " WHERE member_key=? AND section_id=?",
                            (key, section_id))
                        removed += 1
        results.append({"role_id": rid, "name": name,
                        "section_id": section_id,
                        "created": created, "adopted": adopted,
                        "renamed": renamed,
                        "member_count": member_count,
                        "added": added, "removed": removed})
    con.commit()
    return 200, {"ok": True, "imported": results,
                 "role_import": role_import_payload(circle)}

def _identity_candidates(circle):
    """Accounts an admin can choose when linking a subaccount to
    its main account by hand: this server's human members only
    (all of them, not only those counted as members -- either
    account may lack the member role). People known to the app
    from tickets/sections are NOT added: they may belong to
    another circle sharing this backend, and other circles'
    members must not show up here (2026-12-28 user report).
    Names and usernames are labels only; the link is by Discord
    ID, never by name matching."""
    people = {}
    def _add(name, username, discord_id):
        uid = str(discord_id or "")
        if not uid or not name:
            return
        cur = people.setdefault(uid, {"name": name,
                                      "username": username or "",
                                      "discord_id": uid})
        if username and not cur.get("username"):
            cur["username"] = username
    discord = discord_guild_members(circle)
    if discord:
        for m in discord:
            _add(m["name"], m.get("username"), m["member_id"])
    else:
        # Bnder's list is this guild's own members; still scoped
        # to this circle, unlike the app-known union.
        for m in bnder_members(circle):
            _add(m["name"], m.get("username"), m["member_id"])
    bots = bot_member_ids(circle, list(people))
    out = [e for uid, e in people.items() if uid not in bots]
    return sorted(out, key=lambda e: (e["name"], e["username"]))

def identity_payload(circle):
    """Admin-only same-person account links and the accounts
    choosable for a new link. Only sent to admins (see
    dashboard): everyone else just sees each person once."""
    links = identity_links()
    candidates = _identity_candidates(circle)
    by_id = {e["discord_id"]: e for e in candidates}
    out = []
    for alias, row in sorted(links.items(),
                             key=lambda kv: kv[1].get("primary_name") or ""):
        primary = str(row.get("primary_id") or "")
        # Links are stored globally (one link covers every circle),
        # but a circle's admin settings show only links touching
        # this server: a link between two accounts of another
        # circle is that circle's business, not visible here.
        if alias not in by_id and primary not in by_id:
            continue
        out.append({
            "alias_id": alias,
            "alias_name": (by_id.get(alias) or {}).get("name")
                          or row.get("alias_name") or alias,
            "alias_username": (by_id.get(alias) or {}).get("username") or "",
            "primary_id": primary,
            "primary_name": (by_id.get(primary) or {}).get("name")
                            or row.get("primary_name") or primary,
            "primary_username": (by_id.get(primary) or {}).get("username") or "",
        })
    return {"links": out, "candidates": candidates}

def _fold_identity_into_primary(circle, alias_id, primary_id,
                                primary_name, actor=None):
    """Move one circle's org-chart data from a subaccount to its
    main account when linking: section memberships union (the
    main account's role in a section wins), the general role,
    section leadership and the representative slot. Ticket
    assignments keep the account they were made with and are
    folded only when shown/counted, so unlinking restores them."""
    con = db(circle)
    now = int(time.time())
    local_name = primary_name
    for table in ("discord_members", "bnder_members"):
        row = con.execute(
            f"SELECT name FROM {table} WHERE member_id=?",
            (primary_id,)).fetchone()
        if row and row[0]:
            local_name = row[0]
            break
    for r in rows(con, "SELECT * FROM member_sections"
                       " WHERE member_key=?", (alias_id,)):
        cur = con.execute(
            "SELECT role FROM member_sections"
            " WHERE member_key=? AND section_id=?",
            (primary_id, r["section_id"])).fetchone()
        if cur is None:
            con.execute(
                "INSERT OR IGNORE INTO member_sections"
                "(member_key,section_id,discord_id,name,role,"
                "updated_by,updated_at) VALUES(?,?,?,?,?,?,?)",
                (primary_id, r["section_id"], primary_id, local_name,
                 r.get("role") or "", str(actor or ""), now))
        elif not cur[0] and r.get("role"):
            con.execute(
                "UPDATE member_sections SET role=?,updated_by=?,"
                "updated_at=? WHERE member_key=? AND section_id=?",
                (r["role"], str(actor or ""), now,
                 primary_id, r["section_id"]))
    con.execute("DELETE FROM member_sections WHERE member_key=?",
                (alias_id,))
    alias_role = con.execute(
        "SELECT role FROM member_roles WHERE member_key=?",
        (alias_id,)).fetchone()
    if alias_role and alias_role[0] and not con.execute(
            "SELECT 1 FROM member_roles WHERE member_key=?",
            (primary_id,)).fetchone():
        con.execute(
            "INSERT OR REPLACE INTO member_roles"
            "(member_key,discord_id,name,role,updated_by,updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (primary_id, primary_id, local_name, alias_role[0],
             str(actor or ""), now))
    con.execute("DELETE FROM member_roles WHERE member_key=?",
                (alias_id,))
    con.execute(
        "UPDATE sections SET leader_key=?,leader_discord_id=?,"
        "leader_name=?,updated_by=?,updated_at=?"
        " WHERE leader_key=?",
        (primary_id, primary_id, local_name, str(actor or ""),
         now, alias_id))
    for r in rows(con, "SELECT section_id FROM section_leaders"
                       " WHERE member_key=?", (alias_id,)):
        con.execute(
            "INSERT OR IGNORE INTO section_leaders"
            "(section_id,member_key,discord_id,name,updated_by,"
            "updated_at) VALUES(?,?,?,?,?,?)",
            (r["section_id"], primary_id, primary_id, local_name,
             str(actor or ""), now))
    con.execute("DELETE FROM section_leaders WHERE member_key=?",
                (alias_id,))
    con.execute(
        "UPDATE org_representative SET member_key=?,discord_id=?,"
        "name=?,updated_by=?,updated_at=? WHERE member_key=?",
        (primary_id, primary_id, local_name, str(actor or ""),
         now, alias_id))
    con.commit()

def set_identity_link(circle, fields, actor=None):
    """Link a subaccount to its main account, or unlink one
    (admin only, checked by the route). Manual only: both
    accounts are chosen from this server's members, because a
    subaccount often uses a different name and cannot be matched
    by name or username. The link applies to every circle
    sharing this backend, so linking once covers the other circle and
    the example circle alike."""
    action = str(fields.get("action") or "link").strip()
    alias_id = str(fields.get("alias_id") or "").strip()
    if action == "unlink":
        if not alias_id:
            return 400, {"error": "alias_id is required"}
        # Same scoping as the listing: only links touching this
        # server can be managed from this server's admin settings.
        row = identity_links().get(alias_id)
        if row is not None:
            here = {e["discord_id"]
                    for e in _identity_candidates(circle)}
            if alias_id not in here and \
                    str(row.get("primary_id") or "") not in here:
                return 404, {"error": "identity link not found",
                             "detail": "その紐づけは見つかりませんでした。"}
        con = _identity_db()
        cur = con.execute(
            "DELETE FROM identity_links WHERE alias_id=?",
            (alias_id,))
        con.commit()
        con.close()
        _IDENTITY_CACHE.clear()
        if not cur.rowcount:
            return 404, {"error": "identity link not found",
                         "detail": "その紐づけは見つかりませんでした。"}
        return 200, {"ok": True, "identity_links": identity_payload(circle)}
    if action != "link":
        return 400, {"error": "action must be link or unlink"}
    primary_id = str(fields.get("primary_id") or "").strip()
    if not alias_id or not primary_id:
        return 400, {"error": "alias_id and primary_id are required",
                     "detail": "サブアカウントと本アカウントの両方を選んでください。"}
    if alias_id == primary_id:
        return 400, {"error": "same account",
                     "detail": "同じアカウント同士は紐づけられません。"}
    candidates = {e["discord_id"]: e
                  for e in _identity_candidates(circle)}
    alias = candidates.get(alias_id)
    primary = candidates.get(primary_id)
    if alias is None or primary is None:
        return 404, {"error": "account not found",
                     "detail": "選んだアカウントがこのサーバーのメンバーに見つかりませんでした。"}
    links = identity_links()
    existing = links.get(alias_id)
    if existing and str(existing.get("primary_id")) == primary_id:
        return 200, {"ok": True, "identity_links": identity_payload(circle)}
    if existing:
        return 409, {"error": "already linked",
                     "detail": "そのサブアカウントは既に別の本アカウントに紐づいています。先に解除してください。"}
    if primary_id in links:
        return 400, {"error": "primary is a subaccount",
                     "detail": "本アカウント側が既にサブアカウントとして紐づいています。本アカウントそのものを選んでください。"}
    if any(str(r.get("primary_id")) == alias_id
           for r in links.values()):
        return 400, {"error": "alias is a main account",
                     "detail": "サブアカウント側に既に別のアカウントが紐づいています。先にそちらを解除してください。"}
    # Fold org data in every circle sharing this backend (only
    # DBs that already exist; a locked deployment touches only
    # its own circle).
    circles = [circle] if LOCKED_CIRCLE else [
        c for c in CIRCLES
        if c == circle or os.path.exists(os.path.join(DATA, c + ".db"))]
    for c in circles:
        _fold_identity_into_primary(c, alias_id, primary_id,
                                    primary["name"], actor)
    con = _identity_db()
    con.execute(
        "INSERT OR REPLACE INTO identity_links"
        "(alias_id,primary_id,alias_name,primary_name,updated_by,"
        "updated_at) VALUES(?,?,?,?,?,?)",
        (alias_id, primary_id, alias["name"], primary["name"],
         str(actor or ""), int(time.time())))
    con.commit()
    con.close()
    _IDENTITY_CACHE.clear()
    return 200, {"ok": True, "identity_links": identity_payload(circle)}

def mention_names(circle):
    """Names for rendering Discord mentions in descriptions and
    comments: user mentions resolve to the member's name, role
    mentions (<@&id>) to the role's name (e.g. 立体が得意なフレンズ),
    instead of showing the raw <@&...> text. Unknown mentions
    stay as-is in the frontend."""
    users = {}
    try:
        users = {str(k): v for k, v in _member_name_by_id(circle).items()}
    except Exception:
        users = {}
    return {"users": users, "roles": guild_role_names(circle)}

def discussion_payload(circle):
    refresh_discussion_threads(circle)
    con = db(circle)
    guild = CIRCLE_IDS[circle]
    items = rows(con, "SELECT * FROM discussion_threads"
                      " WHERE parent_id=?"
                      " ORDER BY CAST(COALESCE(NULLIF(last_message_id,''),'0')"
                      " AS INTEGER) DESC, thread_id DESC",
                 (str(discussion_forum_id(circle) or ""),))
    return [{"id": d["thread_id"], "title": d["title"],
             "state": d["state"] if d["state"] in DISCUSSION_STATES else "open",
             "description": d.get("description") or "",
             "image_url": d.get("image_url") or "",
             "url": f"https://discord.com/channels/{guild}/{d['thread_id']}"}
            for d in items]

def discussion_set_state(circle, thread_id, fields):
    state = str(fields.get("state") or "")
    if state not in DISCUSSION_STATES:
        return 400, {"error": "state must be open, resolved or rejected"}
    con = db(circle)
    cur = con.execute("UPDATE discussion_threads SET state=?"
                      " WHERE thread_id=?", (state, str(thread_id)))
    if cur.rowcount == 0:
        return 404, {"error": "thread not found"}
    con.commit()
    return 200, {"ok": True, "thread_id": str(thread_id), "state": state}

WAITING_STATES = ("request_unanswered", "opinion_not_obtained")

def _bigrams(text):
    clean = _norm_title(text)
    return {clean[i:i+2] for i in range(len(clean) - 1)}

def _title_match(a, b):
    """Does ticket title b correspond to pending-request title a?
    Exact/containment after normalization, or strong bigram overlap.
    Deliberately conservative: a wrong auto-complete hides real work."""
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    short, long = sorted((na, nb), key=len)
    if len(short) >= 4 and short in long:
        return True
    ga, gb = _bigrams(a), _bigrams(b)
    if not ga or not gb:
        return False
    dice = 2 * len(ga & gb) / (len(ga) + len(gb))
    return dice >= 0.62

def reconcile_waiting(con):
    """Assignment-pending items complete themselves once a corresponding
    ticket exists (created here or in Bnder). Items too small for a
    ticket are closed with the 完了 button instead. Returns count."""
    waiting = rows(con, "SELECT * FROM reminders WHERE done=0 AND state IN (?,?)",
                   WAITING_STATES)
    if not waiting:
        return 0
    tickets = rows(con, "SELECT id,title FROM tickets WHERE status!='deleted'")
    done = 0
    for w in waiting:
        hits = [t for t in tickets if _title_match(w["title"], t["title"])]
        if len(hits) == 1:
            con.execute("UPDATE reminders SET done=1,ticket_id=? WHERE id=?",
                        (hits[0]["id"], w["id"]))
            done += 1
    if done:
        con.commit()
    return done

def waiting_complete(circle, wid):
    con = db(circle)
    row = con.execute("SELECT id FROM reminders WHERE id=? AND state IN (?,?)",
                      (wid, *WAITING_STATES)).fetchone()
    if row is None:
        return 404, {"error": "waiting item not found"}
    con.execute("UPDATE reminders SET done=1 WHERE id=?", (wid,))
    con.commit()
    return 200, {"ok": True, "completed_waiting_id": wid}

# ------------------------------------------------------- DM reminders
# Division of labour among the three bots (2026-12-28 user: the
# worst case is the progress-check bot, Project Tracker and
# Bnder all nagging about the same thing). Bnder's Task Manager
# (bnder.net/help/notifications and /help/tasks, checked
# 2026-12-28) notifies about what it knows: task assignment (not
# when self-assigned or direct notifications are off, and not to
# People teams of 10+), a deadline due within 12 hours, a missed
# deadline (past 12 hours; high/urgent also past 36 hours),
# repeats, new comments to assignees/previous commenters,
# subscriber updates, and a milestone due within 6 hours (to the
# project manager, when it still has undone tasks). Delivery
# follows each person's settings (browser push may come first;
# per-person/per-project muting exists), so this division
# assumes Bnder notifications are left enabled. Project Tracker
# must not duplicate any of that. The progress-check bot
# (Message Helper, kft-progress-check cron) covers only what
# neither Bnder nor this app can see: replies/feedback/opinions
# waiting in a conversation thread that is neither a ticket nor
# an assignment-pending item, and agreed work with no deadline
# (which neither Bnder nor this app ever nags about). Its cron
# instructions carry the same division and yield on everything
# below.
# What Bnder cannot cover, because it lives only in this app
# (2026-12-28 user instruction: leave what Task Manager can do to
# Task Manager, DM from Project Tracker only for the rest, with a
# button that launches the Activity straight to the item):
#   - 担当依頼中 items: no ticket exists yet, so Bnder has nothing
#     to remind about. The person has not agreed to anything.
#   - Assignment-pending on a ticket (agreement not yet given):
#     Bnder does not know the person has not agreed.
#   - Sub assignees' deadlines: 主担当/副担当 are app-only and
#     never sent to Bnder, so a sub assignee gets no Bnder DM.
#   - The main assignee of a ticket not yet in Bnder: Bnder has
#     no such task.
# A linked ticket's main-assignee deadline and milestones stay
# with Bnder. Where Bnder is not introduced at all (no API key
# for that server, 2026-12-28 user instruction), Project Tracker
# covers Bnder's share too: a DM when someone is newly assigned
# (not to the assigner themselves), a DM to assignees and
# previous commenters when a comment is posted (comments are
# kept in this app then, since there is no Bnder to hold them),
# every assignee's deadline including a stale linked ticket's
# main assignee, and a milestone DM the day before and on the
# day when its project still has undone tickets (to the circle
# representative, or to the main assignees of the undone tickets
# when no representative is set). The DM wording drops the
# "Task Managerでまかなえない分だけ" line in that case.
# the other circle shows no 担当依頼中 (display and patrol
# additions are off there), so no assignment-pending DM is sent
# for it either; sub/unlinked deadline DMs still apply.
# Sending is one DM per person per run (chunked only when the
# items outnumber Discord's 5 action rows), items listed with a
# launch button each. The button is a component button, never a
# link button / browser URL (2026-12-28 user: a browser URL
# exposes and lets people rewrite the parameters): its custom_id
# carries the destination ("launch-project-tracker:<guild_id>:
# ticket:<id>:<n>" or "...:waiting:<n>"), the Interactions
# endpoint answers LAUNCH_ACTIVITY, and the frontend reads the
# destination from the custom_id Discord hands the Activity.
# Whether Discord propagates a component custom_id into the
# Activity launch is not documented, so sending also records a
# pending destination per person; a launch from a DM context
# with no custom_id destination consumes it once (7 days).
# Cadence is gentle: assignment-pending first after 14 days
# undecided and then every 14 days (2026-12-28 user: 3 days
# puts too much pressure on the person); deadlines the day
# before, on the day, and
# every 3 days once overdue. Every attempt (including a closed
# DM) is logged in dm_reminders and counts for the cadence, so a
# person is never nagged daily. An admin can turn the whole
# thing off per server (管理者設定); manual sends from the
# 担当依頼中 page respect the same switch and a 1-day guard.
DM_REMINDER_NO_WAITING = set(filter(None, os.environ.get("NO_WAITING_CIRCLES", "").split(",")))
DM_PENDING_AFTER_DAYS = 14
DM_PENDING_EVERY_DAYS = 14
DM_OVERDUE_EVERY_DAYS = 3
# Stale items are inventory to clean up, not something to nag
# about forever: automatic DMs stop after 4 attempts per item,
# and a deadline more than 14 days past gets no automatic DM.
# Manual sends from the page remain possible.
DM_AUTO_MAX_ATTEMPTS = 4
DM_OVERDUE_MAX_DAYS = 14
DM_MANUAL_GUARD_SECONDS = 20 * 3600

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
    No browser URL is exposed or rewriteable."""
    rows = []
    for i, it in enumerate(items[:5]):
        rows.append({"type": 1, "components": [{
            "type": 2, "style": 1, "label": it["button_label"],
            "custom_id": "launch-project-tracker:%s:%s:%d" % (
                CIRCLE_IDS[circle], it["dest"], i)}]})
    return rows

def _record_launch_destination(discord_id, circle, items, now=None):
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
        "created_at) VALUES(?,?,?,?) ON CONFLICT(discord_id) DO "
        "UPDATE SET circle=excluded.circle,dest=excluded.dest,"
        "created_at=excluded.created_at",
        (str(discord_id), circle, json.dumps(dests),
         int(now or time.time())))
    con.commit()
    con.close()

def record_pressed_destination(discord_id, guild_id, dest, now=None):
    """A launch button was pressed: record exactly that
    button's destination for the pressing person, so the
    Activity lands on it even when Discord does not propagate
    the custom_id into the launch URL and the DM is old or
    listed several items. Returns True when recorded."""
    circle = resolve_circle(str(guild_id or ""))
    uid = canonical_id(discord_id or "")
    if not circle or not uid:
        return False
    if not re.match(r"^(waiting|timeline|board|ticket:\d+)$",
                    dest or ""):
        return False
    _record_launch_destination(uid, circle, [{"dest": dest}], now)
    return True

# A reminder button may be pressed long after the DM arrived;
# 7 days lost late presses (2026-12-29 user report).
LAUNCH_DESTINATION_TTL = 30 * 86400

def consume_launch_destination(discord_id, apply):
    """Take (and always clear) the pending DM destination for a
    person. apply=True only for a launch from a DM context with
    no destination in the launch custom_id; a launch that
    already knows its destination just clears the pending one
    so it cannot hijack a later launch."""
    uid = canonical_id(discord_id or "")
    if not uid:
        return None
    con = _identity_db()
    row = con.execute(
        "SELECT circle,dest,created_at FROM launch_destinations"
        " WHERE discord_id=?", (uid,)).fetchone()
    if row is not None:
        con.execute("DELETE FROM launch_destinations"
                    " WHERE discord_id=?", (uid,))
        con.commit()
    con.close()
    if not apply or row is None:
        return None
    if int(time.time()) - int(row["created_at"] or 0) \
            > LAUNCH_DESTINATION_TTL:
        return None
    if row["circle"] not in CIRCLES:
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
             if re.match(r"^(waiting|timeline|board|ticket:\d+)$",
                         str(d or ""))]
    if not dests:
        dests = ["board"]
    return {"guild_id": CIRCLE_IDS[row["circle"]],
            "dest": dests[0], "dests": dests}

def resolve_launch_candidates(discord_id):
    """Destinations an old DM button could mean, rebuilt from
    this person's own reminder history across every circle.

    Discord does not hand the pressed button's custom_id to the
    Activity, and the pending destination recorded at DM send
    time is consumed by the first launch (or expires), so a
    button in an older DM -- pressed again, or after another
    launch consumed the record -- arrived with no circle and
    no ticket at all (2026-12-29 user report, build
    202612290910: 「サークルを指定してください」 dead end).
    The dm_reminders log still knows what was sent to this
    person, so offer those items (newest first) plus their
    open assigned tickets as pickable choices. Only the
    person's own items are returned."""
    ids = linked_account_ids(discord_id or "")
    if not ids:
        return {"choices": [], "circles": circles_payload()["circles"]}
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
            "circles": circles_payload()["circles"]}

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
    today = datetime.fromtimestamp(now, JST).date()
    con = db(circle)
    links = identity_links()
    by_person = {}

    def add(kind, ref, discord_id, line, button_label, dest,
            merge_line=None):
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
                it.setdefault("also", []).append((kind, str(ref)))
                return
        items.append(
            {"kind": kind, "ref": str(ref), "line": line,
             "button_label": button_label, "dest": dest})

    if circle not in DM_REMINDER_NO_WAITING:
        # 担当依頼中: asked, no answer yet, no ticket. 14 days
        # from when the item arose, then every 14 days.
        for w in rows(con, "SELECT * FROM reminders WHERE done=0"
                           " AND state IN (?,?) AND discord_id IS NOT NULL"
                           " AND discord_id!=''", WAITING_STATES):
            uid = canonical_id(w["discord_id"], links)
            if _dm_attempts(con, "waiting", w["id"], uid) \
                    >= DM_AUTO_MAX_ATTEMPTS:
                continue
            since = w.get("created_at") or now
            last = _dm_last_attempt(con, "waiting", w["id"], uid)
            if last:
                if now - last < DM_PENDING_EVERY_DAYS * 86400:
                    continue
            elif now - since < DM_PENDING_AFTER_DAYS * 86400:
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
                    >= DM_AUTO_MAX_ATTEMPTS:
                continue
            since = a.get("assigned_at") or now
            last = _dm_last_attempt(con, "pending", ref, uid)
            if last:
                if now - last < DM_PENDING_EVERY_DAYS * 86400:
                    continue
            elif now - since < DM_PENDING_AFTER_DAYS * 86400:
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
        if bnder_configured(circle) and role == "main" \
                and a.get("bnder_task_id"):
            continue
        try:
            end = datetime.strptime(a["end_date"], "%Y-%m-%d").date()
        except ValueError:
            continue
        days = (end - today).days
        if days > 1 or days < -DM_OVERDUE_MAX_DAYS:
            continue
        uid = canonical_id(a["discord_id"], links)
        ref = f"{a['ticket_id']}:{uid}"
        last = _dm_last_attempt(con, "deadline", ref, uid)
        if last:
            last_day = datetime.fromtimestamp(last, JST).date()
            if last_day >= today:
                continue
            if days < 0 and (today - last_day).days < DM_OVERDUE_EVERY_DAYS:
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
                       f"担当のお願いへの返事待ち: {a['title']}")
    if not bnder_configured(circle):
        # Milestones are Bnder's share (6 hours before, to the
        # project manager, when undone tasks remain). With no
        # Bnder, the daily run covers the day before and the day
        # itself; the representative stands in for the project
        # manager, else the undone tickets' main assignees.
        rep = representative_payload(circle) or {}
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
                if last and datetime.fromtimestamp(last, JST).date() >= today:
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
    if bnder_configured(circle):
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
    code, chan = _discord_bot_post(
        "/users/@me/channels", {"recipient_id": str(discord_id)})
    if code not in (200, 201) or not isinstance(chan, dict) \
            or not chan.get("id"):
        return False, f"open DM failed: HTTP {code}"
    payload = {"content": content,
               "allowed_mentions": {"parse": []}}
    if components:
        payload["components"] = components
    code, msg = _discord_bot_post(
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
    if bnder_configured(circle) or not new_assignees \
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
    if bnder_configured(circle) or not dm_reminders_enabled(circle):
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
    if circle in DM_REMINDER_NO_WAITING:
        return 404, {"error": "waiting item not found"}
    if not dm_reminders_enabled(circle):
        return 403, {"error": "dm_reminders_disabled",
                     "detail": "このサーバーではDMリマインドが無効になっています（管理者設定）。"}
    con = db(circle)
    row = con.execute(
        "SELECT * FROM reminders WHERE id=? AND done=0 AND state IN (?,?)",
        (wid, *WAITING_STATES)).fetchone()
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
    if last and now - last < DM_MANUAL_GUARD_SECONDS:
        when = datetime.fromtimestamp(last, JST).strftime("%m/%d %H:%M")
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

def _public_ticket(t, assignees, circle=None, names=None):
    """Enumeration only: no internal memos, no mechanical statuses.
    pending=True means assigned-but-not-agreed (担当依頼中).
    Assignees are shown as people, not accounts: a linked
    subaccount folds into its main account, and a ticket
    assigned to both accounts shows the person once (main role
    and agreement win)."""
    links = identity_links()
    if names is None and circle:
        names = _member_name_by_id(circle)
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
    global DEFER_REFRESH
    if fast:
        # No Bnder pull, no Discord fetches: DB + caches only.
        # The frontend renders this at once and refreshes behind
        # it via /api/refresh (refresh_all).
        DEFER_REFRESH = True
        try:
            return _dashboard_body(circle, auth, {"status": "deferred"})
        finally:
            DEFER_REFRESH = False
    sync = maybe_pull(circle)
    return _dashboard_body(circle, auth, sync)

def _dashboard_body(circle, auth, sync):
    con = db(circle)
    reconcile_waiting(con)
    tickets = rows(con, "SELECT * FROM tickets WHERE status!='deleted'"
                        " ORDER BY COALESCE(end_date,'9999'),id")
    assigns = rows(con, "SELECT * FROM assignments")
    by_ticket = {}
    for a in assigns: by_ticket.setdefault(a["ticket_id"], []).append(a)
    roster = member_roster(circle)
    names = _member_name_by_id(circle)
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
    auth_info = auth_payload(auth, circle)
    return {
        "circle": CIRCLE_IDS[circle], "circle_slug": circle, "circle_name": CIRCLES[circle],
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
                                  WAITING_STATES)],
        # チームで相談: the server's Discord threads, grouped by the
        # app-side state (open / resolved / rejected). The old seed
        # decisions table is kept in the DB but no longer displayed.
        "discussions": discussion_payload(circle),
        "mention_names": mention_names(circle),
        "discussion_forum": discussion_forum_payload(circle),
        "discussion_forums": discussion_forums(circle),
        "calendar_events": [{"id": e["id"], "title": e["title"],
                             "start_date": e["start_date"], "end_date": e["end_date"]}
                            for e in rows(con, "SELECT * FROM calendar_events"
                                               " ORDER BY start_date")],
        "members": [e["name"] for e in roster],
        "member_roster": roster,
        "bot_member_ids": sorted(bot_member_ids(circle)),
        # Org chart: representative under the circle name, sections
        # each with its one leader; members carry section_id +
        # role-within-section on the roster entries.
        "representative": representative_payload(circle),
        "sections": sections_payload(circle),
        "locked_circle": CIRCLE_IDS[LOCKED_CIRCLE] if LOCKED_CIRCLE else None,
        # The member-role setting is admin-only, in the payload as
        # well as on screen: non-admins never receive it.
        **({"member_role_setting": member_role_payload(circle),
            "role_import": role_import_payload(circle),
            "drive_setting": drive_setting_payload(circle),
            "dm_reminder_setting": dm_reminder_setting_payload(circle),
            "bnder_setting": {"configured": bool(bnder_api_key(circle))},
            "identity_links": identity_payload(circle)}
           if auth_info.get("is_admin") else {}),
        "auth": auth_info,
        "files": files_payload(circle),
        "logo": logo_payload(circle),
        "bnder_sync": sync,
        "bnder_configured": bool(bnder_api_key(circle)),
    }

def circles_payload():
    """Circle list keyed by numeric guild ID."""
    items = {CIRCLE_IDS[slug]: dict(info, slug=slug) for slug, info in CIRCLES.items()}
    return {"circles": items,
            "locked": CIRCLE_IDS[LOCKED_CIRCLE] if LOCKED_CIRCLE else None}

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
    for m in bnder_members(circle):
        names[str(m["member_id"])] = m["name"]
    # Discord server names (cached member list) are the names
    # people actually see in this server.
    con = db(circle)
    for r in con.execute("SELECT member_id,name FROM discord_members"):
        if r[1]:
            names[str(r[0])] = r[1]
    # Assignment names (the representative, ren, ...) win over Bnder display names so
    # the personal dashboard keeps matching the names used in assignments.
    for uid, name in member_map().items():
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
    if not bnder_api_key(circle):
        return None, None
    guild = CIRCLE_IDS[circle]
    path = f"/consumer/v1/guilds/{guild}/projects/{bnder_project}/milestones"
    if milestone_id:
        path += f"/{milestone_id}"
    code, data = _bnder_request(circle, method, path,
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
        code, data = _bnder_request(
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
    if not bnder_api_key(circle):
        return {"status": "not_configured",
                "detail": f"BNDER_API_KEYS に {guild} のキーが未設定。"}
    code, data = _bnder_request(circle, "GET",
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
            code, tdata = _bnder_request(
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
                  "waiting_completed": reconcile_waiting(con)}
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
    for fn in (lambda: discord_guild_members(circle),
               lambda: bnder_members(circle),
               lambda: refresh_discussion_threads(circle),
               lambda: discussion_forum_payload(circle),
               lambda: guild_role_names(circle),
               lambda: guild_role_list(circle),
               lambda: guild_owner_id(circle),
               lambda: member_roster(circle)):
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
    if not bnder_api_key(circle):
        return {"status": "not_configured"}
    age = _last_pull_age(db(circle))
    if age is not None and age < max_age:
        return {"status": "cached", "age_seconds": int(age)}
    return bnder_pull(circle)

def _ticket_payload(con, tid, circle=None):
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return None
    return _public_ticket(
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
        body["status"] = INDEX_BY_STATUS.get(str(fields["status"]), 0)
    if "start_date" in fields:
        body["start_date"] = _date_to_iso(fields.get("start_date"))
    if "end_date" in fields:
        body["deadline"] = _date_to_iso(fields.get("end_date"), end=True)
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
    names = _member_name_by_id(circle)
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
    if bnder_api_key(circle):
        guild = CIRCLE_IDS[circle]
        code, data = _bnder_request(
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
    if row["bnder_project_id"] and bnder_api_key(circle) \
            and name != row["name"]:
        guild = CIRCLE_IDS[circle]
        code, data = _bnder_request(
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

def ticket_create(circle, fields, actor_id=None):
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
    if not pid:
        return 400, {"error": "project_id is required",
                     "detail": "プロジェクトは必須項目です。"}
    for key, label in (("start_date", "開始日"), ("end_date", "終了日")):
        value = str(fields.get(key) or "").strip()
        if not value:
            return 400, {"error": f"{key} is required",
                         "detail": f"{label}は必須項目です。"}
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return 400, {"error": f"{key} must be YYYY-MM-DD",
                         "detail": f"{label}の形式が正しくありません。"}
    if str(fields["end_date"]) < str(fields["start_date"]):
        return 400, {"error": "end_date is before start_date",
                     "detail": "終了日が開始日より前になっています。"}
    idem = "pt-" + circle + "-" + secrets.token_hex(12)
    body = _push_body(circle, fields)
    body.setdefault("text", title)
    body["idempotency_key"] = idem
    project_id = str(fields.get("bnder_project_id")
                     or (proj or {}).get("bnder_project_id") or "default")
    bnder_task = None
    if bnder_api_key(circle):
        code, data = _bnder_request(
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
         fields.get("effort"), "dashboard", project_id,
         fields.get("description"), fields.get("priority"), idem,
         datetime.now(JST).isoformat(timespec="seconds"), parent_id,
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
    reconcile_waiting(con)
    con.commit()
    notify_new_assignees(circle, tid, new_assignees, actor_id)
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
    if bnder_api_key(circle) and (bnder_move or set(fields) - {
            "parent_id", "section_id", "project_id",
            "main_assignee_id", "sub_assignee_ids", "assignee_ids"}):
        body = _push_body(circle, fields)
        if row["bnder_task_id"]:
            if bnder_move:
                body["project_id"] = target_bnder_project
            code, data = _bnder_request(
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
                body["deadline"] = _date_to_iso(row["end_date"], end=True)
            if "start_date" not in body and row["start_date"]:
                body["start_date"] = _date_to_iso(row["start_date"])
            idem = row["idempotency_key"] or (
                "pt-" + circle + "-" + secrets.token_hex(12))
            body["idempotency_key"] = idem
            code, data = _bnder_request(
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
    args.append(datetime.now(JST).isoformat(timespec="seconds"))
    con.execute(f"UPDATE tickets SET {','.join(sets)} WHERE id=?",
                (*args, tid))
    af = _assignee_fields(fields)
    new_assignees = []
    if af is not None:
        con.commit()
        new_assignees = _set_local_assignees(
            con, circle, tid, af[0], af[1], actor_id)
    reconcile_waiting(con)
    con.commit()
    notify_new_assignees(circle, tid, new_assignees, actor_id)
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
    if row["bnder_task_id"] and bnder_api_key(circle):
        project_id = str(row["bnder_project_id"] or "default")
        # Bnder requires the task to be in the bin before permanent deletion.
        _bnder_request(
            circle, "PUT",
            f"/consumer/v1/guilds/{guild}/projects/{project_id}"
            f"/tasks/{row['bnder_task_id']}", {"in_bin": True})
        code, data = _bnder_request(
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
def _comment_time(value):
    try:
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0

def _local_comment_payload(circle, con, tid):
    names = _member_name_by_id(circle)
    out = []
    for c in rows(con, "SELECT * FROM ticket_comments WHERE ticket_id=?"
                       " ORDER BY created_at,id", (tid,)):
        author_id, author_name = canonical_person(
            c.get("discord_id"), c.get("name"))
        created = datetime.fromtimestamp(
            int(c.get("created_at") or 0), JST).isoformat(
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
    names = _member_name_by_id(circle)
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
    code, data = _bnder_request(
        circle, "GET",
        f"/consumer/v1/guilds/{guild}/projects/{project_id}"
        f"/tasks/{row['bnder_task_id']}")
    return code, data, project_id

def ticket_comments(circle, tid):
    con = db(circle)
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    if not bnder_configured(circle):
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
    if not bnder_configured(circle):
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
        notify_new_comment(circle, tid, cur.lastrowid, actor_id,
                           actor_name, recipients)
        return 201, {"linked": False, "local": True,
                     "bnder_configured": False,
                     "comments": _comment_payload(circle, con, None, tid)}
    if not row["bnder_task_id"]:
        # Explicit user action, same as saving: an unlinked ticket is
        # created in Bnder first, then the comment lands on it.
        code, obj = ticket_update(circle, tid, {"title": row["title"]},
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
    code, data = _bnder_request(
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
                     "bnder_configured": bnder_configured(circle),
                     "comments": _comment_payload(circle, con, None, tid)
                     if not row["bnder_task_id"] else None}
    # Bnder comment.
    if not bnder_configured(circle) or not row["bnder_task_id"]:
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
        code, data = _bnder_request(circle, "DELETE", path,
                                    {"comment_id": cid})
    else:
        code, data = _bnder_request(circle, "PATCH", path,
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
DRIVE_DEFAULT_ROOTS = {}
_DRIVE_TOKEN = {"value": "", "exp": 0}

def _env_json_map(name):
    try:
        data = json.loads(os.environ.get(name, "") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}

def drive_root_id(circle):
    """This circle's shared-drive root (drive ID or folder ID).

    An admin may set it per server from the members page
    (app_settings drive_root_id in this circle's own DB), so each
    server can point at a different shared drive. An explicitly
    cleared setting ("") disables the file tab for that server
    even if an env/default root exists. Until an admin sets
    anything, DRIVE_FOLDER_IDS (JSON guild-id -> drive/folder ID)
    and then the seed default apply."""
    setting = _setting(circle, "drive_root_id")
    if setting is not None:
        return setting.strip()
    roots = _env_json_map("DRIVE_FOLDER_IDS")
    return str(roots.get(CIRCLE_IDS[circle]) or roots.get(circle)
               or DRIVE_DEFAULT_ROOTS.get(circle) or "")

def knowledge_base_url(circle):
    """This circle's knowledge-base URL, set per server by an
    admin (app_settings knowledge_base_url; "" = explicitly
    unset, button disabled). Until then KNOWLEDGE_BASE_URLS
    (JSON guild-id -> URL) applies; the bare KNOWLEDGE_BASE_URL
    env is the the example circle one and must not leak into the other
    servers once they enable their own drive."""
    setting = _setting(circle, "knowledge_base_url")
    if setting is not None:
        return setting.strip()
    urls = _env_json_map("KNOWLEDGE_BASE_URLS")
    return str(urls.get(CIRCLE_IDS[circle]) or urls.get(circle)
               or os.environ.get("KNOWLEDGE_BASE_URL", "") or "")

def _parse_drive_root(value):
    """Accept a bare drive/folder ID or a Google Drive URL
    (…/drive/folders/<id>, …/drive/u/0/folders/<id>, ?id=<id>).
    Returns the ID, "" for empty input, or None if unusable."""
    value = str(value or "").strip()
    if not value:
        return ""
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", value) \
        or re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", value)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", value):
        return value
    return None

def drive_setting_payload(circle):
    """Admin-only: this server's drive / knowledge-base setting.
    Only sent to admins (see dashboard); the root ID and the
    service-account address never reach other members. The
    service-account address is shown so an admin can add that
    one account to each server's shared drive."""
    sa = _service_account()
    return {"root_id": drive_root_id(circle),
            "explicitly_set": _setting(circle, "drive_root_id")
                              is not None,
            "knowledge_base_url": knowledge_base_url(circle),
            "service_account_configured": sa is not None,
            "service_account_email": (sa or {}).get("client_email") or ""}

def set_drive_setting(circle, fields, actor=None):
    """Set / clear this server's shared drive and knowledge-base
    URL (admin only, checked by the route). Empty drive = unset:
    the file button stays visible but disabled. Empty URL =
    unset: the knowledge-base button is disabled likewise."""
    root = _parse_drive_root(fields.get("root_id"))
    if root is None:
        return 400, {"error": "invalid drive id",
                     "detail": "共有ドライブのIDか、Google DriveのフォルダURLを入れてください。"}
    url = str(fields.get("knowledge_base_url") or "").strip()
    if url and not re.match(r"https?://[^\s]+$", url):
        return 400, {"error": "invalid url",
                     "detail": "ナレッジベースのURLは http:// か https:// で始めてください。"}
    _set_setting(circle, "drive_root_id", root, actor)
    _set_setting(circle, "knowledge_base_url", url, actor)
    return 200, {"ok": True,
                 "drive_setting": drive_setting_payload(circle),
                 "files": files_payload(circle)}

LOGO_MAX_BYTES = 2 * 1024 * 1024
_LOGO_TYPES = {
    "image/png": lambda b: b.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": lambda b: b.startswith(b"\xff\xd8\xff"),
    "image/gif": lambda b: b[:6] in (b"GIF87a", b"GIF89a"),
    "image/webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
    "image/svg+xml": lambda b: b"<svg" in b[:1024].lower()
                     and b"<script" not in b.lower(),
}

def logo_payload(circle):
    """This server's header logo, for everyone (it sits in the
    header next to the circle name). Only the version stamp is
    sent; the image itself comes from GET /api/logo. Setting it
    is admin-only (admin settings tab)."""
    updated = _setting(circle, "logo_updated_at")
    if not updated or not _setting(circle, "logo_mime"):
        return None
    return {"updated_at": updated}

def set_logo(circle, fields, actor=None):
    """Set / remove this server's header logo (admin only,
    checked by the route). The image is stored in this circle's
    own DB, so each server has its own logo."""
    if fields.get("remove"):
        for key in ("logo_data", "logo_mime", "logo_updated_at"):
            _set_setting(circle, key, "", actor)
        return 200, {"ok": True, "logo": None}
    mime = str(fields.get("content_type") or "").strip().lower()
    check = _LOGO_TYPES.get(mime)
    if not check:
        return 400, {"error": "invalid logo type",
                     "detail": "ロゴはPNG・JPEG・GIF・WebP・SVGの画像を選んでください。"}
    try:
        data = base64.b64decode(
            str(fields.get("data_base64") or ""), validate=True)
    except Exception:
        return 400, {"error": "invalid logo data",
                     "detail": "画像を読み取れませんでした。"}
    if not data or len(data) > LOGO_MAX_BYTES:
        return 400, {"error": "logo too large",
                     "detail": "ロゴは2MBまでの画像を選んでください。"}
    if not check(data):
        return 400, {"error": "invalid logo data",
                     "detail": "選んだファイルが画像として読み取れませんでした。"}
    _set_setting(circle, "logo_data",
                 base64.b64encode(data).decode(), actor)
    _set_setting(circle, "logo_mime", mime, actor)
    _set_setting(circle, "logo_updated_at", str(int(time.time())), actor)
    return 200, {"ok": True, "logo": logo_payload(circle)}

def logo_bytes(circle):
    """(code, extra headers, bytes | error dict) for GET /api/logo.
    Public, like the header it appears in. The sandbox CSP keeps
    an SVG logo from scripting against this origin."""
    mime = _setting(circle, "logo_mime")
    raw = _setting(circle, "logo_data")
    if not mime or not raw:
        return 404, [], {"error": "no logo"}
    try:
        data = base64.b64decode(raw)
    except Exception:
        return 404, [], {"error": "no logo"}
    return 200, [("Content-Type", mime),
                 ("Content-Security-Policy", "sandbox"),
                 ("X-Content-Type-Options", "nosniff"),
                 ("Cache-Control", "public, max-age=86400")], data

def _service_account():
    path = (os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
            or os.path.join(DATA, "google-service-account.json"))
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("client_email") and data.get("private_key"):
            return data
    except Exception:
        pass
    return None

def files_payload(circle):
    return {"enabled": bool(drive_root_id(circle)),
            "configured": _service_account() is not None,
            "knowledge_base_url": knowledge_base_url(circle)}

def _asn1_read(buf, pos):
    tag = buf[pos]; pos += 1
    length = buf[pos]; pos += 1
    if length & 0x80:
        n = length & 0x7f
        length = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    return tag, buf[pos:pos + length], pos + length

def _rsa_sign_rs256(private_key_pem, message):
    """RS256 (PKCS#1 v1.5) with stdlib only: parse the PKCS#8 PEM
    for modulus/private exponent, then pow()."""
    b64 = "".join(line.strip() for line in private_key_pem.splitlines()
                  if line.strip() and "-----" not in line)
    der = base64.b64decode(b64)
    _tag, body, _ = _asn1_read(der, 0)          # PrivateKeyInfo seq
    _tag, _ver, pos = _asn1_read(body, 0)       # version
    _tag, _alg, pos = _asn1_read(body, pos)     # algorithm
    _tag, key_der, _ = _asn1_read(body, pos)    # privateKey octet string
    _tag, key_body, _ = _asn1_read(key_der, 0)  # RSAPrivateKey seq
    ints, pos = [], 0
    while pos < len(key_body) and len(ints) < 4:
        _tag, raw, pos = _asn1_read(key_body, pos)
        ints.append(int.from_bytes(raw, "big"))
    _version, modulus, _public, exponent = ints
    digest = hashlib.sha256(message).digest()
    digest_info = (bytes.fromhex("3031300d060960864801650304020105000420")
                   + digest)
    size = (modulus.bit_length() + 7) // 8
    padding = b"\xff" * (size - len(digest_info) - 3)
    encoded = b"\x00\x01" + padding + b"\x00" + digest_info
    return pow(int.from_bytes(encoded, "big"), exponent,
               modulus).to_bytes(size, "big")

def _drive_access_token():
    if _DRIVE_TOKEN["value"] and _DRIVE_TOKEN["exp"] > time.time() + 60:
        return _DRIVE_TOKEN["value"]
    sa = _service_account()
    if not sa:
        return ""
    now = int(time.time())
    def _b64(raw):
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64(json.dumps({
        "iss": sa["client_email"],
        "scope": "https://www.googleapis.com/auth/drive",
        "aud": "https://oauth2.googleapis.com/token",
        "iat": now, "exp": now + 3600}).encode())
    signing = f"{header}.{claims}".encode()
    jwt = signing.decode() + "." + _b64(
        _rsa_sign_rs256(sa["private_key"], signing))
    body = urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": jwt}).encode()
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token", data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read())
    _DRIVE_TOKEN["value"] = data.get("access_token") or ""
    _DRIVE_TOKEN["exp"] = now + int(data.get("expires_in") or 3600)
    return _DRIVE_TOKEN["value"]

def _drive_request(method, path, params=None, body=None,
                   content_type="application/json"):
    token = _drive_access_token()
    if not token:
        return 503, {"error": "drive_not_configured",
                     "detail": "共有ドライブ連携のサービスアカウントが未設定です。"}
    url = "https://www.googleapis.com" + path
    if params:
        url += "?" + urlencode(params)
    data = None
    headers = {"Authorization": "Bearer " + token}
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read())
        except Exception:
            detail = {}
        message = ((detail.get("error") or {}).get("message")
                   if isinstance(detail, dict) else "") or ""
        return e.code, {"error": "drive_failed", "detail": message[:300]}
    except Exception as e:
        return 502, {"error": "drive_failed", "detail": str(e)[:300]}

_DRIVE_FIELDS = ("id,name,mimeType,size,modifiedTime,version,parents,driveId,"
                 "webViewLink,capabilities(canEdit,canTrash,canRename)")

def _drive_get(file_id):
    return _drive_request(
        "GET", f"/drive/v3/files/{file_id}",
        {"supportsAllDrives": "true", "fields": _DRIVE_FIELDS})

def _drive_in_root(circle, file_id):
    """(ok, file): the file must belong to this circle's shared
    drive (or sit under the configured root folder)."""
    root = drive_root_id(circle)
    if not root or not file_id:
        return False, None
    if file_id == root:
        return True, {"id": root,
                      "mimeType": "application/vnd.google-apps.folder"}
    code, data = _drive_get(file_id)
    if code != 200:
        return False, None
    if data.get("driveId") and data["driveId"] == root:
        return True, data
    seen, parents = set(), list(data.get("parents") or [])
    while parents:
        parent = parents.pop()
        if parent == root:
            return True, data
        if parent in seen or len(seen) > 30:
            continue
        seen.add(parent)
        code, pdata = _drive_get(parent)
        if code == 200:
            if pdata.get("driveId") == root:
                return True, data
            parents += list(pdata.get("parents") or [])
    return False, None

# --- Checkout locks (2026-12-29) ---
# Editing on a device is a checkout: while checked out, other
# members cannot edit/replace it (preview/download stay
# allowed), and rename/move/trash are blocked for everyone
# (they would break the edit session's paths) -- check in
# first. A folder lock covers everything under it; a lock
# inside a folder blocks checking out / renaming / moving /
# trashing that folder. Locks live in the data dir (outside
# docroot, 0600), separate from edit-session tokens: a lock
# lasts 7 days from checkout (renewed by activity/resume), so
# closing the edit page does not silently free the file and
# the owner can resume by checking out again. An admin can
# force-release a left-behind lock; that also revokes the
# edit sessions, so watching stops but the file on that
# person's device stays and can be uploaded later.
LOCK_TTL = 7 * 24 * 3600

def _locks_locked(fn):
    import fcntl
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, "file_locks.json")
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw = os.read(fd, 1 << 22)
        try:
            locks = json.loads(raw) if raw else {}
        except ValueError:
            locks = {}
        if not isinstance(locks, dict):
            locks = {}
        now = int(time.time())
        expired = [v for v in locks.values()
                   if isinstance(v, dict)
                   and int(v.get("exp") or 0) <= now]
        locks = {k: v for k, v in locks.items()
                 if isinstance(v, dict)
                 and int(v.get("exp") or 0) > now}
        result = fn(locks)
        data = json.dumps(locks).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, data)
        os.ftruncate(fd, len(data))
    finally:
        os.close(fd)
    # Auto-expiry also lifts the Drive read-only restriction
    # (outside the flock; failures are queued for retry),
    # revokes edit sessions and tells the owner why -- an
    # expiry is a forced release like the others, not a
    # silent disappearance (2026-12-29).
    for lock in expired:
        try:
            _lift_lock_readonly(lock)
            _revoke_edit_sessions(
                lock.get("circle"), lock.get("file_id"),
                reason="expired",
                detail=_forced_release_notice(lock, "expired"))
            _notify_forced_release(lock.get("circle"), lock,
                                   "expired")
        except Exception:
            continue
    return result

def _lock_key(circle, file_id):
    return circle + ":" + str(file_id)

def _all_locks(circle):
    return _locks_locked(
        lambda locks: [v for v in locks.values()
                       if v.get("circle") == circle])

def _drive_ancestors(circle, data):
    """Parent folder ids from the file up to the drive root."""
    root = drive_root_id(circle)
    ancestors, seen = [], set()
    parents = list((data or {}).get("parents") or [])
    while parents:
        parent = parents.pop(0)
        if parent in seen or len(seen) > 30:
            continue
        seen.add(parent)
        ancestors.append(parent)
        if parent == root:
            break
        code, pdata = _drive_get(parent)
        if code == 200:
            # Every item in a shared drive carries
            # driveId == root, so that must not stop the walk:
            # intermediate folders are exactly what lock
            # conflict checks need (2026-12-29 fix; the old
            # early break hid folder/child lock conflicts).
            parents += list(pdata.get("parents") or [])
    return ancestors

def _lock_conflict(locks, circle, target_id, ancestors,
                   include_descendants=True):
    for lock in locks:
        if lock.get("circle") != circle:
            continue
        if lock.get("file_id") == target_id:
            return lock
        if lock.get("file_id") in (ancestors or []):
            return lock
        if include_descendants and target_id in \
                (lock.get("ancestors") or []):
            return lock
    return None

def _lock_public(lock, via, actor=None):
    return {"file_id": lock.get("file_id"),
            "name": lock.get("name") or "",
            "kind": lock.get("kind") or "file",
            "owner_name": lock.get("owner_name") or "",
            "uid": lock.get("uid") or "",
            "started": lock.get("started") or 0,
            "exp": lock.get("exp") or 0,
            "via": via,
            "readonly": bool(lock.get("readonly_ids")),
            "mine": bool(actor) and str(actor) == str(lock.get("uid"))}

def _lock_block_obj(lock, actor=None):
    owner = lock.get("owner_name") or "他のメンバー"
    if actor and str(actor) == str(lock.get("uid")):
        detail = ("あなたがチェックアウト中です。"
                  "先にチェックインしてください。")
    else:
        detail = (f"「{lock.get('name') or 'ファイル'}」は{owner}が"
                  "編集中（チェックアウト中）です。"
                  "チェックインされるまで編集できません。")
    return 409, {"error": "checked out", "detail": detail,
                 "lock": _lock_public(lock, "self", actor)}

def _check_lock(circle, target_id, data, actor,
                allow_own=False, include_descendants=True):
    """(code, obj) when a checkout lock blocks this operation,
    else None. allow_own lets the lock owner through (their
    edit session reflecting saves, uploads into their folder).
    include_descendants=False is for operations *inside* a
    parent folder, where a lock deeper down is no conflict."""
    locks = _all_locks(circle)
    if not locks:
        return None
    ancestors = _drive_ancestors(circle, data) if data else []
    lock = _lock_conflict(locks, circle, target_id, ancestors,
                          include_descendants)
    if not lock:
        return None
    if allow_own and actor and str(actor) == str(lock.get("uid")):
        return None
    return _lock_block_obj(lock, actor)

def _acquire_lock(circle, target_id, kind, name, uid,
                  owner_name, ancestors):
    """Atomic checkout. Returns (lock, conflict, resumed):
    resumed=True when the same person already held this exact
    target (their lock is refreshed, not duplicated)."""
    now = int(time.time())
    def attempt(locks):
        conflict = _lock_conflict(
            list(locks.values()), circle, target_id, ancestors)
        if conflict:
            if str(conflict.get("uid")) == str(uid) and \
                    conflict.get("file_id") == target_id:
                conflict["exp"] = now + LOCK_TTL
                conflict["ancestors"] = ancestors
                if owner_name:
                    conflict["owner_name"] = owner_name
                return conflict, None, True
            return None, conflict, False
        lock = {"circle": circle, "file_id": target_id,
                "kind": kind, "name": name, "uid": str(uid or ""),
                "owner_name": owner_name or "",
                "started": now, "exp": now + LOCK_TTL,
                "ancestors": ancestors, "readonly_ids": []}
        locks[_lock_key(circle, target_id)] = lock
        return lock, None, False
    return _locks_locked(attempt)

def _release_lock(circle, target_id):
    return _locks_locked(
        lambda locks: locks.pop(_lock_key(circle, target_id), None))

# Forced-release reasons (2026-12-29): a checkout can end
# without the owner checking in -- an admin force-releases
# it, the Drive read-only restriction is removed externally,
# the file/folder is trashed in Drive, or 7 days pass. The
# owner is always told which one, by DM and on the edit
# page; the device file stays and its changes can be
# applied by replacing from that file (warning: replacing
# overwrites any edit someone else applied meanwhile). These notices are event notices about the
# person's own work being interrupted, not reminders, so
# they are sent even where DM reminders are switched off.
RELEASE_REASONS = {
    "admin_force": "管理者が強制解除しました",
    "external_unlock":
        "Drive側で読み取り専用が外されたため解除しました",
    "trashed": "Drive側でゴミ箱へ移動されたため解除しました",
    "expired": "7日経過したため自動解除しました",
}

def _release_reason_text(reason, actor_name=None):
    if reason == "admin_force" and actor_name:
        return f"管理者（{actor_name}）が強制解除しました"
    return RELEASE_REASONS.get(
        reason, "チェックアウトが解除されました")

def _forced_release_notice(lock, reason, actor_name=None,
                           when=None):
    name = (lock or {}).get("name") or "ファイル"
    kind = "フォルダ" if (lock or {}).get("kind") == "folder" \
        else "ファイル"
    stamp = time.strftime(
        "%Y-%m-%d %H:%M",
        time.gmtime(int(when or time.time()) + 9 * 3600))
    lines = [
        f"「{name}」のチェックアウトを解除しました。",
        f"理由：{_release_reason_text(reason, actor_name)}"
        f"（{stamp} JST）。",
        "監視（自動反映）は終了していますが、端末の"
        f"{kind}はそのまま残っています。"
        "ファイルから差し替えれば変更を適用出来ます。"
        "先に別の編集を適用している人がいる場合、その人の"
        "編集は消えてしまうため変更した人がいないか事前に"
        "確認して下さい。"]
    if reason == "trashed":
        lines.append(
            "Drive側のものはゴミ箱にあります。差し替える"
            "前に、必要ならゴミ箱から戻してください。")
    lines.append(
        "再開する場合はActivityからチェックアウトし直して"
        "ください。")
    return "\n".join(lines)

def _notify_forced_release(circle, lock, reason,
                           actor_name=None):
    uid = str((lock or {}).get("uid") or "")
    if not uid:
        return False
    try:
        ok, _detail = send_dm(
            uid, _forced_release_notice(lock, reason,
                                        actor_name))
        return ok
    except Exception:
        return False

def _renew_lock(circle, target_id, uid):
    now = int(time.time())
    def renew(locks):
        lock = locks.get(_lock_key(circle, target_id))
        if lock and str(lock.get("uid")) == str(uid):
            lock["exp"] = now + LOCK_TTL
            return lock
        return None
    return _locks_locked(renew)

def _revoke_edit_sessions(circle, target_id, reason=None,
                          detail=None):
    """Drop every edit session for one target (force-release /
    check-in from the file list). The file on that device is
    untouched; only the watching stops. With a reason, the
    session stays as a tombstone until its own expiry so the
    edit page's next poll can show why watching ended instead
    of a bare "session expired"."""
    def drop(sessions):
        keys = [k for k, v in sessions.items()
                if v.get("circle") == circle
                and v.get("file_id") == target_id
                and not v.get("revoked_reason")]
        for k in keys:
            if reason:
                sessions[k]["revoked_reason"] = reason
                sessions[k]["revoked_detail"] = detail or ""
                sessions[k]["revoked_at"] = int(time.time())
            else:
                sessions.pop(k, None)
        return len(keys)
    return _edit_sessions_locked(drop)

def _lock_mark_reflecting(circle, target_id, file_id, seconds):
    """Record that the owner is about to lift Drive read-only
    themselves for a reflected save, so external-unlock
    detection does not mistake that temporary lift for
    someone unlocking the file in Drive. The marker expires:
    an abandoned upload (restriction left off) is eventually
    treated as an external unlock and force-released."""
    until = int(time.time()) + int(seconds)
    def mark(locks):
        lock = locks.get(_lock_key(circle, target_id))
        if lock is not None:
            lock.setdefault("reflecting", {})[str(file_id)] = until
        return lock
    return _locks_locked(mark)

def _lock_clear_reflecting(circle, target_id, file_id):
    def clear(locks):
        lock = locks.get(_lock_key(circle, target_id))
        if lock is not None:
            (lock.get("reflecting") or {}).pop(str(file_id), None)
        return lock
    return _locks_locked(clear)

def _lock_mark_releasing(circle, target_id, seconds=600):
    """Check-in / force-release is lifting read-only itself;
    detection stands down until this expires. If the lift
    fails and the owner never retries, expiry lets detection
    resolve the half-lifted lock instead of leaving it stuck."""
    until = int(time.time()) + int(seconds)
    def mark(locks):
        lock = locks.get(_lock_key(circle, target_id))
        if lock is not None:
            lock["releasing_until"] = until
        return lock
    return _locks_locked(mark)


# Drive-side read-only while checked out (2026-12-29): a
# checkout also sets contentRestrictions.readOnly on the
# file(s) in Drive itself, so editing directly in Drive /
# Drive for Desktop is refused while someone has it checked
# out, not just editing through this app. Verified on the
# real shared drive: the service account (content manager)
# can set and lift it; while set, content replace and rename
# return 403 even for the service account, so the owner's own
# reflected saves lift it for the upload and re-apply it
# after. Folders cannot be restricted by the service account
# (canModifyEditorContentRestriction is false for folders),
# so a folder checkout restricts every file under it instead
# (batch API, 100 per request). Limits: ownerRestricted
# cannot be set by the service account (not an organizer), so
# any member with editor rights can unlock the file in Drive
# themselves; trashing is not blocked by a content
# restriction. If that happens the lock's integrity is gone,
# so detection (file list / edit-session poll) treats it
# exactly like an admin force-release (2026-12-29 user
# decision): lock released, remaining restrictions lifted,
# edit sessions revoked (watching stops, the device file
# stays), and the owner is told by DM. For a folder lock,
# even one file under it unlocked externally releases the
# whole lock -- a partially-unlocked tree is not a lock.
# Setting/lifting bumps the Drive version, so conflict
# baselines are advanced to the post-change version.
def _drive_set_readonly(ids, value, reason=""):
    """Set/lift readOnly on many files. Returns
    (versions, failed): versions maps file id -> new Drive
    version for successes, failed lists the rest."""
    ids = [str(i) for i in dict.fromkeys(ids or []) if i]
    versions, failed = {}, []
    if not ids:
        return versions, failed
    body = {"contentRestrictions": [
        {"readOnly": True, "reason": reason[:500]} if value
        else {"readOnly": False}]}
    if len(ids) == 1:
        code, data = _drive_request(
            "PATCH", f"/drive/v3/files/{ids[0]}",
            {"supportsAllDrives": "true",
             "fields": "id,version,modifiedTime"}, body)
        if code == 200:
            versions[ids[0]] = str(data.get("version") or "")
        else:
            failed.append(ids[0])
        return versions, failed
    token = _drive_access_token()
    if not token:
        return versions, ids
    chunks = [ids[i:i + 100] for i in range(0, len(ids), 100)]
    def run_chunk(chunk):
        boundary = "pt-" + secrets.token_hex(8)
        parts = []
        for fid in chunk:
            parts.append(
                f"--{boundary}\r\nContent-Type: application/http\r\n"
                f"Content-ID: <{fid}>\r\n\r\n"
                f"PATCH /drive/v3/files/{fid}"
                "?supportsAllDrives=true&fields=id,version,modifiedTime"
                " HTTP/1.1\r\nContent-Type: application/json\r\n\r\n"
                + json.dumps(body) + "\r\n")
        payload = ("".join(parts) + f"--{boundary}--\r\n").encode()
        req = urllib.request.Request(
            "https://www.googleapis.com/batch/drive/v3",
            data=payload, method="POST",
            headers={"Authorization": "Bearer " + token,
                     "Content-Type":
                         f"multipart/mixed; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                text = r.read().decode(errors="replace")
        except Exception:
            return {}, list(chunk)
        ok = {}
        for part in text.split("--batch_"):
            m = re.search(r"Content-ID: <response-([^>]+)>", part)
            if not m:
                continue
            fid = m.group(1)
            status = re.search(r"HTTP/1\.1 (\d+)", part)
            if status and status.group(1) == "200":
                vm = re.search(r'"version":\s*"(\d+)"', part)
                ok[fid] = vm.group(1) if vm else ""
        return ok, [fid for fid in chunk if fid not in ok]
    if len(chunks) == 1:
        return run_chunk(chunks[0])
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as ex:
        for ok, bad in ex.map(run_chunk, chunks):
            versions.update(ok)
            failed += bad
    return versions, failed

def _pending_lifts_locked(fn):
    import fcntl
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, "pending_lifts.json")
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw = os.read(fd, 1 << 22)
        try:
            pending = json.loads(raw) if raw else []
        except ValueError:
            pending = []
        if not isinstance(pending, list):
            pending = []
        result = fn(pending)
        data = json.dumps(pending).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, data)
        os.ftruncate(fd, len(data))
        return result
    finally:
        os.close(fd)

def _queue_pending_lift(ids):
    ids = [str(i) for i in ids or [] if i]
    if not ids:
        return
    def add(pending):
        for fid in ids:
            if fid not in pending:
                pending.append(fid)
    _pending_lifts_locked(add)

def _retry_pending_lifts():
    """Lift read-only restrictions whose lift failed earlier
    (force-release / expiry). Cheap when the queue is empty."""
    pending = _pending_lifts_locked(lambda p: list(p))
    if not pending:
        return
    _versions, failed = _drive_set_readonly(pending, False)
    done = [fid for fid in pending if fid not in failed]
    if done:
        _pending_lifts_locked(
            lambda p: p.__setitem__(
                slice(None), [x for x in p if x not in done]))

def _readonly_reason(owner_name):
    who = owner_name or "a member"
    return (f"Checked out in Project Tracker by {who}. "
            "It becomes editable again at check-in.")

def _lock_store_readonly(circle, target_id, ids):
    now = int(time.time())
    def store(locks):
        lock = locks.get(_lock_key(circle, target_id))
        if lock is not None:
            lock["readonly_ids"] = list(ids)
            # When each restriction was (re-)applied, so
            # external-unlock detection can allow a short
            # grace for Drive read-after-write lag and can
            # tell a re-application from an external lift.
            lock["readonly_since"] = {str(i): now for i in ids}
        return lock
    return _locks_locked(store)

def _lock_add_readonly(circle, target_id, file_id):
    now = int(time.time())
    def add(locks):
        lock = locks.get(_lock_key(circle, target_id))
        if lock is not None:
            ids = lock.setdefault("readonly_ids", [])
            if file_id not in ids:
                ids.append(file_id)
            lock.setdefault("readonly_since", {})[
                str(file_id)] = now
        return lock
    return _locks_locked(add)

def _lift_lock_readonly(lock):
    """Lift every read-only restriction a lock set. Returns
    the ids whose lift failed (also queued for retry)."""
    ids = list((lock or {}).get("readonly_ids") or [])
    if not ids:
        return []
    _versions, failed = _drive_set_readonly(ids, False)
    if failed:
        _queue_pending_lift(failed)
    return failed

# External unlock = force-release (2026-12-29): if someone
# with editor rights removes contentRestrictions.readOnly in
# Drive while a checkout holds it, the lock no longer means
# anything, so it is released exactly like an admin forced
# release. Detection runs on the file list (throttled per
# lock) and on the edit session's own status/info/upload
# calls (unthrottled), never on a timer of its own. The
# owner's reflected saves lift the restriction themselves;
# those lifts carry a "reflecting" marker (and check-in /
# force-release a "releasing_until" marker) so they are not
# mistaken for an external unlock. A folder lock is released
# whole when even one restricted file under it is unlocked.
UNLOCK_CHECK_EVERY = 30
UNLOCK_GRACE = 20

def _drive_readonly_states(ids):
    """{file_id: {"readonly": bool, "trashed": bool}} for ids
    whose state Drive confirmed; unknown (error / not found)
    ids are absent, so a Drive hiccup never releases a lock.
    Trashing is not blocked by a content restriction, so a
    checked-out file/folder (or one under a folder lock)
    moved to Drive's trash is a breach like an external
    unlock (2026-12-29)."""
    ids = [str(i) for i in dict.fromkeys(ids or []) if i]
    states = {}
    if not ids:
        return states
    def state_of(data):
        return {"readonly": any(
                    isinstance(r, dict) and r.get("readOnly")
                    for r in (data.get("contentRestrictions")
                              or [])),
                "trashed": bool(data.get("trashed"))}
    if len(ids) == 1:
        code, data = _drive_request(
            "GET", f"/drive/v3/files/{ids[0]}",
            {"supportsAllDrives": "true",
             "fields": "id,contentRestrictions,trashed"})
        if code == 200:
            states[ids[0]] = state_of(data)
        return states
    token = _drive_access_token()
    if not token:
        return states
    chunks = [ids[i:i + 100] for i in range(0, len(ids), 100)]
    def run_chunk(chunk):
        boundary = "pt-" + secrets.token_hex(8)
        parts = []
        for fid in chunk:
            parts.append(
                f"--{boundary}\r\nContent-Type: application/http\r\n"
                f"Content-ID: <{fid}>\r\n\r\n"
                f"GET /drive/v3/files/{fid}"
                "?supportsAllDrives=true"
                "&fields=id,contentRestrictions,trashed"
                " HTTP/1.1\r\n\r\n")
        payload = ("".join(parts) + f"--{boundary}--\r\n").encode()
        req = urllib.request.Request(
            "https://www.googleapis.com/batch/drive/v3",
            data=payload, method="POST",
            headers={"Authorization": "Bearer " + token,
                     "Content-Type":
                         f"multipart/mixed; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                text = r.read().decode(errors="replace")
        except Exception:
            return {}
        found = {}
        for part in text.split("--batch_"):
            m = re.search(r"Content-ID: <response-([^>]+)>", part)
            if not m:
                continue
            status = re.search(r"HTTP/1\.1 (\d+)", part)
            if not status or status.group(1) != "200":
                continue
            jm = re.search(r"\{.*\}", part, re.S)
            if not jm:
                continue
            try:
                found[m.group(1)] = state_of(json.loads(jm.group(0)))
            except ValueError:
                continue
        return found
    if len(chunks) == 1:
        return run_chunk(chunks[0])
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as ex:
        for found in ex.map(run_chunk, chunks):
            states.update(found)
    return states

def _external_breach(circle, lock, force=False):
    """(reason, ids) when Drive no longer backs this lock:
    "trashed" when the target or a restricted file under it
    was moved to Drive's trash, "external_unlock" when a
    read-only restriction was removed externally. (None, [])
    = no breach (or nothing checkable / throttled). The
    owner's own reflected saves lift the restriction
    themselves; those lifts (reflecting markers, just-applied
    restrictions) are excluded from the unlock check, but
    trashing is never part of a reflected save."""
    restricted = [str(i) for i in
                  (lock.get("readonly_ids") or []) if i]
    target = str(lock.get("file_id") or "")
    ids = list(dict.fromkeys(
        ([target] if target else []) + restricted))
    if not ids:
        return None, []
    now = int(time.time())
    if int(lock.get("releasing_until") or 0) > now:
        return None, []
    if not force and now - int(lock.get("unlock_checked_at")
                               or 0) < UNLOCK_CHECK_EVERY:
        return None, []
    reflecting = lock.get("reflecting") or {}
    since = lock.get("readonly_since") or {}
    unlock_check = [fid for fid in restricted
                    if int(reflecting.get(fid) or 0) <= now
                    and now - int(since.get(fid) or 0)
                    >= UNLOCK_GRACE]
    def stamp(locks):
        cur = locks.get(_lock_key(circle, lock["file_id"]))
        if cur is not None:
            cur["unlock_checked_at"] = now
        return cur
    _locks_locked(stamp)
    states = _drive_readonly_states(ids)
    trashed = [fid for fid in ids
               if (states.get(fid) or {}).get("trashed")]
    if trashed:
        return "trashed", trashed
    unlocked = [fid for fid in unlock_check
                if (states.get(fid) or {}).get("readonly")
                is False]
    if unlocked:
        return "external_unlock", unlocked
    return None, []

def _handle_external_unlock(circle, lock, force=False):
    """Release the lock like an admin force-release when its
    Drive backing is gone (read-only removed externally, or
    the target / a file under it trashed in Drive). Returns
    the release reason when this call released it, else
    None."""
    detected_at = int(time.time())
    reason, breached = _external_breach(circle, lock,
                                        force=force)
    if not reason:
        return None
    def pop(locks):
        cur = locks.get(_lock_key(circle, lock["file_id"]))
        if cur is None \
                or cur.get("started") != lock.get("started") \
                or str(cur.get("uid")) != str(lock.get("uid")):
            return None
        now = int(time.time())
        if int(cur.get("releasing_until") or 0) > now:
            return None
        if reason == "external_unlock":
            reflecting = cur.get("reflecting") or {}
            since = cur.get("readonly_since") or {}
            # The owner started (or finished) a reflected save
            # after detection: that lift/re-apply is theirs.
            if any(int(reflecting.get(fid) or 0) > now
                   or int(since.get(fid) or 0) > detected_at
                   for fid in breached):
                return None
        return locks.pop(_lock_key(circle, lock["file_id"]), None)
    released = _locks_locked(pop)
    if not released:
        return None
    # Same as force-release: lift what remains (no upload --
    # the device file stays), revoke sessions so watching
    # stops, and tell the owner the reason.
    _lift_lock_readonly(released)
    notice = _forced_release_notice(released, reason)
    _revoke_edit_sessions(circle, released["file_id"],
                          reason=reason, detail=notice)
    _notify_forced_release(circle, released, reason)
    return reason

def _sweep_external_unlocks(circle):
    """File-list timing: check every lock in the circle
    (throttled per lock). Returns released target ids."""
    released = []
    for lock in _all_locks(circle):
        try:
            if _handle_external_unlock(circle, lock):
                released.append(lock["file_id"])
        except Exception:
            continue
    return released

def _own_lock_covering(circle, file_id, uid, data=None):
    """The caller's own checkout lock covering file_id, if any
    (the file itself, or a checked-out ancestor folder)."""
    if not uid:
        return None
    locks = _all_locks(circle)
    if not locks:
        return None
    ancestors = _drive_ancestors(circle, data) if data else []
    lock = _lock_conflict(locks, circle, file_id, ancestors,
                          include_descendants=False)
    if lock and str(lock.get("uid")) == str(uid):
        return lock
    return None

def _apply_checkout_readonly(circle, lock, ids, owner_name):
    """Set Drive read-only for a fresh/resumed checkout and
    record the ids on the lock. Returns (versions, failed)."""
    versions, failed = _drive_set_readonly(
        ids, True, _readonly_reason(owner_name))
    _lock_store_readonly(circle, lock["file_id"],
                         list(versions.keys()))
    return versions, failed

def drive_readonly_reapply(circle, fields, actor=None):
    """After a reflected save / new upload inside the caller's
    own checkout, put the Drive read-only restriction back
    (it was lifted for the upload). No-op without own lock."""
    file_id = str(fields.get("file_id") or "")
    ok, data = _drive_in_root(circle, file_id)
    if not ok:
        return 404, {"error": "file not found"}
    lock = _own_lock_covering(circle, file_id, actor, data)
    if not lock:
        return 200, {"ok": True, "readonly": False}
    versions, failed = _drive_set_readonly(
        [file_id], True, _readonly_reason(lock.get("owner_name")))
    if failed:
        return 502, {"error": "readonly_failed",
                     "detail": "Driveの読み取り専用に戻せませんでした。"}
    _lock_add_readonly(circle, lock["file_id"], file_id)
    _lock_clear_reflecting(circle, lock["file_id"], file_id)
    return 200, {"ok": True, "readonly": True,
                 "version": versions.get(file_id) or ""}

def drive_list(circle, folder_id, actor=None):
    _retry_pending_lifts()
    # A restriction removed in Drive releases the lock like
    # an admin force-release, before badges are annotated.
    _sweep_external_unlocks(circle)
    root = drive_root_id(circle)
    folder_id = folder_id or root
    ok, _folder = _drive_in_root(circle, folder_id)
    if not ok:
        return 404, {"error": "folder not found",
                     "detail": "そのフォルダは共有ドライブ内に見つかりませんでした。"}
    files, page_token = [], None
    while True:
        params = {
            "q": f"'{folder_id}' in parents and trashed=false",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
            "pageSize": "1000",
            "orderBy": "folder,name",
            "fields": f"nextPageToken,files({_DRIVE_FIELDS})"}
        if page_token:
            params["pageToken"] = page_token
        code, data = _drive_request("GET", "/drive/v3/files", params)
        if code != 200:
            return code, data
        files += data.get("files") or []
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    # Annotate checkout locks: a lock on this folder or an
    # ancestor covers every row; a lock on a row itself, or
    # inside a folder row, marks just that row.
    locks = _all_locks(circle)
    folder_lock = None
    if locks:
        ok_f, folder_data = _drive_in_root(circle, folder_id)
        folder_ancestors = (_drive_ancestors(circle, folder_data)
                            if ok_f and folder_id != root else [])
        inherited = _lock_conflict(
            locks, circle, folder_id, folder_ancestors,
            include_descendants=False)
        if inherited:
            folder_lock = _lock_public(
                inherited,
                "self" if inherited.get("file_id") == folder_id
                else "parent", actor)
        for f in files:
            if inherited:
                f["lock"] = folder_lock
                continue
            lock = _lock_conflict(locks, circle, f["id"], [])
            if lock:
                f["lock"] = _lock_public(lock, "self", actor)
            elif f.get("mimeType") == \
                    "application/vnd.google-apps.folder":
                child = _lock_conflict(
                    locks, circle, f["id"], [],
                    include_descendants=True)
                if child:
                    f["lock"] = _lock_public(child, "child", actor)
    return 200, {"folder_id": folder_id, "root_id": root,
                 "files": files, "folder_lock": folder_lock}

def drive_create_folder(circle, fields, actor=None):
    parent = str(fields.get("parent_id") or drive_root_id(circle))
    name = str(fields.get("name") or "").strip()[:255]
    if not name:
        return 400, {"error": "name is required"}
    ok, parent_data = _drive_in_root(circle, parent)
    if not ok:
        return 404, {"error": "folder not found"}
    blocked = _check_lock(circle, parent, parent_data, actor,
                          allow_own=True,
                          include_descendants=False)
    if blocked:
        return blocked
    return _drive_request(
        "POST", "/drive/v3/files",
        {"supportsAllDrives": "true", "fields": _DRIVE_FIELDS},
        {"name": name,
         "mimeType": "application/vnd.google-apps.folder",
         "parents": [parent]})

def drive_ensure_folder(circle, fields, actor=None):
    """Folder-upload support (2026-12-29): walk/create a folder
    path under parent_id, reusing a same-name folder at each
    level instead of duplicating it. fields: parent_id (empty =
    drive root), path = list of folder names (or name for one).
    Returns the deepest folder id plus which levels were newly
    created. Empty folders are created too, so a dropped folder
    tree is reproduced as-is."""
    parent = str(fields.get("parent_id") or drive_root_id(circle))
    raw = fields.get("path")
    if not isinstance(raw, list):
        raw = [fields.get("name") or ""]
    segments = [str(s).strip()[:255] for s in raw]
    segments = [s for s in segments if s and s not in (".", "..")]
    if not segments or len(segments) > 32:
        return 400, {"error": "path is required"}
    ok, parent_data = _drive_in_root(circle, parent)
    if not ok:
        return 404, {"error": "folder not found"}
    created = []
    for name in segments:
        # Creating a subfolder inside a folder someone else has
        # checked out would change their tree under them.
        blocked = _check_lock(circle, parent, parent_data, actor,
                              allow_own=True,
                              include_descendants=False)
        if blocked:
            return blocked
        esc = name.replace("\\", "\\\\").replace("'", "\\'")
        code, data = _drive_request("GET", "/drive/v3/files", {
            "q": (f"'{parent}' in parents and trashed=false "
                  f"and mimeType='application/vnd.google-apps.folder' "
                  f"and name='{esc}'"),
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
            "pageSize": "10",
            "fields": f"files({_DRIVE_FIELDS})"})
        if code != 200:
            return code, data
        found = data.get("files") or []
        if found:
            parent = found[0]["id"]
            parent_data = found[0]
            continue
        code, data = _drive_request(
            "POST", "/drive/v3/files",
            {"supportsAllDrives": "true", "fields": _DRIVE_FIELDS},
            {"name": name,
             "mimeType": "application/vnd.google-apps.folder",
             "parents": [parent]})
        if code not in (200, 201):
            return code, data
        parent = data["id"]
        parent_data = data
        created.append(name)
    return 200, {"folder_id": parent, "created": created,
                 "path": segments}

def drive_rename(circle, fields, actor=None):
    file_id = str(fields.get("file_id") or "")
    name = str(fields.get("name") or "").strip()[:255]
    if not name:
        return 400, {"error": "name is required"}
    ok, data = _drive_in_root(circle, file_id)
    if not ok or file_id == drive_root_id(circle):
        return 404, {"error": "file not found"}
    blocked = _check_lock(circle, file_id, data, actor)
    if blocked:
        return blocked
    return _drive_request(
        "PATCH", f"/drive/v3/files/{file_id}",
        {"supportsAllDrives": "true", "fields": _DRIVE_FIELDS},
        {"name": name})

def drive_move(circle, fields, actor=None):
    file_id = str(fields.get("file_id") or "")
    # Empty parent_id means the shared-drive root (the frontend
    # picker's root entry); without this, moving to root 404'd.
    parent = str(fields.get("parent_id") or drive_root_id(circle))
    ok, data = _drive_in_root(circle, file_id)
    ok_parent, parent_data = _drive_in_root(circle, parent)
    if not ok or not ok_parent or file_id == drive_root_id(circle) \
            or file_id == parent:
        return 404, {"error": "file or folder not found"}
    blocked = _check_lock(circle, file_id, data, actor)
    if blocked:
        return blocked
    blocked = _check_lock(circle, parent, parent_data, actor,
                          allow_own=True,
                          include_descendants=False)
    if blocked:
        return blocked
    current = ",".join(data.get("parents") or [])
    return _drive_request(
        "PATCH", f"/drive/v3/files/{file_id}",
        {"supportsAllDrives": "true", "fields": _DRIVE_FIELDS,
         "addParents": parent, "removeParents": current}, {})

def drive_trash(circle, fields, actor=None):
    file_id = str(fields.get("file_id") or "")
    ok, data = _drive_in_root(circle, file_id)
    if not ok or file_id == drive_root_id(circle):
        return 404, {"error": "file not found"}
    blocked = _check_lock(circle, file_id, data, actor)
    if blocked:
        return blocked
    return _drive_request(
        "PATCH", f"/drive/v3/files/{file_id}",
        {"supportsAllDrives": "true", "fields": _DRIVE_FIELDS},
        {"trashed": True})

def _drive_upload_body(metadata, mime_type, content):
    boundary = "pt-" + secrets.token_hex(12)
    parts = [
        f"--{boundary}\r\nContent-Type: application/json; "
        "charset=UTF-8\r\n\r\n".encode()
        + json.dumps(metadata, ensure_ascii=False).encode()
        + b"\r\n",
        f"--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n".encode()
        + content + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), f"multipart/related; boundary={boundary}"

def drive_upload(circle, fields, actor=None):
    parent = str(fields.get("parent_id") or drive_root_id(circle))
    name = str(fields.get("name") or "").strip()[:255]
    mime = str(fields.get("mime_type") or "application/octet-stream")
    if not name:
        return 400, {"error": "name is required"}
    try:
        content = base64.b64decode(fields.get("content_base64") or "",
                                   validate=True)
    except Exception:
        return 400, {"error": "content_base64 is invalid"}
    if len(content) > 20 * 1024 * 1024:
        return 400, {"error": "file too large",
                     "detail": "この画面から追加できるのは20MBまでです。大きいファイルはGoogle Driveから追加してください。"}
    ok, parent_data = _drive_in_root(circle, parent)
    if not ok:
        return 404, {"error": "folder not found"}
    blocked = _check_lock(circle, parent, parent_data, actor,
                          allow_own=True,
                          include_descendants=False)
    if blocked:
        return blocked
    body, ctype = _drive_upload_body(
        {"name": name, "parents": [parent]}, mime, content)
    code, data = _drive_request(
        "POST", "/upload/drive/v3/files",
        {"uploadType": "multipart", "supportsAllDrives": "true",
         "fields": _DRIVE_FIELDS}, body, ctype)
    if code in (200, 201) and data.get("id"):
        lock = _own_lock_covering(circle, parent, actor, parent_data)
        if lock:
            versions, failed = _drive_set_readonly(
                [data["id"]], True,
                _readonly_reason(lock.get("owner_name")))
            if not failed:
                _lock_add_readonly(circle, lock["file_id"],
                                   data["id"])
                if versions.get(data["id"]):
                    data["version"] = versions[data["id"]]
    return code, data

def drive_replace(circle, fields, actor=None):
    file_id = str(fields.get("file_id") or "")
    mime = str(fields.get("mime_type") or "application/octet-stream")
    try:
        content = base64.b64decode(fields.get("content_base64") or "",
                                   validate=True)
    except Exception:
        return 400, {"error": "content_base64 is invalid"}
    if len(content) > 20 * 1024 * 1024:
        return 400, {"error": "file too large",
                     "detail": "この画面から編集できるのは20MBまでです。"}
    ok, current = _drive_in_root(circle, file_id)
    if not ok or file_id == drive_root_id(circle):
        return 404, {"error": "file not found"}
    blocked = _check_lock(circle, file_id, current, actor,
                          allow_own=True)
    if blocked:
        return blocked
    # Local editing (file written to the device, saved in the
    # associated app, reflected back) passes the Drive version it
    # started from: if someone else changed the Drive file in the
    # meantime, refuse instead of silently overwriting them.
    # force=true is the user's explicit overwrite choice.
    expected_version = str(fields.get("expected_version") or "")
    expected_modified = str(fields.get("expected_modified_time") or "")
    if not fields.get("force") and (
            (expected_version
             and str(current.get("version") or "") != expected_version)
            or (not expected_version and expected_modified
                and str(current.get("modifiedTime") or "")
                != expected_modified)):
        return 409, {"error": "drive file changed",
                     "detail": "Drive側のファイルが、端末に書き出した後で"
                               "変更されています。上書きしてよいか確認してください。",
                     "modifiedTime": current.get("modifiedTime"),
                     "version": current.get("version")}
    # Own checkout: Drive read-only would refuse the replace,
    # so lift it for this save and put it back after.
    own_lock = _own_lock_covering(circle, file_id, actor, current)
    if own_lock:
        _lock_mark_reflecting(circle, own_lock["file_id"],
                              file_id, 300)
        _drive_set_readonly([file_id], False)
    body, ctype = _drive_upload_body({}, mime, content)
    code, data = _drive_request(
        "PATCH", f"/upload/drive/v3/files/{file_id}",
        {"uploadType": "multipart", "supportsAllDrives": "true",
         "fields": _DRIVE_FIELDS}, body, ctype)
    if own_lock:
        versions, failed = _drive_set_readonly(
            [file_id], True,
            _readonly_reason(own_lock.get("owner_name")))
        if not failed:
            _lock_add_readonly(circle, own_lock["file_id"], file_id)
            _lock_clear_reflecting(circle, own_lock["file_id"],
                                   file_id)
            if code == 200 and versions.get(file_id):
                data["version"] = versions[file_id]
    return code, data

# Direct device -> Drive upload (2026-12-29): the backend only
# issues a resumable-upload session URL (service account); the
# browser PUTs the bytes straight to Google in chunks, so files
# no longer pass through this CGI and the old 20MB relay limit is
# gone. The Origin header must be forwarded when the session is
# created or Google's upload endpoint answers without CORS headers
# and the browser blocks the direct PUT. Only known app origins
# are forwarded (Discord Activity, GitHub Pages, local dev).
_UPLOAD_ORIGIN_RE = re.compile(
    r"^https://[A-Za-z0-9-]+\.discordsays\.com$"
    r"|^https://[A-Za-z0-9-]+\.github\.io$"
    r"|^https://example\.com$"
    r"|^http://(localhost|127\.0\.0\.1)(:\d+)?$")

def drive_upload_session(circle, fields, origin="", uid=""):
    mode = str(fields.get("mode") or "upload")
    mime = str(fields.get("mime_type") or "application/octet-stream")
    try:
        size = int(fields.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size < 0:
        return 400, {"error": "invalid size"}
    if mode == "replace":
        file_id = str(fields.get("file_id") or "")
        ok, current = _drive_in_root(circle, file_id)
        if not ok or file_id == drive_root_id(circle):
            return 404, {"error": "file not found"}
        blocked = _check_lock(circle, file_id, current, uid,
                              allow_own=True)
        if blocked:
            return blocked
        expected_version = str(fields.get("expected_version") or "")
        expected_modified = str(
            fields.get("expected_modified_time") or "")
        if not fields.get("force") and (
                (expected_version
                 and str(current.get("version") or "")
                 != expected_version)
                or (not expected_version and expected_modified
                    and str(current.get("modifiedTime") or "")
                    != expected_modified)):
            return 409, {"error": "drive file changed",
                         "detail": "Drive側のファイルが、端末に書き出した後で"
                                   "変更されています。上書きしてよいか確認してください。",
                         "modifiedTime": current.get("modifiedTime"),
                         "version": current.get("version")}
        # Own checkout: lift Drive read-only so the reflected
        # save can land; edit-synced / readonly-reapply puts
        # it back once the upload completes. The reflecting
        # marker (1h, cleared on re-apply) keeps external-
        # unlock detection from mistaking this lift for
        # someone unlocking the file in Drive; an upload
        # abandoned past the marker is treated as unlocked.
        own_lock = _own_lock_covering(circle, file_id, uid, current)
        if own_lock:
            _lock_mark_reflecting(circle, own_lock["file_id"],
                                  file_id, 3600)
            _drive_set_readonly([file_id], False)
        method, path, metadata = (
            "PATCH", f"/upload/drive/v3/files/{file_id}", {})
    else:
        parent = str(fields.get("parent_id") or drive_root_id(circle))
        name = str(fields.get("name") or "").strip()[:255]
        if not name:
            return 400, {"error": "name is required"}
        ok, parent_data = _drive_in_root(circle, parent)
        if not ok:
            return 404, {"error": "folder not found"}
        blocked = _check_lock(circle, parent, parent_data, uid,
                              allow_own=True,
                              include_descendants=False)
        if blocked:
            return blocked
        method, path, metadata = (
            "POST", "/upload/drive/v3/files",
            {"name": name, "parents": [parent]})
    token = _drive_access_token()
    if not token:
        return 503, {"error": "drive_not_configured",
                     "detail": "共有ドライブ連携のサービスアカウントが未設定です。"}
    url = "https://www.googleapis.com" + path + "?" + urlencode({
        "uploadType": "resumable", "supportsAllDrives": "true",
        "fields": _DRIVE_FIELDS})
    headers = {"Authorization": "Bearer " + token,
               "Content-Type": "application/json; charset=UTF-8",
               "X-Upload-Content-Type": mime,
               "X-Upload-Content-Length": str(size)}
    if origin and _UPLOAD_ORIGIN_RE.match(origin):
        headers["Origin"] = origin
    req = urllib.request.Request(
        url, data=json.dumps(metadata).encode(),
        headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            upload_url = r.headers.get("Location") or ""
            r.read()
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read())
        except Exception:
            detail = {}
        message = ((detail.get("error") or {}).get("message")
                   if isinstance(detail, dict) else "") or ""
        return e.code, {"error": "drive_failed",
                        "detail": message[:300]}
    except Exception as e:
        return 502, {"error": "drive_failed", "detail": str(e)[:300]}
    if not upload_url:
        return 502, {"error": "drive_failed",
                     "detail": "アップロード用URLを取得できませんでした。"}
    # Keep the session server-side too (2026-12-29): inside the
    # Discord Activity, direct PUTs to www.googleapis.com are
    # CSP-blocked unless a /gdrive URL mapping is configured, so
    # the browser may instead relay chunks through this API
    # (drive_upload_chunk). Each relayed request is one small
    # chunk, so even a 1GB+ file never hits CGI memory/time
    # limits and there is no size cap. The upload_url itself is
    # a bearer credential for this one upload: it stays in the
    # data dir (outside docroot, 0600), never in a response to
    # anyone but the member who created the session.
    upload_id = secrets.token_urlsafe(24)
    _upload_sessions_save(upload_id, {
        "circle": circle, "uid": str(uid or ""),
        "upload_url": upload_url, "size": size, "mime": mime,
        "created": int(time.time())})
    return 200, {"upload_url": upload_url, "upload_id": upload_id,
                 "chunk_size": 8 * 1024 * 1024,
                 "relay_chunk_size": 4 * 1024 * 1024}

# --- Chunk-relay fallback for uploads (2026-12-29) ---
# Sessions live in one JSON file in the data dir; CGI processes
# are separate, so guard read/modify/write with an flock.
_UPLOAD_SESSION_TTL = 24 * 3600

def _upload_sessions_path():
    return os.path.join(DATA, "upload_sessions.json")

def _upload_sessions_locked(fn):
    import fcntl
    os.makedirs(DATA, exist_ok=True)
    path = _upload_sessions_path()
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw = os.read(fd, 1 << 22)
        try:
            sessions = json.loads(raw) if raw else {}
        except ValueError:
            sessions = {}
        if not isinstance(sessions, dict):
            sessions = {}
        now = int(time.time())
        sessions = {k: v for k, v in sessions.items()
                    if isinstance(v, dict)
                    and now - int(v.get("created") or 0)
                    < _UPLOAD_SESSION_TTL}
        result = fn(sessions)
        data = json.dumps(sessions).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, data)
        os.ftruncate(fd, len(data))
        return result
    finally:
        os.close(fd)

def _upload_sessions_save(upload_id, entry):
    _upload_sessions_locked(
        lambda sessions: sessions.__setitem__(upload_id, entry))

def _upload_sessions_get(upload_id):
    return _upload_sessions_locked(lambda sessions: sessions.get(upload_id))

def _upload_sessions_drop(upload_id):
    _upload_sessions_locked(
        lambda sessions: sessions.pop(upload_id, None))

def drive_upload_chunk(circle, query, body, uid=""):
    """Relay one chunk to the stored resumable-upload session.

    Query: upload_id, offset (byte offset of this chunk), or
    query=1 with an empty body to ask Google how much arrived.
    Returns {received, done, file?}."""
    upload_id = (query.get("upload_id") or [""])[0]
    entry = _upload_sessions_get(upload_id) if upload_id else None
    if not entry or entry.get("circle") != circle:
        return 404, {"error": "upload session not found",
                     "detail": "アップロードセッションが見つかりません。最初からやり直してください。"}
    if entry.get("uid") and str(uid or "") != entry["uid"]:
        return 403, {"error": "upload session belongs to another user"}
    size = int(entry.get("size") or 0)
    if (query.get("query") or [""])[0] == "1" or size == 0:
        content_range = f"bytes */{size}"
        body = b""
    else:
        try:
            offset = int((query.get("offset") or ["0"])[0])
        except ValueError:
            offset = -1
        if offset < 0 or offset >= size or not body:
            return 400, {"error": "invalid chunk offset"}
        end = min(offset + len(body), size)
        body = body[:end - offset]
        content_range = f"bytes {offset}-{end - 1}/{size}"
    req = urllib.request.Request(
        entry["upload_url"], data=body, method="PUT",
        headers={"Content-Range": content_range,
                 "Content-Length": str(len(body)),
                 "Content-Type": entry.get("mime")
                 or "application/octet-stream"})
    status, range_header, payload = 0, "", b""
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            status, payload = r.status, r.read()
            range_header = r.headers.get("Range") or ""
    except urllib.error.HTTPError as e:
        # 308 Resume Incomplete arrives here (urllib does not
        # follow it for PUT); Range says how much Google holds.
        status, payload = e.code, e.read()
        range_header = e.headers.get("Range") or "" if e.headers else ""
    except Exception as e:
        return 502, {"error": "drive_failed", "detail": str(e)[:300]}
    if status in (200, 201):
        _upload_sessions_drop(upload_id)
        try:
            file_obj = json.loads(payload or b"{}")
        except ValueError:
            file_obj = {}
        return 200, {"received": size, "done": True, "file": file_obj}
    if status == 308:
        m = re.search(r"bytes=0-(\d+)", range_header)
        return 200, {"received": int(m.group(1)) + 1 if m else 0,
                     "done": False}
    if status in (404, 410):
        _upload_sessions_drop(upload_id)
        return 410, {"error": "upload session expired",
                     "detail": "アップロードセッションが期限切れです。最初からやり直してください。"}
    detail = ""
    try:
        detail = ((json.loads(payload).get("error") or {})
                  .get("message") or "")
    except Exception:
        pass
    return status if 400 <= status < 600 else 502, {
        "error": "drive_failed", "detail": detail[:300]}

# Clicking a file opens it on the device (2026-12-28): the backend
# fetches the bytes with the service account and returns them, so
# no Google login is needed and the browser/device opens the file
# with its own viewer. Executable files are the exception: they
# are always sent as a download (attachment), never opened inline.
EXECUTABLE_EXTS = {
    "exe", "msi", "bat", "cmd", "com", "scr", "pif", "ps1", "psm1",
    "vbs", "vbe", "js", "jse", "wsf", "wsh", "hta", "jar", "apk",
    "dmg", "pkg", "deb", "rpm", "sh", "bash", "zsh", "run", "bin",
    "dll", "sys", "ocx", "cpl", "inf", "reg", "lnk", "url", "scf",
    "gadget", "application", "appref-ms", "xbap", "xap", "air",
    "workflow", "command", "terminal", "action", "app", "ipa",
}
EXECUTABLE_MIMES = {
    "application/x-msdownload", "application/x-msi",
    "application/x-executable", "application/x-sh",
    "application/x-shellscript", "application/x-bat",
    "application/x-msdos-program", "application/java-archive",
    "application/vnd.android.package-archive",
    "application/x-apple-diskimage",
}
# Google-native files cannot be downloaded as-is; export them to a
# format the device opens directly.
DRIVE_EXPORTS = {
    "application/vnd.google-apps.document":
        ("application/pdf", ".pdf"),
    "application/vnd.google-apps.spreadsheet":
        ("application/vnd.openxmlformats-officedocument"
         ".spreadsheetml.sheet", ".xlsx"),
    "application/vnd.google-apps.presentation":
        ("application/pdf", ".pdf"),
    "application/vnd.google-apps.drawing": ("image/png", ".png"),
}
# Preview exports: a spreadsheet previews as PDF (xlsx cannot
# render in the page); the download export stays xlsx.
DRIVE_PREVIEW_EXPORTS = dict(
    DRIVE_EXPORTS,
    **{"application/vnd.google-apps.spreadsheet":
       ("application/pdf", ".pdf")})
DRIVE_OPEN_MAX = 100 * 1024 * 1024
# Office preview (2026-12-29): extracting text/media with
# mammoth/SheetJS lost the actual layout, so Office files are
# previewed faithfully instead: copy-convert to the matching
# Google-native type inside the same shared drive, export PDF,
# delete the temporary copy, and cache the PDF by
# file id + modified time + version. OnlyOffice/Collabora would
# need a resident Docker server (impossible on the hosting provider shared
# CGI hosting) and Univer's Office import/export is commercial,
# so Drive conversion is the zero-operations faithful route.
# Editing stays with Edit on Device / Drive for Desktop.
OFFICE_CONVERT_MIMES = {
    "application/vnd.openxmlformats-officedocument"
    ".wordprocessingml.document":
        "application/vnd.google-apps.document",
    "application/msword": "application/vnd.google-apps.document",
    "application/vnd.oasis.opendocument.text":
        "application/vnd.google-apps.document",
    "application/rtf": "application/vnd.google-apps.document",
    "text/rtf": "application/vnd.google-apps.document",
    "application/vnd.openxmlformats-officedocument"
    ".spreadsheetml.sheet":
        "application/vnd.google-apps.spreadsheet",
    "application/vnd.ms-excel":
        "application/vnd.google-apps.spreadsheet",
    "application/vnd.oasis.opendocument.spreadsheet":
        "application/vnd.google-apps.spreadsheet",
    "application/vnd.openxmlformats-officedocument"
    ".presentationml.presentation":
        "application/vnd.google-apps.presentation",
    "application/vnd.ms-powerpoint":
        "application/vnd.google-apps.presentation",
    "application/vnd.oasis.opendocument.presentation":
        "application/vnd.google-apps.presentation",
}
OFFICE_CONVERT_EXTS = {
    "docx": "application/vnd.google-apps.document",
    "doc": "application/vnd.google-apps.document",
    "odt": "application/vnd.google-apps.document",
    "rtf": "application/vnd.google-apps.document",
    "xlsx": "application/vnd.google-apps.spreadsheet",
    "xls": "application/vnd.google-apps.spreadsheet",
    "ods": "application/vnd.google-apps.spreadsheet",
    "pptx": "application/vnd.google-apps.presentation",
    "ppt": "application/vnd.google-apps.presentation",
    "odp": "application/vnd.google-apps.presentation",
}
# Google's import conversion rejects very large Office files;
# above this the frontend falls back to extraction display.
OFFICE_CONVERT_MAX = 50 * 1024 * 1024
PREVIEW_CACHE_MAX_BYTES = 200 * 1024 * 1024
PREVIEW_CACHE_MAX_AGE = 7 * 24 * 3600

def _office_convert_target(name, mime):
    target = OFFICE_CONVERT_MIMES.get((mime or "").lower())
    if target:
        return target
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return OFFICE_CONVERT_EXTS.get(ext)

def _preview_cache_dir():
    path = os.path.join(DATA, "preview-cache")
    os.makedirs(path, exist_ok=True)
    return path

def _preview_cache_prune(cache_dir):
    try:
        entries = []
        total = 0
        now = time.time()
        for fn in os.listdir(cache_dir):
            fp = os.path.join(cache_dir, fn)
            try:
                st = os.stat(fp)
            except OSError:
                continue
            if now - st.st_mtime > PREVIEW_CACHE_MAX_AGE:
                try:
                    os.remove(fp)
                except OSError:
                    pass
                continue
            entries.append((st.st_mtime, st.st_size, fp))
            total += st.st_size
        entries.sort()
        while total > PREVIEW_CACHE_MAX_BYTES and entries:
            _mtime, size, fp = entries.pop(0)
            try:
                os.remove(fp)
                total -= size
            except OSError:
                break
    except OSError:
        pass

def _office_preview_pdf(circle, data):
    """PDF bytes for an Office file via Drive conversion, or
    None when conversion is not possible (caller falls back)."""
    name = str(data.get("name") or "file")
    mime = str(data.get("mimeType") or "")
    target = _office_convert_target(name, mime)
    if not target:
        return None
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size > OFFICE_CONVERT_MAX:
        return None
    file_id = str(data.get("id") or "")
    key_src = "|".join([file_id, str(data.get("modifiedTime") or ""),
                        str(data.get("version") or ""), target])
    key = hashlib.sha256(key_src.encode()).hexdigest()
    cache_dir = _preview_cache_dir()
    cache_path = os.path.join(cache_dir, key + ".pdf")
    try:
        with open(cache_path, "rb") as f:
            return f.read()
    except OSError:
        pass
    parents = [p for p in (data.get("parents") or []) if p]
    parent = parents[0] if parents else drive_root_id(circle)
    code, copied = _drive_request(
        "POST", f"/drive/v3/files/{file_id}/copy",
        {"supportsAllDrives": "true", "fields": "id,mimeType"},
        {"name": ".project-tracker-preview-" + key[:12],
         "mimeType": target, "parents": [parent]})
    if code not in (200, 201) or not copied.get("id"):
        return None
    copy_id = copied["id"]
    try:
        code, ctype, payload = _drive_download(
            copy_id, "application/pdf")
        if code != 200 or ctype is None or not payload:
            return None
        if len(payload) > DRIVE_OPEN_MAX:
            return None
        try:
            tmp_path = cache_path + "." + secrets.token_hex(4)
            with open(tmp_path, "wb") as f:
                f.write(payload)
            os.replace(tmp_path, cache_path)
            _preview_cache_prune(cache_dir)
        except OSError:
            pass
        return payload
    finally:
        # The temporary converted copy must not linger in the
        # shared drive: permanent delete, trash as a fallback.
        code, _obj = _drive_request(
            "DELETE", f"/drive/v3/files/{copy_id}",
            {"supportsAllDrives": "true"})
        if code not in (200, 204):
            _drive_request(
                "PATCH", f"/drive/v3/files/{copy_id}",
                {"supportsAllDrives": "true"}, {"trashed": True})

def _is_executable(name, mime):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext in EXECUTABLE_EXTS or (mime or "").lower() \
        in EXECUTABLE_MIMES

def _drive_download(file_id, export_mime=None):
    """(code, content_type, bytes) or (code, None, error dict)."""
    token = _drive_access_token()
    if not token:
        return 503, None, {"error": "drive_not_configured",
                           "detail": "共有ドライブ連携のサービスアカウントが未設定です。"}
    if export_mime:
        url = ("https://www.googleapis.com/drive/v3/files/"
               f"{file_id}/export?"
               + urlencode({"mimeType": export_mime}))
    else:
        url = ("https://www.googleapis.com/drive/v3/files/"
               f"{file_id}?"
               + urlencode({"alt": "media",
                            "supportsAllDrives": "true"}))
    req = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.headers.get_content_type(), r.read()
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read())
        except Exception:
            detail = {}
        message = ((detail.get("error") or {}).get("message")
                   if isinstance(detail, dict) else "") or ""
        return e.code, None, {"error": "drive_failed",
                              "detail": message[:300]}
    except Exception as e:
        return 502, None, {"error": "drive_failed",
                           "detail": str(e)[:300]}

def drive_open(circle, file_id, download=False, preview=False):
    """(code, extra headers, bytes | error dict). Attachment
    (download) when download=True or the file is executable, so
    the device opens it with the app associated with its
    extension instead of rendering it in the browser
    (2026-12-28 user instruction); inline otherwise. The sandbox
    CSP keeps an opened HTML/SVG file from scripting against
    this origin (the session cookie rides along)."""
    ok, data = _drive_in_root(circle, file_id)
    if not ok or file_id == drive_root_id(circle):
        return 404, [], {"error": "file not found",
                         "detail": "そのファイルは共有ドライブ内に見つかりませんでした。"}
    name = str(data.get("name") or "file")
    mime = str(data.get("mimeType") or "application/octet-stream")
    if mime == "application/vnd.google-apps.folder":
        return 400, [], {"error": "folder",
                         "detail": "フォルダは開けません。"}
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size > DRIVE_OPEN_MAX:
        return 413, [], {"error": "file too large",
                         "detail": "100MBを超えるファイルはこの画面から開けません。Google Driveから開いてください。"}
    export_mime = None
    if mime.startswith("application/vnd.google-apps."):
        export = (DRIVE_PREVIEW_EXPORTS if preview
                  else DRIVE_EXPORTS).get(mime)
        if not export:
            return 400, [], {"error": "not exportable",
                             "detail": "この形式はこの画面から開けません。Google Driveから開いてください。"}
        export_mime, suffix = export
        if not name.lower().endswith(suffix):
            name += suffix
        mime = export_mime
    # preview="raw" returns the original Office bytes without
    # conversion: the frontend shows the extraction view from
    # them while the converted PDF is still being made, then
    # swaps (2026-12-29 staged preview).
    preview_kind = ""
    if preview and preview != "raw" and not export_mime:
        pdf = _office_preview_pdf(circle, data)
        if pdf is not None:
            code, ctype, payload = 200, "application/pdf", pdf
            mime = "application/pdf"
            preview_kind = "converted"
        else:
            code, ctype, payload = _drive_download(file_id, export_mime)
            if _office_convert_target(name, mime):
                preview_kind = "fallback"
    elif preview == "raw" and not export_mime:
        code, ctype, payload = _drive_download(file_id, export_mime)
        if _office_convert_target(name, mime):
            preview_kind = "raw"
    else:
        code, ctype, payload = _drive_download(file_id, export_mime)
    if code != 200 or ctype is None:
        return code, [], payload
    if len(payload) > DRIVE_OPEN_MAX:
        return 413, [], {"error": "file too large",
                         "detail": "100MBを超えるファイルはこの画面から開けません。Google Driveから開いてください。"}
    disposition = "attachment" if download \
        or _is_executable(name, mime) else "inline"
    # RFC 5987 filename so Japanese names survive; ASCII fallback.
    fallback = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "file"
    headers = [
        ("Content-Type", mime),
        ("Content-Disposition",
         f"{disposition}; filename=\"{fallback}\"; "
         f"filename*=UTF-8''{quote(name)}"),
        ("Content-Security-Policy", "sandbox"),
        ("X-Content-Type-Options", "nosniff"),
        ("Cache-Control", "private, no-store"),
    ]
    if preview_kind:
        headers.append(("X-PT-Preview", preview_kind))
    return 200, headers, payload

def drive_open_link(circle, fields, actor=None):
    """Short-lived signed URL for opening one file. Inside the
    Discord Activity a plain external link does nothing (links
    must go through the SDK's openExternalLink), and the file
    then opens in the device's browser, where the Activity's
    partitioned session cookie does not exist -- so the URL
    itself carries a 5-minute signature bound to this circle
    and file. Issued to logged-in members only (route check)."""
    file_id = str(fields.get("file_id") or "")
    ok, _data = _drive_in_root(circle, file_id)
    if not ok or file_id == drive_root_id(circle):
        return 404, {"error": "file not found",
                     "detail": "そのファイルは共有ドライブ内に見つかりませんでした。"}
    token = sign_payload({"kind": "file-open", "circle": circle,
                          "file_id": file_id, "uid": str(actor or ""),
                          "exp": int(time.time()) + 300})
    base = redirect_uri().rsplit("/auth/callback", 1)[0]
    url = (base + "/api/files/open?circle="
           + quote(CIRCLE_IDS[circle]) + "&file_id=" + quote(file_id)
           + ("&download=1" if fields.get("download") else "")
           + "&token=" + quote(token))
    return 200, {"url": url}

def _drive_open_token_ok(circle, file_id, token):
    payload = verify_payload(token or "")
    return bool(payload and payload.get("kind") == "file-open"
                and payload.get("circle") == circle
                and payload.get("file_id") == file_id)

# --- Edit sessions (2026-12-29) ---
# Inside the Discord Activity, showSaveFilePicker is refused, so
# "Edit on Device" used to end as a plain download plus a manual
# Replace afterwards. Instead the Activity now issues a one-file
# edit token and opens edit.html in the device browser; that page
# writes the file to a chosen location (File System Access),
# watches it, and reflects every save back to Drive. The token
# is random, stored only as a SHA-256 hash in the data dir
# (outside docroot, 0600), bound to one circle + one file + the
# member who asked, expires after 12 hours, and is revoked when
# the edit page ends the session. It travels in the URL fragment
# (never sent to a server or logged) and then in a header.
EDIT_SESSION_TTL = 12 * 3600

def _edit_sessions_locked(fn):
    import fcntl
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, "edit_sessions.json")
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw = os.read(fd, 1 << 22)
        try:
            sessions = json.loads(raw) if raw else {}
        except ValueError:
            sessions = {}
        if not isinstance(sessions, dict):
            sessions = {}
        now = int(time.time())
        sessions = {k: v for k, v in sessions.items()
                    if isinstance(v, dict)
                    and int(v.get("exp") or 0) > now}
        result = fn(sessions)
        data = json.dumps(sessions).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, data)
        os.ftruncate(fd, len(data))
        return result
    finally:
        os.close(fd)

def _edit_token_key(token):
    return hashlib.sha256(str(token or "").encode()).hexdigest()

def _edit_session(token):
    if not token:
        return None
    return _edit_sessions_locked(
        lambda s: s.get(_edit_token_key(token)))

# Folder edit sessions (2026-12-29): same token mechanism, but
# bound to one folder tree instead of one file, so dependent
# files (a .blend and its textures, say) can be written out
# together, watched together, and reflected back together.
# Limits keep one session from trying to mirror the whole
# shared drive: at most 1000 files / 2GB total, and a single
# file over the 100MB download cap is listed as skipped
# (it cannot be fetched through this CGI in one piece).
EDIT_FOLDER_MAX_FILES = 1000
EDIT_FOLDER_MAX_BYTES = 2 * 1024 * 1024 * 1024

def _drive_tree(circle, folder_id):
    """Recursive listing under folder_id.
    Returns (folders, files, total_bytes) where folders is a
    list of relative paths and files a list of dicts with a
    relative "path". Raises ValueError(detail) over limits."""
    folders, files, total = [], [], 0
    queue = [(folder_id, "")]
    seen = set()
    while queue:
        parent, prefix = queue.pop(0)
        if parent in seen:
            continue
        seen.add(parent)
        page_token = ""
        while True:
            params = {
                "q": f"'{parent}' in parents and trashed=false",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "pageSize": "1000",
                "orderBy": "folder,name",
                "fields": f"nextPageToken,files({_DRIVE_FIELDS})"}
            if page_token:
                params["pageToken"] = page_token
            code, data = _drive_request("GET", "/drive/v3/files", params)
            if code != 200:
                raise ValueError(
                    "フォルダの中身を取得できませんでした。")
            for f in data.get("files") or []:
                name = str(f.get("name") or "file")
                rel = f"{prefix}{name}"
                mime = str(f.get("mimeType") or "")
                if mime == "application/vnd.google-apps.folder":
                    folders.append(rel)
                    queue.append((f["id"], rel + "/"))
                    continue
                try:
                    size = int(f.get("size") or 0)
                except (TypeError, ValueError):
                    size = 0
                total += size
                skip = ""
                if mime.startswith("application/vnd.google-apps."):
                    skip = "google-native"
                elif size > DRIVE_OPEN_MAX:
                    skip = "too-large"
                files.append({
                    "id": f["id"], "path": rel, "name": name,
                    "mime": mime, "size": size,
                    "version": str(f.get("version") or ""),
                    "modifiedTime": str(f.get("modifiedTime") or ""),
                    "skip": skip})
                if len(files) > EDIT_FOLDER_MAX_FILES:
                    raise ValueError(
                        f"ファイルが{EDIT_FOLDER_MAX_FILES}件を超える"
                        "フォルダは、フォルダごと端末で編集できません。"
                        "下のフォルダを選んでください。")
                if total > EDIT_FOLDER_MAX_BYTES:
                    raise ValueError(
                        "合計2GBを超えるフォルダは、フォルダごと"
                        "端末で編集できません。下のフォルダを"
                        "選んでください。")
            page_token = data.get("nextPageToken") or ""
            if not page_token:
                break
    return folders, files, total

def _edit_rel_segments(path):
    """Validate a client-supplied relative path from the edit
    page; returns the segment list or None."""
    raw = str(path or "").replace("\\", "/")
    segments = [seg.strip() for seg in raw.split("/")]
    if not segments or len(segments) > 32:
        return None
    if any(not seg or seg in (".", "..") or len(seg) > 255
           for seg in segments):
        return None
    return segments

def drive_edit_link(circle, fields, actor=None, actor_name=None):
    """Check out one file (or one folder) and issue its edit
    token (member-only route). Folder form: fields.folder_id.
    Checking out something you already hold resumes it: the
    old sessions are revoked and a fresh token is issued."""
    folder_id = str(fields.get("folder_id") or "")
    if folder_id:
        ok, data = _drive_in_root(circle, folder_id)
        if not ok or folder_id == drive_root_id(circle):
            return 404, {"error": "folder not found",
                         "detail": "そのフォルダは共有ドライブ内に見つかりませんでした。"}
        if str(data.get("mimeType") or "") != \
                "application/vnd.google-apps.folder":
            return 400, {"error": "not a folder",
                         "detail": "フォルダを選んでください。"}
        try:
            folders, files, total = _drive_tree(circle, folder_id)
        except ValueError as e:
            return 413, {"error": "folder too large",
                         "detail": str(e)}
        ancestors = _drive_ancestors(circle, data)
        lock, conflict, resumed = _acquire_lock(
            circle, folder_id, "folder",
            str(data.get("name") or "folder"), actor,
            actor_name, ancestors)
        if conflict:
            return _lock_block_obj(conflict, actor)
        if resumed:
            _revoke_edit_sessions(circle, folder_id)
        # Drive-side read-only on every file under the folder
        # (folders themselves cannot be restricted). Setting it
        # bumps each file's version, so baselines move to the
        # post-restriction version.
        versions, ro_failed = _apply_checkout_readonly(
            circle, lock, [f["id"] for f in files], actor_name)
        if files and not versions and not resumed:
            _release_lock(circle, folder_id)
            return 502, {"error": "readonly_failed",
                         "detail": "Drive側を読み取り専用にできなかったため、"
                                   "チェックアウトを中止しました。"}
        for f in files:
            if versions.get(f["id"]):
                f["version"] = versions[f["id"]]
        token = secrets.token_urlsafe(32)
        exp = int(time.time()) + EDIT_SESSION_TTL
        entry = {"circle": circle, "kind": "folder",
                 "file_id": folder_id,
                 "uid": str(actor or ""), "exp": exp,
                 "owner_name": actor_name or "",
                 "ancestors": ancestors,
                 "name": str(data.get("name") or "folder"),
                 "mime": "application/vnd.google-apps.folder",
                 "size": total, "folders": folders,
                 "files": {f["id"]: {
                     "path": f["path"],
                     "expected_version": f["version"],
                     "expected_modified": f["modifiedTime"]}
                     for f in files if not f["skip"]}}
        _edit_sessions_locked(
            lambda s: s.__setitem__(_edit_token_key(token), entry))
        return 200, {"token": token, "exp": exp,
                     "circle": CIRCLE_IDS[circle], "kind": "folder",
                     "file_count": len(files), "size": total,
                     "resumed": resumed,
                     "readonly_failed": len(ro_failed),
                     "lock": _lock_public(
                         dict(lock, readonly_ids=list(versions)),
                         "self", actor)}
    file_id = str(fields.get("file_id") or "")
    ok, data = _drive_in_root(circle, file_id)
    if not ok or file_id == drive_root_id(circle):
        return 404, {"error": "file not found",
                     "detail": "そのファイルは共有ドライブ内に見つかりませんでした。"}
    name = str(data.get("name") or "file")
    mime = str(data.get("mimeType") or "application/octet-stream")
    if mime == "application/vnd.google-apps.folder" \
            or mime.startswith("application/vnd.google-apps.") \
            or _is_executable(name, mime):
        return 400, {"error": "not editable",
                     "detail": "このファイルは端末編集セッションでは開けません。"}
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size > DRIVE_OPEN_MAX:
        return 413, {"error": "file too large",
                     "detail": "100MBを超えるファイルはこの画面から開けません。Google Driveから開いてください。"}
    ancestors = _drive_ancestors(circle, data)
    lock, conflict, resumed = _acquire_lock(
        circle, file_id, "file", name, actor, actor_name,
        ancestors)
    if conflict:
        return _lock_block_obj(conflict, actor)
    if resumed:
        _revoke_edit_sessions(circle, file_id)
    versions, ro_failed = _apply_checkout_readonly(
        circle, lock, [file_id], actor_name)
    if ro_failed and not resumed:
        _release_lock(circle, file_id)
        return 502, {"error": "readonly_failed",
                     "detail": "Drive側を読み取り専用にできなかったため、"
                               "チェックアウトを中止しました。"}
    if versions.get(file_id):
        data = dict(data, version=versions[file_id])
    token = secrets.token_urlsafe(32)
    exp = int(time.time()) + EDIT_SESSION_TTL
    entry = {"circle": circle, "kind": "file", "file_id": file_id,
             "uid": str(actor or ""), "exp": exp,
             "owner_name": actor_name or "",
             "ancestors": ancestors,
             "name": name, "mime": mime, "size": size,
             "expected_version": str(data.get("version") or ""),
             "expected_modified": str(data.get("modifiedTime") or "")}
    _edit_sessions_locked(
        lambda s: s.__setitem__(_edit_token_key(token), entry))
    return 200, {"token": token, "exp": exp,
                 "circle": CIRCLE_IDS[circle],
                 "resumed": resumed,
                 "readonly_failed": len(ro_failed),
                 "lock": _lock_public(
                     dict(lock, readonly_ids=list(versions)),
                     "self", actor)}

def _edit_session_or_401(circle, token):
    entry = _edit_session(token)
    if not entry or entry.get("circle") != circle:
        return None, (401, {"error": "edit session expired",
                            "detail": "編集セッションの期限が切れているか、終了しています。Activityから開き直してください。"})
    if entry.get("revoked_reason"):
        # Forced release: say which pattern ended the watching.
        return None, (401, {
            "error": "force released",
            "reason": entry["revoked_reason"],
            "detail": entry.get("revoked_detail") or
                _forced_release_notice(
                    entry, entry["revoked_reason"])})
    return entry, None

def _ensure_session_lock(circle, entry):
    """The edit session's checkout must still be theirs: renew
    it while they work, re-acquire it if it merely expired,
    and refuse (409) if someone else holds it now. A forced
    release revokes the session itself, so it never gets here.
    An external unlock (restriction removed in Drive) is
    detected here -- the edit page's 30s status poll, info
    and upload calls all pass through -- and handled as a
    forced release: 401, session revoked, watching stops."""
    current = _locks_locked(
        lambda locks: locks.get(
            _lock_key(circle, entry["file_id"])))
    if current and str(current.get("uid")) == \
            str(entry.get("uid")):
        reason = _handle_external_unlock(circle, current,
                                         force=True)
        if reason:
            return None, (401, {
                "error": "force released",
                "reason": reason,
                "detail": _forced_release_notice(current,
                                                 reason)})
    lock = _renew_lock(circle, entry["file_id"], entry.get("uid"))
    if lock:
        return lock, None
    lock, conflict, _resumed = _acquire_lock(
        circle, entry["file_id"], entry.get("kind") or "file",
        entry.get("name") or "", entry.get("uid"),
        entry.get("owner_name"), entry.get("ancestors") or [])
    if conflict:
        return None, _lock_block_obj(conflict, entry.get("uid"))
    # The lock had expired (read-only was lifted with it), so
    # put the Drive read-only restriction back on.
    if entry.get("kind") == "folder":
        try:
            _folders, files, _total = _drive_tree(
                circle, entry["file_id"])
            ids = [f["id"] for f in files]
        except ValueError:
            ids = []
    else:
        ids = [entry["file_id"]]
    if ids:
        _apply_checkout_readonly(circle, lock, ids,
                                 entry.get("owner_name"))
    return lock, None

def drive_edit_status(circle, token):
    """Lightweight poll for the edit page: still checked out?
    A forced release revokes the session, so this turns 401
    and the page stops watching (the local file stays)."""
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    lock, blocked = _ensure_session_lock(circle, entry)
    if blocked:
        return blocked
    return 200, {"ok": True,
                 "lock": _lock_public(lock, "self",
                                      entry.get("uid"))}

def drive_edit_info(circle, token):
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    lock, blocked = _ensure_session_lock(circle, entry)
    if blocked:
        return blocked
    if entry.get("kind") == "folder":
        # Re-walk so the page sees the current tree; the stored
        # per-file baselines (advanced by edit-synced) win over
        # the fresh listing for conflict checks.
        try:
            folders, files, total = _drive_tree(
                circle, entry["file_id"])
        except ValueError as e:
            return 413, {"error": "folder too large",
                         "detail": str(e)}
        stored = entry.get("files") or {}
        for f in files:
            base = stored.get(f["id"]) or {}
            if base.get("expected_version"):
                f["version"] = base["expected_version"]
            if base.get("expected_modified"):
                f["modifiedTime"] = base["expected_modified"]
        return 200, {"kind": "folder", "name": entry["name"],
                     "mime": entry["mime"], "size": total,
                     "folders": folders, "files": files,
                     "exp": entry["exp"],
                     "lock": _lock_public(lock, "self",
                                          entry.get("uid"))}
    ok, data = _drive_in_root(circle, entry["file_id"])
    if not ok:
        return 404, {"error": "file not found"}
    return 200, {"kind": "file",
                 "name": data.get("name") or entry["name"],
                 "mime": data.get("mimeType") or entry["mime"],
                 "size": int(data.get("size") or 0),
                 "modifiedTime": data.get("modifiedTime"),
                 "version": data.get("version"),
                 "exp": entry["exp"],
                 "lock": _lock_public(lock, "self",
                                      entry.get("uid"))}

def drive_edit_download(circle, token, fields=None):
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err[0], [], err[1]
    if entry.get("kind") == "folder":
        file_id = str((fields or {}).get("file_id") or "")
        # Only files from the session snapshot (or created in
        # this session and recorded by edit-synced) may be
        # fetched with a folder token.
        if file_id not in (entry.get("files") or {}):
            return 404, [], {"error": "file not in edit folder"}
        return drive_open(circle, file_id, download=True)
    return drive_open(circle, entry["file_id"], download=True)

def drive_edit_upload_session(circle, token, fields, origin=""):
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    _lock, blocked = _ensure_session_lock(circle, entry)
    if blocked:
        return blocked
    if entry.get("kind") == "folder":
        file_id = str(fields.get("file_id") or "")
        if file_id:
            base = (entry.get("files") or {}).get(file_id)
            if base is None:
                return 404, {"error": "file not in edit folder"}
            return drive_upload_session(circle, {
                "mode": "replace", "file_id": file_id,
                "mime_type": fields.get("mime_type")
                    or "application/octet-stream",
                "size": fields.get("size") or 0,
                "expected_version":
                    base.get("expected_version") or "",
                "expected_modified_time":
                    base.get("expected_modified") or "",
                "force": bool(fields.get("force"))},
                origin or "", entry.get("uid") or "")
        # New file inside the folder tree: path is relative to
        # the session folder; parent folders are ensured.
        segments = _edit_rel_segments(fields.get("path"))
        if not segments:
            return 400, {"error": "invalid path"}
        parent = entry["file_id"]
        if len(segments) > 1:
            code, obj = drive_ensure_folder(circle, {
                "parent_id": parent, "path": segments[:-1]},
                entry.get("uid") or "")
            if code != 200:
                return code, obj
            parent = obj["folder_id"]
        return drive_upload_session(circle, {
            "mode": "upload", "parent_id": parent,
            "name": segments[-1],
            "mime_type": fields.get("mime_type")
                or "application/octet-stream",
            "size": fields.get("size") or 0},
            origin or "", entry.get("uid") or "")
    return drive_upload_session(circle, {
        "mode": "replace", "file_id": entry["file_id"],
        "mime_type": fields.get("mime_type") or entry["mime"],
        "size": fields.get("size") or 0,
        "expected_version": entry.get("expected_version") or "",
        "expected_modified_time":
            entry.get("expected_modified") or "",
        "force": bool(fields.get("force"))},
        origin or "", entry.get("uid") or "")

def drive_edit_ensure_folder(circle, token, fields):
    """Create (or reuse) a subfolder of a folder edit session,
    so a new empty folder on the device is reflected too."""
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    _lock, blocked = _ensure_session_lock(circle, entry)
    if blocked:
        return blocked
    if entry.get("kind") != "folder":
        return 400, {"error": "not a folder session"}
    segments = _edit_rel_segments(fields.get("path"))
    if not segments:
        return 400, {"error": "invalid path"}
    return drive_ensure_folder(circle, {
        "parent_id": entry["file_id"], "path": segments},
        entry.get("uid") or "")

def drive_edit_synced(circle, token, fields):
    """After a reflected save, advance the conflict baseline
    and put the Drive read-only restriction back (it was
    lifted for the upload; re-applying bumps the version, so
    the baseline moves to the post-restriction version)."""
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    synced_id = str(fields.get("file_id") or "") or \
        (entry["file_id"] if entry.get("kind") != "folder" else "")
    if synced_id:
        lock = _locks_locked(
            lambda locks: locks.get(
                _lock_key(circle, entry["file_id"])))
        if lock and str(lock.get("uid")) == str(entry.get("uid")):
            versions, failed = _drive_set_readonly(
                [synced_id], True,
                _readonly_reason(lock.get("owner_name")))
            if not failed:
                _lock_add_readonly(circle, entry["file_id"],
                                   synced_id)
                _lock_clear_reflecting(circle, entry["file_id"],
                                       synced_id)
                if versions.get(synced_id):
                    fields = dict(fields,
                                  version=versions[synced_id])
    def update(sessions):
        e = sessions.get(_edit_token_key(token))
        if e and e.get("kind") == "folder":
            file_id = str(fields.get("file_id") or "")
            if file_id:
                files = e.setdefault("files", {})
                base = files.setdefault(file_id, {})
                if fields.get("path"):
                    base["path"] = str(fields["path"])[:1024]
                if fields.get("version"):
                    base["expected_version"] = str(fields["version"])
                if fields.get("modifiedTime"):
                    base["expected_modified"] = \
                        str(fields["modifiedTime"])
        elif e:
            if fields.get("version"):
                e["expected_version"] = str(fields["version"])
            if fields.get("modifiedTime"):
                e["expected_modified"] = str(fields["modifiedTime"])
        return bool(e)
    if not _edit_sessions_locked(update):
        return 401, {"error": "edit session expired"}
    return 200, {"ok": True}

def drive_edit_end(circle, token):
    """Check-in from the edit page: end the session and
    release the checkout lock."""
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    lock = _locks_locked(
        lambda locks: locks.get(
            _lock_key(circle, entry["file_id"])))
    if lock and str(lock.get("uid")) == str(entry.get("uid")):
        # Check-in: lift the Drive read-only restriction first
        # (the final save was already reflected), then release.
        # If lifting fails, keep the session and lock so the
        # check-in can be retried instead of leaving the file
        # read-only with nobody holding it.
        _lock_mark_releasing(circle, entry["file_id"])
        failed = _lift_lock_readonly(lock)
        if failed:
            return 502, {"error": "readonly_lift_failed",
                         "detail": "Driveの読み取り専用を解除できませんでした。"
                                   "もう一度チェックインを試してください。"}
        _release_lock(circle, entry["file_id"])
    _edit_sessions_locked(
        lambda s: s.pop(_edit_token_key(token), None))
    return 200, {"ok": True, "checked_in": True}

def drive_lock_release(circle, fields, actor=None,
                       is_admin=False, force=False,
                       actor_name=None):
    """Check-in from the file list (owner), or an admin's
    forced release of a left-behind lock. Either way the edit
    sessions are revoked: watching stops, the file on that
    device stays, and its changes can be applied by
    replacing from that file."""
    file_id = str(fields.get("file_id") or "")
    lock = _locks_locked(
        lambda locks: locks.get(_lock_key(circle, file_id)))
    if not lock:
        return 200, {"ok": True, "already_released": True}
    if force:
        if not is_admin:
            return 403, {"error": "admin_required",
                         "detail": "強制解除は管理者だけができます。"}
    elif str(lock.get("uid")) != str(actor or ""):
        return 403, {"error": "not lock owner",
                     "detail": "チェックインはチェックアウトした本人だけができます。"}
    # Lift Drive read-only first; a forced release only lifts
    # (no upload -- the device file stays for a later upload)
    # and goes ahead even if lifting fails (queued for retry),
    # while the owner's check-in keeps the lock on failure so
    # it can be retried.
    _lock_mark_releasing(circle, file_id)
    failed = _lift_lock_readonly(lock)
    if failed and not force:
        return 502, {"error": "readonly_lift_failed",
                     "detail": "Driveの読み取り専用を解除できませんでした。"
                               "もう一度チェックインを試してください。"}
    _release_lock(circle, file_id)
    if force:
        notice = _forced_release_notice(lock, "admin_force",
                                        actor_name)
        _revoke_edit_sessions(circle, file_id,
                              reason="admin_force",
                              detail=notice)
        # Tell the owner why -- unless the admin released
        # their own checkout, which is their own action.
        if str(lock.get("uid") or "") != str(actor or ""):
            _notify_forced_release(circle, lock, "admin_force",
                                   actor_name)
    else:
        _revoke_edit_sessions(circle, file_id)
    return 200, {"ok": True, "forced": bool(force),
                 "reason": "admin_force" if force else None,
                 "readonly_failed": len(failed),
                 "owner_name": lock.get("owner_name") or "",
                 "name": lock.get("name") or ""}

# ---------------------------------------------------------------- Discord login
# OAuth2 (identify + guilds). Enabled only when DISCORD_CLIENT_ID and
# DISCORD_CLIENT_SECRET are set; otherwise login endpoints report
# login_enabled=false and anonymous viewing keeps working as before.
# Session = HMAC-signed cookie (stdlib only, no server-side store), so it
# works under CGI where each request is a fresh process.
SESSION_COOKIE = "pt_session"
SESSION_TTL = 30 * 24 * 3600
DISCORD_API = "https://discord.com/api"

def discord_client_id():
    return os.environ.get("DISCORD_CLIENT_ID", "").strip()

def discord_client_secret():
    return os.environ.get("DISCORD_CLIENT_SECRET", "").strip()

def login_enabled():
    return bool(discord_client_id() and discord_client_secret())

def redirect_uri():
    return os.environ.get(
        "DISCORD_REDIRECT_URI",
        "https://example.com/api/project-tracker/auth/callback").strip()

def _session_key():
    secret = (os.environ.get("SESSION_SECRET", "").strip()
              or discord_client_secret())
    return hashlib.sha256(("project-tracker:" + secret).encode()).digest()

def _b64e(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")

def _b64d(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))

def sign_payload(payload):
    body = _b64e(json.dumps(payload, ensure_ascii=False,
                             separators=(",", ":")).encode())
    sig = _b64e(hmac.new(_session_key(), body.encode(), hashlib.sha256).digest())
    return body + "." + sig

def verify_payload(token):
    try:
        body, sig = token.split(".", 1)
        expect = _b64e(hmac.new(_session_key(), body.encode(),
                                 hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expect):
            return None
        payload = json.loads(_b64d(body))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None

def member_map():
    mapping = dict(MEMBER_DISCORD_IDS)
    raw = os.environ.get("DISCORD_MEMBER_MAP", "").strip()
    if raw:
        try:
            extra = json.loads(raw)
            if isinstance(extra, dict):
                mapping.update({str(k): str(v) for k, v in extra.items()})
        except ValueError:
            pass
    return mapping

def resolve_member_name(user, circle=None):
    """Discord user -> display name, by Discord user ID only.
    Username / display-name matching is not used: the ID is the one
    identifier that can always be obtained, so match on that alone."""
    uid = str(user.get("id") or "")
    if not uid:
        return None
    person = canonical_id(uid)
    if circle:
        for entry in member_roster(circle):
            if entry.get("discord_id") \
                    and str(entry["discord_id"]) == person:
                return entry["name"]
    names = member_map()
    if person in names:
        return names[person]
    _pid, pname = canonical_person(uid)
    return pname or names.get(uid)

def auth_from_cookie(cookie_header):
    if not cookie_header or not login_enabled():
        return None
    for part in cookie_header.split(";"):
        part = part.strip()
        if part.startswith(SESSION_COOKIE + "="):
            return verify_payload(part[len(SESSION_COOKIE) + 1:])
    return None

def auth_payload(auth, circle=None):
    """What the frontend needs to render login state + personal dashboard."""
    if not login_enabled():
        return {"login_enabled": False, "authenticated": False}
    if not auth:
        # client_id is public; the Discord Activity frontend needs
        # it to start the Embedded App SDK handshake.
        return {"login_enabled": True, "authenticated": False,
                "client_id": discord_client_id()}
    guilds = auth.get("guilds") or []
    payload = {
        "login_enabled": True,
        "client_id": discord_client_id(),
        "authenticated": True,
        "user": {"id": auth.get("uid"), "username": auth.get("username"),
                 "global_name": auth.get("global_name"),
                 "avatar_url": auth.get("avatar_url")},
        "discord_id": str(auth.get("uid") or ""),
        # The person, as opposed to the account logged in with:
        # a linked subaccount is its main account everywhere.
        "person_id": canonical_id(auth.get("uid") or ""),
        "guilds": guilds,
        "member_name": None,
        "is_member_of_circle": None,
        "is_team_member": None,
        "is_manager": False,
        "manager_role_configured": False,
        "is_admin": False,
        "admin_role_configured": False,
        "is_server_admin": False,
        "roles_missing": False,
        "admin_info_missing": False,
    }
    if circle:
        in_guild = CIRCLE_IDS[circle] in guilds
        role = team_role_id(circle)
        roles = (auth.get("roles") or {}).get(CIRCLE_IDS[circle])
        # Same person, whichever account logged in: membership
        # and roles held by any linked account count. The session
        # carries only the logged-in account's own guilds/roles,
        # so the other accounts are read from Discord's member
        # list (refreshed here when stale, as the roster does) --
        # opening the Activity with a subaccount must behave
        # exactly as opening it with the main account.
        account_ids = linked_account_ids(auth.get("uid") or "")
        person_rows = {}
        if len(account_ids) > 1:
            cached_roles = []
            for m in discord_guild_members(circle):
                if str(m["member_id"]) in account_ids:
                    person_rows[str(m["member_id"])] = m
            # The member-list cache can be empty/stale (intent,
            # fetch failure); fetch each linked account directly
            # so roles held only by the main account -- 管理者
            # included -- count for the subaccount too.
            _fetch_person_member_rows(circle, account_ids, person_rows)
            for aid in account_ids:
                row = person_rows.get(aid)
                if row is not None:
                    in_guild = True
                    try:
                        cached_roles += [str(x) for x in
                                         json.loads(row.get("roles")
                                                    or "[]")]
                    except ValueError:
                        pass
            if roles is not None or cached_roles:
                roles = sorted(set(
                    [str(x) for x in (roles or [])] + cached_roles))
        if role:
            # Role-bound circle: team membership is the role, when the
            # session carries role info (guilds.members.read at login).
            # Older sessions without roles fall back to guild membership
            # until the next login.
            payload["is_team_member"] = (role in [str(x) for x in roles]
                                         if roles is not None else None)
            payload["is_member_of_circle"] = (
                payload["is_team_member"] if roles is not None else in_guild)
        else:
            payload["is_member_of_circle"] = in_guild
        # Server administrators (guild owner, or the Administrator
        # permission in the guild list fetched at login) are the
        # fallback for section management in circles that have no
        # マネージャー role configured; where one IS configured,
        # only its holders may act. For the forum setting they may
        # always act (see is_admin below).
        admin_guilds = auth.get("admin_guilds")
        payload["is_server_admin"] = bool(
            admin_guilds is not None
            and CIRCLE_IDS[circle] in [str(x) for x in admin_guilds])
        admin_checked = admin_guilds is not None
        if len(account_ids) > 1 and not payload["is_server_admin"]:
            # The main account may own the server or hold an
            # Administrator role the subaccount does not; the
            # subaccount's session cannot show that, so judge it
            # on the person via the bot (owner + role permissions).
            derived, checked = _person_is_server_admin(
                circle, account_ids, roles)
            payload["is_server_admin"] = derived
            admin_checked = admin_checked or checked
        # Section creation/editing is for holders of the Discord
        # マネージャー role; in a circle with no such role
        # configured, server administrators may do it instead.
        # Sessions from before roles were fetched carry no role
        # info: not a manager until re-login.
        mrole = manager_role_id(circle)
        payload["manager_role_configured"] = bool(mrole)
        if mrole:
            payload["is_manager"] = bool(
                roles is not None
                and mrole in [str(x) for x in roles])
        else:
            payload["is_manager"] = payload["is_server_admin"]
        # Changing which forum チームで相談 pulls from is for holders
        # of the Discord 管理者 role and for server administrators:
        # a server administrator may change it even where an
        # 管理者 role is configured and they do not hold it (the
        # server owner / Administrator permission is the higher
        # authority in Discord itself). Where no such role is
        # configured (Example Circle C), server administrators
        # are the only ones who may.
        arole = admin_role_id(circle)
        payload["admin_role_configured"] = bool(arole)
        payload["is_admin"] = bool(
            payload["is_server_admin"]
            or (arole and roles is not None
                and arole in [str(x) for x in roles]))
        # Sessions issued before roles were fetched at login carry
        # no role info, so a manager looked like a non-manager and
        # could not create sections. Sessions issued before server
        # -admin guilds were stored likewise cannot show the
        # fallback above. Flag both; the frontend refreshes the
        # session once (Activity auto-auth, or one browser login).
        payload["roles_missing"] = bool(in_guild and roles is None)
        payload["admin_info_missing"] = bool(
            in_guild and not admin_checked)
        payload["member_name"] = resolve_member_name(
            {"id": auth.get("uid")}, circle)
        if len(account_ids) > 1:
            # The header shows the person: main account's name,
            # username and avatar, not the subaccount's. (The raw
            # account stays in discord_id; person_id is the person.)
            main_row = person_rows.get(payload["person_id"]) or {}
            payload["user"] = {
                "id": payload["person_id"],
                "username": main_row.get("username")
                            or auth.get("username"),
                "global_name": payload["member_name"]
                               or main_row.get("name")
                               or auth.get("global_name"),
                "avatar_url": main_row.get("avatar_url")
                              or auth.get("avatar_url")}
    return payload

def _cookie_header(value, max_age, activity=False):
    secure = redirect_uri().startswith("https://")
    parts = [f"{SESSION_COOKIE}={value}", "Path=/", "HttpOnly",
             f"Max-Age={max_age}"]
    if activity:
        # Discord Activity cookies are stored for the Activity iframe
        # origin, not for the API host behind the URL mapping. Discord's
        # networking guide requires the app's discordsays.com domain
        # plus SameSite=None and Partitioned; without them the browser
        # drops the session cookie and the next dashboard load falls
        # back to view-only even though token exchange succeeded.
        cid = discord_client_id()
        if cid:
            parts.append(f"Domain={cid}.discordsays.com")
        parts += ["SameSite=None", "Secure", "Partitioned"]
    elif secure:
        # Frontend is on another origin (GitHub Pages): cross-site cookie.
        parts += ["SameSite=None", "Secure"]
    else:
        parts += ["SameSite=Lax"]
    return "; ".join(parts)

def _discord_error_detail(e):
    """Safe, secret-free description of a Discord API failure.

    Returns (http_status_or_None, error_code, message). Authorization
    codes, access tokens and the client secret are never included.
    """
    if isinstance(e, urllib.error.HTTPError):
        # The body can be read only once; cache the parse on the
        # exception so the retry check and the final report agree.
        cached = getattr(e, "_pt_detail", None)
        if cached is not None:
            return cached
        code, message = "", ""
        try:
            data = json.loads(e.read().decode("utf-8", "replace"))
            if isinstance(data, dict):
                code = str(data.get("error") or "")
                message = str(data.get("error_description")
                              or data.get("message") or "")
        except Exception:
            pass
        result = (e.code, code, message[:200])
        try:
            e._pt_detail = result
        except Exception:
            pass
        return result
    return None, type(e).__name__, str(e)[:200]

def _log_activity_auth(stage, status, code):
    # CGI stderr lands in the host error log. Stage/status/code only:
    # never the authorization code, token, cookie or secret.
    print(f"project-tracker activity-auth stage={stage} "
          f"status={status} error={code}", file=sys.stderr, flush=True)

def _valid_return_to(url):
    if not url:
        return None
    allowed = [o.strip() for o in
               os.environ.get("FRONTEND_ORIGINS", "").split(",") if o.strip()]
    u = urlparse(url)
    origin = f"{u.scheme}://{u.netloc}"
    if allowed:
        return url if origin in allowed else None
    if u.scheme == "https":
        return url
    if u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1"):
        return url
    return None

def auth_login(query):
    """-> (code, headers, body) redirect to Discord, or JSON if disabled."""
    if not login_enabled():
        return 200, [], {"login_enabled": False,
                         "detail": "DISCORD_CLIENT_ID / DISCORD_CLIENT_SECRET が未設定のためログイン無効。閲覧は従来通り可能。"}
    circle = resolve_circle((query.get("circle") or [""])[0])
    return_to = _valid_return_to((query.get("return_to") or [""])[0])
    state = sign_payload({
        "nonce": secrets.token_urlsafe(16),
        "circle": CIRCLE_IDS[circle] if circle else None,
        "return_to": return_to,
        "exp": int(time.time()) + 600,
    })
    params = {
        "client_id": discord_client_id(),
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": "identify guilds guilds.members.read",
        "state": state,
    }
    url = "https://discord.com/oauth2/authorize?" + urlencode(params)
    return 302, [("Location", url)], None

def _discord_json(path, token):
    req = urllib.request.Request(
        DISCORD_API + path,
        headers={"Authorization": "Bearer " + token,
                 "User-Agent": "project-tracker (https://example.com)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())

def _exchange_code(code, redirect=None):
    """Authorization code -> access token, server-side only.
    Browser OAuth passes its redirect_uri; the Discord Activity
    authorize command has no redirect, so none is sent unless
    DISCORD_ACTIVITY_REDIRECT_URI is configured."""
    form = {
        "client_id": discord_client_id(),
        "client_secret": discord_client_secret(),
        "grant_type": "authorization_code",
        "code": code,
    }
    if redirect:
        form["redirect_uri"] = redirect
    req = urllib.request.Request(
        DISCORD_API + "/oauth2/token", data=urlencode(form).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "User-Agent": "project-tracker (https://example.com)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())["access_token"]

def _session_for_token(token):
    """Access token -> (session cookie value, user, circle guilds).
    Roles are fetched per circle guild (guilds.members.read) so
    team/manager/admin judgement works the same in the browser
    and in the Discord Activity. The guild list itself carries
    owner + permissions per guild, so the circle guilds where
    this person is a server administrator (owner, or the
    Administrator permission bit 0x8) are stored too: they are
    the fallback for management operations in circles with no
    マネージャー role configured, and always for the forum
    setting."""
    user = _discord_json("/users/@me", token)
    guilds = _discord_json("/users/@me/guilds", token)
    _load_registry()
    # Keep every guild the person belongs to (not only registered
    # circles): a first Activity launch in a new server proves
    # membership / administrator rights from this list and
    # registers the server (maybe_auto_register). Roles are still
    # fetched only for registered circles.
    circle_guilds = [g["id"] for g in guilds if g.get("id")]
    admin_guilds = []
    for g in guilds:
        if not g.get("id"):
            continue
        try:
            permissions = int(g.get("permissions") or 0)
        except (TypeError, ValueError):
            permissions = 0
        if g.get("owner") or permissions & 0x8:
            admin_guilds.append(g["id"])
    roles_by_guild = {}
    for gid in [g for g in circle_guilds if g in GUILD_IDS]:
        try:
            member = _discord_json(f"/users/@me/guilds/{gid}/member", token)
            roles_by_guild[gid] = [str(x) for x in member.get("roles") or []]
        except Exception:
            pass
    avatar_url = None
    if user.get("avatar"):
        avatar_url = (f"https://cdn.discordapp.com/avatars/{user['id']}/"
                      f"{user['avatar']}.png?size=64")
    session = sign_payload({
        "uid": user["id"],
        "username": user.get("username"),
        "global_name": user.get("global_name"),
        "avatar_url": avatar_url,
        "guilds": circle_guilds,
        "roles": roles_by_guild,
        "admin_guilds": admin_guilds,
        "exp": int(time.time()) + SESSION_TTL,
    })
    return session, user, circle_guilds

def auth_callback(query):
    if not login_enabled():
        return 200, [], {"login_enabled": False}
    state = verify_payload((query.get("state") or [""])[0])
    code = (query.get("code") or [""])[0]
    if not state or not code:
        return 400, [], {"error": "invalid state or missing code"}
    try:
        token = _exchange_code(code, redirect_uri())
        session, user, circle_guilds = _session_for_token(token)
    except Exception as e:
        return 502, [], {"error": "discord oauth failed", "detail": str(e)}
    headers = [("Set-Cookie", _cookie_header(session, SESSION_TTL))]
    return_to = _valid_return_to(state.get("return_to") or "")
    if return_to:
        sep = "&" if "?" in return_to else "?"
        if state.get("circle") and "circle=" not in return_to:
            return_to += sep + "circle=" + quote(state["circle"])
        headers.append(("Location", return_to))
        return 302, headers, None
    return 200, headers, {"authenticated": True,
                          "user": {"id": user["id"],
                                   "username": user.get("username")},
                          "guilds": circle_guilds}

def auth_activity_token(body, query):
    """Discord Activity token exchange (the auth relay).

    The Embedded App SDK authorize command hands the frontend a
    short-lived code; this endpoint exchanges it with the client
    secret held only on this server (the role Cloudflare Workers
    would otherwise play -- the existing the hosting provider API does it, so
    no extra service or secret copy is needed), sets the usual
    session cookie, and returns the access_token the SDK needs
    for its authenticate command."""
    if not login_enabled():
        return 200, [], {"login_enabled": False}
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        payload = {}
    code = str(payload.get("code") or "")
    if not code:
        return 400, [], {"error": "missing code"}
    redirect = os.environ.get("DISCORD_ACTIVITY_REDIRECT_URI", "").strip() or None
    stage = "token-exchange"
    try:
        try:
            token = _exchange_code(code, redirect)
        except urllib.error.HTTPError as e:
            status, err, msg = _discord_error_detail(e)
            # Only a redirect mismatch is worth one retry with the
            # placeholder redirect. Retrying any other failure would
            # spend the one-time code and mask the real error.
            if redirect or "redirect" not in (err + " " + msg).lower():
                raise
            _log_activity_auth("token-exchange-retry", status, err)
            token = _exchange_code(code, "https://127.0.0.1")
        stage = "session"
        session, user, circle_guilds = _session_for_token(token)
    except Exception as e:
        status, err, message = _discord_error_detail(e)
        _log_activity_auth(stage, status, err)
        return 502, [], {"error": "discord oauth failed",
                         "stage": stage, "http": status,
                         "error_code": err, "detail": message}
    _log_activity_auth("ok", 200, "")
    circle = resolve_circle((query.get("circle") or [""])[0])
    headers = [("Set-Cookie",
                _cookie_header(session, SESSION_TTL, activity=True))]
    return 200, headers, {
        "access_token": token,
        "authenticated": True,
        "user": {"id": user["id"], "username": user.get("username")},
        "guilds": circle_guilds,
        "auth": auth_payload(verify_payload(session), circle),
    }

def auth_logout():
    return 200, [("Set-Cookie", _cookie_header("", 0))], {"ok": True}

# ---------------------------------------------------------------- request core
def cors_headers(origin):
    configured = os.environ.get("CORS_ORIGIN", "").strip()
    # Credentialed fetch (session cookie) requires echoing a concrete
    # origin; "*" cannot be used with credentials.
    allow = configured or origin or "*"
    return [("Access-Control-Allow-Origin", allow),
            ("Access-Control-Allow-Credentials", "true"),
            ("Access-Control-Allow-Methods", "GET,POST,OPTIONS"),
            ("Access-Control-Allow-Headers",
             "Content-Type, X-Edit-Token"),
            ("Vary", "Origin")]

# --- Discord Interactions endpoint (Entry Point handler) ---
# The default Entry Point handler (DISCORD_LAUNCH_ACTIVITY) makes
# Discord post a "started Project Tracker" message in the channel
# every time someone opens the Activity. With handler=APP_HANDLER
# the interaction comes here instead and we answer LAUNCH_ACTIVITY
# (type 12) only -- no channel message, no notification. Requires
# DISCORD_PUBLIC_KEY in .env (Developer Portal > General
# Information > Public Key; it is public, but keep it in .env with
# the rest) and the Interactions Endpoint URL set to
# https://example.com/api/project-tracker/interactions
# Signature is Ed25519 over timestamp+body; verified with stdlib
# only (RFC 8032), no extra dependency on shared hosting.
_ED_Q = 2**255 - 19
_ED_L = 2**252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, _ED_Q - 2, _ED_Q)) % _ED_Q
_ED_I = pow(2, (_ED_Q - 1) // 4, _ED_Q)

def _ed_decode_point(s):
    y = int.from_bytes(s, "little") & ((1 << 255) - 1)
    sign = (s[31] >> 7) & 1
    if y >= _ED_Q:
        return None
    u = (y * y - 1) % _ED_Q
    v = (_ED_D * y * y + 1) % _ED_Q
    x = pow(u * pow(v, _ED_Q - 2, _ED_Q) % _ED_Q,
            (_ED_Q + 3) // 8, _ED_Q)
    if (v * x * x - u) % _ED_Q:
        x = x * _ED_I % _ED_Q
    if (v * x * x - u) % _ED_Q:
        return None
    if x & 1 != sign:
        x = _ED_Q - x
    return (x, y)

def _ed_add(P, Q):
    x1, y1 = P; x2, y2 = Q
    t = _ED_D * x1 * x2 * y1 * y2 % _ED_Q
    x = (x1 * y2 + x2 * y1) * pow(1 + t, _ED_Q - 2, _ED_Q) % _ED_Q
    y = (y1 * y2 + x1 * x2) * pow(1 - t, _ED_Q - 2, _ED_Q) % _ED_Q
    return (x, y)

def _ed_mul(P, e):
    Q = (0, 1)
    while e:
        if e & 1:
            Q = _ed_add(Q, P)
        P = _ed_add(P, P)
        e >>= 1
    return Q

_ED_B = _ed_decode_point(bytes.fromhex(
    "5866666666666666666666666666666666666666666666666666666666666666"))

def ed25519_verify(public_key, signature, message):
    try:
        if len(public_key) != 32 or len(signature) != 64:
            return False
        A = _ed_decode_point(public_key)
        R = _ed_decode_point(signature[:32])
        S = int.from_bytes(signature[32:], "little")
        if A is None or R is None or S >= _ED_L:
            return False
        h = int.from_bytes(hashlib.sha512(
            signature[:32] + public_key + message).digest(), "little")
        return _ed_mul(_ED_B, S) == _ed_add(R, _ed_mul(A, h))
    except Exception:
        return False

def _interactions_log(result, payload_type=None, sig_present=False):
    """Append one diagnostic line per Interactions request that
    actually reaches this process (data/interactions.log). If a
    Discord PING attempt leaves no line here and no access-log
    entry, it was stopped before the origin (e.g. the host's
    Imunify360 WebShield JS bot check, which Discord cannot pass).
    Never log the signature, timestamp, or body."""
    try:
        os.makedirs(DATA, exist_ok=True)
        line = "%s result=%s type=%s sig=%s\n" % (
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            result, payload_type, "yes" if sig_present else "no")
        with open(os.path.join(DATA, "interactions.log"), "a",
                  encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass

SETUP_COMMAND_NAME = "project-tracker-setup"

def setup_message_payload(guild_id):
    """The rich message the setup command installs in the channel:
    the same explanation the pinned launch buttons have carried,
    as an Embed, plus what an admin may still want to set. The
    button launches the Activity in this channel; its custom_id
    carries the guild ID from the start."""
    return {
        "embeds": [{
            "title": "プロジェクト管理ツール『Project Tracker』",
            "description": (
                "Bnder TaskManagerと連携した独自のプロジェクト管理"
                "ツールです。\n"
                "チームや自分の今やるべきことを見渡して管理する"
                "ことができます。"
                "アプリ上でタスクやフォーラムの作成・編集も可能です。"
                "あらかじめ設定したGoogleドライブのフォルダの"
                "ファイルの作成・編集・削除もできます。"),
            "fields": [
                {"name": "使い方",
                 "value": "下の「起動」ボタンで、このチャンネルで"
                          "Project Trackerが開きます。"},
                {"name": "管理者向け初期設定（任意）",
                 "value": "起動後「管理者設定」タブで、共有ドライブ、"
                          "Bnder APIキー、議題を拾うフォーラム、"
                          "メンバーとして数えるロールを設定できます。"
                          "未設定でもチケット管理はそのまま使えます。"},
            ],
        }],
        "components": [{
            "type": 1,
            "components": [{
                "type": 2, "style": 1, "label": "起動",
                "custom_id": f"launch-project-tracker:{guild_id}",
            }],
        }],
        "allowed_mentions": {"parse": []},
    }

def _setup_find_pinned(channel_id, guild_id):
    """Existing pinned launch-button message in this channel, so
    re-running setup edits it instead of posting a second one
    (the three original servers were set up by hand that way)."""
    code, pins = _discord_bot_get(
        f"/channels/{channel_id}/messages/pins?limit=50")
    if code != 200 or not isinstance(pins, dict):
        return None
    custom_id = f"launch-project-tracker:{guild_id}"
    for item in pins.get("items") or []:
        message = item.get("message") or {}
        for row in message.get("components") or []:
            for comp in row.get("components") or []:
                if comp.get("custom_id") == custom_id:
                    return message.get("id")
    return None

def run_setup(guild_id, channel_id, actor_id=None):
    """Register this server and install/refresh the setup message
    in the channel. Idempotent: existing settings are kept, the
    message is edited in place when it still exists.
    Returns a result dict for the ephemeral follow-up."""
    guild_id, channel_id = str(guild_id), str(channel_id)
    code, guild = _discord_bot_get(f"/guilds/{guild_id}")
    if code != 200 or not isinstance(guild, dict):
        return {"ok": False, "error": "guild_unreachable",
                "detail": "Botがこのサーバーに参加していないか、"
                          "サーバー情報を取得できませんでした。"
                          "Project TrackerのBotをサーバーへ招待して"
                          "から、もう一度実行してください。"}
    slug, created = register_circle(guild_id, guild.get("name"))
    payload = setup_message_payload(guild_id)
    row = _registry_row(guild_id) or {}
    message_id = row.get("setup_message_id") \
        if str(row.get("setup_channel_id") or "") == channel_id else None
    if not message_id:
        message_id = _setup_find_pinned(channel_id, guild_id)
    posted = False
    if message_id:
        code, _msg = _discord_bot_request(
            "PATCH", f"/channels/{channel_id}/messages/{message_id}",
            payload)
        if code not in (200, 201, 204):
            message_id = None
    if not message_id:
        code, msg = _discord_bot_post(
            f"/channels/{channel_id}/messages", payload)
        if code not in (200, 201) or not isinstance(msg, dict) \
                or not msg.get("id"):
            return {"ok": False, "error": "post_failed",
                    "created": created,
                    "detail": "説明メッセージを投稿できませんでした。"
                              "このチャンネルでBotに「メッセージを送信」"
                              "「埋め込みリンク」の権限があるか"
                              "確認してください。サーバーの登録自体は"
                              "完了しています。"}
        message_id = msg["id"]
        posted = True
    pin_code, _ = _discord_bot_request(
        "PUT", f"/channels/{channel_id}/messages/pins/{message_id}")
    if pin_code == 404:
        pin_code, _ = _discord_bot_request(
            "PUT", f"/channels/{channel_id}/pins/{message_id}")
    _registry_set_setup_message(guild_id, channel_id, message_id)
    return {"ok": True, "created": created, "posted": posted,
            "pinned": pin_code in (200, 201, 204),
            "circle": slug,
            "circle_name": CIRCLES[slug].get("name") or slug,
            "message_id": str(message_id)}

def setup_interaction(headers, body):
    """POST /setup/interaction: the Cloudflare Worker forwards the
    raw signed slash-command interaction here (no shared secret
    needed -- the Discord Ed25519 signature is verified again
    here, with a freshness window and one-shot interaction IDs).
    Returns (code, result dict) for the Worker's follow-up."""
    pub = os.environ.get("DISCORD_PUBLIC_KEY", "").strip()
    sig = headers.get("x-signature-ed25519", "")
    ts = headers.get("x-signature-timestamp", "")
    if not pub:
        return 503, {"ok": False, "error": "public key not configured"}
    try:
        fresh = abs(time.time() - int(ts)) <= 300
        ok = fresh and ed25519_verify(
            bytes.fromhex(pub), bytes.fromhex(sig),
            ts.encode() + (body or b""))
    except (ValueError, TypeError):
        ok = False
    if not ok:
        return 401, {"ok": False, "error": "invalid request signature"}
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return 400, {"ok": False, "error": "bad json"}
    data = payload.get("data") or {}
    if payload.get("type") != 2 \
            or data.get("name") != SETUP_COMMAND_NAME:
        return 400, {"ok": False, "error": "not a setup command"}
    guild_id = str(payload.get("guild_id") or "")
    channel_id = str(payload.get("channel_id") or "")
    if not guild_id.isdigit() or not channel_id.isdigit():
        return 200, {"ok": False, "error": "guild_only",
                     "detail": "このコマンドはサーバーのチャンネルで"
                               "実行してください。"}
    member = payload.get("member") or {}
    try:
        permissions = int(member.get("permissions") or 0)
    except (TypeError, ValueError):
        permissions = 0
    is_admin = bool(permissions & 0x8)  # Administrator
    if not is_admin:
        # 管理者ロール holders may also run it where one is set.
        slug = resolve_circle(guild_id)
        role = admin_role_id(slug) if slug else None
        is_admin = bool(role) and role in [
            str(r) for r in member.get("roles") or []]
    if not is_admin:
        return 200, {"ok": False, "error": "admin_required",
                     "detail": "セットアップはサーバー管理者"
                               "（Administrator権限）か管理者ロールを"
                               "持つ人だけが実行できます。"}
    interaction_id = str(payload.get("id") or "")
    if interaction_id:
        con = _registry_db()
        cur = con.execute(
            "INSERT OR IGNORE INTO setup_interactions"
            "(interaction_id,guild_id,at) VALUES(?,?,?)",
            (interaction_id, guild_id, int(time.time())))
        con.commit()
        duplicate = cur.rowcount == 0
        con.close()
        if duplicate:
            return 200, {"ok": True, "duplicate": True,
                         "detail": "セットアップは既に実行済みです。"}
    actor = (member.get("user") or {}).get("id")
    return 200, run_setup(guild_id, channel_id, actor)

def maybe_auto_register(auth, guild_id):
    """Fallback registration: a logged-in member opening the
    Activity in a not-yet-registered server registers it (the
    setup command's origin call can be blocked by the host's bot
    check; this path rides the member's own authenticated
    request). Membership is proven by the session's guild list,
    so arbitrary guild IDs cannot be registered by strangers."""
    guild_id = str(guild_id or "").strip()
    if LOCKED_CIRCLE or not guild_id.isdigit() or not auth:
        return None
    if guild_id not in [str(g) for g in auth.get("guilds") or []]:
        return None
    # Registration is an admin act, same as the setup command:
    # only a server administrator's first launch registers it.
    if guild_id not in [str(g) for g in auth.get("admin_guilds")
                        or []]:
        return None
    if resolve_circle(guild_id):
        return resolve_circle(guild_id)
    code, guild = _discord_bot_get(f"/guilds/{guild_id}")
    name = guild.get("name") if code == 200 \
        and isinstance(guild, dict) else None
    slug, _created = register_circle(guild_id, name)
    return slug

def discord_interactions(headers, body):
    """Returns (code, obj). Ping -> Pong; Entry Point and the pinned
    launch button -> launch the Activity with no follow-up message
    in the channel."""
    pub = os.environ.get("DISCORD_PUBLIC_KEY", "").strip()
    sig = headers.get("x-signature-ed25519", "")
    ts = headers.get("x-signature-timestamp", "")
    if not pub:
        _interactions_log("503-no-public-key", sig_present=bool(sig))
        return 503, {"error": "DISCORD_PUBLIC_KEY not configured"}
    try:
        ok = ed25519_verify(bytes.fromhex(pub), bytes.fromhex(sig),
                            ts.encode() + (body or b""))
    except ValueError:
        ok = False
    if not ok:
        _interactions_log("401-bad-signature", sig_present=bool(sig))
        return 401, {"error": "invalid request signature"}
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        _interactions_log("400-bad-json", sig_present=True)
        return 400, {"error": "bad json"}
    _interactions_log("200-ok", payload.get("type"), sig_present=True)
    if payload.get("type") == 1:  # PING
        return 200, {"type": 1}
    data = payload.get("data") or {}
    if payload.get("type") == 2 \
            and data.get("name") == SETUP_COMMAND_NAME:
        # Origin copy of the setup command (production goes
        # through the Worker, which defers and forwards the raw
        # signed payload to /setup/interaction).
        _code, result = setup_interaction(headers, body)
        if result.get("ok"):
            text = ("セットアップが完了しました。このチャンネルに"
                    "説明と起動ボタンを設置しました。")
        else:
            text = result.get("detail") or "セットアップに失敗しました。"
        return 200, {"type": 4, "data": {"content": text,
                                         "flags": 64}}
    if payload.get("type") == 2 and data.get("type") == 4:
        # PRIMARY_ENTRY_POINT: launch only, post nothing.
        return 200, {"type": 12}
    # Pinned dashboard button: launch-project-tracker:<guild_id>
    # DM reminder button: ...:<guild_id>:ticket:<id>:<n>,
    # ...:<guild_id>:waiting:<n> or ...:<guild_id>:timeline:<n>
    # (milestone DM where Bnder is not introduced) -- the
    # destination rides in the
    # custom_id, never in a browser URL.
    launch = (payload.get("type") == 3 and re.match(
        r"^launch-project-tracker(?::(\d+)"
        r"(?::(waiting|timeline|ticket:\d+)(?::\d+)?)?)?$",
        data.get("custom_id") or ""))
    if launch:
        # Launch button: launch in this channel (a DM reminder
        # button has no guild_id; its destination is in the
        # custom_id). The guild identifier baked into the
        # custom_id must match the guild it was pressed in when
        # there is one; Discord puts guild_id on the Activity
        # launch URL and the frontend uses it as the circle, so
        # each server's button opens its own board.
        if (launch.group(1) and payload.get("guild_id")
                and launch.group(1) != str(payload["guild_id"])):
            return 200, {"type": 4, "data": {
                "content": "このボタンは別のサーバー用です",
                "flags": 64}}
        # Record this exact button's destination for the person
        # who pressed it (2026-12-29): Discord does not always
        # hand the custom_id to the Activity, and the DM-time
        # pending destination cannot tell which of several
        # buttons (or which old DM) was pressed. The frontend
        # consumes this on a DM-context launch. The production
        # endpoint is the Cloudflare Worker, which forwards the
        # press to /launch-destination/record; this origin copy
        # does the same when it receives the interaction.
        if launch.group(1) and launch.group(2):
            user = payload.get("user") or \
                (payload.get("member") or {}).get("user") or {}
            try:
                record_pressed_destination(
                    user.get("id"), launch.group(1), launch.group(2))
            except Exception:
                pass
        return 200, {"type": 12}
    return 200, {"type": 4, "data": {"content": "project-tracker",
                                     "flags": 64}}

def handle(method, path, query, headers, body=b""):
    """Shared by the local server and the CGI entry.
    headers: dict with lowercase keys. Returns (code, header list, obj|None)."""
    origin = headers.get("origin")
    cors = cors_headers(origin)
    if method == "OPTIONS":
        return 204, cors, None
    if path.endswith("/interactions") and method == "POST":
        code, obj = discord_interactions(headers, body)
        return code, cors, obj
    if path.endswith("/setup/interaction") and method == "POST":
        # The Worker forwards the raw signed setup slash-command
        # interaction; signature verified again in setup_interaction.
        code, obj = setup_interaction(headers, body)
        return code, cors, obj
    auth = auth_from_cookie(headers.get("cookie", ""))

    def circle_of():
        raw = (query.get("circle") or [next(iter(CIRCLE_IDS.values()), "")])[0]
        c = resolve_circle(raw)
        if c is None and auth:
            # First Activity launch in a new server registers it
            # (member-proven; see maybe_auto_register).
            c = maybe_auto_register(auth, raw)
        if c is None or (LOCKED_CIRCLE and c != LOCKED_CIRCLE):
            return None
        return c

    if path.endswith("/auth/login"):
        code, extra, obj = auth_login(query)
        return code, cors + extra, obj
    if path.endswith("/auth/callback"):
        code, extra, obj = auth_callback(query)
        return code, cors + extra, obj
    if path.endswith("/auth/activity-token") and method == "POST":
        code, extra, obj = auth_activity_token(body, query)
        return code, cors + extra, obj
    if path.endswith("/auth/logout"):
        code, extra, obj = auth_logout()
        return code, cors + extra, obj
    if path.endswith("/auth/me"):
        c = circle_of() if query.get("circle") else None
        return 200, cors, auth_payload(auth, c)
    if path.endswith("/circles"):
        return 200, cors, circles_payload()
    if path.endswith("/launch-destination/record") and method == "POST":
        # The Cloudflare Worker (production Interactions
        # endpoint) forwards a DM button press here so the exact
        # destination is recorded at press time. Shared-secret
        # only; unset secret = endpoint disabled.
        secret = os.environ.get("LAUNCH_RECORD_SECRET", "").strip()
        if not secret or headers.get("x-launch-record-secret") != secret:
            return 403, cors, {"error": "forbidden"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        ok = record_pressed_destination(
            payload.get("discord_id"), payload.get("guild_id"),
            payload.get("dest"))
        return 200, cors, {"ok": ok}
    if path.endswith("/launch-destination/consume") and method == "POST":
        # DM reminder button fallback: a launch from a DM context
        # whose custom_id destination Discord did not hand over
        # consumes the pending destination recorded when the DM
        # was sent. Authenticated person only; the destination
        # is theirs alone.
        if not auth:
            return 401, cors, {"error": "login_required"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        dest = consume_launch_destination(
            (auth or {}).get("uid") or "",
            bool(payload.get("apply")))
        return 200, cors, {"destination": dest}
    if path.endswith("/launch-destination/resolve") and method == "POST":
        # Old DM button with no pending destination left: rebuild
        # pickable choices from this person's reminder history
        # across all circles (see resolve_launch_candidates).
        if not auth:
            return 401, cors, {"error": "login_required"}
        return 200, cors, resolve_launch_candidates(
            (auth or {}).get("uid") or "")
    if path.endswith("/dashboard") or path.endswith("/bnder/sync") \
            or path.endswith("/refresh"):
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible in this deployment"}
        if path.endswith("/bnder/sync"):
            # Explicit sync button: force a pull (read from Bnder).
            return 200, cors, bnder_pull(c)
        if path.endswith("/refresh"):
            # Background refresh behind the fast first paint.
            force = (query.get("force") or [""])[0] in ("1", "true")
            return 200, cors, refresh_all(c, force=force)
        fast = (query.get("fast") or [""])[0] in ("1", "true")
        return 200, cors, dashboard(c, auth, fast=fast)
    # Ticket writes (dashboard -> Bnder). Viewing is open, but writing
    # requires a Discord-login session belonging to this circle's server;
    # otherwise anyone on the internet could edit Bnder tasks.
    wm = re.search(r"/waiting/(\d+)/(complete|remind)$", path)
    if wm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        if wm.group(2) == "remind":
            # Manual DM reminder for one assignment-pending item
            # (Bnder has no ticket for it, so it cannot remind).
            code, obj = waiting_remind(
                c, int(wm.group(1)),
                canonical_id((auth or {}).get("uid") or "") or None)
        else:
            code, obj = waiting_complete(c, int(wm.group(1)))
        return code, cors, obj
    # DM reminders on/off per server: admin-only, like the other
    # admin settings (the setting itself is likewise only sent
    # to admins in the dashboard payload).
    if path.endswith("/settings/bnder") and method == "POST":
        # This server's Bnder API key (per-server config, admin
        # only). The key is stored in this circle's DB and never
        # sent back to the frontend -- only whether one is set.
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("Bnder APIキーの設定は管理者ロールを持つ人とサーバー管理者だけが変更できます。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、Bnder APIキーの設定はサーバー管理者だけが変更できます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        _set_setting(c, "cfg_bnder_api_key",
                     str(payload.get("api_key") or "").strip(),
                     canonical_id((auth or {}).get("uid") or "") or None)
        return 200, cors, {"ok": True,
                           "bnder_setting": {
                               "configured": bool(bnder_api_key(c))}}
    if path.endswith("/settings/dm-reminders") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("DMリマインドの設定は管理者ロールを持つ人とサーバー管理者だけが変更できます。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、DMリマインドの設定はサーバー管理者だけが変更できます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = set_dm_reminder_setting(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Org chart writes. Sections (create / edit / delete, leader
    # included) are for holders of the Discord マネージャー role,
    # or -- where no such role is configured -- server
    # administrators. Everyone else sets only their own section
    # assignments (several sections allowed); a manager may set
    # anyone's.
    sm = re.search(r"/sections(?:/(\d+)(/delete|/move)?)?$", path)
    is_rep = path.endswith("/representative")
    if (path.endswith("/members/role")
            or path.endswith("/members/section") or sm or is_rep) \
            and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        actor = canonical_id((auth or {}).get("uid") or "") or None
        if (sm or is_rep) and not path.endswith(
                ("/members/role", "/members/section")):
            if not payload_auth.get("is_manager"):
                return 403, cors, {
                    "error": "manager_required",
                    "detail": ("セクションの作成・編集はマネージャーロールを持つ人だけが行えます。"
                               if payload_auth.get("manager_role_configured")
                               else "マネージャーロールが無いため、セクションの作成・編集はサーバー管理者だけが行えます。")}
            if is_rep:
                code, obj = set_representative(c, payload, actor)
                return code, cors, obj
            if sm.group(2) == "/move":
                code, obj = move_section(c, int(sm.group(1)), payload)
            elif sm.group(2):
                code, obj = delete_section(c, int(sm.group(1)))
            elif sm.group(1):
                code, obj = upsert_section(c, payload, actor,
                                           int(sm.group(1)))
            else:
                code, obj = upsert_section(c, payload, actor)
            return code, cors, obj
        target_id = str(payload.get("discord_id") or "").strip()
        # Own assignment: the same person under either account.
        if not payload_auth.get("is_manager") \
                and canonical_id(target_id) != canonical_id(actor or ""):
            return 403, cors, {
                "error": "own_assignment_only",
                "detail": "自分の割り当てだけを設定できます。"}
        if path.endswith("/members/role"):
            code, obj = set_member_role(c, payload, actor)
        else:
            code, obj = set_member_section(c, payload, actor)
        return code, cors, obj
    # Projects: created / edited from the ticket popup. Structural,
    # like sections, so holders of the マネージャー role only (or
    # server administrators where no such role is configured).
    # Assigning a ticket to an existing project is a ticket edit
    # and stays open to any logged-in member.
    pm = re.search(r"/projects(?:/([^/]+)/update)?$", path)
    if pm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        if not payload_auth.get("is_manager"):
            return 403, cors, {
                "error": "manager_required",
                "detail": ("プロジェクトの作成・編集はマネージャーロールを持つ人だけが行えます。"
                           if payload_auth.get("manager_role_configured")
                           else "マネージャーロールが無いため、プロジェクトの作成・編集はサーバー管理者だけが行えます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        if pm.group(1):
            code, obj = project_update(c, unquote(pm.group(1)), payload,
                                       canonical_id((auth or {}).get("uid") or "") or None)
        else:
            code, obj = project_create(c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Milestones: click the line to add, click a milestone to edit;
    # both write through to Bnder. Logged-in server members only.
    mm = re.search(r"/milestones(?:/(\d+))?$", path)
    if mm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        if mm.group(1):
            code, obj = milestone_update(c, int(mm.group(1)), payload,
                                         canonical_id((auth or {}).get("uid") or "") or None)
        else:
            code, obj = milestone_create(c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Which Discord role's holders count as members: admin-only,
    # like the forum setting (管理者 role holders and server
    # administrators; server administrators only where no such
    # role is configured). The setting itself is likewise only
    # sent to admins in the dashboard payload.
    if path.endswith("/settings/member-role") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("メンバーとして数えるロールの設定は管理者ロールを持つ人とサーバー管理者だけが変更できます。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、メンバーとして数えるロールの設定はサーバー管理者だけが変更できます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = set_member_role_setting(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Importing Discord roles as sections: admin-only, like the
    # member-role setting above (the candidates are likewise only
    # sent to admins in the dashboard payload). The role name
    # becomes the section name.
    if path.endswith("/sections/import-roles") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("ロールからセクションをインポートできるのは管理者ロールを持つ人とサーバー管理者だけです。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、ロールからセクションをインポートできるのはサーバー管理者だけです。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = import_roles_as_sections(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Per-server shared-drive / knowledge-base setting: admin-only,
    # like the member-role setting (the setting itself is likewise
    # only sent to admins in the dashboard payload). Each server
    # points at its own shared drive; unset = button disabled.
    if path.endswith("/settings/drive") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("共有ドライブの設定は管理者ロールを持つ人とサーバー管理者だけが変更できます。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、共有ドライブの設定はサーバー管理者だけが変更できます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = set_drive_setting(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Header logo: public image (it appears in the header for
    # everyone); setting it is admin-only, in the admin tab.
    if path.endswith("/logo") and method == "GET":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        code, extra, obj = logo_bytes(c)
        return code, cors + extra, obj
    if path.endswith("/settings/logo") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("ロゴの設定は管理者ロールを持つ人とサーバー管理者だけが変更できます。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、ロゴの設定はサーバー管理者だけが変更できます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = set_logo(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Shared-drive files: circle members only (Discord Activity
    # auto-auth; no Google login). Fully login-free write/delete
    # on this public URL would expose production files to anyone.
    fm = re.search(r"/files(?:/(upload|replace|upload-session|upload-chunk|create-folder|ensure-folder|rename|move|trash|open|open-link|edit-link|edit-info|edit-status|edit-download|edit-upload-session|edit-upload-chunk|edit-ensure-folder|edit-synced|edit-end|checkin|force-release|readonly-reapply))?$", path)
    if fm and method in ("GET", "POST"):
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        # A signed open-link (5 minutes, one file) stands in for
        # the session cookie, which the device browser opening
        # the file from the Activity does not have.
        token_ok = (method == "GET" and fm.group(1) == "open"
                    and _drive_open_token_ok(
                        c, (query.get("file_id") or [""])[0],
                        (query.get("token") or [""])[0]))
        # Edit-session actions carry their own one-file token in
        # a header (the device browser has no session cookie);
        # each handler re-checks it against this circle.
        if method == "POST" and fm.group(1) in (
                "edit-info", "edit-status", "edit-download",
                "edit-upload-session",
                "edit-upload-chunk", "edit-ensure-folder",
                "edit-synced", "edit-end"):
            token_ok = bool(_edit_session(
                headers.get("x-edit-token", "")))
        if not token_ok and not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "ファイルはDiscordのActivityから開いたときに使えます（自動で認証されます）。Googleログインは不要です。"}
        if not drive_root_id(c):
            return 404, cors, {"error": "drive not configured",
                               "detail": "このサークルには共有ドライブが設定されていません。"}
        action = fm.group(1)
        if method == "GET" and not action:
            code, obj = drive_list(
                c, (query.get("folder_id") or [""])[0],
                canonical_id((auth or {}).get("uid") or "") or None)
            return code, cors, obj
        if method == "GET" and action == "open":
            # Clicking a file opens it on the device; executables
            # come back as a download (see drive_open).
            code, extra, obj = drive_open(
                c, (query.get("file_id") or [""])[0],
                download=(query.get("download") or [""])[0] in ("1", "true"),
                preview=((query.get("preview") or [""])[0]
                         if (query.get("preview") or [""])[0]
                         in ("1", "true", "raw") else False))
            return code, cors + extra, obj
        if method != "POST" or not action:
            return 404, cors, {"error": "not found"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        if action == "open-link":
            code, obj = drive_open_link(
                c, payload, canonical_id((auth or {}).get("uid") or "") or None)
            return code, cors, obj
        if action == "edit-link":
            code, obj = drive_edit_link(
                c, payload,
                canonical_id((auth or {}).get("uid") or "") or None,
                payload_auth.get("member_name")
                or (auth or {}).get("global_name")
                or (auth or {}).get("username"))
            return code, cors, obj
        if action in ("checkin", "force-release"):
            code, obj = drive_lock_release(
                c, payload,
                canonical_id((auth or {}).get("uid") or "") or None,
                bool(payload_auth.get("is_admin")),
                force=action == "force-release",
                actor_name=payload_auth.get("member_name")
                or (auth or {}).get("global_name")
                or (auth or {}).get("username"))
            return code, cors, obj
        if action and action.startswith("edit-"):
            edit_token = headers.get("x-edit-token", "")
            if action == "edit-info":
                code, obj = drive_edit_info(c, edit_token)
            elif action == "edit-status":
                code, obj = drive_edit_status(c, edit_token)
            elif action == "edit-download":
                code, extra, obj = drive_edit_download(
                    c, edit_token, payload)
                return code, cors + extra, obj
            elif action == "edit-upload-session":
                code, obj = drive_edit_upload_session(
                    c, edit_token, payload, origin or "")
            elif action == "edit-upload-chunk":
                entry, err = _edit_session_or_401(c, edit_token)
                if err:
                    return err[0], cors, err[1]
                code, obj = drive_upload_chunk(
                    c, query, body, entry.get("uid") or "")
            elif action == "edit-ensure-folder":
                code, obj = drive_edit_ensure_folder(
                    c, edit_token, payload)
            elif action == "edit-synced":
                code, obj = drive_edit_synced(c, edit_token, payload)
            else:  # edit-end
                code, obj = drive_edit_end(c, edit_token)
            return code, cors, obj
        if action == "upload-session":
            code, obj = drive_upload_session(
                c, payload, origin or "",
                canonical_id((auth or {}).get("uid") or "") or "")
            return code, cors, obj
        if action == "upload-chunk":
            # Raw chunk bytes in the body (not JSON); one small
            # chunk per request, relayed to Google (see
            # drive_upload_chunk). Auth/member checks above apply.
            code, obj = drive_upload_chunk(
                c, query, body,
                canonical_id((auth or {}).get("uid") or "") or "")
            return code, cors, obj
        handler = {"upload": drive_upload, "replace": drive_replace,
                   "create-folder": drive_create_folder,
                   "ensure-folder": drive_ensure_folder,
                   "rename": drive_rename, "move": drive_move,
                   "trash": drive_trash,
                   "readonly-reapply": drive_readonly_reapply}[action]
        code, obj = handler(
            c, payload,
            canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Same-person account links: admin-only, like the
    # member-role setting (the link list and candidates are
    # likewise only sent to admins in the dashboard payload).
    # Manual linking only -- a subaccount's name often differs
    # from the main account's, so nothing is matched by name.
    if path.endswith("/settings/identity-link") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("同一人物のアカウント紐づけは管理者ロールを持つ人とサーバー管理者だけが変更できます。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、同一人物のアカウント紐づけはサーバー管理者だけが変更できます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = set_identity_link(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    if path.endswith("/discussions/forum") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("拾うフォーラムの設定は管理者ロールを持つ人とサーバー管理者だけが変更できます。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、拾うフォーラムの設定はサーバー管理者だけが変更できます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = set_discussion_forum(c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    if path.endswith("/discussions/create") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = discussion_create(
            c, payload,
            payload_auth.get("member_name")
            or (auth or {}).get("global_name")
            or (auth or {}).get("username"))
        return code, cors, obj
    du = re.search(r"/discussions/(\d+)/update$", path)
    if du and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = discussion_update(c, du.group(1), payload)
        return code, cors, obj
    dm = re.search(r"/discussions/(\d+)/state$", path)
    if dm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = discussion_set_state(c, dm.group(1), payload)
        return code, cors, obj
    cm = re.search(r"/tickets/(\d+)/comments$", path)
    if cm and method == "GET":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        code, obj = ticket_comments(c, int(cm.group(1)))
        return code, cors, obj
    if cm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = ticket_comment_create(
            c, int(cm.group(1)), payload, canonical_id((auth or {}).get("uid") or "") or None,
            payload_auth.get("member_name")
            or (auth or {}).get("global_name")
            or (auth or {}).get("username"))
        return code, cors, obj
    cmu = re.search(r"/tickets/(\d+)/comments/(update|delete)$", path)
    if cmu and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = ticket_comment_modify(
            c, int(cmu.group(1)), payload,
            canonical_id((auth or {}).get("uid") or "") or None,
            bool(payload_auth.get("is_admin")),
            delete=cmu.group(2) == "delete")
        # A local comment on a Bnder-linked ticket: the payload
        # above has no Bnder side, so refetch the merged list.
        if code == 200 and obj.get("comments") is None:
            code, obj = ticket_comments(c, int(cmu.group(1)))
        return code, cors, obj
    m = re.search(r"/tickets(?:/(\d+)(?:/(update|delete))?)?$", path)
    if m and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        tid, action = m.group(1), m.group(2)
        actor_id = canonical_id((auth or {}).get("uid") or "") or None
        if tid is None:
            code, obj = ticket_create(c, payload, actor_id)
        elif action == "delete":
            code, obj = ticket_delete(c, int(tid), payload)
        else:
            code, obj = ticket_update(c, int(tid), payload, actor_id)
        return code, cors, obj
    if path in ("/", "") or path.endswith("/project-tracker"):
        return 200, cors, {"service": "project-tracker", "status": "ok",
                           "login_enabled": login_enabled()}
    return 404, cors, {"error": "not found"}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _dispatch(self, method):
        u = urlparse(self.path); q = parse_qs(u.query)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        headers = {k.lower(): v for k, v in self.headers.items()}
        # Local server serves the API under /api/... like production;
        # normalize so handle() sees the same suffixes as CGI PATH_INFO.
        path = u.path
        if path.startswith("/api/") and not path.startswith("/api/project-tracker"):
            path = "/api/project-tracker" + path[len("/api"):]
        if method == "GET" and not ("/auth/" in path or path.endswith(
                ("/circles", "/dashboard", "/bnder/sync", "/refresh", "/project-tracker", "/comments", "/files", "/files/open", "/logo"))):
            return self._static(u.path)
        code, hdrs, obj = handle(method, path, q, headers, body)
        data = obj if isinstance(obj, bytes) else \
            b"" if obj is None else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in hdrs: self.send_header(k, v)
        if obj is not None and not any(
                k.lower() == "content-type" for k, _v in hdrs):
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def _static(self, url_path):
        path = "index.html" if url_path in ("/", "") else url_path.lstrip("/")
        fp = os.path.join(ROOT, "frontend", path)
        if os.path.isfile(fp) and os.path.abspath(fp).startswith(os.path.join(ROOT, "frontend")):
            data = open(fp, "rb").read()
            ct = "text/html; charset=utf-8" if fp.endswith(".html") else "text/javascript; charset=utf-8" if fp.endswith(".js") else "text/css; charset=utf-8"
            self.send_response(200); self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        else:
            body = json.dumps({"error": "not found"}).encode()
            self.send_response(404); self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self): self._dispatch("GET")
    def do_POST(self): self._dispatch("POST")
    def do_OPTIONS(self): self._dispatch("OPTIONS")

if __name__ == "__main__":
    print(f"project-tracker on http://127.0.0.1:{PORT} locked_circle={LOCKED_CIRCLE} login_enabled={login_enabled()}")
    ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), PORT), H).serve_forever()
