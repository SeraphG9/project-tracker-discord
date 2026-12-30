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
            _drop_active_deltas(circle, file_id=folder_id)
            _drop_delta_cache(circle, file_id=folder_id)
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
        _drop_active_deltas(circle, file_id=file_id)
        _drop_delta_cache(circle, file_id=file_id)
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
    if synced_id and fields.get("version"):
        _delta_mark_final(circle, synced_id, fields["version"])
    return 200, {"ok": True}

# --- Delta reflection (2026-12-30) ---
# Reflecting a save used to re-upload the whole file every
# time. The Drive API has no partial-content update (a
# resumable upload replaces the whole content), so the delta
# is between the device and this server only: the edit page
# hashes fixed-size blocks of the last reflected content
# (baseline) and of the new save, sends only the changed
# blocks, and this server downloads the current Drive
# content, reassembles the new content, verifies it, and
# uploads it whole to Drive. The device uplink -- the slow
# leg -- carries only the difference; the server<->Drive
# legs stay whole-file, on datacenter links.
#
# Conflict handling is the point of the design. A delta is
# only valid against one exact baseline, so:
# - the Drive version must still be the checkout/last-sync
#   version at begin, before download, and again before the
#   final upload; a mismatch is a 409 conflict and nothing
#   is applied (the page offers the existing explicit
#   overwrite, which is a full upload);
# - the downloaded baseline must hash to the client's
#   baseline root; if the version matched but the content
#   did not, the client's baseline was wrong (e.g. a file
#   edited before it was dropped), which is reported as
#   delta_base_mismatch and the page falls back to a full
#   upload instead of prompting;
# - the reassembled content must hash to the client's new
#   root before anything is uploaded;
# - Drive read-only stays on during download/assembly and
#   is lifted only for the final upload, like a full
#   reflection, so the unprotected window does not grow;
# - a completed delta is remembered (24h) so a retry after
#   a lost response is recognised as already applied
#   instead of looking like someone else's change;
# - partial literal uploads and step calls are idempotent
#   (same-offset resend, status query after an uncertain
#   upload chunk), and an abandoned delta never touches
#   Drive: temp files are swept after a day.
# Each step call does one bounded unit (download, assemble,
# or one 8MB upload chunk) so no CGI request has to move a
# whole large file in both directions at once.
# The page scales the block size with the file (about 64
# blocks, at most 256KB) so files of any size diff; the
# block-count cap keeps a tiny block size on a huge file
# from turning into an unbounded manifest.
DELTA_BLOCK_MIN = 1
DELTA_BLOCK_MAX = 1024 * 1024
DELTA_MAX_BLOCKS = 4096
DELTA_MAX_ACTIVE = 4
DELTA_TTL = 24 * 3600
DELTA_UPLOAD_CHUNK = 8 * 1024 * 1024
DELTA_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
DELTA_ROOT_RE = re.compile(r"^[0-9a-f]{64}$")

def _delta_sessions_locked(fn):
    import fcntl
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, "delta_sessions.json")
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
                    and now - int(v.get("created") or 0) < DELTA_TTL}
        result = fn(sessions)
        data = json.dumps(sessions).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, data)
        os.ftruncate(fd, len(data))
        return result
    finally:
        os.close(fd)

def _delta_dir(delta_id):
    if not DELTA_ID_RE.match(str(delta_id or "")):
        return None
    return os.path.join(DATA, "delta", delta_id)

def _delta_cleanup(delta_id):
    import shutil
    path = _delta_dir(delta_id)
    if path:
        shutil.rmtree(path, ignore_errors=True)

def _delta_get(delta_id):
    return _delta_sessions_locked(
        lambda s: dict(s[delta_id]) if delta_id in s else None)

def _delta_update(delta_id, **kw):
    def fn(sessions):
        rec = sessions.get(delta_id)
        if not rec:
            return None
        rec.update(kw)
        return dict(rec)
    return _delta_sessions_locked(fn)

def _delta_block_len(size, block, index):
    start = index * block
    if start >= size:
        return 0
    return min(block, size - start)

def _delta_block_count(size, block):
    return (size + block - 1) // block if size > 0 else 0

def _delta_root(size, block, block_hashes):
    """Root hash over per-block SHA-256 digests; the edit
    page computes the same value, so neither side needs a
    whole-file digest in memory."""
    h = hashlib.sha256()
    h.update(f"{size}:{block}:".encode())
    for digest in block_hashes:
        h.update(digest if isinstance(digest, bytes)
                 else bytes.fromhex(digest))
    return h.hexdigest()

