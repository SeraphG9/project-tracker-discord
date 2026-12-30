"""Discord login / Activity auth, sessions, member name resolution."""
from core import *
import discussions as discussions_mod
import members as members_mod

SESSION_COOKIE = "pt_session"
# Activity auto-auth renews this on launch, so a week is plenty;
# membership/roles are also re-checked against Discord on use
# (auth_payload), so leaving a server takes effect promptly
# rather than at session expiry (2026-12-29 security review).
SESSION_TTL = 7 * 24 * 3600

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

def sign_payload(payload, typ=None):
    # Every signed string carries its purpose and verification
    # requires it: a pre-login OAuth state (or a file-open link)
    # must never verify as a session (2026-12-29 review).
    payload = dict(payload)
    payload["typ"] = typ or payload.get("typ") \
        or payload.get("kind") or "session"
    body = _b64e(json.dumps(payload, ensure_ascii=False,
                             separators=(",", ":")).encode())
    sig = _b64e(hmac.new(_session_key(), body.encode(), hashlib.sha256).digest())
    return body + "." + sig

def verify_payload(token, typ=None):
    try:
        body, sig = token.split(".", 1)
        expect = _b64e(hmac.new(_session_key(), body.encode(),
                                 hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expect):
            return None
        payload = json.loads(_b64d(body))
        if typ is not None and payload.get("typ") != typ:
            return None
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
        for entry in members_mod.member_roster(circle):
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
    # The browser can send several pt_session cookies at once
    # (host-only / Domain / Partitioned variants from earlier
    # issuances are distinct cookies). The first one is not
    # necessarily the current session: after the typ change
    # (2026-12-29) the stale typ-less cookie shadowed the fresh
    # Activity session and every dashboard load 401'd with
    # "DiscordのActivityから開いてください" even though token
    # exchange had just succeeded. Try every one.
    best = None
    for part in cookie_header.split(";"):
        part = part.strip()
        if part.startswith(SESSION_COOKIE + "="):
            auth = verify_payload(
                part[len(SESSION_COOKIE) + 1:].strip('"'), "session")
            # Several variants can be valid at once (an older
            # issuance next to the fresh one); the newest wins,
            # so no deletion cookies need to be sent alongside
            # the fresh one (see _activity_cookie_headers).
            if auth and (best is None or
                         (auth.get("iat") or 0, auth.get("exp") or 0)
                         >= (best.get("iat") or 0,
                             best.get("exp") or 0)):
                best = auth
    return best

def auth_from_request(cookie_header, session_header=""):
    """Session from the cookie, or from the X-PT-Session header.

    The Activity session cookie is not retained in every
    Discord client (2026-12-29: token exchange and session
    restore both succeeded, yet the next dashboard fetch had
    no cookie and 401'd with "session-cookie: not retained",
    even with exactly one Set-Cookie carrying the documented
    Domain/SameSite=None/Secure/Partitioned attributes and a
    client ID matching the Activity). So the auth endpoints
    also return the same signed session in the JSON body, the
    frontend keeps it in sessionStorage (next to the Discord
    access token it already holds there) and sends it as
    X-PT-Session on API calls. The cookie is still set and
    still works where it is retained (it is what <img> logo
    loads and plain links rely on); when both arrive, the
    newest valid session wins, as with cookie variants.
    The header is a custom header, so a cross-site form/fetch
    cannot set it -- the CSRF origin check in handle() is
    unaffected."""
    candidates = [auth_from_cookie(cookie_header)]
    if session_header and login_enabled():
        candidates.append(verify_payload(
            session_header.strip().strip('"'), "session"))
    best = None
    for auth in candidates:
        if auth and (best is None or
                     (auth.get("iat") or 0, auth.get("exp") or 0)
                     >= (best.get("iat") or 0,
                         best.get("exp") or 0)):
            best = auth
    return best

def launch_message_url(circle):
    """Discord URL of this circle's pinned launch-button message.

    Mobile Discord does not start the Activity from a
    discord.com/activities/<app> link tapped in a browser: the
    app opens the bot DM and nothing happens (2026-12-30 esora
    report). A channels/<guild>/<channel>/<message> link does
    open the app at that message, and the pinned button there
    launches the Activity through an interaction, which works
    on mobile. The IDs are identifiers, not credentials --
    Discord still enforces channel permissions -- so this is
    safe to hand to the unauthenticated guidance screen, which
    already knows the guild ID from the shared link. Empty
    when setup has not recorded a launch message.
    """
    if not circle:
        return ""
    row = _registry_row(CIRCLE_IDS.get(circle) or "") or {}
    channel = str(row.get("setup_channel_id") or "")
    message = str(row.get("setup_message_id") or "")
    if not (channel.isdigit() and message.isdigit()):
        return ""
    return ("https://discord.com/channels/"
            + CIRCLE_IDS[circle] + "/" + channel + "/" + message)

def auth_payload(auth, circle=None):
    """What the frontend needs to render login state + personal dashboard."""
    if not login_enabled():
        return {"login_enabled": False, "authenticated": False,
                "launch_message_url": launch_message_url(circle)}
    if not auth:
        # client_id is public; the Discord Activity frontend needs
        # it to start the Embedded App SDK handshake.
        return {"login_enabled": True, "authenticated": False,
                "client_id": discord_client_id(),
                "launch_message_url": launch_message_url(circle)}
    guilds = auth.get("guilds") or []
    payload = {
        "login_enabled": True,
        "client_id": discord_client_id(),
        "launch_message_url": launch_message_url(circle),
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
        role = members_mod.team_role_id(circle)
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
        # Membership and roles are re-checked against Discord
        # (member-list cache, 5min; individual fetch when stale),
        # not trusted from the session alone: someone removed
        # from the server, or stripped of a role, loses access
        # promptly instead of at session expiry (2026-12-29
        # security review). Same person, whichever account
        # logged in: any linked account's membership/roles count,
        # so opening the Activity with a subaccount behaves
        # exactly as opening it with the main account.
        for m in members_mod.discord_guild_members(circle):
            if str(m["member_id"]) in account_ids:
                person_rows[str(m["member_id"])] = m
        discussions_mod._fetch_person_member_rows(
            circle, account_ids, person_rows)
        membership_checked = False
        if person_rows:
            in_guild = True
            membership_checked = True
            row_roles = []
            for row in person_rows.values():
                try:
                    row_roles += [str(x) for x in
                                  json.loads(row.get("roles")
                                             or "[]")]
                except ValueError:
                    pass
            roles = sorted(set(row_roles))
        else:
            # No row for any linked account. That is proof of
            # non-membership only when Discord actually answered:
            # a recent 404 per account (remembered by
            # _fetch_person_member_rows), or a fresh full member
            # list without them. Otherwise (bot/intent trouble)
            # fall back to the session rather than locking
            # everyone out.
            now = int(time.time())
            miss_fresh = bool(account_ids) and all(
                now - int(_setting(circle,
                                   f"person_member_miss_{aid}")
                          or 0) < 3600
                for aid in account_ids)
            try:
                list_at = int(_setting(
                    circle, "discord_members_fetched_at") or 0)
            except (TypeError, ValueError):
                list_at = 0
            if miss_fresh or (list_at and now - list_at < 300):
                in_guild = False
                roles = []
                membership_checked = True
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
            in_guild and admin_guilds is not None
            and CIRCLE_IDS[circle] in [str(x) for x in admin_guilds])
        admin_checked = admin_guilds is not None
        if in_guild and len(account_ids) > 1 \
                and not payload["is_server_admin"]:
            # The main account may own the server or hold an
            # Administrator role the subaccount does not; the
            # subaccount's session cannot show that, so judge it
            # on the person via the bot (owner + role permissions).
            derived, checked = discussions_mod._person_is_server_admin(
                circle, account_ids, roles)
            payload["is_server_admin"] = derived
            admin_checked = admin_checked or checked
        # Section creation/editing is for holders of the Discord
        # マネージャー role; in a circle with no such role
        # configured, server administrators may do it instead.
        # Sessions from before roles were fetched carry no role
        # info: not a manager until re-login.
        mrole = members_mod.manager_role_id(circle)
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
        arole = members_mod.admin_role_id(circle)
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
    """Browser Discord login is abolished (2026-12-29 security
    review): viewing and editing happen inside the Discord
    Activity, which authenticates automatically. A browser
    session cookie on a cross-site frontend was the surface for
    impersonation from other sites, and anonymous viewing
    exposed every server's data. The device edit page keeps its
    own one-file token and is unaffected."""
    return 410, [], {"error": "browser_login_disabled",
                     "detail": "ブラウザでのログインは廃止しました。"
                               "DiscordのActivityから開いてください。"}

def _discord_json(path, token):
    req = urllib.request.Request(
        DISCORD_API + path,
        headers={"Authorization": "Bearer " + token,
                 "User-Agent": USER_AGENT})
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
                 "User-Agent": USER_AGENT})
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
        "iat": int(time.time()),
        "exp": int(time.time()) + SESSION_TTL,
    }, typ="session")
    return session, user, circle_guilds

