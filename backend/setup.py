"""Discord Interactions endpoint, /project-tracker-setup and the
/assign /discuss slash commands."""
from core import *
import discussions as discussions_mod
import members as members_mod
import reminders as reminders_mod
import tickets as tickets_mod

def allowed_origins():
    """Origins allowed to call the API with credentials.

    FRONTEND_ORIGINS (comma-separated) is the documented setting;
    CORS_ORIGIN is accepted as a legacy alias. The API's own
    origin (from DISCORD_REDIRECT_URI, where edit.html lives)
    and this app's Discord Activity origin are always allowed.
    Anything else gets no CORS grant at all: echoing an arbitrary
    Origin with credentials let any site act as a logged-in
    member (2026-12-29 security review)."""
    origins = set()
    for name in ("FRONTEND_ORIGINS", "CORS_ORIGIN"):
        for part in os.environ.get(name, "").split(","):
            part = part.strip().rstrip("/")
            if part:
                origins.add(part)
    redirect = os.environ.get("DISCORD_REDIRECT_URI", "").strip()
    if redirect:
        u = urlparse(redirect)
        if u.scheme and u.netloc:
            origins.add(f"{u.scheme}://{u.netloc}")
    client_id = os.environ.get("DISCORD_CLIENT_ID", "").strip()
    if client_id:
        origins.add(f"https://{client_id}.discordsays.com")
    return origins

def origin_allowed(origin):
    if not origin:
        return False
    origin = origin.strip().rstrip("/")
    if origin in allowed_origins():
        return True
    u = urlparse(origin)
    return u.scheme == "http" and u.hostname in (
        "localhost", "127.0.0.1")