def _delta_literal_bytes(base_size, new_size, block, changed):
    return sum(_delta_block_len(new_size, block, i)
               for i in changed)

def _delta_assemble(base_path, literal_path, out_path, rec):
    """Write the new content from baseline + changed blocks.
    Returns the new root hash, or None on any inconsistency
    (short reads, leftover literals)."""
    block = int(rec["block_size"])
    changed = set(rec["changed"])
    hashes = []
    md5 = hashlib.md5()
    literal_left = int(rec["literal_bytes"])
    try:
        with open(base_path, "rb") as base, \
                open(literal_path, "rb") as literal, \
                open(out_path, "wb") as out:
            for i in range(_delta_block_count(
                    int(rec["new_size"]), block)):
                length = _delta_block_len(
                    int(rec["new_size"]), block, i)
                if i in changed:
                    data = literal.read(length)
                    literal_left -= len(data)
                else:
                    base.seek(i * block)
                    data = base.read(length)
                if len(data) != length:
                    return None
                hashes.append(hashlib.sha256(data).digest())
                md5.update(data)
                out.write(data)
            if literal_left != 0 or literal.read(1):
                return None
    except OSError:
        return None, None
    return _delta_root(int(rec["new_size"]), block, hashes), \
        md5.hexdigest()

def _delta_target(entry, fields):
    """(file_id, path, expected_version, expected_modified)
    for a delta against this edit session, or None when the
    target is not part of the session (new folder files have
    no baseline and always upload whole)."""
    if entry.get("kind") == "folder":
        file_id = str(fields.get("file_id") or "")
        base = (entry.get("files") or {}).get(file_id)
        if not file_id or base is None:
            return None
        return (file_id, str(fields.get("path") or base.get("path") or ""),
                base.get("expected_version") or "",
                base.get("expected_modified") or "")
    return (entry["file_id"], "",
            entry.get("expected_version") or "",
            entry.get("expected_modified") or "")

def _delta_conflicts(current, expected_version, expected_modified):
    if expected_version:
        return str(current.get("version") or "") != expected_version
    if expected_modified:
        return str(current.get("modifiedTime") or "") \
            != expected_modified
    return False

def _delta_public(rec):
    obj = {"delta_id": rec["delta_id"], "phase": rec["phase"],
           "received": int(rec.get("received") or 0),
           "literal_bytes": int(rec.get("literal_bytes") or 0),
           "upload_offset": int(rec.get("upload_offset") or 0),
           "new_size": int(rec.get("new_size") or 0),
           "chunk_size": 4 * 1024 * 1024,
           "done": rec["phase"] == "done"}
    if rec["phase"] == "done":
        obj["file"] = rec.get("result") or {}
        obj["no_upload"] = bool(rec.get("no_upload"))
    return obj

def _delta_reapply_readonly(circle, entry, file_id):
    """Put Drive read-only back after a delta that lifted it
    but will not land, so the checkout stays protected."""
    lock = drive_mod._locks_locked(
        lambda locks: locks.get(
            drive_mod._lock_key(circle, entry["file_id"])))
    if lock and str(lock.get("uid")) == str(entry.get("uid")):
        _versions, failed = drive_mod._drive_set_readonly(
            [file_id], True,
            drive_mod._readonly_reason(lock.get("owner_name")))
        if not failed:
            drive_mod._lock_add_readonly(
                circle, entry["file_id"], file_id)
            drive_mod._lock_clear_reflecting(
                circle, entry["file_id"], file_id)

def _delta_fail(circle, entry, rec, code, error, detail):
    if rec.get("lifted") and rec["phase"] != "done":
        _delta_reapply_readonly(circle, entry, rec["file_id"])
    _delta_update(rec["delta_id"], phase="failed",
                  upload_url="", lifted=False)
    _delta_cleanup(rec["delta_id"])
    return code, {"error": error, "detail": detail}

def _drop_active_deltas(circle, file_id=None, token_key=None):
    def fn(sessions):
        dropped = []
        for delta_id, rec in list(sessions.items()):
            if rec.get("phase") in ("done", "failed"):
                continue
            if rec.get("circle") != circle:
                continue
            if file_id and rec.get("file_id") != file_id \
                    and rec.get("target_id") != file_id:
                continue
            if token_key and rec.get("token_key") != token_key:
                continue
            dropped.append(delta_id)
            del sessions[delta_id]
        return dropped
    for delta_id in _delta_sessions_locked(fn):
        _delta_cleanup(delta_id)

