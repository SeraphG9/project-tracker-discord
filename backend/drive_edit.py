"""Drive preview conversion, chunk-relay upload, edit sessions."""
from core import *
import auth as auth_mod
import drive as drive_mod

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
                    < drive_mod._UPLOAD_SESSION_TTL}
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
    parent = parents[0] if parents else drive_mod.drive_root_id(circle)
    code, copied = drive_mod._drive_request(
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
        code, _obj = drive_mod._drive_request(
            "DELETE", f"/drive/v3/files/{copy_id}",
            {"supportsAllDrives": "true"})
        if code not in (200, 204):
            drive_mod._drive_request(
                "PATCH", f"/drive/v3/files/{copy_id}",
                {"supportsAllDrives": "true"}, {"trashed": True})

def _is_executable(name, mime):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext in EXECUTABLE_EXTS or (mime or "").lower() \
        in EXECUTABLE_MIMES

def _drive_download(file_id, export_mime=None):
    """(code, content_type, bytes) or (code, None, error dict)."""
    token = drive_mod._drive_access_token()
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
    ok, data = drive_mod._drive_in_root(circle, file_id)
    if not ok or file_id == drive_mod.drive_root_id(circle):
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
    ok, _data = drive_mod._drive_in_root(circle, file_id)
    if not ok or file_id == drive_mod.drive_root_id(circle):
        return 404, {"error": "file not found",
                     "detail": "そのファイルは共有ドライブ内に見つかりませんでした。"}
    token = auth_mod.sign_payload({"kind": "file-open", "circle": circle,
                          "file_id": file_id, "uid": str(actor or ""),
                          "exp": int(time.time()) + 300})
    base = auth_mod.redirect_uri().rsplit("/auth/callback", 1)[0]
    url = (base + "/api/files/open?circle="
           + quote(CIRCLE_IDS[circle]) + "&file_id=" + quote(file_id)
           + ("&download=1" if fields.get("download") else "")
           + "&token=" + quote(token))
    return 200, {"url": url}

def _drive_open_token_ok(circle, file_id, token):
    payload = auth_mod.verify_payload(token or "", "file-open")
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
                "fields": f"nextPageToken,files({drive_mod._DRIVE_FIELDS})"}
            if page_token:
                params["pageToken"] = page_token
            code, data = drive_mod._drive_request("GET", "/drive/v3/files", params)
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
                        "フォルダは、フォルダごとチェックアウトできません。"
                        "下のフォルダを選んでください。")
                if total > EDIT_FOLDER_MAX_BYTES:
                    raise ValueError(
                        "合計2GBを超えるフォルダは、フォルダごと"
                        "チェックアウトできません。下のフォルダを"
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
        ok, data = drive_mod._drive_in_root(circle, folder_id)
        if not ok or folder_id == drive_mod.drive_root_id(circle):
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
        ancestors = drive_mod._drive_ancestors(circle, data)
        lock, conflict, resumed = drive_mod._acquire_lock(
            circle, folder_id, "folder",
            str(data.get("name") or "folder"), actor,
            actor_name, ancestors)
        if conflict:
            return drive_mod._lock_block_obj(conflict, actor)
        if resumed:
            drive_mod._revoke_edit_sessions(circle, folder_id)
        # Drive-side read-only on every file under the folder
        # (folders themselves cannot be restricted). Setting it
        # bumps each file's version, so baselines move to the
        # post-restriction version.
        versions, ro_failed = drive_mod._apply_checkout_readonly(
            circle, lock, [f["id"] for f in files], actor_name)
        if files and not versions and not resumed:
            drive_mod._release_lock(circle, folder_id)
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
                     "lock": drive_mod._lock_public(
                         dict(lock, readonly_ids=list(versions)),
                         "self", actor)}
    file_id = str(fields.get("file_id") or "")
    ok, data = drive_mod._drive_in_root(circle, file_id)
    if not ok or file_id == drive_mod.drive_root_id(circle):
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
    ancestors = drive_mod._drive_ancestors(circle, data)
    lock, conflict, resumed = drive_mod._acquire_lock(
        circle, file_id, "file", name, actor, actor_name,
        ancestors)
    if conflict:
        return drive_mod._lock_block_obj(conflict, actor)
    if resumed:
        drive_mod._revoke_edit_sessions(circle, file_id)
    versions, ro_failed = drive_mod._apply_checkout_readonly(
        circle, lock, [file_id], actor_name)
    if ro_failed and not resumed:
        drive_mod._release_lock(circle, file_id)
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
                 "lock": drive_mod._lock_public(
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
                drive_mod._forced_release_notice(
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
    current = drive_mod._locks_locked(
        lambda locks: locks.get(
            drive_mod._lock_key(circle, entry["file_id"])))
    if current and str(current.get("uid")) == \
            str(entry.get("uid")):
        reason = drive_mod._handle_external_unlock(circle, current,
                                         force=True)
        if reason:
            return None, (401, {
                "error": "force released",
                "reason": reason,
                "detail": drive_mod._forced_release_notice(current,
                                                 reason)})
    lock = drive_mod._renew_lock(circle, entry["file_id"], entry.get("uid"))
    if lock:
        return lock, None
    lock, conflict, _resumed = drive_mod._acquire_lock(
        circle, entry["file_id"], entry.get("kind") or "file",
        entry.get("name") or "", entry.get("uid"),
        entry.get("owner_name"), entry.get("ancestors") or [])
    if conflict:
        return None, drive_mod._lock_block_obj(conflict, entry.get("uid"))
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
        drive_mod._apply_checkout_readonly(circle, lock, ids,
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
                 "lock": drive_mod._lock_public(lock, "self",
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
                     "frontend_url": os.environ.get(
                         "FRONTEND_URL",
                         "https://example.github.io/project-tracker/"),
                     "mime": entry["mime"], "size": total,
                     "folders": folders, "files": files,
                     "exp": entry["exp"],
                     "lock": drive_mod._lock_public(lock, "self",
                                          entry.get("uid"))}
    ok, data = drive_mod._drive_in_root(circle, entry["file_id"])
    if not ok:
        return 404, {"error": "file not found"}
    return 200, {"kind": "file",
                 "frontend_url": os.environ.get(
                     "FRONTEND_URL",
                     "https://example.github.io/project-tracker/"),
                 "name": data.get("name") or entry["name"],
                 "mime": data.get("mimeType") or entry["mime"],
                 "size": int(data.get("size") or 0),
                 "modifiedTime": data.get("modifiedTime"),
                 "version": data.get("version"),
                 "exp": entry["exp"],
                 "lock": drive_mod._lock_public(lock, "self",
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

def drive_edit_download_link(circle, token):
    """Signed download URL for the edit page inside the Discord
    Activity: the sandboxed Activity iframe silently drops
    blob-anchor downloads (no allow-downloads), so the file
    must be handed to the device browser through the SDK's
    openExternalLink, like drive_open_link does for the file
    list. The edit token itself never goes in the URL; this
    5-minute signature is bound to the session's one file."""
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    if entry.get("kind") == "folder":
        return 400, {"error": "folder",
                     "detail": "フォルダはZIPでダウンロードします。"}
    file_id = entry["file_id"]
    signed = auth_mod.sign_payload(
        {"kind": "file-open", "circle": circle,
         "file_id": file_id, "uid": str(entry.get("uid") or ""),
         "exp": int(time.time()) + 300})
    base = auth_mod.redirect_uri().rsplit("/auth/callback", 1)[0]
    url = (base + "/api/files/open?circle="
           + quote(CIRCLE_IDS[circle]) + "&file_id=" + quote(file_id)
           + "&download=1&token=" + quote(signed))
    return 200, {"url": url}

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
            return drive_mod.drive_upload_session(circle, {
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
            code, obj = drive_mod.drive_ensure_folder(circle, {
                "parent_id": parent, "path": segments[:-1]},
                entry.get("uid") or "")
            if code != 200:
                return code, obj
            parent = obj["folder_id"]
        return drive_mod.drive_upload_session(circle, {
            "mode": "upload", "parent_id": parent,
            "name": segments[-1],
            "mime_type": fields.get("mime_type")
                or "application/octet-stream",
            "size": fields.get("size") or 0},
            origin or "", entry.get("uid") or "")
    return drive_mod.drive_upload_session(circle, {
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
    return drive_mod.drive_ensure_folder(circle, {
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
        lock = drive_mod._locks_locked(
            lambda locks: locks.get(
                drive_mod._lock_key(circle, entry["file_id"])))
        if lock and str(lock.get("uid")) == str(entry.get("uid")):
            versions, failed = drive_mod._drive_set_readonly(
                [synced_id], True,
                drive_mod._readonly_reason(lock.get("owner_name")))
            if not failed:
                drive_mod._lock_add_readonly(circle, entry["file_id"],
                                   synced_id)
                drive_mod._lock_clear_reflecting(circle, entry["file_id"],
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
    lock = drive_mod._locks_locked(
        lambda locks: locks.get(
            drive_mod._lock_key(circle, entry["file_id"])))
    if lock and str(lock.get("uid")) == str(entry.get("uid")):
        # Check-in: lift the Drive read-only restriction first
        # (the final save was already reflected), then release.
        # If lifting fails, keep the session and lock so the
        # check-in can be retried instead of leaving the file
        # read-only with nobody holding it.
        drive_mod._lock_mark_releasing(circle, entry["file_id"])
        failed = drive_mod._lift_lock_readonly(lock)
        if failed:
            return 502, {"error": "readonly_lift_failed",
                         "detail": "Driveの読み取り専用を解除できませんでした。"
                                   "もう一度チェックインを試してください。"}
        drive_mod._release_lock(circle, entry["file_id"])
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
    lock = drive_mod._locks_locked(
        lambda locks: locks.get(drive_mod._lock_key(circle, file_id)))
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
    drive_mod._lock_mark_releasing(circle, file_id)
    failed = drive_mod._lift_lock_readonly(lock)
    if failed and not force:
        return 502, {"error": "readonly_lift_failed",
                     "detail": "Driveの読み取り専用を解除できませんでした。"
                               "もう一度チェックインを試してください。"}
    drive_mod._release_lock(circle, file_id)
    if force:
        notice = drive_mod._forced_release_notice(lock, "admin_force",
                                        actor_name)
        drive_mod._revoke_edit_sessions(circle, file_id,
                              reason="admin_force",
                              detail=notice)
        # Tell the owner why -- unless the admin released
        # their own checkout, which is their own action.
        if str(lock.get("uid") or "") != str(actor or ""):
            drive_mod._notify_forced_release(circle, lock, "admin_force",
                                   actor_name)
    else:
        drive_mod._revoke_edit_sessions(circle, file_id)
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

__all__ = ['DRIVE_EXPORTS', 'DRIVE_OPEN_MAX', 'DRIVE_PREVIEW_EXPORTS', 'EDIT_FOLDER_MAX_BYTES', 'EDIT_FOLDER_MAX_FILES', 'EDIT_SESSION_TTL', 'EXECUTABLE_EXTS', 'EXECUTABLE_MIMES', 'OFFICE_CONVERT_EXTS', 'OFFICE_CONVERT_MAX', 'OFFICE_CONVERT_MIMES', 'PREVIEW_CACHE_MAX_AGE', 'PREVIEW_CACHE_MAX_BYTES', '_drive_download', '_drive_open_token_ok', '_drive_tree', '_edit_rel_segments', '_edit_session', '_edit_session_or_401', '_edit_sessions_locked', '_edit_token_key', '_ensure_session_lock', '_is_executable', '_office_convert_target', '_office_preview_pdf', '_preview_cache_dir', '_preview_cache_prune', '_upload_sessions_drop', '_upload_sessions_get', '_upload_sessions_locked', '_upload_sessions_path', '_upload_sessions_save', 'drive_edit_download', 'drive_edit_download_link', 'drive_edit_end', 'drive_edit_ensure_folder', 'drive_edit_info', 'drive_edit_link', 'drive_edit_status', 'drive_edit_synced', 'drive_edit_upload_session', 'drive_lock_release', 'drive_open', 'drive_open_link', 'drive_upload_chunk']
