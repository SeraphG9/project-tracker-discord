"""Team discussion: Discord forum threads as topics, waiting items."""
from core import *
import core
import bnder as bnder_mod
import members as members_mod

def _discord_bot_get(path):
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        return 0, None
    req = urllib.request.Request(
        DISCORD_API + path,
        headers={"Authorization": "Bot " + token,
                 "User-Agent": USER_AGENT})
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
               "User-Agent": USER_AGENT}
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
        if any(x in name for x in members_mod.DISCUSSION_EXCLUDE_PARENTS):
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
    if not core.DEFER_REFRESH and os.environ.get(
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

def _invite_ids(fields, key, cap=50):
    out = []
    for value in fields.get(key) or []:
        value = str(value or "").strip()
        if value.isdigit() and value not in out:
            out.append(value)
        if len(out) >= cap:
            break
    return out

def _role_member_ids(circle, role_ids):
    """Known holders of the given roles, from the discord_members
    cache. The bot has no Server Members intent, so the full
    guild roster cannot be listed (403, verified 2026-12-28);
    the cache carries everyone the app has seen (logins, past
    fetches). Role mentions in the starter message cover the
    rest: they are notified and can join, they just are not
    added as thread members automatically."""
    if not role_ids:
        return []
    wanted = set(role_ids)
    con = db(circle)
    out = []
    for row in rows(con, "SELECT member_id,roles FROM discord_members"):
        try:
            roles = {str(r) for r in json.loads(row.get("roles") or "[]")}
        except ValueError:
            roles = set()
        if roles & wanted and str(row["member_id"]) not in out:
            out.append(str(row["member_id"]))
    return out

def discussion_create(circle, fields, actor_name=None, actor_id=None):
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
    # Invitees (2026-12-30): people and roles named at creation
    # become thread members from the start. Discord has no
    # "add a role to a thread" call, so a role expands to its
    # known holders (see _role_member_ids) and is also mentioned
    # in the starter message. The creator is added too: the bot
    # starts the thread, so without this the person who asked
    # for the topic is not a member of it.
    invite_users = _invite_ids(fields, "invite_user_ids")
    invite_roles = [r for r in _invite_ids(fields, "invite_role_ids")
                    if r != CIRCLE_IDS[circle]]
    content = description
    mentions = [f"<@{uid}>" for uid in invite_users] \
        + [f"<@&{rid}>" for rid in invite_roles]
    if mentions:
        content += "\n\n招待: " + " ".join(mentions)
    if actor_name:
        content = (content + "\n\n" if content else "") \
            + f"— {actor_name}（Project Trackerから作成）"
    allowed_mentions = {"users": invite_users,
                        "roles": invite_roles} if mentions else None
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
        if allowed_mentions:
            message["allowed_mentions"] = allowed_mentions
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
        if allowed_mentions:
            starter["allowed_mentions"] = allowed_mentions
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
    # Add invitees (and the creator) as thread members. A
    # failure here does not undo the topic; it is counted and
    # reported so the creator knows who still needs inviting.
    own = os.environ.get("DISCORD_CLIENT_ID", "").strip()
    member_ids = []
    for uid in ([str(actor_id)] if actor_id else []) + invite_users \
            + _role_member_ids(circle, invite_roles):
        if uid.isdigit() and uid != own and uid not in member_ids:
            member_ids.append(uid)
    added, failed = 0, 0
    for uid in member_ids[:100]:
        code, _ = _discord_bot_request(
            "PUT", f"/channels/{tid}/thread-members/{uid}")
        if code in (200, 201, 204):
            added += 1
        else:
            failed += 1
    guild = CIRCLE_IDS[circle]
    return 201, {"ok": True, "thread_id": tid,
                 "url": f"https://discord.com/channels/{guild}/{tid}",
                 "invited": added, "invite_failed": failed}

_TOPIC_SIGNATURE = re.compile(
    r"\n\n— .*（(?:project-tracker|Project Tracker)から作成）$")
_TOPIC_INVITE_LINE = re.compile(
    r"\n\n招待: (?:<@!?\d+>|<@&\d+>)(?: (?:<@!?\d+>|<@&\d+>))*")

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
    invite = _TOPIC_INVITE_LINE.search(content)
    invite_line = invite.group(0) if invite else ""
    current_description = _TOPIC_INVITE_LINE.sub(
        "", content[:sig.start()] if sig else content)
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
        payload = {"content": description + invite_line + signature}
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
    # the negative cache; core.DEFER_REFRESH serves the cache as-is.
    if fresh or core.DEFER_REFRESH or _attempt_recent(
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
               for x in members_mod.DISCUSSION_EXCLUDE_PARENTS):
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
        if any(x in parent_name for x in members_mod.DISCUSSION_EXCLUDE_PARENTS):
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
        desc = _TOPIC_INVITE_LINE.sub("", _TOPIC_SIGNATURE.sub(
            "", starter.get("content") or ""))[:4000]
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
    if not core.DEFER_REFRESH and time.time() - cached_at >= 3600:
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
    role_id, explicitly_set = members_mod.member_role_setting(circle)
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
    if not core.DEFER_REFRESH and (time.time() - cached_at >= 3600 or (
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
    if not core.DEFER_REFRESH and time.time() - cached_at >= 3600:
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
    if core.DEFER_REFRESH:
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
    for m in members_mod.discord_guild_members(circle):
        names[str(m["member_id"])] = m["name"]
    for m in members_mod.discord_guild_members(circle):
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
    if include_members and not members_mod.discord_guild_members(circle):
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
                key = members_mod._member_key(e)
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
    discord = members_mod.discord_guild_members(circle)
    if discord:
        for m in discord:
            _add(m["name"], m.get("username"), m["member_id"])
    else:
        # Bnder's list is this guild's own members; still scoped
        # to this circle, unlike the app-known union.
        for m in members_mod.bnder_members(circle):
            _add(m["name"], m.get("username"), m["member_id"])
    bots = members_mod.bot_member_ids(circle, list(people))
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
        users = {str(k): v for k, v in bnder_mod._member_name_by_id(circle).items()}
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
             "state": d["state"] if d["state"] in members_mod.DISCUSSION_STATES else "open",
             "description": d.get("description") or "",
             "image_url": d.get("image_url") or "",
             "url": f"https://discord.com/channels/{guild}/{d['thread_id']}"}
            for d in items]

def discussion_set_state(circle, thread_id, fields):
    state = str(fields.get("state") or "")
    if state not in members_mod.DISCUSSION_STATES:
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
    clean = bnder_mod._norm_title(text)
    return {clean[i:i+2] for i in range(len(clean) - 1)}

def _title_match(a, b):
    """Does ticket title b correspond to pending-request title a?
    Exact/containment after normalization, or strong bigram overlap.
    Deliberately conservative: a wrong auto-complete hides real work."""
    na, nb = bnder_mod._norm_title(a), bnder_mod._norm_title(b)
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

# --- Server invite link (header, 2026-12-30) -------------------
# Shown next to the reload button so a member can copy it --
# rejoining with a subaccount, or inviting someone, without
# hunting through Discord's own UI. The bot creates the invite
# itself: 7-day expiry, unlimited uses, refreshed automatically
# before it lapses (the old code is deleted, so the previous
# link stops working). Creating invites needs the bot to hold
# Create Instant Invite in some channel; where it does not, an
# admin can paste a link by hand in 管理者設定 as a fallback
# (that one is not refreshed). Refresh happens on the
# background refresh behind the first paint, never on the fast
# dashboard, and failed attempts are retried at most every
# five minutes -- short enough that granting the bot the
# Create Instant Invite permission takes effect on a near
# reopen instead of an hour later (2026-12-30: the first
# attempt ran before the permission was granted, and the
# hourly guard then hid the link despite the grant).
INVITE_MAX_AGE = 7 * 24 * 3600
INVITE_REFRESH_MARGIN = 24 * 3600
INVITE_RETRY_SECONDS = 300

def _invite_cached(circle):
    raw = _setting(circle, "invite_auto")
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if data.get("code") and int(data.get("expires_at") or 0):
            return data
    except (ValueError, TypeError, AttributeError):
        pass
    return None

def _invite_manual(circle):
    return (_setting(circle, "invite_url_manual") or "").strip()

def invite_url(circle):
    """Current invite URL for the header, or "" when none.
    Cache/manual only -- never a Discord fetch, so the fast
    dashboard stays fast. An expired auto invite is not shown;
    the background refresh replaces it."""
    cached = _invite_cached(circle)
    if cached and int(cached["expires_at"]) > time.time():
        return "https://discord.gg/" + str(cached["code"])
    return _invite_manual(circle)

def _invite_channel_candidates(circle):
    out = []
    row = _registry_row(CIRCLE_IDS[circle]) or {}
    setup = str(row.get("setup_channel_id") or "")
    if setup.isdigit():
        out.append(setup)
    code, channels = _discord_bot_get(
        f"/guilds/{CIRCLE_IDS[circle]}/channels")
    if code == 200 and isinstance(channels, list):
        text = [c for c in channels if isinstance(c, dict)
                and c.get("type") == 0 and c.get("id")]
        text.sort(key=lambda c: int(c.get("position") or 0))
        for c in text:
            if str(c["id"]) not in out:
                out.append(str(c["id"]))
    return out[:6]

def refresh_invite(circle):
    """Create/refresh the 7-day invite when it is missing or
    within a day of expiring. Returns the current URL."""
    now = int(time.time())
    cached = _invite_cached(circle)
    if cached and int(cached["expires_at"]) - now \
            > INVITE_REFRESH_MARGIN:
        return invite_url(circle)
    try:
        last = int(_setting(circle, "invite_attempt_at") or 0)
    except (TypeError, ValueError):
        last = 0
    if now - last < INVITE_RETRY_SECONDS:
        return invite_url(circle)
    _set_setting(circle, "invite_attempt_at", str(now))
    for channel_id in _invite_channel_candidates(circle):
        code, data = _discord_bot_post(
            f"/channels/{channel_id}/invites",
            {"max_age": INVITE_MAX_AGE, "max_uses": 0,
             "unique": True})
        if code in (200, 201) and isinstance(data, dict) \
                and data.get("code"):
            if cached and cached.get("code") != data["code"]:
                # The previous link stops working at refresh.
                _discord_bot_request(
                    "DELETE", f"/invites/{cached['code']}")
            _set_setting(circle, "invite_auto", json.dumps({
                "code": str(data["code"]),
                "channel_id": channel_id,
                "expires_at": now + INVITE_MAX_AGE}))
            return "https://discord.gg/" + str(data["code"])
    return invite_url(circle)

def invite_setting_payload(circle):
    cached = _invite_cached(circle)
    return {"manual_url": _invite_manual(circle),
            "auto_url": ("https://discord.gg/" + str(cached["code"])
                         if cached and int(cached["expires_at"])
                         > time.time() else ""),
            "auto_expires_at": (int(cached["expires_at"])
                                if cached else None)}

def set_invite_url(circle, fields, actor=None):
    """Admin fallback link, used only while the bot cannot
    create invites itself. Empty clears it."""
    url = str(fields.get("invite_url") or "").strip()
    if url and not re.match(
            r"https://(discord\.gg|discord\.com/invite)/"
            r"[A-Za-z0-9-]+$", url):
        return 400, {"error": "invalid invite url",
                     "detail": "招待リンクは https://discord.gg/… "
                               "の形で入れてください。"}
    _set_setting(circle, "invite_url_manual", url, actor)
    # Let the next background refresh retry auto-creation at
    # once instead of waiting out the retry guard.
    _set_setting(circle, "invite_attempt_at", "0")
    return 200, {"ok": True,
                 "invite_setting": invite_setting_payload(circle),
                 "invite_url": invite_url(circle)}


__all__ = ['DM_AUTO_MAX_ATTEMPTS', 'DM_MANUAL_GUARD_SECONDS', 'DM_OVERDUE_EVERY_DAYS', 'DM_OVERDUE_MAX_DAYS', 'DM_PENDING_AFTER_DAYS', 'DM_PENDING_EVERY_DAYS', 'DM_REMINDER_NO_WAITING', 'WAITING_STATES', '_TOPIC_SIGNATURE', '_bigrams', '_discord_bot_get', '_discord_bot_post', '_discord_bot_request', '_discord_create_detail', '_fetch_person_member_rows', '_fold_identity_into_primary', '_identity_candidates', '_person_is_server_admin', '_role_holders', '_thread_starter', '_thread_starter_message', '_title_match', '_topic_image_file', 'discussion_create', 'discussion_forum_id', 'discussion_forum_payload', 'discussion_forum_tag_info', 'discussion_forums', 'discussion_parent_channel', 'discussion_payload', 'discussion_set_state', 'discussion_update', 'guild_owner_id', 'guild_role_list', 'guild_role_names', 'identity_payload', 'invite_setting_payload', 'invite_url', 'refresh_invite', 'set_invite_url', 'import_roles_as_sections', 'member_role_payload', 'mention_names', 'reconcile_waiting', 'refresh_discussion_threads', 'role_import_payload', 'set_discussion_forum', 'set_identity_link', 'set_member_role_setting', 'waiting_complete']