def _delta_mark_final(circle, file_id, version):
    if not version:
        return
    def fn(sessions):
        for rec in sessions.values():
            if rec.get("circle") == circle \
                    and rec.get("file_id") == file_id \
                    and rec.get("phase") == "done":
                rec["final_version"] = str(version)
    _delta_sessions_locked(fn)


def _delta_cache_path(delta_id):
    return os.path.join(DATA, "delta-cache", delta_id)

def _drop_delta_cache(circle, file_id=None, token_key=None):
    """Delete retained baseline copies (check-in, release,
    resume): the copy only lives while the same checkout
    keeps saving."""
    def fn(sessions):
        paths = []
        for rec in sessions.values():
            if rec.get("circle") != circle or not rec.get("cache_path"):
                continue
            if file_id and rec.get("file_id") != file_id \
                    and rec.get("target_id") != file_id:
                continue
            if token_key and rec.get("token_key") != token_key:
                continue
            paths.append(rec["cache_path"])
            rec["cache_path"] = ""
        return paths
    for path in _delta_sessions_locked(fn):
        try:
            os.remove(path)
        except OSError:
            pass

def _delta_sweep():
    """Drop abandoned active deltas (2h) and orphan temp dirs
    (1h) so a closed edit page cannot hold the active cap or
    disk space; done records stay for retry recognition."""
    now = int(time.time())
    def fn(sessions):
        dropped = []
        for delta_id, rec in list(sessions.items()):
            if rec.get("phase") not in ("done", "failed") \
                    and now - int(rec.get("created") or 0) > 2 * 3600:
                dropped.append(delta_id)
                del sessions[delta_id]
        return dropped, set(sessions)
    dropped, live = _delta_sessions_locked(fn)
    for delta_id in dropped:
        _delta_cleanup(delta_id)
    def expire_cache(sessions):
        paths = []
        for rec in sessions.values():
            if rec.get("cache_path") and now - int(
                    rec.get("finished_at") or 0) > 2 * 3600:
                paths.append(rec["cache_path"])
                rec["cache_path"] = ""
        return paths
    for path in _delta_sessions_locked(expire_cache):
        try:
            os.remove(path)
        except OSError:
            pass
    base = os.path.join(DATA, "delta")
    try:
        for name in os.listdir(base):
            if name in live:
                continue
            path = os.path.join(base, name)
            try:
                if now - os.stat(path).st_mtime > 3600:
                    _delta_cleanup(name)
            except OSError:
                pass
    except OSError:
        pass