def auth_callback(query):
    """Abolished with browser login (see auth_login)."""
    return 410, [], {"error": "browser_login_disabled",
                     "detail": "ブラウザでのログインは廃止しました。"
                               "DiscordのActivityから開いてください。"}

def _activity_cookie_headers(session):
    # Exactly ONE Set-Cookie. Sending deletion cookies for the
    # shadow variants alongside the fresh one (2026-12-29)
    # broke the fresh cookie in the real Activity: the
    # response passes the Discord URL-mapping proxy (and the
    # host / Cloudflare in front of the origin), and folded or
    # truncated multi-Set-Cookie responses left only an empty
    # deletion cookie, so the dashboard kept 401ing with
    # "DiscordのActivityから開いてください" inside the
    # Activity itself even though token exchange succeeded.
    # Stale variants are harmless now: auth_from_cookie tries
    # every pt_session sent and takes the newest valid one.
    return [("Set-Cookie",
             _cookie_header(session, SESSION_TTL, activity=True))]

def _validate_activity_token(token):
    """The access token must have been issued to THIS application
    with the scopes the Activity asks for. A token minted for
    another Discord app (even for the same person) must not be
    replayable here to mint a session."""
    info = _discord_json("/oauth2/@me", token)
    app_id = str((info.get("application") or {}).get("id") or "")
    scopes = set(info.get("scopes") or [])
    if app_id != discord_client_id() or not {
            "identify", "guilds", "guilds.members.read"} <= scopes:
        raise ValueError("token was not issued to this application")

