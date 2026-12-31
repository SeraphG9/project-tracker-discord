#!/usr/bin/env python3
"""project-tracker backend entry point.

The implementation lives in responsibility-sized modules next to
this file (core, members, discussions, reminders, dashboard,
bnder, tickets, comments, drive, drive_edit, auth, setup); this
module only routes HTTP requests to them and re-exports their
names so existing callers (CGI, dm-reminders, tests) keep working
with `import app`. Python stdlib only, SQLite per circle.
"""
from core import *
import members as members_mod, discussions as discussions_mod, reminders as reminders_mod, dashboard as dashboard_mod, bnder as bnder_mod, tickets as tickets_mod
import comments as comments_mod, drive as drive_mod, drive_edit as drive_edit_mod, auth as auth_mod, setup as setup_mod
import debuglog as debuglog_mod
from members import *
from discussions import *
from reminders import *
from dashboard import *
from bnder import *
from tickets import *
from comments import *
from drive import *
from drive_edit import *
from auth import *
from setup import *
from debuglog import *
import threading
_REQUEST = threading.local()

# Routing table: path pattern -> handler. Each handler returns
# (code, headers, obj) or None when the path is not theirs;
# handle() tries them in order. Order matters only where
# patterns overlap (e.g. /settings/* before /files*).

def _route_auth(method, path, query, headers, body, cors, auth, circle_of):
    if path.endswith("/auth/login"):
        code, extra, obj = auth_mod.auth_login(query)
        return code, cors + extra, obj
    if path.endswith("/auth/callback"):
        code, extra, obj = auth_mod.auth_callback(query)
        return code, cors + extra, obj
    if path.endswith("/auth/activity-token") and method == "POST":
        code, extra, obj = auth_mod.auth_activity_token(body, query)
        return code, cors + extra, obj
    if path.endswith("/auth/activity-session") and method == "POST":
        # Session-cookie re-issue from the access token the
        # frontend already holds; authorize() cannot be repeated
        # once the Activity instance is authenticated.
        code, extra, obj = auth_mod.auth_activity_session(body, query)
        return code, cors + extra, obj
    if path.endswith("/auth/logout"):
        code, extra, obj = auth_mod.auth_logout()
        return code, cors + extra, obj
    if path.endswith("/auth/me"):
        c = circle_of() if query.get("circle") else None
        return 200, cors, auth_mod.auth_payload(auth, c)
    if path.endswith("/circles"):
        # No anonymous server list (2026-12-29 security review):
        # only servers the logged-in person belongs to.
        if auth_mod.login_enabled() and not auth:
            return 401, cors, {"error": "login_required",
                               "detail": "DiscordのActivityから開いてください。"}
        return 200, cors, dashboard_mod.circles_payload(auth)

