"""Google Drive shared-drive files: list/upload, checkout locks,
read-only enforcement and external-unlock detection."""
from core import *
import drive_edit as drive_edit_mod
import reminders as reminders_mod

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
               or _bare_knowledge_base_url(circle) or "")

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

def _drive_root_name_ids(root, name):
    """IDs of files/folders called `name` sitting directly in
    the drive root, as seen by the service account."""
    code, data = _drive_request(
        "GET", "/drive/v3/files",
        {"q": f"'{root}' in parents and trashed = false",
         "supportsAllDrives": "true",
         "includeItemsFromAllDrives": "true",
         "corpora": "allDrives", "pageSize": "1000",
         "fields": "files(id,name)"})
    if code != 200 or not isinstance(data, dict):
        return []
    return [f["id"] for f in data.get("files") or []
            if f.get("name") == name and f.get("id")]

def _drive_delete_files(file_ids):
    """Best-effort removal of the ownership-verification file
    once proof succeeded, so it does not linger in the drive
    root. Permanent delete first, trash as fallback; any
    failure is ignored and never blocks the setting itself."""
    for file_id in file_ids:
        try:
            code, _ = _drive_request(
                "DELETE", f"/drive/v3/files/{file_id}",
                {"supportsAllDrives": "true"})
            if code not in (200, 204):
                _drive_request(
                    "PATCH", f"/drive/v3/files/{file_id}",
                    {"supportsAllDrives": "true"},
                    {"trashed": True})
        except Exception:
            pass

def set_drive_setting(circle, fields, actor=None):
    """Set / clear this server's shared drive and knowledge-base
    URL (admin only, checked by the route). Empty drive = unset:
    the file button stays visible but disabled. Empty URL =
    unset: the knowledge-base button is disabled likewise.

    Pointing at a NEW drive root requires proof the admin can
    write in that drive themselves: the service account is
    shared by every server, so knowing another team's drive ID
    must not be enough to operate on its files (2026-12-29
    security review). First save returns a one-time file name;
    the admin creates a file/folder with that name in the drive
    root (in Google Drive, as themselves) and saves again."""
    root = _parse_drive_root(fields.get("root_id"))
    if root is None:
        return 400, {"error": "invalid drive id",
                     "detail": "共有ドライブのIDか、Google DriveのフォルダURLを入れてください。"}
    url = str(fields.get("knowledge_base_url") or "").strip()
    if url and not re.match(r"https?://[^\s]+$", url):
        return 400, {"error": "invalid url",
                     "detail": "ナレッジベースのURLは http:// か https:// で始めてください。"}
    if root and root != drive_root_id(circle):
        pending_root = _setting(circle, "drive_verify_root") or ""
        pending_name = _setting(circle, "drive_verify_name") or ""
        try:
            pending_exp = int(_setting(circle, "drive_verify_exp")
                              or 0)
        except (TypeError, ValueError):
            pending_exp = 0
        if pending_root != root or not pending_name \
                or pending_exp < time.time():
            pending_name = ("project-tracker-verify-"
                            + secrets.token_hex(4) + ".txt")
            _set_setting(circle, "drive_verify_root", root, actor)
            _set_setting(circle, "drive_verify_name",
                         pending_name, actor)
            _set_setting(circle, "drive_verify_exp",
                         str(int(time.time()) + 3600), actor)
            return 409, {
                "error": "drive_verification_required",
                "verify_name": pending_name,
                "detail": "確認のため、この共有ドライブの直下に"
                          f"「{pending_name}」という名前のファイル"
                          "（空で構いません）を作成してから、"
                          "もう一度保存してください。確認が"
                          "終わったら、このファイルは自動で"
                          "削除されます。"}
        verify_ids = _drive_root_name_ids(root, pending_name)
        if not verify_ids:
            return 409, {
                "error": "drive_verification_required",
                "verify_name": pending_name,
                "detail": f"「{pending_name}」が共有ドライブの"
                          "直下に見つかりません。Google Driveで"
                          "作成してから、もう一度保存してください。"
                          "サービスアカウントを共有ドライブの"
                          "メンバー（コンテンツ管理者）に追加済みかも"
                          "確認してください。"}
        for key in ("drive_verify_root", "drive_verify_name",
                    "drive_verify_exp"):
            _set_setting(circle, key, "", actor)
        _drive_delete_files(verify_ids)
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
                 "md5Checksum,webViewLink,"
                 "capabilities(canEdit,canTrash,canRename)")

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
        ok, _detail = reminders_mod.send_dm(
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
    return drive_edit_mod._edit_sessions_locked(drop)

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
    r"|^http://(localhost|127\.0\.0\.1)(:\d+)?$")
_UPLOAD_ORIGINS = {APP_PUBLIC_URL} | {
    o.strip().rstrip("/") for o in
    os.environ.get("FRONTEND_ORIGINS", "").split(",") if o.strip()}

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
    if origin and (_UPLOAD_ORIGIN_RE.match(origin)
                   or origin.rstrip("/") in _UPLOAD_ORIGINS):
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
    drive_edit_mod._upload_sessions_save(upload_id, {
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

__all__ = ['LOCK_TTL', 'LOGO_MAX_BYTES', 'RELEASE_REASONS', 'UNLOCK_CHECK_EVERY', 'UNLOCK_GRACE', '_DRIVE_FIELDS', '_DRIVE_TOKEN', '_LOGO_TYPES', '_UPLOAD_ORIGINS', '_UPLOAD_ORIGIN_RE', '_UPLOAD_SESSION_TTL', '_acquire_lock', '_all_locks', '_apply_checkout_readonly', '_asn1_read', '_check_lock', '_drive_access_token', '_drive_ancestors', '_drive_get', '_drive_in_root', '_drive_readonly_states', '_drive_request', '_drive_set_readonly', '_drive_upload_body', '_env_json_map', '_external_breach', '_forced_release_notice', '_handle_external_unlock', '_lift_lock_readonly', '_lock_add_readonly', '_lock_block_obj', '_lock_clear_reflecting', '_lock_conflict', '_lock_key', '_lock_mark_reflecting', '_lock_mark_releasing', '_lock_public', '_lock_store_readonly', '_locks_locked', '_notify_forced_release', '_own_lock_covering', '_parse_drive_root', '_pending_lifts_locked', '_queue_pending_lift', '_readonly_reason', '_release_lock', '_release_reason_text', '_renew_lock', '_retry_pending_lifts', '_revoke_edit_sessions', '_rsa_sign_rs256', '_service_account', '_sweep_external_unlocks', 'drive_create_folder', 'drive_ensure_folder', 'drive_list', 'drive_move', 'drive_readonly_reapply', 'drive_rename', 'drive_replace', 'drive_root_id', 'drive_setting_payload', 'drive_trash', 'drive_upload', 'drive_upload_session', 'files_payload', 'knowledge_base_url', 'logo_bytes', 'logo_payload', 'set_drive_setting', 'set_logo']