def drive_edit_delta_begin(circle, token, fields):
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    _lock, blocked = _ensure_session_lock(circle, entry)
    if blocked:
        return blocked
    _delta_sweep()
    target = _delta_target(entry, fields)
    if not target:
        return 404, {"error": "delta_no_baseline",
                     "detail": "差分の基準がありません。全体を送信します。"}
    file_id, path, expected_version, expected_modified = target
    try:
        block = int(fields.get("block_size") or 0)
        base_size = int(fields.get("base_size") or 0)
        new_size = int(fields.get("new_size") or 0)
        literal_bytes = int(fields.get("literal_bytes") or 0)
        changed = [int(i) for i in (fields.get("changed") or [])]
    except (TypeError, ValueError):
        return 400, {"error": "delta_invalid"}
    base_root = str(fields.get("base_root") or "")
    new_root = str(fields.get("new_root") or "")
    if not (DELTA_BLOCK_MIN <= block <= DELTA_BLOCK_MAX) \
            or not (0 <= base_size <= DRIVE_OPEN_MAX) \
            or not (0 <= new_size <= DRIVE_OPEN_MAX) \
            or _delta_block_count(base_size, block) \
                > DELTA_MAX_BLOCKS \
            or _delta_block_count(new_size, block) \
                > DELTA_MAX_BLOCKS \
            or len(changed) > DELTA_MAX_BLOCKS \
            or not DELTA_ROOT_RE.match(base_root) \
            or not DELTA_ROOT_RE.match(new_root) \
            or changed != sorted(set(changed)) \
            or any(i < 0 or i >= _delta_block_count(new_size, block)
                   for i in changed) \
            or literal_bytes != _delta_literal_bytes(
                base_size, new_size, block, changed) \
            or any(i not in changed and (
                i >= _delta_block_count(base_size, block)
                or _delta_block_len(new_size, block, i)
                != _delta_block_len(base_size, block, i))
                for i in range(_delta_block_count(new_size, block))):
        return 400, {"error": "delta_invalid",
                     "detail": "差分の内容が正しくありません。全体を送信します。"}
    ok, current = drive_mod._drive_in_root(circle, file_id)
    if not ok or file_id == drive_mod.drive_root_id(circle):
        return 404, {"error": "file not found"}
    blocked = drive_mod._check_lock(
        circle, file_id, current, entry.get("uid"), allow_own=True)
    if blocked:
        return blocked
    records = _delta_sessions_locked(
        lambda s: [(k, dict(v)) for k, v in s.items()])
    # A retry after a lost response: this exact delta already
    # landed and Drive still holds its result, so it is not a
    # conflict with someone else's change.
    for _rid, rec in records:
        if rec.get("phase") == "done" \
                and rec.get("circle") == circle \
                and rec.get("file_id") == file_id \
                and rec.get("base_root") == base_root \
                and rec.get("new_root") == new_root \
                and str(current.get("version") or "") in (
                    str(rec.get("result_version") or ""),
                    str(rec.get("final_version") or "")):
            return 200, {"already_applied": True, "done": True,
                         "file": rec.get("result") or {},
                         "no_upload": bool(rec.get("no_upload"))}
    if _delta_conflicts(current, expected_version, expected_modified):
        return 409, {"error": "drive_changed",
                     "detail": "Drive側のファイルが、端末に書き出した後で"
                               "変更されています。上書きしてよいか確認してください。",
                     "modifiedTime": current.get("modifiedTime"),
                     "version": current.get("version")}
    try:
        current_size = int(current.get("size") or 0)
    except (TypeError, ValueError):
        current_size = -1
    if current_size != base_size:
        # The version still matches the checkout, so Drive
        # holds what was checked out and the device baseline
        # is the wrong one: fall back to a whole upload.
        if expected_version or expected_modified:
            return 409, {"error": "delta_base_mismatch",
                         "detail": "端末側の基準がDriveの内容と一致しません。"
                                   "全体を送信します。"}
        return 409, {"error": "drive_changed",
                     "detail": "Drive側のファイルが変更されています。"
                               "上書きしてよいか確認してください。"}
    token_key = _edit_token_key(token)
    cached_base, cached_md5 = "", ""
    for _rid, rec in records:
        if rec.get("phase") == "done" \
                and rec.get("circle") == circle \
                and rec.get("file_id") == file_id \
                and rec.get("uid") == str(entry.get("uid") or "") \
                and rec.get("new_root") == base_root \
                and rec.get("cache_path") \
                and os.path.exists(rec["cache_path"]):
            cached_base = rec["cache_path"]
            cached_md5 = rec.get("new_md5") or ""
    active = [rec for _rid, rec in records
              if rec.get("phase") not in ("done", "failed")]
    for rec in active:
        if rec.get("token_key") == token_key \
                and rec.get("file_id") == file_id:
            if rec.get("base_root") == base_root \
                    and rec.get("new_root") == new_root:
                return 200, _delta_public(rec)
            return 409, {"error": "delta_in_progress",
                         "detail": "別の差分を反映中です。"}
    if len(active) >= DELTA_MAX_ACTIVE:
        return 503, {"error": "delta_busy",
                     "detail": "差分反映が混み合っています。全体を送信します。"}
    delta_id = secrets.token_urlsafe(24)
    os.makedirs(_delta_dir(delta_id), exist_ok=True)
    with open(os.path.join(_delta_dir(delta_id), "literals"),
              "wb") as f:
        pass
    rec = {"delta_id": delta_id, "circle": circle,
           "token_key": token_key, "uid": str(entry.get("uid") or ""),
           "target_id": entry["file_id"], "file_id": file_id,
           "path": path,
           "mime": str(fields.get("mime_type") or entry.get("mime")
                       or "application/octet-stream"),
           "block_size": block, "base_size": base_size,
           "base_root": base_root, "new_size": new_size,
           "new_root": new_root, "changed": changed,
           "literal_bytes": literal_bytes, "received": 0,
           "expected_version": expected_version,
           "expected_modified": expected_modified,
           "cached_base": cached_base, "base_md5": cached_md5,
           "phase": "receiving" if literal_bytes else "ready",
           "upload_offset": 0, "created": int(time.time())}
    _delta_sessions_locked(
        lambda s: s.__setitem__(delta_id, rec))
    return 200, _delta_public(rec)

def _delta_record_for(circle, token, delta_id):
    rec = _delta_get(delta_id) if delta_id else None
    if not rec or rec.get("circle") != circle \
            or rec.get("token_key") != _edit_token_key(token):
        return None
    return rec