def cors_headers(origin):
    # Credentialed fetch (session cookie) requires echoing a
    # concrete, allowlisted origin; "*" cannot be used with
    # credentials, and echoing any origin defeats the cookie's
    # protection entirely.
    if not origin_allowed(origin):
        return [("Vary", "Origin")]
    return [("Access-Control-Allow-Origin", origin.strip().rstrip("/")),
            ("Access-Control-Allow-Credentials", "true"),
            ("Access-Control-Allow-Methods", "GET,POST,OPTIONS"),
            ("Access-Control-Allow-Headers",
             "Content-Type, X-Edit-Token, X-PT-Session"),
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
                "チームや自分の今やるべきことを見渡して管理します。"
                "アプリ上でチケットや議題の作成・編集もできます。"
                "設定したGoogle共有ドライブのファイルも、"
                "プレビュー、チェックアウト編集、整理ができます。"),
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
    code, pins = discussions_mod._discord_bot_get(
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
    code, guild = discussions_mod._discord_bot_get(f"/guilds/{guild_id}")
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
        code, _msg = discussions_mod._discord_bot_request(
            "PATCH", f"/channels/{channel_id}/messages/{message_id}",
            payload)
        if code not in (200, 201, 204):
            message_id = None
    if not message_id:
        code, msg = discussions_mod._discord_bot_post(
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
    pin_code, _ = discussions_mod._discord_bot_request(
        "PUT", f"/channels/{channel_id}/messages/pins/{message_id}")
    if pin_code == 404:
        pin_code, _ = discussions_mod._discord_bot_request(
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
        role = members_mod.admin_role_id(slug) if slug else None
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

COMMAND_NAMES = ("assign", "discuss")

def _verify_signed_interaction(headers, body):
    """(payload, error_result): verify the Discord Ed25519
    signature on a Worker-forwarded interaction, with a
    freshness window. The Worker already verified it; verifying
    again here means no shared secret is needed."""
    pub = os.environ.get("DISCORD_PUBLIC_KEY", "").strip()
    sig = headers.get("x-signature-ed25519", "")
    ts = headers.get("x-signature-timestamp", "")
    if not pub:
        return None, (503, {"ok": False,
                            "error": "public key not configured"})
    try:
        fresh = abs(time.time() - int(ts)) <= 300
        ok = fresh and ed25519_verify(
            bytes.fromhex(pub), bytes.fromhex(sig),
            ts.encode() + (body or b""))
    except (ValueError, TypeError):
        ok = False
    if not ok:
        return None, (401, {"ok": False,
                            "error": "invalid request signature"})
    try:
        return json.loads(body or b"{}"), None
    except ValueError:
        return None, (400, {"ok": False, "error": "bad json"})

def _interaction_seen(payload, guild_id):
    """One-shot interaction IDs: a replayed forward must not
    create a second ticket/topic. Shares the setup table."""
    interaction_id = str(payload.get("id") or "")
    if not interaction_id:
        return False
    con = _registry_db()
    cur = con.execute(
        "INSERT OR IGNORE INTO setup_interactions"
        "(interaction_id,guild_id,at) VALUES(?,?,?)",
        (interaction_id, guild_id, int(time.time())))
    con.commit()
    duplicate = cur.rowcount == 0
    con.close()
    return duplicate

def _command_options(payload):
    options = {}
    for opt in (payload.get("data") or {}).get("options") or []:
        if isinstance(opt, dict) and opt.get("name"):
            options[opt["name"]] = opt.get("value")
    return options

def _ticket_share_url(guild_id, ticket_id):
    base = os.environ.get(
        "FRONTEND_URL",
        "https://example.github.io/project-tracker/").strip()
    if not base.endswith("/"):
        base += "/"
    token = reminders_mod.make_launch_link_token(
        guild_id, f"ticket:{ticket_id}")
    url = f"{base}?circle={guild_id}"
    if token:
        url += f"&lt={token}"
    return url + f"#team/board/ticket/{ticket_id}"

def command_interaction(headers, body):
    """POST /command/interaction: /assign (file a ticket with
    title + assignee only) and /discuss (start a topic with
    title + body, inviting named people/roles). For when
    launching the Activity just to file something is the
    friction; details are filled in later in the Tracker.
    Returns (code, result dict) for the Worker's follow-up."""
    payload, error = _verify_signed_interaction(headers, body)
    if error:
        return error
    data = payload.get("data") or {}
    name = data.get("name")
    if payload.get("type") != 2 or name not in COMMAND_NAMES:
        return 400, {"ok": False, "error": "not a command"}
    guild_id = str(payload.get("guild_id") or "")
    channel_id = str(payload.get("channel_id") or "")
    if not guild_id.isdigit() or not channel_id.isdigit():
        return 200, {"ok": False, "error": "guild_only",
                     "detail": "このコマンドはサーバーのチャンネルで"
                               "実行してください。"}
    circle = resolve_circle(guild_id)
    if not circle:
        return 200, {"ok": False, "error": "not_registered",
                     "detail": "このサーバーはProject Trackerに"
                               "未登録です。管理者が"
                               "/project-tracker-setup を実行するか、"
                               "起動ボタンから一度開いてください。"}
    member = payload.get("member") or {}
    actor = member.get("user") or {}
    actor_id = str(actor.get("id") or "")
    try:
        permissions = int(member.get("permissions") or 0)
    except (TypeError, ValueError):
        permissions = 0
    # Same edit gate as the Activity: where a member role is
    # configured, only its holders (and server administrators)
    # may create; otherwise every server member may.
    role = members_mod.effective_member_role_id(circle)
    if role and not (permissions & 0x8) and role not in [
            str(r) for r in member.get("roles") or []]:
        return 200, {"ok": False, "error": "member_role_required",
                     "detail": "このサーバーでは、メンバーとして"
                               "数えるロールを持つ人だけが"
                               "チケットや議題を作成できます。"}
    if _interaction_seen(payload, guild_id):
        return 200, {"ok": True, "duplicate": True,
                     "detail": "このコマンドは既に実行済みです。"}
    options = _command_options(payload)
    actor_name = actor.get("global_name") or actor.get("username")
    if name == "assign":
        title = str(options.get("title") or "").strip()
        if not title:
            return 200, {"ok": False, "error": "title_required",
                         "detail": "タイトルを入力してください。"}
        fields = {"title": title[:500]}
        assignee = str(options.get("assignee") or "").strip()
        if assignee.isdigit():
            resolved = ((data.get("resolved") or {}).get("users")
                        or {}).get(assignee) or {}
            if resolved.get("bot"):
                return 200, {"ok": False, "error": "bot_assignee",
                             "detail": "Botは担当者にできません。"}
            fields["main_assignee_id"] = assignee
        code, obj = tickets_mod.ticket_create(
            circle, fields, actor_id or None, minimal=True)
        if code not in (200, 201) or not obj.get("ok"):
            return 200, {"ok": False, "error": "ticket_create_failed",
                         "detail": obj.get("detail")
                         or "チケットを作成できませんでした。"}
        ticket = obj.get("ticket") or {}
        tid = ticket.get("id")
        lines = [f"チケットを作成しました: {title}"]
        if assignee.isdigit():
            lines.append(f"担当: <@{assignee}>"
                         "（本人の了承が取れるまでは担当依頼中です）")
        else:
            lines.append("担当: 未定")
        lines.append("プロジェクトと期間は未設定です。"
                     "Trackerで設定してください。")
        if tid:
            lines.append(_ticket_share_url(guild_id, tid))
        return 200, {"ok": True, "ticket_id": tid,
                     "detail": "\n".join(lines)}
    # /discuss
    title = str(options.get("title") or "").strip()
    description = str(options.get("body") or "").strip()
    if not title or not description:
        return 200, {"ok": False, "error": "title_body_required",
                     "detail": "タイトルと本文を入力してください。"}
    invite = str(options.get("invite") or "")
    invite_users = re.findall(r"<@!?(\d+)>", invite)
    invite_roles = re.findall(r"<@&(\d+)>", invite)
    code, obj = discussions_mod.discussion_create(
        circle,
        {"title": title, "description": description,
         "invite_user_ids": invite_users,
         "invite_role_ids": invite_roles},
        actor_name, actor_id or None)
    if code not in (200, 201) or not obj.get("ok"):
        return 200, {"ok": False, "error": "discussion_create_failed",
                     "detail": obj.get("detail")
                     or "議題を作成できませんでした。"}
    lines = [f"議題を作成しました: {title}", obj.get("url") or ""]
    if obj.get("invited"):
        lines.append(f"スレッドメンバーに{obj['invited']}人を"
                     "入れました。")
    if obj.get("invite_failed"):
        lines.append(f"{obj['invite_failed']}人は入れられません"
                     "でした。スレッドで手動で招待してください。")
    return 200, {"ok": True, "thread_id": obj.get("thread_id"),
                 "detail": "\n".join(x for x in lines if x)}

EXTEND_DEADLINE_DAYS = (3, 7)

def _extended_end_date(end_date, days, today=None):
    """New deadline: max(today, current deadline) + days, so an
    overdue ticket extends from today, not from the past."""
    end = datetime.strptime(end_date, "%Y-%m-%d").date()
    base = max(end, today or datetime.now(
        timezone(timedelta(hours=9))).date())
    return (base + timedelta(days=days)).isoformat()

def extend_deadline(circle, ticket_id, days, actor_id, today=None):
    """Extend one ticket's deadline from a DM reminder button.
    Only an assignee (canonical ID, linked accounts included)
    may extend. A Bnder-linked ticket goes through the existing
    ticket_update sync; an unlinked ticket is updated locally
    only, so a button press never creates it in Bnder.
    Returns a result dict for the Worker's follow-up."""
    con = db(circle)
    row = con.execute("SELECT * FROM tickets WHERE id=?",
                      (ticket_id,)).fetchone()
    if row is None or row["status"] == "deleted":
        return {"ok": False, "error": "ticket_not_found",
                "detail": "そのチケットは見つかりませんでした。"}
    if row["status"] == "done":
        return {"ok": False, "error": "ticket_done",
                "detail": "そのチケットは完了済みのため、"
                          "期限は延ばしませんでした。"}
    if not row["end_date"]:
        return {"ok": False, "error": "no_deadline",
                "detail": "そのチケットには期限が設定されていないため、"
                          "期限は延ばしませんでした。"}
    actor = canonical_id(actor_id or "")
    assignees = {canonical_id(a["discord_id"]) for a in rows(
        con, "SELECT discord_id FROM assignments WHERE ticket_id=?"
             " AND discord_id IS NOT NULL AND discord_id!=''",
        (ticket_id,))}
    if not actor or actor not in assignees:
        return {"ok": False, "error": "not_assignee",
                "detail": "期限を延ばせるのは、そのチケットの"
                          "担当者だけです。"}
    try:
        new_end = _extended_end_date(row["end_date"], days, today)
    except ValueError:
        return {"ok": False, "error": "bad_deadline",
                "detail": "現在の期限の形式が正しくないため、"
                          "期限は延ばしませんでした。"}
    if row["bnder_task_id"]:
        code, obj = tickets_mod.ticket_update(
            circle, ticket_id, {"end_date": new_end}, actor)
        if code != 200 or not obj.get("ok"):
            return {"ok": False, "error": "update_failed",
                    "detail": "期限を延ばせませんでした。"
                              "時間をおいてもう一度押してください。"}
    else:
        con.execute("UPDATE tickets SET end_date=?,synced_at=?"
                    " WHERE id=?",
                    (new_end,
                     datetime.now(timezone(timedelta(hours=9)))
                     .isoformat(timespec="seconds"), ticket_id))
        con.commit()
    return {"ok": True, "ticket_id": ticket_id,
            "end_date": new_end,
            "detail": f"期限を {new_end} に延ばしました。"}

def deadline_extend_interaction(headers, body):
    """POST /deadline/extend-interaction: the Worker forwards
    the raw signed 「3日延ばす」「1週間延ばす」 button press
    (custom_id extend-deadline:<guild_id>:<ticket_id>:<days>)
    from a DM reminder. Signature verified again here;
    one-shot interaction IDs keep a replayed forward from
    extending twice. Returns (code, result dict)."""
    payload, error = _verify_signed_interaction(headers, body)
    if error:
        return error
    data = payload.get("data") or {}
    m = payload.get("type") == 3 and re.match(
        r"^extend-deadline:(\d+):(\d+):(\d+)$",
        data.get("custom_id") or "")
    if not m:
        return 400, {"ok": False, "error": "not an extend button"}
    guild_id, ticket_id, days = m.group(1), int(m.group(2)), int(m.group(3))
    if days not in EXTEND_DEADLINE_DAYS:
        return 200, {"ok": False, "error": "bad_days",
                     "detail": "そのボタンでは期限を延ばせません。"}
    circle = resolve_circle(guild_id)
    if not circle:
        return 200, {"ok": False, "error": "not_registered",
                     "detail": "このサーバーはProject Trackerに"
                               "未登録のため、期限を延ばせませんでした。"}
    user = payload.get("user") or \
        (payload.get("member") or {}).get("user") or {}
    if _interaction_seen(payload, guild_id):
        return 200, {"ok": True, "duplicate": True,
                     "detail": "期限の延長は既に実行済みです。"}
    return 200, extend_deadline(circle, ticket_id, days,
                                user.get("id"))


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
    code, guild = discussions_mod._discord_bot_get(f"/guilds/{guild_id}")
    # The bot must actually be in the server. Launching the
    # Activity (My Apps) in a server where Project Tracker was
    # never installed used to register a phantom circle named
    # by its numeric ID (2026-12-30 user report): the bot could
    # not read the guild, so no name, no members, auth errors.
    # Unregistered stays unregistered; the dashboard route
    # answers with setup guidance instead.
    if code != 200 or not isinstance(guild, dict) \
            or not str(guild.get("name") or "").strip():
        return None
    slug, _created = register_circle(guild_id, guild["name"])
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
    if payload.get("type") == 2 \
            and data.get("name") in COMMAND_NAMES:
        # Origin copy of /assign /discuss (production goes
        # through the Worker, which defers and forwards the raw
        # signed payload to /command/interaction).
        _code, result = command_interaction(headers, body)
        text = result.get("detail") or "実行できませんでした。"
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
    if payload.get("type") == 3 and str(
            data.get("custom_id") or "").startswith("extend-deadline:"):
        # Origin copy of the DM deadline-extend buttons
        # (production goes through the Worker, which defers and
        # forwards to /deadline/extend-interaction).
        _code, result = deadline_extend_interaction(headers, body)
        text = result.get("detail") or "期限を延ばせませんでした。"
        return 200, {"type": 4, "data": {"content": text,
                                         "flags": 64}}
    launch = (payload.get("type") == 3 and re.match(
        r"^launch-project-tracker(?::(\d+)"
        r"(?::(waiting|timeline|ticket:\d+(?::comment:\d+)?"
        r"|page:(?:team|mine|files|admin)"
        r"-(?:board|waiting|timeline|work|people|decisions))"
        r"(?::\d+)?)?)?$",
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
                reminders_mod.record_pressed_destination(
                    user.get("id"), launch.group(1), launch.group(2))
            except Exception:
                pass
        return 200, {"type": 12}
    return 200, {"type": 4, "data": {"content": "Project Tracker",
                                     "flags": 64}}

__all__ = ['COMMAND_NAMES', 'SETUP_COMMAND_NAME', '_ED_B', '_ED_D', '_ED_I', '_ED_L', '_ED_Q', '_command_options', '_ed_add', '_ed_decode_point', '_ed_mul', '_interaction_seen', '_interactions_log', '_setup_find_pinned', '_ticket_share_url', '_verify_signed_interaction', 'allowed_origins', 'command_interaction', 'cors_headers', 'deadline_extend_interaction', 'discord_interactions', 'extend_deadline', '_extended_end_date', 'ed25519_verify', 'maybe_auto_register', 'origin_allowed', 'run_setup', 'setup_interaction', 'setup_message_payload']