def auth_activity_session(body, query):
    """Re-issue the session cookie from an access token the
    frontend already holds.

    Once sdk.commands.authenticate() has succeeded, the Discord
    client keeps that state for the life of the Activity
    instance -- across iframe reloads too -- and a second
    authorize() is refused with "Already authenticated"
    (2026-12-29). So when the session cookie was not retained
    (or the frame reloaded), authorize cannot be the recovery
    path: the frontend caches the access token in
    sessionStorage and asks here for a fresh cookie instead.
    The token is validated against Discord (application +
    scopes, then the usual user/guild fetch) before any
    session is minted."""
    if not login_enabled():
        return 200, [], {"login_enabled": False}
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        payload = {}
    token = str(payload.get("access_token") or "")
    if not token:
        return 400, [], {"error": "missing access_token"}
    try:
        _validate_activity_token(token)
        session, user, circle_guilds = _session_for_token(token)
    except Exception as e:
        status, err, message = _discord_error_detail(e)
        _log_activity_auth("session-restore", status, err)
        return 401, [], {"error": "discord oauth failed",
                         "stage": "session-restore", "http": status,
                         "error_code": err, "detail": message}
    _log_activity_auth("session-restore-ok", 200, "")
    circle = resolve_circle((query.get("circle") or [""])[0])
    return 200, _activity_cookie_headers(session), {
        "authenticated": True,
        "session_token": session,
        "user": {"id": user["id"], "username": user.get("username")},
        "guilds": circle_guilds,
        "auth": auth_payload(verify_payload(session, "session"), circle),
    }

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
    return 200, _activity_cookie_headers(session), {
        "access_token": token,
        "session_token": session,
        "authenticated": True,
        "user": {"id": user["id"], "username": user.get("username")},
        "guilds": circle_guilds,
        "auth": auth_payload(verify_payload(session, "session"), circle),
    }

def auth_logout():
    return 200, [("Set-Cookie", _cookie_header("", 0))], {"ok": True}

# ---------------------------------------------------------------- request core

__all__ = ['SESSION_COOKIE', 'SESSION_TTL', '_b64d', '_b64e', '_cookie_header', '_discord_error_detail', '_discord_json', '_exchange_code', '_log_activity_auth', '_session_for_token', '_session_key', '_valid_return_to', 'auth_activity_session', 'auth_activity_token', 'auth_callback', 'auth_from_cookie', 'auth_from_request', 'auth_login', 'auth_logout', 'auth_payload', 'discord_client_id', 'discord_client_secret', 'launch_message_url', 'login_enabled', 'member_map', 'redirect_uri', 'resolve_member_name', 'sign_payload', 'verify_payload']