def drive_edit_delta_chunk(circle, token, query, body):
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    delta_id = (query.get("delta_id") or [""])[0]
    rec = _delta_record_for(circle, token, delta_id)
    if not rec:
        return 404, {"error": "delta_not_found",
                     "detail": "差分セッションが見つかりません。全体を送信します。"}
    if rec["phase"] not in ("receiving", "ready"):
        return 409, {"error": "delta_in_progress",
                     "detail": "差分を反映中です。"}
    try:
        offset = int((query.get("offset") or ["0"])[0])
    except ValueError:
        offset = -1
    received = int(rec.get("received") or 0)
    literal_bytes = int(rec["literal_bytes"])
    if offset < 0 or offset > literal_bytes \
            or offset + len(body) > literal_bytes or not body:
        return 400, {"error": "delta_invalid",
                     "received": received}
    path = os.path.join(_delta_dir(delta_id), "literals")
    if offset < received:
        # Idempotent resend after a lost response: accept
        # only byte-identical overlap, never splice two
        # different deltas together.
        try:
            with open(path, "rb") as f:
                f.seek(offset)
                stored = f.read(len(body))
        except OSError:
            stored = b""
        if stored != body:
            return 409, {"error": "delta_chunk_conflict",
                         "detail": "差分の送信内容が食い違っています。"
                                   "全体を送信します。",
                         "received": received}
        return 200, {"received": received,
                     "done": received >= literal_bytes}
    if offset > received:
        return 400, {"error": "delta_invalid",
                     "received": received}
    try:
        with open(path, "r+b") as f:
            f.seek(offset)
            f.write(body)
    except OSError as e:
        return 502, {"error": "delta_failed", "detail": str(e)[:300]}
    received += len(body)
    rec = _delta_update(
        delta_id, received=received,
        phase="ready" if received >= literal_bytes else "receiving")
    return 200, {"received": received,
                 "done": received >= literal_bytes}

def _delta_download_baseline(rec):
    """Stream the current Drive content to the temp dir,
    hashing per block. Returns (size, root, md5) or
    (None, error_code, detail)."""
    token = drive_mod._drive_access_token()
    if not token:
        return None, "drive_not_configured", \
            "共有ドライブ連携のサービスアカウントが未設定です。"
    url = ("https://www.googleapis.com/drive/v3/files/"
           f"{rec['file_id']}?"
           + urlencode({"alt": "media", "supportsAllDrives": "true"}))
    req = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + token})
    block = int(rec["block_size"])
    hashes, buf, size = [], bytearray(), 0
    md5 = hashlib.md5()
    path = os.path.join(_delta_dir(rec["delta_id"]), "base")
    try:
        with urllib.request.urlopen(req, timeout=120) as r, \
                open(path, "wb") as out:
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > DRIVE_OPEN_MAX:
                    return None, "delta_too_large", \
                        "ファイルが大きすぎます。全体を送信します。"
                md5.update(chunk)
                out.write(chunk)
                buf += chunk
                while len(buf) >= block:
                    hashes.append(
                        hashlib.sha256(bytes(buf[:block])).digest())
                    del buf[:block]
    except Exception as e:
        return None, "delta_download_failed", str(e)[:300]
    if buf:
        hashes.append(hashlib.sha256(bytes(buf)).digest())
    return size, _delta_root(size, block, hashes), md5.hexdigest()