def _route_launch(method, path, query, headers, body, cors, auth, circle_of):
    if path.endswith(("/launch-destination/record",
                     "/interactions/launch-record")) and method == "POST":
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
        ok = reminders_mod.record_pressed_destination(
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
        dest = reminders_mod.consume_launch_destination(
            (auth or {}).get("uid") or "",
            bool(payload.get("apply")))
        return 200, cors, {"destination": dest}
    if path.endswith("/launch-destination/link-token") and method == "POST":
        # Shareable link token: member of this circle only.
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        token = reminders_mod.make_launch_link_token(
            CIRCLE_IDS[c], payload.get("dest"))
        if not token:
            return 400, cors, {"error": "bad destination"}
        return 200, cors, {"token": token}
    if path.endswith("/launch-destination/link-click") and method == "POST":
        # The public page records a signed share-link click
        # before redirecting into Discord. No session exists in
        # that browser; the signature is the credential, and it
        # only ever names a destination inside one circle.
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        ok = reminders_mod.record_launch_link_click(
            payload.get("token"))
        return (200 if ok else 400), cors, {"ok": ok}
    if path.endswith("/launch-destination/link-clicks") and method == "POST":
        # An already-open screen that just regained focus asks
        # whether a share link was clicked moments ago.
        if not auth:
            return 401, cors, {"error": "login_required"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        return 200, cors, {"destination":
            reminders_mod.latest_launch_link_click(
                payload.get("guild_id"), consume=True)}
    if path.endswith("/launch-destination/resolve") and method == "POST":
        # Old DM button with no pending destination left: rebuild
        # pickable choices from this person's reminder history
        # across all circles (see resolve_launch_candidates).
        if not auth:
            return 401, cors, {"error": "login_required"}
        return 200, cors, reminders_mod.resolve_launch_candidates(
            (auth or {}).get("uid") or "")

def _route_debug(method, path, query, headers, body, cors, auth, circle_of):
    # Client debug reports (2026-12-30): the Activity has no
    # DevTools, so errors are captured in the frontend and
    # stored here. Writing needs an authenticated member of
    # this circle; reading needs an admin of this same circle.
    # No anonymous path either way.
    if path.endswith("/debug/report") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = debuglog_mod.debug_report(
            c, (auth or {}).get("uid") or "", payload)
        return code, cors, obj
    if path.endswith("/debug/reports") and method == "GET":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not payload_auth.get("is_admin"):
            return 403, cors, {"error": "admin_only"}
        code, obj = debuglog_mod.debug_reports(
            c, (query.get("limit") or ["50"])[0])
        return code, cors, obj

def _route_dashboard(method, path, query, headers, body, cors, auth, circle_of):
    if path.endswith("/dashboard") or path.endswith("/bnder/sync") \
            or path.endswith("/refresh"):
        c = circle_of()
        if not c:
            raw = str((query.get("circle") or [""])[0]).strip()
            if raw.isdigit() and auth and raw in [
                    str(g) for g in auth.get("guilds") or []]:
                # A member launched the Activity in a server
                # where Project Tracker is not set up yet (bot
                # not installed, or setup not run). That is not
                # an auth failure and must not register anything:
                # say what setup takes.
                return 403, cors, {
                    "error": "circle_not_registered",
                    "detail": ("このサーバーではProject Trackerの"
                               "セットアップがまだ済んでいません。"
                               "サーバー管理者がProject Trackerの"
                               "Botをこのサーバーに追加したうえで、"
                               "/project-tracker-setup を実行して"
                               "ください。")}
            return 403, cors, {"error": "circle not accessible in this deployment"}
        # Viewing requires Activity authentication as a member
        # of this server (2026-12-29 security review): the guild
        # ID in the URL is an identifier, not a credential.
        if auth_mod.login_enabled():
            payload_auth = auth_mod.auth_payload(auth, c)
            if not payload_auth.get("authenticated"):
                return 401, cors, {"error": "login_required",
                                   "detail": "DiscordのActivityから開いてください。",
                                   "auth": payload_auth}
            if not payload_auth.get("is_member_of_circle"):
                return 403, cors, {"error": "not_member",
                                   "detail": "このサーバーのメンバーだけが閲覧できます。",
                                   "auth": payload_auth}
        if path.endswith("/bnder/sync"):
            # Explicit sync button: force a pull (read from Bnder).
            return 200, cors, bnder_mod.bnder_pull(c)
        if path.endswith("/refresh"):
            # Background refresh behind the fast first paint.
            force = (query.get("force") or [""])[0] in ("1", "true")
            return 200, cors, bnder_mod.refresh_all(c, force=force)
        fast = (query.get("fast") or [""])[0] in ("1", "true")
        return 200, cors, dashboard_mod.dashboard(c, auth, fast=fast)
    # Ticket writes (dashboard -> Bnder). Viewing is open, but writing
    # requires a Discord-login session belonging to this circle's server;
    # otherwise anyone on the internet could edit Bnder tasks.

def _route_work(method, path, query, headers, body, cors, auth, circle_of):
    wm = re.search(r"/waiting/(\d+)/(complete|remind)$", path)
    if wm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        if wm.group(2) == "remind":
            # Manual DM reminder for one assignment-pending item
            # (Bnder has no ticket for it, so it cannot remind).
            code, obj = reminders_mod.waiting_remind(
                c, int(wm.group(1)),
                canonical_id((auth or {}).get("uid") or "") or None)
        else:
            code, obj = discussions_mod.waiting_complete(c, int(wm.group(1)))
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
        payload_auth = auth_mod.auth_payload(auth, c)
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
                               "configured": bool(members_mod.bnder_api_key(c))}}
    if path.endswith("/settings/dm-reminders") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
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
        code, obj = reminders_mod.set_dm_reminder_setting(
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
        payload_auth = auth_mod.auth_payload(auth, c)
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
                code, obj = members_mod.set_representative(c, payload, actor)
                return code, cors, obj
            if sm.group(2) == "/move":
                code, obj = members_mod.move_section(c, int(sm.group(1)), payload)
            elif sm.group(2):
                code, obj = members_mod.delete_section(c, int(sm.group(1)))
            elif sm.group(1):
                code, obj = members_mod.upsert_section(c, payload, actor,
                                           int(sm.group(1)))
            else:
                code, obj = members_mod.upsert_section(c, payload, actor)
            return code, cors, obj
        target_id = str(payload.get("discord_id") or "").strip()
        # Own assignment: the same person under either account.
        if not payload_auth.get("is_manager") \
                and canonical_id(target_id) != canonical_id(actor or ""):
            return 403, cors, {
                "error": "own_assignment_only",
                "detail": "自分の割り当てだけを設定できます。"}
        if path.endswith("/members/role"):
            code, obj = members_mod.set_member_role(c, payload, actor)
        else:
            code, obj = members_mod.set_member_section(c, payload, actor)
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
        payload_auth = auth_mod.auth_payload(auth, c)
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
            code, obj = tickets_mod.project_update(c, unquote(pm.group(1)), payload,
                                       canonical_id((auth or {}).get("uid") or "") or None)
        else:
            code, obj = tickets_mod.project_create(c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Milestones: click the line to add, click a milestone to edit;
    # both write through to Bnder. Logged-in server members only.
    mm = re.search(r"/milestones(?:/(\d+))?$", path)
    if mm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        if mm.group(1):
            code, obj = bnder_mod.milestone_update(c, int(mm.group(1)), payload,
                                         canonical_id((auth or {}).get("uid") or "") or None)
        else:
            code, obj = bnder_mod.milestone_create(c, payload, canonical_id((auth or {}).get("uid") or "") or None)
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
        payload_auth = auth_mod.auth_payload(auth, c)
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
        code, obj = discussions_mod.set_member_role_setting(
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
        payload_auth = auth_mod.auth_payload(auth, c)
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
        code, obj = discussions_mod.import_roles_as_sections(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Per-server shared-drive / knowledge-base setting: admin-only,
    # like the member-role setting (the setting itself is likewise
    # only sent to admins in the dashboard payload). Each server
    # points at its own shared drive; unset = button disabled.

def _route_files(method, path, query, headers, body, cors, auth, circle_of):
    if path.endswith("/settings/drive") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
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
        code, obj = drive_mod.set_drive_setting(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Header logo: public image (it appears in the header for
    # everyone); setting it is admin-only, in the admin tab.
    if path.endswith("/logo") and method == "GET":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        code, extra, obj = drive_mod.logo_bytes(c)
        return code, cors + extra, obj
    if path.endswith("/settings/logo") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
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
        code, obj = drive_mod.set_logo(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Server invite link fallback (admin only): the header copy
    # box normally shows a bot-created 7-day invite refreshed
    # automatically; this manual link covers servers where the
    # bot lacks Create Instant Invite.
    if path.endswith("/settings/invite") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not payload_auth.get("authenticated"):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインが必要です。"}
        if not payload_auth.get("is_admin"):
            return 403, cors, {
                "error": "admin_required",
                "detail": ("招待リンクの設定は管理者ロールを持つ人とサーバー管理者だけが変更できます。"
                           if payload_auth.get("admin_role_configured")
                           else "管理者ロールが無いため、招待リンクの設定はサーバー管理者だけが変更できます。")}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = discussions_mod.set_invite_url(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Shared-drive files: circle members only (Discord Activity
    # auto-auth; no Google login). Fully login-free write/delete
    # on this public URL would expose production files to anyone.
    fm = re.search(r"/files(?:/(upload|replace|upload-session|upload-chunk|create-folder|ensure-folder|rename|move|trash|open|open-link|edit-link|edit-info|edit-status|edit-download|edit-download-link|edit-upload-session|edit-upload-chunk|edit-delta-begin|edit-delta-chunk|edit-delta-step|edit-ensure-folder|edit-synced|edit-end|checkin|force-release|readonly-reapply))?$", path)
    if fm and method in ("GET", "POST"):
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        # A signed open-link (5 minutes, one file) stands in for
        # the session cookie, which the device browser opening
        # the file from the Activity does not have.
        token_ok = (method == "GET" and fm.group(1) == "open"
                    and drive_edit_mod._drive_open_token_ok(
                        c, (query.get("file_id") or [""])[0],
                        (query.get("token") or [""])[0]))
        # Edit-session actions carry their own one-file token in
        # a header (the device browser has no session cookie);
        # each handler re-checks it against this circle.
        if method == "POST" and fm.group(1) in (
                "edit-info", "edit-status", "edit-download",
                "edit-download-link",
                "edit-upload-session",
                "edit-upload-chunk", "edit-delta-begin",
                "edit-delta-chunk", "edit-delta-step",
                "edit-ensure-folder",
                "edit-synced", "edit-end"):
            token_ok = bool(drive_edit_mod._edit_session(
                headers.get("x-edit-token", "")))
        if not token_ok and not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "ファイルはDiscordのActivityから開いたときに使えます（自動で認証されます）。Googleログインは不要です。"}
        if not drive_mod.drive_root_id(c):
            return 404, cors, {"error": "drive not configured",
                               "detail": "このサークルには共有ドライブが設定されていません。"}
        action = fm.group(1)
        if method == "GET" and not action:
            code, obj = drive_mod.drive_list(
                c, (query.get("folder_id") or [""])[0],
                canonical_id((auth or {}).get("uid") or "") or None)
            return code, cors, obj
        if method == "GET" and action == "open":
            # Clicking a file opens it on the device; executables
            # come back as a download (see drive_open).
            code, extra, obj = drive_edit_mod.drive_open(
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
            code, obj = drive_edit_mod.drive_open_link(
                c, payload, canonical_id((auth or {}).get("uid") or "") or None)
            return code, cors, obj
        if action == "edit-link":
            code, obj = drive_edit_mod.drive_edit_link(
                c, payload,
                canonical_id((auth or {}).get("uid") or "") or None,
                payload_auth.get("member_name")
                or (auth or {}).get("global_name")
                or (auth or {}).get("username"))
            return code, cors, obj
        if action in ("checkin", "force-release"):
            code, obj = drive_edit_mod.drive_lock_release(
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
                code, obj = drive_edit_mod.drive_edit_info(c, edit_token)
            elif action == "edit-status":
                code, obj = drive_edit_mod.drive_edit_status(c, edit_token)
            elif action == "edit-download-link":
                code, obj = drive_edit_mod.drive_edit_download_link(
                    c, edit_token)
            elif action == "edit-download":
                code, extra, obj = drive_edit_mod.drive_edit_download(
                    c, edit_token, payload)
                return code, cors + extra, obj
            elif action == "edit-upload-session":
                code, obj = drive_edit_mod.drive_edit_upload_session(
                    c, edit_token, payload,
                    getattr(_REQUEST, "origin", "") or "")
            elif action == "edit-upload-chunk":
                entry, err = drive_edit_mod._edit_session_or_401(c, edit_token)
                if err:
                    return err[0], cors, err[1]
                code, obj = drive_edit_mod.drive_upload_chunk(
                    c, query, body, entry.get("uid") or "")
            elif action == "edit-delta-begin":
                code, obj = drive_edit_mod.drive_edit_delta_begin(
                    c, edit_token, payload)
            elif action == "edit-delta-chunk":
                # Raw changed-block bytes, like edit-upload-chunk.
                code, obj = drive_edit_mod.drive_edit_delta_chunk(
                    c, edit_token, query, body)
            elif action == "edit-delta-step":
                code, obj = drive_edit_mod.drive_edit_delta_step(
                    c, edit_token, payload)
            elif action == "edit-ensure-folder":
                code, obj = drive_edit_mod.drive_edit_ensure_folder(
                    c, edit_token, payload)
            elif action == "edit-synced":
                code, obj = drive_edit_mod.drive_edit_synced(c, edit_token, payload)
            else:  # edit-end
                code, obj = drive_edit_mod.drive_edit_end(c, edit_token)
            return code, cors, obj
        if action == "upload-session":
            code, obj = drive_mod.drive_upload_session(
                c, payload, getattr(_REQUEST, "origin", "") or "",
                canonical_id((auth or {}).get("uid") or "") or "")
            return code, cors, obj
        if action == "upload-chunk":
            # Raw chunk bytes in the body (not JSON); one small
            # chunk per request, relayed to Google (see
            # drive_upload_chunk). Auth/member checks above apply.
            code, obj = drive_edit_mod.drive_upload_chunk(
                c, query, body,
                canonical_id((auth or {}).get("uid") or "") or "")
            return code, cors, obj
        handler = {"upload": drive_mod.drive_upload, "replace": drive_mod.drive_replace,
                   "create-folder": drive_mod.drive_create_folder,
                   "ensure-folder": drive_mod.drive_ensure_folder,
                   "rename": drive_mod.drive_rename, "move": drive_mod.drive_move,
                   "trash": drive_mod.drive_trash,
                   "readonly-reapply": drive_mod.drive_readonly_reapply}[action]
        code, obj = handler(
            c, payload,
            canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    # Same-person account links: admin-only, like the
    # member-role setting (the link list and candidates are
    # likewise only sent to admins in the dashboard payload).
    # Manual linking only -- a subaccount's name often differs
    # from the main account's, so nothing is matched by name.

def _route_discussions(method, path, query, headers, body, cors, auth, circle_of):
    if path.endswith("/settings/identity-link") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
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
        code, obj = discussions_mod.set_identity_link(
            c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    if path.endswith("/discussions/forum") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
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
        code, obj = discussions_mod.set_discussion_forum(c, payload, canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    if path.endswith("/discussions/create") and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = discussions_mod.discussion_create(
            c, payload,
            payload_auth.get("member_name")
            or (auth or {}).get("global_name")
            or (auth or {}).get("username"),
            canonical_id((auth or {}).get("uid") or "") or None)
        return code, cors, obj
    du = re.search(r"/discussions/(\d+)/update$", path)
    if du and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = discussions_mod.discussion_update(c, du.group(1), payload)
        return code, cors, obj
    dm = re.search(r"/discussions/(\d+)/state$", path)
    if dm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = discussions_mod.discussion_set_state(c, dm.group(1), payload)
        return code, cors, obj

def _route_tickets(method, path, query, headers, body, cors, auth, circle_of):
    # Chunked comment-attachment uploads (Nitro-size files):
    # start/finish are JSON, chunk is raw bytes.
    um = re.search(r"/tickets/(\d+)/comments/attachments/"
                   r"(upload|upload-chunk|upload-finish)$", path)
    if um and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "DiscordのActivityから開いてください。"}
        tid = int(um.group(1))
        actor = canonical_id((auth or {}).get("uid") or "") or None
        if um.group(2) == "upload-chunk":
            try:
                offset = int((query.get("offset") or ["-1"])[0])
            except ValueError:
                offset = -1
            code, obj = comments_mod.\
                comment_attachment_upload_chunk(
                    c, tid, (query.get("upload_id") or [""])[0],
                    offset, body, actor)
            return code, cors, obj
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        if um.group(2) == "upload":
            code, obj = comments_mod.\
                comment_attachment_upload_start(c, tid, payload,
                                                actor)
        else:
            code, obj = comments_mod.\
                comment_attachment_upload_finish(
                    c, tid, str(payload.get("upload_id") or ""),
                    actor)
        return code, cors, obj
    am = re.search(r"/tickets/(\d+)/comments/attachments/(\d+)"
                   r"(/link|/replace|/delete|/save-to-drive)?$", path)
    if am and ((method == "GET" and not am.group(3))
               or (method == "POST" and am.group(3))):
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        tid, aid = int(am.group(1)), int(am.group(2))
        token_ok = (method == "GET"
                    and comments_mod._attachment_token_ok(
                        c, tid, aid, (query.get("token") or [""])[0]))
        payload_auth = auth_mod.auth_payload(auth, c)
        if not token_ok and not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "DiscordのActivityから開いてください。"}
        if method == "POST" and am.group(3) == "/link":
            code, obj = comments_mod.comment_attachment_link(
                c, tid, aid,
                canonical_id((auth or {}).get("uid") or "") or None)
            return code, cors, obj
        if method == "POST":
            # Replace/delete/save-to-drive: member auth only
            # (checked above; the signed download token never
            # authorizes a write).
            try:
                payload = json.loads(body or b"{}")
            except ValueError:
                payload = {}
            actor = canonical_id((auth or {}).get("uid") or "") or None
            if am.group(3) == "/save-to-drive":
                code, obj = comments_mod.\
                    comment_attachment_save_to_drive(
                        c, tid, aid, payload, actor)
                return code, cors, obj
            code, obj = comments_mod.comment_attachment_modify(
                c, tid, aid, payload, actor,
                bool(payload_auth.get("is_admin")),
                action=am.group(3).lstrip("/"))
            if code == 200 and obj.get("comments") is None:
                code, obj = comments_mod.ticket_comments(c, tid)
            return code, cors, obj
        code, extra, obj = comments_mod.comment_attachment_download(
            c, tid, aid)
        return code, cors + extra, obj
    cm = re.search(r"/tickets/(\d+)/comments$", path)
    if cm and method == "GET":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        if auth_mod.login_enabled():
            payload_auth = auth_mod.auth_payload(auth, c)
            if not (payload_auth.get("authenticated")
                    and payload_auth.get("is_member_of_circle")):
                return 401, cors, {"error": "login_required",
                                   "detail": "DiscordのActivityから開いてください。"}
        code, obj = comments_mod.ticket_comments(c, int(cm.group(1)))
        return code, cors, obj
    if cm and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = comments_mod.ticket_comment_create(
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
        payload_auth = auth_mod.auth_payload(auth, c)
        if not (payload_auth.get("authenticated")
                and payload_auth.get("is_member_of_circle")):
            return 401, cors, {"error": "login_required",
                               "detail": "Discordログインしたこのサーバーのメンバーだけが編集できます。"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {}
        code, obj = comments_mod.ticket_comment_modify(
            c, int(cmu.group(1)), payload,
            canonical_id((auth or {}).get("uid") or "") or None,
            bool(payload_auth.get("is_admin")),
            delete=cmu.group(2) == "delete")
        # A local comment on a Bnder-linked ticket: the payload
        # above has no Bnder side, so refetch the merged list.
        if code == 200 and obj.get("comments") is None:
            code, obj = comments_mod.ticket_comments(c, int(cmu.group(1)))
        return code, cors, obj
    m = re.search(r"/tickets(?:/(\d+)(?:/(update|delete))?)?$", path)
    if m and method == "POST":
        c = circle_of()
        if not c:
            return 403, cors, {"error": "circle not accessible"}
        payload_auth = auth_mod.auth_payload(auth, c)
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
            code, obj = tickets_mod.ticket_create(c, payload, actor_id)
        elif action == "delete":
            code, obj = tickets_mod.ticket_delete(c, int(tid), payload)
        else:
            code, obj = tickets_mod.ticket_update(c, int(tid), payload, actor_id)
        return code, cors, obj

def _route_root(method, path, query, headers, body, cors, auth, circle_of):
    if path in ("/", "") or path.endswith("/project-tracker"):
        return 200, cors, {"service": "project-tracker", "status": "ok",
                           "login_enabled": auth_mod.login_enabled()}

ROUTES = [
    ('/auth/*, /circles', _route_auth),
    ('/launch-destination/*', _route_launch),
    ('/debug/*', _route_debug),
    ('/dashboard, /bnder/sync, /refresh', _route_dashboard),
    ('/waiting/*, /settings/*, /sections*, /members/*, /projects*, /milestones*', _route_work),
    ('/settings/drive, /logo, /settings/logo, /settings/invite, /files*', _route_files),
    ('/settings/identity-link, /discussions/*', _route_discussions),
    ('/tickets* (incl. comments)', _route_tickets),
    ('/', _route_root),
]

def handle(method, path, query, headers, body=b""):
    """Shared by the local server and the CGI entry.
    headers: dict with lowercase keys. Returns (code, header list, obj|None)."""
    origin = headers.get("origin")
    _REQUEST.origin = origin or ""
    cors = setup_mod.cors_headers(origin)
    if method == "OPTIONS":
        return 204, cors, None
    if path.endswith("/interactions") and method == "POST":
        code, obj = setup_mod.discord_interactions(headers, body)
        return code, cors, obj
    if method == "POST" and origin \
            and not headers.get("x-edit-token") \
            and not setup_mod.origin_allowed(origin) \
            and not path.endswith(("/interactions",
                                   "/setup/interaction",
                                   "/interactions/setup",
                                   "/command/interaction",
                                   "/deadline/extend-interaction",
                                   "/launch-destination/record",
                                   "/interactions/launch-record")):
        # A cross-site form/fetch from a non-allowlisted origin
        # must not ride a member's session cookie, whatever the
        # CORS configuration says (2026-12-29 security review).
        # Edit-session calls authenticate by their one-file
        # token header instead of the cookie, so they are exempt
        # (a cross-site simple request cannot set that header).
        return 403, cors, {"error": "origin_not_allowed"}
    if path.endswith(("/setup/interaction",
                      "/interactions/setup")) and method == "POST":
        # The Worker forwards the raw signed setup slash-command
        # interaction; signature verified again in setup_interaction.
        code, obj = setup_mod.setup_interaction(headers, body)
        return code, cors, obj
    if path.endswith("/command/interaction") and method == "POST":
        # Same forwarding for /assign and /discuss; signature
        # verified again in command_interaction.
        code, obj = setup_mod.command_interaction(headers, body)
        return code, cors, obj
    if path.endswith("/deadline/extend-interaction") \
            and method == "POST":
        # Same forwarding for the DM 「3日延ばす」「1週間延ばす」
        # buttons; signature verified again in
        # deadline_extend_interaction.
        code, obj = setup_mod.deadline_extend_interaction(
            headers, body)
        return code, cors, obj
    auth = auth_mod.auth_from_request(
        headers.get("cookie", ""), headers.get("x-pt-session", ""))

    def circle_of():
        raw = (query.get("circle") or [next(iter(CIRCLE_IDS.values()), "")])[0]
        c = resolve_circle(raw)
        if c is None and auth:
            # First Activity launch in a new server registers it
            # (member-proven; see maybe_auto_register).
            c = setup_mod.maybe_auto_register(auth, raw)
        if c is None or (LOCKED_CIRCLE and c != LOCKED_CIRCLE):
            return None
        return c

    for _pattern, handler in ROUTES:
        result = handler(method, path, query, headers, body,
                         cors, auth, circle_of)
        if result is not None:
            return result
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
        if method == "GET" and not ("/auth/" in path
                or "/comments/attachments/" in path or path.endswith(
                ("/circles", "/dashboard", "/bnder/sync", "/refresh", "/project-tracker", "/comments", "/files", "/files/open", "/logo", "/debug/reports"))):
            return self._static(u.path)
        code, hdrs, obj = handle(method, path, q, headers, body)
        if obj is not None and not isinstance(
                obj, (bytes, dict, list, str)):
            # Streaming body (large attachment download): the
            # handler set Content-Length itself.
            self.send_response(code)
            for k, v in hdrs: self.send_header(k, v)
            self.end_headers()
            for chunk in obj:
                self.wfile.write(chunk)
            return
        data = obj if isinstance(obj, bytes) else \
            b"" if obj is None else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in hdrs: self.send_header(k, v)
        if obj is not None and not any(
                k.lower() == "content-type" for k, _v in hdrs):
            self.send_header("Content-Type", "application/json; charset=utf-8")
        if not any(k.lower() == "content-length" for k, _v in hdrs):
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
