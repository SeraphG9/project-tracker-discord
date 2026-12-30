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
# Public URL of this deployment (User-Agent / origin allowlist).
APP_PUBLIC_URL = os.environ.get("APP_PUBLIC_URL",
                                "https://example.com").rstrip("/")
USER_AGENT = "project-tracker (%s)" % APP_PUBLIC_URL
DRIVE_DEFAULT_ROOTS = {}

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
CREATE TABLE IF NOT EXISTS comment_attachments(id INTEGER PRIMARY KEY,ticket_id INTEGER,comment_ref TEXT,filename TEXT,mime TEXT,size INTEGER,stored_name TEXT,created_at INTEGER);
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
        # Optional initial representative per circle, from the
        # deployment config (ORG_REPRESENTATIVES JSON: slug or guild
        # ID -> {member_key, discord_id, name}); seeded once, then
        # changeable by drag like any other slot, no special powers.
        rep0 = {}
        try:
            reps = json.loads(os.environ.get("ORG_REPRESENTATIVES", "")
                              or "{}")
            if isinstance(reps, dict):
                rep0 = reps.get(circle) or reps.get(
                    CIRCLE_IDS.get(circle, "")) or {}
        except ValueError:
            rep0 = {}
        if isinstance(rep0, dict) and rep0.get("name"):
            con.execute(
                "INSERT INTO org_representative"
                "(id,member_key,discord_id,name,updated_by,updated_at)"
                " VALUES(1,?,?,?,?,?)",
                (str(rep0.get("member_key") or rep0.get("discord_id")
                     or ""), str(rep0.get("discord_id") or ""),
                 str(rep0["name"]), "", int(time.time())))
        else:
            con.execute(
                "INSERT INTO org_representative(id,updated_at)"
                " VALUES(1,?)", (int(time.time()),))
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


def _bare_knowledge_base_url(circle):
    """Bare KNOWLEDGE_BASE_URL env, optionally scoped to one circle
    via KNOWLEDGE_BASE_CIRCLE (slug or guild ID) so it does not
    leak into the other servers sharing this deployment."""
    scope = os.environ.get("KNOWLEDGE_BASE_CIRCLE", "").strip()
    if scope and scope not in (circle, CIRCLE_IDS.get(circle, "")):
        return ""
    return os.environ.get("KNOWLEDGE_BASE_URL", "")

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
            or _bare_knowledge_base_url(circle),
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
    # source: 'dm' = recorded when a DM was sent, 'press' =
    # a launch button was actually pressed. Only a press may
    # navigate an already-open Activity (2026-12-30); a DM
    # arriving must not hijack the screen being looked at.
    cols = [r[1] for r in con.execute(
        "PRAGMA table_info(launch_destinations)")]
    if "source" not in cols:
        con.execute(
            "ALTER TABLE launch_destinations ADD COLUMN "
            "source TEXT DEFAULT 'dm'")
    # Signed share-link clicks (2026-12-30): clicking a
    # discord.com/activities link while the Activity is already
    # open only focuses the existing frame -- no interaction,
    # no new custom_id, nothing recorded -- so the open screen
    # never moved. Share links therefore go through the public
    # page, which records the click here before redirecting
    # into Discord; the focused screen then navigates itself.
    con.execute(
        "CREATE TABLE IF NOT EXISTS launch_link_clicks("
        "circle TEXT PRIMARY KEY,dest TEXT,created_at INTEGER)")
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

# Explicit so `from core import *` also brings the _private
# helpers the sibling modules share.
__all__ = ['ADMIN_ROLE_IDS', 'APP_PUBLIC_URL', 'BaseHTTPRequestHandler', 'CALENDAR_EVENTS', 'CIRCLES', 'CIRCLE_IDS', 'DATA', 'DECISIONS', 'DEFER_REFRESH', 'DISCORD_API', 'DISCUSSION_FORUMS', 'DISCUSSION_PARENT_CHANNELS', 'DRIVE_DEFAULT_ROOTS', 'GUILD_IDS', 'LOCKED_CIRCLE', 'MANAGER_ROLE_IDS', 'MEMBER_DISCORD_IDS', 'MILESTONES', 'PORT', 'PROJECTS', 'REMINDERS', 'ROOT', 'SCHEMA', 'TEAM_ROLE_IDS', 'TICKETS', 'ThreadingHTTPServer', 'USER_AGENT', 'WAITING_MEMBERS', '_CONFIG_MIGRATED', '_IDENTITY_CACHE', '_REGISTRY_CACHE', '_attempt_recent', '_bare_knowledge_base_url', '_default_projects', '_identity_db', '_identity_db_path', '_legacy_env_map', '_load_env_file', '_load_registry', '_mark_attempt', '_migrate', '_migrate_server_config', '_registry_db', '_registry_row', '_registry_set_setup_message', '_set_setting', '_setting', 'base64', 'canonical_id', 'canonical_person', 'datetime', 'db', 'hashlib', 'hmac', 'identity_links', 'json', 'linked_account_ids', 'os', 'parse_qs', 'quote', 're', 'register_circle', 'resolve_circle', 'rows', 'secrets', 'seed', 'sqlite3', 'sys', 'time', 'timedelta', 'timezone', 'unquote', 'urlencode', 'urllib', 'urlparse']