def _delta_put_chunk(rec, data, offset):
    """One PUT to the Google resumable session.
    Returns (status, range_header, payload)."""
    size = int(rec["new_size"])
    end = offset + len(data)
    req = urllib.request.Request(
        rec["upload_url"], data=data, method="PUT",
        headers={"Content-Range": f"bytes {offset}-{end - 1}/{size}",
                 "Content-Length": str(len(data)),
                 "Content-Type": rec.get("mime")
                 or "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.headers.get("Range") or "", r.read()
    except urllib.error.HTTPError as e:
        return e.code, (e.headers.get("Range") or ""
                        if e.headers else ""), e.read()

def _delta_query_upload(rec):
    size = int(rec["new_size"])
    req = urllib.request.Request(
        rec["upload_url"], data=b"", method="PUT",
        headers={"Content-Range": f"bytes */{size}",
                 "Content-Length": "0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.headers.get("Range") or "", r.read()
    except urllib.error.HTTPError as e:
        return e.code, (e.headers.get("Range") or ""
                        if e.headers else ""), e.read()

def _delta_finish(circle, entry, rec, result, no_upload=False):
    # Retain the exact new content as the next save's
    # baseline copy (outside docroot, same data dir as the
    # edit sessions; dropped on check-in/release/resume and
    # swept after 2h), so repeated saves skip the server's
    # baseline download leg too.
    cache_path = ""
    source = rec.get("cached_base") if no_upload else os.path.join(
        _delta_dir(rec["delta_id"]), "new")
    if no_upload and not source:
        source = os.path.join(_delta_dir(rec["delta_id"]), "base")
    try:
        if source and os.path.exists(source):
            os.makedirs(os.path.join(DATA, "delta-cache"),
                        exist_ok=True)
            cache_path = _delta_cache_path(rec["delta_id"])
            if os.path.abspath(source) != os.path.abspath(cache_path):
                os.replace(source, cache_path)
            os.chmod(cache_path, 0o600)
    except OSError:
        cache_path = ""
    rec = _delta_update(
        rec["delta_id"], phase="done", result=result,
        result_version=str(result.get("version") or ""),
        no_upload=no_upload, upload_url="", lifted=False,
        cache_path=cache_path, finished_at=int(time.time()),
        new_md5=rec.get("new_md5") or rec.get("base_md5") or "",
        upload_offset=int(rec["new_size"]))
    _delta_cleanup(rec["delta_id"])
    return 200, _delta_public(rec)

def drive_edit_delta_step(circle, token, fields):
    entry, err = _edit_session_or_401(circle, token)
    if err:
        return err
    delta_id = str(fields.get("delta_id") or "")
    rec = _delta_record_for(circle, token, delta_id)
    if not rec:
        return 404, {"error": "delta_not_found",
                     "detail": "差分セッションが見つかりません。全体を送信します。"}
    if rec["phase"] == "done":
        return 200, _delta_public(rec)
    if rec["phase"] == "failed":
        return 409, {"error": "delta_failed",
                     "detail": "差分反映に失敗しました。全体を送信します。"}
    _lock, blocked = _ensure_session_lock(circle, entry)
    if blocked:
        return blocked
    # One step at a time per delta: a concurrent step (double
    # click, retry racing the original) must not upload the
    # same chunk twice or assemble over itself.
    import fcntl
    lock_dir = os.path.join(DATA, "delta-locks")
    os.makedirs(lock_dir, exist_ok=True)
    lock_fd = os.open(os.path.join(lock_dir, delta_id + ".lock"),
                      os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 409, {"error": "delta_step_in_progress",
                         "detail": "差分を反映中です。"}
        rec = _delta_record_for(circle, token, delta_id)
        if not rec:
            return 404, {"error": "delta_not_found"}
        if rec["phase"] == "done":
            return 200, _delta_public(rec)
        return _delta_step_locked(circle, entry, rec)
    finally:
        os.close(lock_fd)

def _delta_step_locked(circle, entry, rec):
    phase = rec["phase"]
    if phase == "receiving":
        return 200, _delta_public(rec)
    if phase == "ready":
        ok, current = drive_mod._drive_in_root(circle, rec["file_id"])
        if not ok:
            return _delta_fail(circle, entry, rec, 404,
                               "file_not_found",
                               "ファイルが見つかりませんでした。")
        if _delta_conflicts(current, rec.get("expected_version"),
                            rec.get("expected_modified")):
            return _delta_fail(
                circle, entry, rec, 409, "drive_changed",
                "Drive側のファイルが、端末に書き出した後で変更されています。"
                "上書きしてよいか確認してください。")
        if rec.get("cached_base") \
                and os.path.exists(rec["cached_base"]):
            # Retained copy of the exact baseline (verified by
            # root when it was assembled; the assembled output
            # root check below catches any later corruption).
            # The version conflict check above still ran, so a
            # Drive-side change is refused before this is used.
            rec = _delta_update(rec["delta_id"], phase="downloaded")
            if not rec["changed"] \
                    and rec["base_root"] == rec["new_root"]:
                result = {"id": rec["file_id"],
                          "version": str(current.get("version") or ""),
                          "modifiedTime": current.get("modifiedTime"),
                          "size": str(current.get("size") or "")}
                return _delta_finish(circle, entry, rec, result,
                                     no_upload=True)
            return 200, _delta_public(rec)
        size, root, md5 = _delta_download_baseline(rec)
        if size is None:
            # Transient download trouble: stay in "ready" so
            # the page can retry the step; Drive is untouched.
            return 502, {"error": root, "detail": md5}
        if size != int(rec["base_size"]) or root != rec["base_root"]:
            ok, current = drive_mod._drive_in_root(
                circle, rec["file_id"])
            if ok and _delta_conflicts(
                    current, rec.get("expected_version"),
                    rec.get("expected_modified")):
                return _delta_fail(
                    circle, entry, rec, 409, "drive_changed",
                    "Drive側のファイルが、端末に書き出した後で変更されています。"
                    "上書きしてよいか確認してください。")
            return _delta_fail(
                circle, entry, rec, 409, "delta_base_mismatch",
                "端末側の基準がDriveの内容と一致しません。全体を送信します。")
        rec = _delta_update(rec["delta_id"], base_md5=md5,
                            phase="downloaded")
        if not rec["changed"] \
                and rec["base_root"] == rec["new_root"]:
            # Verified identical: nothing to upload.
            result = {"id": rec["file_id"],
                      "version": str(current.get("version") or ""),
                      "modifiedTime": current.get("modifiedTime"),
                      "size": str(current.get("size") or "")}
            return _delta_finish(circle, entry, rec, result,
                                 no_upload=True)
        return 200, _delta_public(rec)
    if phase == "downloaded":
        root, new_md5 = _delta_assemble(
            rec.get("cached_base") or os.path.join(
                _delta_dir(rec["delta_id"]), "base"),
            os.path.join(_delta_dir(rec["delta_id"]), "literals"),
            os.path.join(_delta_dir(rec["delta_id"]), "new"), rec)
        if root != rec["new_root"]:
            return _delta_fail(
                circle, entry, rec, 400, "delta_invalid",
                "差分を組み立てた内容が一致しませんでした。"
                "全体を送信します。")
        rec = _delta_update(rec["delta_id"], phase="assembled",
                            new_md5=new_md5)
        return 200, _delta_public(rec)
    if phase in ("assembled", "uploading"):
        if not rec.get("upload_url"):
            # Last conflict check before read-only is lifted:
            # everything before this point left Drive as it
            # was, so aborting here loses nothing.
            ok, current = drive_mod._drive_in_root(
                circle, rec["file_id"])
            if not ok:
                return _delta_fail(circle, entry, rec, 404,
                                   "file_not_found",
                                   "ファイルが見つかりませんでした。")
            if _delta_conflicts(current,
                                rec.get("expected_version"),
                                rec.get("expected_modified")):
                return _delta_fail(
                    circle, entry, rec, 409, "drive_changed",
                    "Drive側のファイルが、端末に書き出した後で変更されています。"
                    "上書きしてよいか確認してください。")
            code, sess = drive_mod.drive_upload_session(circle, {
                "mode": "replace", "file_id": rec["file_id"],
                "mime_type": rec.get("mime")
                or "application/octet-stream",
                "size": int(rec["new_size"]),
                "expected_version": rec.get("expected_version") or "",
                "expected_modified_time":
                    rec.get("expected_modified") or "",
                "force": False}, "", entry.get("uid") or "")
            if code != 200:
                if code == 409:
                    return _delta_fail(
                        circle, entry, rec, 409, "drive_changed",
                        "Drive側のファイルが、端末に書き出した後で変更されています。"
                        "上書きしてよいか確認してください。")
                return code, {"error": "delta_upload_failed",
                              "detail": sess.get("detail") or ""}
            rec = _delta_update(
                rec["delta_id"], phase="uploading",
                upload_url=sess["upload_url"], upload_offset=0,
                lifted=True, uncertain=False)
        if rec.get("uncertain"):
            try:
                status, range_header, payload = \
                    _delta_query_upload(rec)
            except Exception:
                return 502, {"error": "delta_upload_retry",
                             "detail": "反映を再試行しています。"}
            if status in (200, 201):
                try:
                    result = json.loads(payload or b"{}")
                except ValueError:
                    result = {}
                return _delta_finish(circle, entry, rec, result)
            if status == 308:
                m = re.search(r"bytes=0-(\d+)", range_header)
                rec = _delta_update(
                    rec["delta_id"], uncertain=False,
                    upload_offset=int(m.group(1)) + 1 if m else 0)
            elif status in (404, 410):
                return _delta_recreate_upload(circle, entry, rec)
            else:
                return 502, {"error": "delta_upload_retry",
                             "detail": "反映を再試行しています。"}
        offset = int(rec.get("upload_offset") or 0)
        try:
            with open(os.path.join(_delta_dir(rec["delta_id"]),
                                   "new"), "rb") as f:
                f.seek(offset)
                data = f.read(DELTA_UPLOAD_CHUNK)
        except OSError as e:
            return _delta_fail(circle, entry, rec, 502,
                               "delta_failed", str(e)[:300])
        if not data:
            rec = _delta_update(rec["delta_id"], uncertain=True)
            return 200, _delta_public(rec)
        try:
            status, range_header, payload = \
                _delta_put_chunk(rec, data, offset)
        except Exception:
            _delta_update(rec["delta_id"], uncertain=True)
            return 502, {"error": "delta_upload_retry",
                         "detail": "反映を再試行しています。"}
        if status in (200, 201):
            try:
                result = json.loads(payload or b"{}")
            except ValueError:
                result = {}
            return _delta_finish(circle, entry, rec, result)
        if status == 308:
            m = re.search(r"bytes=0-(\d+)", range_header)
            rec = _delta_update(
                rec["delta_id"],
                upload_offset=int(m.group(1)) + 1 if m
                else offset + len(data))
            return 200, _delta_public(rec)
        if status in (404, 410):
            return _delta_recreate_upload(circle, entry, rec)
        _delta_update(rec["delta_id"], uncertain=True)
        return 502, {"error": "delta_upload_retry",
                     "detail": "反映を再試行しています。"}
    return 409, {"error": "delta_failed",
                 "detail": "差分反映に失敗しました。全体を送信します。"}

def _delta_recreate_upload(circle, entry, rec):
    """The Google upload session expired mid-upload. Read-only
    is already lifted, which itself bumped the version, so
    the expected-version check cannot distinguish our lift
    from someone else's edit; the content checksum can. Only
    recreate when Drive still holds the exact baseline
    content, otherwise it is a real conflict."""
    ok, current = drive_mod._drive_in_root(circle, rec["file_id"])
    if not ok:
        return _delta_fail(circle, entry, rec, 404,
                           "file_not_found",
                           "ファイルが見つかりませんでした。")
    try:
        current_size = int(current.get("size") or 0)
    except (TypeError, ValueError):
        current_size = -1
    if current_size != int(rec["base_size"]) \
            or not rec.get("base_md5") \
            or str(current.get("md5Checksum") or "") \
            != rec["base_md5"]:
        return _delta_fail(
            circle, entry, rec, 409, "drive_changed",
            "Drive側のファイルが、反映の途中で変更されています。"
            "上書きしてよいか確認してください。")
    code, sess = drive_mod.drive_upload_session(circle, {
        "mode": "replace", "file_id": rec["file_id"],
        "mime_type": rec.get("mime") or "application/octet-stream",
        "size": int(rec["new_size"]),
        "expected_version": str(current.get("version") or ""),
        "expected_modified_time":
            str(current.get("modifiedTime") or ""),
        "force": False}, "", entry.get("uid") or "")
    if code != 200:
        return code, {"error": "delta_upload_failed",
                      "detail": sess.get("detail") or ""}
    rec = _delta_update(rec["delta_id"], phase="uploading",
                        upload_url=sess["upload_url"],
                        upload_offset=0, uncertain=False,
                        lifted=True)
    return 200, _delta_public(rec)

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
    _drop_active_deltas(circle, token_key=_edit_token_key(token))
    _drop_delta_cache(circle, token_key=_edit_token_key(token))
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
    _drop_active_deltas(circle, file_id=file_id)
    _drop_delta_cache(circle, file_id=file_id)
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

__all__ = ['DRIVE_EXPORTS', 'DRIVE_OPEN_MAX', 'DRIVE_PREVIEW_EXPORTS', 'EDIT_FOLDER_MAX_BYTES', 'EDIT_FOLDER_MAX_FILES', 'EDIT_SESSION_TTL', 'EXECUTABLE_EXTS', 'EXECUTABLE_MIMES', 'OFFICE_CONVERT_EXTS', 'OFFICE_CONVERT_MAX', 'OFFICE_CONVERT_MIMES', 'PREVIEW_CACHE_MAX_AGE', 'PREVIEW_CACHE_MAX_BYTES', '_drive_download', '_drive_open_token_ok', '_drive_tree', '_edit_rel_segments', '_edit_session', '_edit_session_or_401', '_edit_sessions_locked', '_edit_token_key', '_ensure_session_lock', '_is_executable', '_office_convert_target', '_office_preview_pdf', '_preview_cache_dir', '_preview_cache_prune', '_upload_sessions_drop', '_upload_sessions_get', '_upload_sessions_locked', '_upload_sessions_path', '_upload_sessions_save', 'drive_edit_delta_begin', 'drive_edit_delta_chunk', 'drive_edit_delta_step', 'drive_edit_download', 'drive_edit_download_link', 'drive_edit_end', 'drive_edit_ensure_folder', 'drive_edit_info', 'drive_edit_link', 'drive_edit_status', 'drive_edit_synced', 'drive_edit_upload_session', 'drive_lock_release', 'drive_open', 'drive_open_link', 'drive_upload_chunk']
