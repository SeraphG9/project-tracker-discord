"""Ticket comments (local + Bnder)."""
from core import *
import bnder as bnder_mod
import members as members_mod
import reminders as reminders_mod
import tickets as tickets_mod


# --- Comment attachments (2026-12-30 user instruction) ---
# Stored on this server under DATA/comment-attachments/<circle>/
# (outside the docroot, like the DBs), not in the shared drive:
# a server may have no shared drive configured, and comments must
# work either way. Bnder's comment API takes text only, so where
# Bnder is linked the comment text is reflected there and the
# attachment itself stays in this app (stated in the help).
#
# Hardening (2026-12-30, user: files now live on the AP server,
# so an intrusion must not expose them as-is):
# - Contents and the filename are encrypted at rest with a key
#   derived from ATTACHMENT_ENCRYPTION_KEY (preferred; set it in
#   .env, outside the docroot) or, until that is set, from
#   SESSION_SECRET / the Discord client secret. The key never
#   sits in DATA next to the files, so leaking the data
#   directory or the DB alone yields ciphertext. (A full host
#   compromise that also reads .env / runs code as the app can
#   still decrypt: only client-side encryption would change
#   that, and it would break the download-link flow.)
# - Stored names are random hex with no extension, files are
#   0600 in a 0700 directory, and a stored_name from the DB is
#   validated before it touches a path.
# - The client-supplied MIME type is ignored. Downloads are
#   always application/octet-stream + attachment + nosniff +
#   CSP sandbox, so an uploaded .html/.svg/executable can never
#   run in this origin; it only ever downloads.
# - Access is member auth, or a 5-minute signed URL scoped to
#   exactly one attachment of one ticket in one circle.
# Cipher: stdlib only, so HMAC-SHA256 in counter mode as the
# keystream with encrypt-then-MAC (tag verified before any
# decryption). Format: b"PTA1" + nonce(16) + ciphertext + tag(32).
# Discord Nitro limits (2026-12-30 user instruction: raise to
# Nitro): 1GB per file (raised from 500MB in Oct 2026 per
# Discord's File Attachments FAQ), 10 attachments per message.
# Files arrive in 4MB chunks and are encrypted/downloaded as a
# stream, so a 1GB attachment never sits in CGI memory.
ATTACH_MAX_FILES = 10
ATTACH_MAX_BYTES = 1024 * 1024 * 1024
ATTACH_MAX_TOTAL = ATTACH_MAX_FILES * ATTACH_MAX_BYTES
ATTACH_CHUNK_BYTES = 4 * 1024 * 1024
_ATTACH_MAGIC = b"PTA1"
_ATTACH_MAGIC2 = b"PTA2"
_STORED_RE = re.compile(r"^[0-9a-f]{32}$")

def _attach_keys():
    """Encryption keys to try, best first. Encrypting uses the
    first; decrypting tries all, so setting a dedicated
    ATTACHMENT_ENCRYPTION_KEY later does not orphan files that
    were encrypted under the session-secret fallback."""
    keys = []
    dedicated = os.environ.get("ATTACHMENT_ENCRYPTION_KEY", "").strip()
    if dedicated:
        keys.append(hashlib.sha256(
            ("project-tracker:comment-attachments:v1:"
             + dedicated).encode()).digest())
    fallback = (os.environ.get("SESSION_SECRET", "").strip()
                or os.environ.get("DISCORD_CLIENT_SECRET",
                                  "").strip())
    if fallback:
        keys.append(hashlib.sha256(
            ("project-tracker:comment-attachments:v1:"
             + fallback).encode()).digest())
    # A previously generated key file stays a decrypt candidate
    # even after an env key is set, so old files keep working.
    _key_file = os.path.join(DATA, "attachment-key")
    if keys and os.path.isfile(_key_file):
        try:
            with open(_key_file) as f:
                keys.append(hashlib.sha256(
                    ("project-tracker:comment-attachments:v1:"
                     + f.read().strip()).encode()).digest())
        except OSError:
            pass
    if not keys:
        # No secret configured (login disabled): generate a
        # persistent key file so attachments still work and are
        # not plaintext. It sits in DATA, so this only protects
        # against leaking the attachments/DB alone; setting
        # ATTACHMENT_ENCRYPTION_KEY in .env is the real fix.
        key_path = os.path.join(DATA, "attachment-key")
        try:
            os.makedirs(DATA, exist_ok=True)
            try:
                fd = os.open(key_path,
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(secrets.token_hex(32))
            except FileExistsError:
                pass
            with open(key_path) as f:
                keys.append(hashlib.sha256(
                    ("project-tracker:comment-attachments:v1:"
                     + f.read().strip()).encode()).digest())
        except OSError:
            pass
    return keys

def _attach_crypt(key, nonce, data):
    enc_key = hmac.new(key, b"enc", hashlib.sha256).digest()
    blocks = (len(data) + 31) // 32
    stream = b"".join(
        hmac.new(enc_key, nonce + i.to_bytes(8, "big"),
                 hashlib.sha256).digest()
        for i in range(blocks))[:len(data)]
    if not data:
        return b""
    return (int.from_bytes(data, "big")
            ^ int.from_bytes(stream, "big")).to_bytes(len(data), "big")

def _attach_encrypt(data):
    keys = _attach_keys()
    if not keys:
        raise RuntimeError("no attachment encryption key configured")
    key = keys[0]
    nonce = secrets.token_bytes(16)
    ct = _attach_crypt(key, nonce, data)
    mac_key = hmac.new(key, b"mac", hashlib.sha256).digest()
    tag = hmac.new(mac_key, _ATTACH_MAGIC + nonce + ct,
                   hashlib.sha256).digest()
    return _ATTACH_MAGIC + nonce + ct + tag

def _attach_encrypt2(data):
    keys = _attach_keys()
    if not keys:
        raise RuntimeError("no attachment encryption key configured")
    key = keys[0]
    nonce = secrets.token_bytes(16)
    ct = _attach_crypt2(key, nonce, data)
    return (_ATTACH_MAGIC2 + nonce + ct
            + _attach_tag(key, _ATTACH_MAGIC2, nonce, [ct]))

def _attach_decrypt(blob):
    """Plaintext, or None when the blob is not ours / tampered /
    encrypted under a key this deployment no longer has."""
    if not blob.startswith(_ATTACH_MAGIC) or len(blob) < 52:
        return None
    nonce, ct, tag = blob[4:20], blob[20:-32], blob[-32:]
    for key in _attach_keys():
        mac_key = hmac.new(key, b"mac", hashlib.sha256).digest()
        expect = hmac.new(mac_key, _ATTACH_MAGIC + nonce + ct,
                          hashlib.sha256).digest()
        if hmac.compare_digest(tag, expect):
            return _attach_crypt(key, nonce, ct)
    return None

def _attach_crypt2(key, nonce, data, offset=0):
    """PTA2 keystream: SHAKE256 per 1MiB block (C-speed, random
    access by offset). PTA1's HMAC-per-32-bytes keystream would
    take hours on a 1GB file; the format is otherwise the same
    (magic + nonce + ciphertext + HMAC tag, encrypt-then-MAC)."""
    enc_key = hmac.new(key, b"enc2", hashlib.sha256).digest()
    out = bytearray(len(data))
    pos = 0
    while pos < len(data):
        block = (offset + pos) // (1024 * 1024)
        within = (offset + pos) % (1024 * 1024)
        take = min(len(data) - pos, 1024 * 1024 - within)
        stream = hashlib.shake_256(
            enc_key + nonce + block.to_bytes(8, "big")
        ).digest(within + take)[within:]
        seg = data[pos:pos + take]
        out[pos:pos + take] = (
            int.from_bytes(seg, "big")
            ^ int.from_bytes(stream, "big")).to_bytes(take, "big")
        pos += take
    return bytes(out)

def _attach_tag(key, magic, nonce, ct_iter):
    mac_key = hmac.new(key, b"mac", hashlib.sha256).digest()
    h = hmac.new(mac_key, magic + nonce, hashlib.sha256)
    for chunk in ct_iter:
        h.update(chunk)
    return h.digest()

def _stored_stream(circle, stored):
    """(size, plaintext iterator) or (None, None). The MAC is
    verified over the whole ciphertext before any plaintext is
    yielded, so tampered files are refused, not half-served.
    Legacy plaintext / PTA1 files are small by construction
    (they predate the 1GB limit) and go through memory."""
    path = _attach_path(circle, stored)
    if not path or not os.path.isfile(path):
        return None, None
    with open(path, "rb") as f:
        head = f.read(20)
    if not head.startswith(_ATTACH_MAGIC2):
        data = _read_stored(circle, stored)
        if data is None:
            return None, None
        return len(data), iter([data])
    nonce = head[4:20]
    total = os.path.getsize(path)
    if total < 52:
        return None, None
    size = total - 52
    key = None
    for cand in _attach_keys():
        def ct_chunks():
            with open(path, "rb") as f:
                f.seek(20)
                left = size
                while left > 0:
                    chunk = f.read(min(1024 * 1024, left))
                    if not chunk:
                        break
                    left -= len(chunk)
                    yield chunk
        with open(path, "rb") as f:
            f.seek(20 + size)
            tag = f.read(32)
        if hmac.compare_digest(
                tag, _attach_tag(cand, _ATTACH_MAGIC2, nonce,
                                 ct_chunks())):
            key = cand
            break
    if key is None:
        return None, None
    def plain_chunks():
        with open(path, "rb") as f:
            f.seek(20)
            offset, left = 0, size
            while left > 0:
                chunk = f.read(min(1024 * 1024, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield _attach_crypt2(key, nonce, chunk, offset)
                offset += len(chunk)
    return size, plain_chunks()

def _meta_encrypt(text):
    return "enc:v1:" + base64.urlsafe_b64encode(
        _attach_encrypt(text.encode())).decode()

def _meta_decrypt(value, fallback="file"):
    value = str(value or "")
    if not value.startswith("enc:v1:"):
        return value or fallback  # pre-encryption row
    try:
        plain = _attach_decrypt(base64.urlsafe_b64decode(
            value[len("enc:v1:"):]))
    except Exception:
        plain = None
    return plain.decode("utf-8", "replace") if plain else fallback

def _safe_filename(name):
    name = os.path.basename(str(name or "").strip())
    name = "".join(ch for ch in name
                   if ch.isprintable() and ch not in '"\\')
    name = name.strip(" .")[:200].strip(" .")
    return name or "file"

def _attach_dir(circle):
    return os.path.join(DATA, "comment-attachments",
                        os.path.basename(str(circle)))

def _attach_path(circle, stored):
    if not _STORED_RE.match(str(stored or "")):
        return None
    return os.path.join(_attach_dir(circle), stored)

def _write_stored(circle, data):
    """Encrypt and write one attachment; returns stored_name."""
    directory = _attach_dir(circle)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    stored = secrets.token_hex(16)
    tmp = os.path.join(directory, stored + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(_attach_encrypt2(data))
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, os.path.join(directory, stored))
    return stored

def _read_stored(circle, stored):
    path = _attach_path(circle, stored)
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            blob = f.read()
    except OSError:
        return None
    if blob.startswith(_ATTACH_MAGIC2):
        if len(blob) < 52:
            return None
        nonce, ct, tag = blob[4:20], blob[20:-32], blob[-32:]
        for key in _attach_keys():
            if hmac.compare_digest(tag, _attach_tag(
                    key, _ATTACH_MAGIC2, nonce, [ct])):
                return _attach_crypt2(key, nonce, ct)
        return None
    if blob.startswith(_ATTACH_MAGIC):
        return _attach_decrypt(blob)
    return blob  # pre-encryption file; migrated by _migrate_legacy

def _remove_stored(circle, stored):
    path = _attach_path(circle, stored)
    if path:
        try:
            os.remove(path)
        except OSError:
            pass

def _migrate_legacy(circle, con):
    """Encrypt attachments stored before at-rest encryption
    (same day, 2026-12-30). Best effort and idempotent: a
    failure leaves the file readable and retries next time."""
    try:
        rows_ = rows(con, "SELECT * FROM comment_attachments")
    except Exception:
        return
    for r in rows_:
        try:
            path = _attach_path(circle, r["stored_name"])
            if path and os.path.isfile(path):
                with open(path, "rb") as f:
                    blob = f.read()
                if not blob.startswith((_ATTACH_MAGIC, _ATTACH_MAGIC2)):
                    tmp = path + "." + secrets.token_hex(4) + ".tmp"
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT
                                 | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(_attach_encrypt(blob))
                    os.replace(tmp, path)
            if not str(r["filename"] or "").startswith("enc:v1:"):
                # Guard on the old value so two processes racing
                # cannot encrypt the metadata twice.
                con.execute(
                    "UPDATE comment_attachments SET filename=?,"
                    "mime='application/octet-stream' WHERE id=?"
                    " AND filename=?",
                    (_meta_encrypt(_safe_filename(r["filename"])),
                     r["id"], r["filename"]))
                con.commit()
        except Exception:
            pass

# Chunked attachment uploads (2026-12-30): the browser sends
# 4MB raw chunks; each chunk is encrypted (PTA2, offset-aware)
# and appended to a session file, so neither side holds a 1GB
# file in memory. Finish appends the MAC tag and moves the
# file into the attachment store; the comment/replace call
# then references the upload id, which is consumed on use.
_ATTACH_UPLOAD_TTL = 24 * 3600
_UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")

def _upload_dir(circle):
    return os.path.join(DATA, "comment-attachment-uploads",
                        os.path.basename(str(circle)))

def _upload_paths(circle, upload_id):
    if not _UPLOAD_ID_RE.match(str(upload_id or "")):
        return None, None
    base = os.path.join(_upload_dir(circle), upload_id)
    return base + ".bin", base + ".json"

def _upload_meta(circle, upload_id):
    _bin, meta_path = _upload_paths(circle, upload_id)
    if not meta_path or not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path) as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None
    if int(time.time()) - int(meta.get("created") or 0) \
            > _ATTACH_UPLOAD_TTL:
        _upload_drop(circle, upload_id)
        return None
    return meta

def _upload_save_meta(circle, upload_id, meta):
    _bin, meta_path = _upload_paths(circle, upload_id)
    os.makedirs(os.path.dirname(meta_path), mode=0o700,
                exist_ok=True)
    fd = os.open(meta_path + ".tmp",
                 os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(meta, f)
    os.replace(meta_path + ".tmp", meta_path)

def _upload_drop(circle, upload_id):
    bin_path, meta_path = _upload_paths(circle, upload_id)
    for path in (bin_path, meta_path):
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

def _upload_sweep(circle):
    directory = _upload_dir(circle)
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        if name.endswith(".json"):
            _upload_meta(circle, name[:-5])  # drops when expired

def comment_attachment_upload_start(circle, tid, fields,
                                    actor_id=None):
    con = db(circle)
    if con.execute("SELECT id FROM tickets WHERE id=?",
                   (tid,)).fetchone() is None:
        return 404, {"error": "ticket not found"}
    try:
        size = int(fields.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size <= 0 or size > ATTACH_MAX_BYTES:
        return 400, {"error": "attachment too large"}
    keys = _attach_keys()
    if not keys:
        return 503, {"error": "no attachment encryption key"}
    _upload_sweep(circle)
    upload_id = secrets.token_hex(16)
    bin_path, _meta = _upload_paths(circle, upload_id)
    os.makedirs(os.path.dirname(bin_path), mode=0o700,
                exist_ok=True)
    nonce = secrets.token_bytes(16)
    fd = os.open(bin_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(_ATTACH_MAGIC2 + nonce)
    _upload_save_meta(circle, upload_id, {
        "tid": tid, "actor": canonical_id(actor_id or ""),
        "name": _safe_filename(fields.get("name")),
        "size": size, "received": 0,
        "nonce": base64.b64encode(nonce).decode(),
        "created": int(time.time()), "done": False,
        "stored": ""})
    return 200, {"upload_id": upload_id,
                 "chunk_size": ATTACH_CHUNK_BYTES}

def comment_attachment_upload_chunk(circle, tid, upload_id,
                                    offset, body, actor_id=None):
    meta = _upload_meta(circle, upload_id)
    if not meta or meta.get("tid") != tid or meta.get("done"):
        return 404, {"error": "upload session not found"}
    if meta.get("actor") != canonical_id(actor_id or ""):
        return 403, {"error": "upload session belongs to another user"}
    if offset != int(meta.get("received") or 0) or not body:
        return 400, {"error": "invalid chunk offset",
                     "received": int(meta.get("received") or 0)}
    if offset + len(body) > int(meta["size"]):
        return 400, {"error": "attachment too large"}
    keys = _attach_keys()
    if not keys:
        return 503, {"error": "no attachment encryption key"}
    nonce = base64.b64decode(meta["nonce"])
    bin_path, _m = _upload_paths(circle, upload_id)
    with open(bin_path, "ab") as f:
        f.write(_attach_crypt2(keys[0], nonce, body, offset))
    meta["received"] = offset + len(body)
    _upload_save_meta(circle, upload_id, meta)
    return 200, {"received": meta["received"],
                 "done": meta["received"] >= int(meta["size"])}

def comment_attachment_upload_finish(circle, tid, upload_id,
                                     actor_id=None):
    meta = _upload_meta(circle, upload_id)
    if not meta or meta.get("tid") != tid:
        return 404, {"error": "upload session not found"}
    if meta.get("actor") != canonical_id(actor_id or ""):
        return 403, {"error": "upload session belongs to another user"}
    if meta.get("done"):
        return 200, {"upload_id": upload_id, "done": True}
    if int(meta.get("received") or 0) != int(meta["size"]):
        return 400, {"error": "upload incomplete",
                     "received": int(meta.get("received") or 0)}
    keys = _attach_keys()
    if not keys:
        return 503, {"error": "no attachment encryption key"}
    nonce = base64.b64decode(meta["nonce"])
    bin_path, _m = _upload_paths(circle, upload_id)
    def ct_chunks():
        with open(bin_path, "rb") as f:
            f.seek(20)
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
    tag = _attach_tag(keys[0], _ATTACH_MAGIC2, nonce, ct_chunks())
    with open(bin_path, "ab") as f:
        f.write(tag)
    directory = _attach_dir(circle)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    stored = secrets.token_hex(16)
    os.replace(bin_path, os.path.join(directory, stored))
    meta["done"] = True
    meta["stored"] = stored
    _upload_save_meta(circle, upload_id, meta)
    return 200, {"upload_id": upload_id, "done": True}

def _resolve_uploads(circle, tid, upload_ids, actor_id):
    """Validate finished uploads; returns (list of
    (name, size, stored, upload_id), error). Not consumed yet:
    the caller consumes after the comment actually lands, so a
    Bnder failure does not orphan the upload."""
    if upload_ids is None:
        return [], None
    if not isinstance(upload_ids, list) \
            or len(upload_ids) > ATTACH_MAX_FILES:
        return None, "too many attachments"
    out = []
    for upload_id in upload_ids:
        meta = _upload_meta(circle, str(upload_id or ""))
        if not meta or meta.get("tid") != tid \
                or not meta.get("done") or not meta.get("stored"):
            return None, "attachment upload not found"
        if meta.get("actor") != canonical_id(actor_id or ""):
            return None, "attachment upload belongs to another user"
        out.append((meta["name"], int(meta["size"]),
                    meta["stored"], str(upload_id)))
    return out, None

def _store_uploaded(circle, con, tid, comment_ref, uploads):
    for name, size, stored, upload_id in uploads or []:
        con.execute(
            "INSERT INTO comment_attachments(ticket_id,comment_ref,"
            "filename,mime,size,stored_name,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (tid, comment_ref, _meta_encrypt(name),
             "application/octet-stream", size, stored,
             int(time.time())))
        _upload_drop(circle, upload_id)
    if uploads:
        con.commit()

def _parse_attachments(fields):
    """Validate the attachments list from the request JSON.
    Returns (list of (filename, bytes), error or None). The
    client MIME type is deliberately dropped (see header)."""
    raw = fields.get("attachments") or []
    if not isinstance(raw, list):
        return None, "attachments must be a list"
    if len(raw) > ATTACH_MAX_FILES:
        return None, "too many attachments"
    out, total = [], 0
    for a in raw:
        if not isinstance(a, dict):
            return None, "bad attachment"
        name = _safe_filename(a.get("name"))
        try:
            data = base64.b64decode(str(a.get("data_b64") or ""),
                                    validate=True)
        except (ValueError, TypeError):
            return None, "bad attachment data"
        if not data or len(data) > ATTACH_MAX_BYTES:
            return None, "attachment too large"
        total += len(data)
        if total > ATTACH_MAX_TOTAL:
            return None, "attachments too large"
        out.append((name, data))
    return out, None

def _store_attachments(circle, con, tid, comment_ref, files):
    for name, data in files or []:
        stored = _write_stored(circle, data)
        con.execute(
            "INSERT INTO comment_attachments(ticket_id,comment_ref,"
            "filename,mime,size,stored_name,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (tid, comment_ref, _meta_encrypt(name),
             "application/octet-stream", len(data), stored,
             int(time.time())))
    if files:
        con.commit()

def _attachments_by_ref(con, tid):
    out = {}
    for r in rows(con, "SELECT * FROM comment_attachments"
                       " WHERE ticket_id=? ORDER BY id", (tid,)):
        out.setdefault(r["comment_ref"], []).append({
            "id": r["id"],
            "name": _safe_filename(_meta_decrypt(r["filename"])),
            "size": r["size"]})
    return out

def _delete_attachments(circle, con, tid, comment_ref):
    for r in rows(con, "SELECT * FROM comment_attachments"
                       " WHERE ticket_id=? AND comment_ref=?",
                  (tid, comment_ref)):
        _remove_stored(circle, r["stored_name"])
    con.execute("DELETE FROM comment_attachments"
                " WHERE ticket_id=? AND comment_ref=?",
                (tid, comment_ref))

def _attachment_row(con, tid, aid):
    return con.execute("SELECT * FROM comment_attachments"
                       " WHERE id=? AND ticket_id=?",
                       (aid, tid)).fetchone()

def _attachment_author(con, tid, comment_ref):
    if str(comment_ref).startswith("local-"):
        try:
            local_id = int(str(comment_ref)[len("local-"):])
        except ValueError:
            return ""
        c = con.execute(
            "SELECT discord_id FROM ticket_comments"
            " WHERE id=? AND ticket_id=?",
            (local_id, tid)).fetchone()
        return canonical_id((c["discord_id"] if c else "") or "")
    rec = con.execute(
        "SELECT discord_id FROM comment_authors"
        " WHERE bnder_comment_id=?", (comment_ref,)).fetchone()
    return canonical_id((rec["discord_id"] if rec else "") or "")

def comment_attachment_download(circle, tid, aid):
    con = db(circle)
    _migrate_legacy(circle, con)
    r = _attachment_row(con, tid, aid)
    if r is None:
        return 404, [], {"error": "attachment not found"}
    size, data = _stored_stream(circle, r["stored_name"])
    if data is None:
        return 404, [], {"error": "attachment not found"}
    name = _safe_filename(_meta_decrypt(r["filename"]))
    headers = [
        ("Content-Length", str(size)),
        ("Content-Type", "application/octet-stream"),
        ("Content-Disposition",
         "attachment; filename*=UTF-8''" + quote(name)),
        ("Content-Security-Policy", "sandbox"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        ("Cache-Control", "private, no-store"),
    ]
    return 200, headers, data

def comment_attachment_link(circle, tid, aid, actor=None):
    """5-minute signed URL, same shape as the drive open-link:
    the device browser has no session cookie."""
    import auth as auth_mod
    con = db(circle)
    if _attachment_row(con, tid, aid) is None:
        return 404, {"error": "attachment not found"}
    token = auth_mod.sign_payload(
        {"kind": "comment-attachment", "circle": circle,
         "ticket_id": tid, "attachment_id": aid,
         "uid": str(actor or ""), "exp": int(time.time()) + 300})
    base = auth_mod.redirect_uri().rsplit("/auth/callback", 1)[0]
    url = (base + "/api/tickets/" + str(tid)
           + "/comments/attachments/" + str(aid)
           + "?circle=" + quote(CIRCLE_IDS[circle])
           + "&token=" + quote(token))
    return 200, {"url": url}

def _attachment_token_ok(circle, tid, aid, token):
    import auth as auth_mod
    payload = auth_mod.verify_payload(token or "",
                                      "comment-attachment")
    return bool(payload
                and payload.get("kind") == "comment-attachment"
                and payload.get("circle") == circle
                and payload.get("ticket_id") == tid
                and payload.get("attachment_id") == aid)

def comment_attachment_modify(circle, tid, aid, fields,
                              actor_id=None, is_admin=False,
                              action="replace"):
    """Replace or delete one attachment in place (2026-12-30
    user instruction: like Drive, so revised files do not pile
    up and eat the server's capacity). Replacing keeps the
    attachment id and the comment; the old bytes are removed.
    Replacing is the comment author's own (an admin rewriting
    someone else's file would falsify it); deleting is the
    author's or an admin's, mirroring comment deletion."""
    con = db(circle)
    _migrate_legacy(circle, con)
    row = con.execute("SELECT * FROM tickets WHERE id=?",
                      (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    r = _attachment_row(con, tid, aid)
    if r is None:
        return 404, {"error": "attachment not found"}
    author = _attachment_author(con, tid, r["comment_ref"])
    actor = canonical_id(actor_id or "")
    if not author or author != actor:
        if not (action == "delete" and is_admin):
            return 403, {"error": "not_your_comment"}
    if action == "delete":
        if not fields.get("confirm"):
            return 400, {"error": "confirm=true is required"}
        _remove_stored(circle, r["stored_name"])
        con.execute("DELETE FROM comment_attachments WHERE id=?",
                    (aid,))
        con.commit()
    elif action == "replace":
        if fields.get("attachment_upload"):
            uploads, err = _resolve_uploads(
                circle, tid, [fields.get("attachment_upload")],
                actor)
            if err or not uploads:
                return 400, {"error": err or "attachment is required"}
            name, size, stored, upload_id = uploads[0]
            try:
                con.execute(
                    "UPDATE comment_attachments SET filename=?,size=?,"
                    "stored_name=?,created_at=? WHERE id=?",
                    (_meta_encrypt(name), size, stored,
                     int(time.time()), aid))
                con.commit()
            except Exception:
                _remove_stored(circle, stored)
                _upload_drop(circle, upload_id)
                raise
            _upload_drop(circle, upload_id)
            _remove_stored(circle, r["stored_name"])
            return 200, {"linked": bool(row["bnder_task_id"]),
                         "local": not row["bnder_task_id"],
                         "bnder_configured":
                             members_mod.bnder_configured(circle),
                         "comments": _comment_payload(
                             circle, con, None, tid)
                         if not row["bnder_task_id"] else None}
        files, err = _parse_attachments(
            {"attachments": [fields.get("attachment") or {}]})
        if err or not files:
            return 400, {"error": err or "attachment is required"}
        name, data = files[0]
        stored = _write_stored(circle, data)
        try:
            con.execute(
                "UPDATE comment_attachments SET filename=?,size=?,"
                "stored_name=?,created_at=? WHERE id=?",
                (_meta_encrypt(name), len(data), stored,
                 int(time.time()), aid))
            con.commit()
        except Exception:
            _remove_stored(circle, stored)
            raise
        _remove_stored(circle, r["stored_name"])
    else:
        return 400, {"error": "bad action"}
    return 200, {"linked": bool(row["bnder_task_id"]),
                 "local": not row["bnder_task_id"],
                 "bnder_configured":
                     members_mod.bnder_configured(circle),
                 "comments": _comment_payload(circle, con, None, tid)
                 if not row["bnder_task_id"] else None}

def comment_attachment_save_to_drive(circle, tid, aid, fields,
                                     actor_id=None):
    """Copy one attachment into the shared drive (2026-12-30
    user instruction: a file first shared in a comment may
    become the production file). The attachment itself stays;
    deleting it afterwards is the author's choice. Any member
    may do this, like uploading in the file tab. The Drive
    upload path enforces root containment and checkout locks."""
    import mimetypes
    import drive as drive_mod
    con = db(circle)
    _migrate_legacy(circle, con)
    r = _attachment_row(con, tid, aid)
    if r is None:
        return 404, {"error": "attachment not found"}
    size, stream = _stored_stream(circle, r["stored_name"])
    if stream is None:
        return 404, {"error": "attachment not found"}
    name = _safe_filename(_meta_decrypt(r["filename"]))
    mime = mimetypes.guess_type(name)[0] \
        or "application/octet-stream"
    if size > 20 * 1024 * 1024:
        # Resumable session + server-side chunk relay, so a
        # Nitro-size attachment never sits in memory whole.
        import drive_edit as drive_edit_mod
        code, sess = drive_mod.drive_upload_session(circle, {
            "parent_id": str(fields.get("parent_id") or ""),
            "name": name, "mime_type": mime, "size": size},
            uid=canonical_id(actor_id or ""))
        if code != 200:
            return code, sess
        offset, obj = 0, {}
        buf = b""
        for chunk in stream:
            buf += chunk
            while len(buf) >= ATTACH_CHUNK_BYTES:
                code, obj = drive_edit_mod.drive_upload_chunk(
                    circle,
                    {"upload_id": [sess["upload_id"]],
                     "offset": [str(offset)]},
                    buf[:ATTACH_CHUNK_BYTES],
                    uid=canonical_id(actor_id or ""))
                if code != 200:
                    return code, obj
                offset += ATTACH_CHUNK_BYTES
                buf = buf[ATTACH_CHUNK_BYTES:]
        if buf or offset == 0:
            code, obj = drive_edit_mod.drive_upload_chunk(
                circle,
                {"upload_id": [sess["upload_id"]],
                 "offset": [str(offset)]}, buf,
                uid=canonical_id(actor_id or ""))
            if code != 200:
                return code, obj
        file_obj = (obj or {}).get("file") or {}
        return 200, {"saved": True, "name": name,
                     "file_id": file_obj.get("id")}
    data = b"".join(stream)
    code, obj = drive_mod.drive_upload(circle, {
        "parent_id": str(fields.get("parent_id") or ""),
        "name": name, "mime_type": mime,
        "content_base64": base64.b64encode(data).decode()},
        actor=canonical_id(actor_id or "") or None)
    if code not in (200, 201):
        return code, obj
    return 200, {"saved": True, "name": name,
                 "file_id": (obj or {}).get("id")}

# Bnder comment attribution (2026-12-30 user report: esora posted
# from Project Tracker, Project Tracker showed esora, but Bnder
# showed the user who issued the API key). Bnder's comment API
# (AddCommentTaskDto, checked against the official OpenAPI spec
# 2026-12-30) takes only text: there is no author / on-behalf-of
# field, so a comment posted with the server's shared API key is
# always authored, on the Bnder side, by the key's owner. The
# actual poster is therefore written at the head of the text sent
# to Bnder, where Bnder readers and Bnder's own notifications see
# it; this app strips that line again when displaying, because it
# already shows the real author from comment_authors. Existing
# mismatched comments are repaired the same way when the ticket's
# comments are next read (see _repair_bnder_attribution).
_ATTRIBUTION_RE = re.compile(
    r"^【(.+?)｜Project Trackerから投稿】\r?\n")

def _attribution_name(name, fallback=""):
    clean = re.sub(r"[\r\n｜】]+", " ", str(name or "")).strip()
    clean = re.sub(r"\s+", " ", clean)[:80].strip()
    return clean or str(fallback or "").strip() or "メンバー"

def _bnder_comment_text(name, text, fallback=""):
    prefix = "【%s｜Project Trackerから投稿】\n" % _attribution_name(
        name, fallback)
    return prefix + str(text or "")[:max(0, 4000 - len(prefix))]

def _split_attribution(text):
    """(poster name or None, text without the attribution line)."""
    text = str(text or "")
    m = _ATTRIBUTION_RE.match(text)
    if not m:
        return None, text
    return m.group(1).strip(), text[m.end():]

def _comment_time(value):
    try:
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0

def _local_comment_payload(circle, con, tid):
    names = bnder_mod._member_name_by_id(circle)
    out = []
    for c in rows(con, "SELECT * FROM ticket_comments WHERE ticket_id=?"
                       " ORDER BY created_at,id", (tid,)):
        author_id, author_name = canonical_person(
            c.get("discord_id"), c.get("name"))
        created = datetime.fromtimestamp(
            int(c.get("created_at") or 0), bnder_mod.JST).isoformat(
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
    names = bnder_mod._member_name_by_id(circle)
    local = {r["bnder_comment_id"]: r for r in
             rows(con, "SELECT * FROM comment_authors")}
    out = _local_comment_payload(circle, con, tid) if tid else []
    for c in (task or {}).get("comments") or []:
        cid = str(c.get("id") or "")
        mine = local.get(cid)
        posted_by, text = _split_attribution(c.get("text") or "")
        if mine and mine.get("discord_id"):
            author_id, author_name = canonical_person(
                mine.get("discord_id"), mine.get("name"))
            author_name = names.get(author_id) or author_name \
                or author_id
        elif posted_by:
            # Posted from Project Tracker but the local author
            # record is gone (another deployment, restored DB):
            # the attribution line is the only record of who
            # wrote it. The Bnder author_id is the API key owner,
            # not this person, so it must not be shown or treated
            # as "mine" for editing.
            author_id, author_name = "", posted_by
        else:
            author_id, author_name = canonical_person(
                str(c.get("author_id") or ""), None)
            author_name = names.get(author_id) or author_name \
                or author_id
        out.append({
            "id": cid,
            "text": text,
            "author_id": author_id,
            "author_name": author_name,
            "created_at": c.get("created_at"),
        })
    atts = _attachments_by_ref(con, tid) if tid else {}
    for c in out:
        c["attachments"] = atts.get(c["id"], [])
    out.sort(key=lambda c: _comment_time(c["created_at"]))
    for i, c in enumerate(out, 1):
        c["number"] = i
    return out

def _bnder_task(circle, row):
    guild = CIRCLE_IDS[circle]
    project_id = str(row["bnder_project_id"] or "default")
    code, data = members_mod._bnder_request(
        circle, "GET",
        f"/consumer/v1/guilds/{guild}/projects/{project_id}"
        f"/tasks/{row['bnder_task_id']}")
    return code, data, project_id

def _repair_bnder_attribution(circle, con, row, data, project_id):
    """Add the attribution line to comments posted from here
    before it existed, where Bnder shows the API key owner but
    comment_authors knows the real poster. Best effort and
    capped per read, so opening a ticket with a long history
    does not turn into dozens of PATCHes; the rest are repaired
    on later reads. A comment too long to fit the line inside
    Bnder's 4000-character limit is left alone rather than
    truncated. Returns the (possibly refreshed) task data."""
    local = {r["bnder_comment_id"]: r for r in
             rows(con, "SELECT * FROM comment_authors")}
    if not local:
        return data
    names = None
    guild = CIRCLE_IDS[circle]
    path = (f"/consumer/v1/guilds/{guild}/projects/{project_id}"
            f"/tasks/{row['bnder_task_id']}/comments")
    repaired = 0
    for c in list((data or {}).get("comments") or []):
        if repaired >= 20:
            break
        cid = str(c.get("id") or "")
        rec = local.get(cid)
        if not rec or not rec.get("discord_id"):
            continue
        if canonical_id(rec["discord_id"]) == canonical_id(
                str(c.get("author_id") or "")):
            continue  # Bnder already shows the real poster
        posted_by, _text = _split_attribution(c.get("text") or "")
        if posted_by:
            continue
        if names is None:
            names = bnder_mod._member_name_by_id(circle)
        author_id, author_name = canonical_person(
            rec.get("discord_id"), rec.get("name"))
        display = names.get(author_id) or author_name or author_id
        original = str(c.get("text") or "")
        new_text = _bnder_comment_text(display, original)
        prefix_len = len(new_text.split("\n", 1)[0]) + 1
        if not original or prefix_len + len(original) > 4000:
            continue
        code, updated = members_mod._bnder_request(
            circle, "PATCH", path,
            {"comment_id": cid, "text": new_text})
        if code not in (200, 201, 204) \
                or not isinstance(updated, dict):
            break  # do not hammer Bnder on every read
        data = updated
        repaired += 1
    return data

def ticket_comments(circle, tid):
    con = db(circle)
    _migrate_legacy(circle, con)
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    if not members_mod.bnder_configured(circle):
        return 200, {"linked": False, "local": True,
                     "bnder_configured": False,
                     "comments": _comment_payload(circle, con, None, tid)}
    if not row["bnder_task_id"]:
        return 200, {"linked": False, "local": False,
                     "bnder_configured": True,
                     "comments": _comment_payload(circle, con, None, tid)}
    code, data, project_id = _bnder_task(circle, row)
    if code != 200 or not isinstance(data, dict):
        return 502, {"error": "bnder comments failed", "http": code}
    data = _repair_bnder_attribution(circle, con, row, data,
                                     project_id)
    return 200, {"linked": True, "local": False,
                 "bnder_configured": True,
                 "comments": _comment_payload(circle, con, data, tid)}

def ticket_comment_create(circle, tid, fields, actor_id=None, actor_name=None):
    text = str(fields.get("text") or "").strip()
    files, err = _parse_attachments(fields)
    if err:
        return 400, {"error": err}
    uploads, err = _resolve_uploads(
        circle, tid, fields.get("attachment_uploads"), actor_id)
    if err:
        return 400, {"error": err}
    if len(files) + len(uploads) > ATTACH_MAX_FILES:
        return 400, {"error": "too many attachments"}
    if not text and not files and not uploads:
        return 400, {"error": "text is required"}
    con = db(circle)
    row = con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 404, {"error": "ticket not found"}
    if not members_mod.bnder_configured(circle):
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
        _store_attachments(circle, con, tid,
                           "local-" + str(cur.lastrowid), files)
        _store_uploaded(circle, con, tid,
                        "local-" + str(cur.lastrowid), uploads)
        reminders_mod.notify_new_comment(circle, tid, cur.lastrowid, actor_id,
                           actor_name, recipients)
        return 201, {"linked": False, "local": True,
                     "bnder_configured": False,
                     "comments": _comment_payload(circle, con, None, tid)}
    if not row["bnder_task_id"]:
        # Explicit user action, same as saving: an unlinked ticket is
        # created in Bnder first, then the comment lands on it.
        code, obj = tickets_mod.ticket_update(circle, tid, {"title": row["title"]},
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
    body_text = text or " / ".join(
        [n for n, _d in files]
        + [n for n, _s, _st, _u in uploads])
    if not actor_name and actor_id:
        actor_name = bnder_mod._member_name_by_id(circle).get(
            canonical_id(actor_id)) or ""
    sent_text = _bnder_comment_text(actor_name, body_text,
                                    actor_id or "")
    code, data = members_mod._bnder_request(
        circle, "POST",
        f"/consumer/v1/guilds/{guild}/projects/{project_id}"
        f"/tasks/{row['bnder_task_id']}/comments",
        {"text": sent_text})
    if code not in (200, 201) or not isinstance(data, dict):
        return 502, {"error": "bnder comment failed", "http": code,
                     "detail": data}
    # Record exactly the comment just posted as this actor's.
    # Recording every comment missing from the "before" snapshot
    # would also claim comments other people posted in between
    # (and, when that snapshot fetch failed, the whole history).
    fresh = [c for c in data.get("comments") or []
             if str(c.get("id") or "")
             and str(c.get("id")) not in before_ids]
    exact = [c for c in fresh
             if str(c.get("text") or "") == sent_text]
    pool = exact or fresh
    new_cid = ""
    if pool:
        chosen = max(pool, key=lambda c: _comment_time(
            c.get("created_at")))
        new_cid = str(chosen.get("id") or "")
        con.execute(
            "INSERT OR REPLACE INTO comment_authors"
            "(bnder_comment_id,discord_id,name) VALUES(?,?,?)",
            (new_cid, str(actor_id or ""), actor_name or ""))
    con.commit()
    if files and new_cid:
        _store_attachments(circle, con, tid, new_cid, files)
    if uploads and new_cid:
        _store_uploaded(circle, con, tid, new_cid, uploads)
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
            _delete_attachments(circle, con, tid, cid)
            con.execute("DELETE FROM ticket_comments WHERE id=?",
                        (local_id,))
        else:
            con.execute("UPDATE ticket_comments SET text=? WHERE id=?",
                        (text[:4000], local_id))
        con.commit()
        return 200, {"linked": bool(row["bnder_task_id"]),
                     "local": True,
                     "bnder_configured": members_mod.bnder_configured(circle),
                     "comments": _comment_payload(circle, con, None, tid)
                     if not row["bnder_task_id"] else None}
    # Bnder comment.
    if not members_mod.bnder_configured(circle) or not row["bnder_task_id"]:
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
        code, data = members_mod._bnder_request(circle, "DELETE", path,
                                    {"comment_id": cid})
    else:
        # Editing must not drop the attribution line: Bnder
        # would go back to showing only the API key owner.
        names = bnder_mod._member_name_by_id(circle)
        display = names.get(author) or (rec["name"] if rec else "") \
            or author
        code, data = members_mod._bnder_request(circle, "PATCH", path,
                                    {"comment_id": cid,
                                     "text": _bnder_comment_text(
                                         display, text)})
    if code not in (200, 201, 204) or not isinstance(data, dict):
        return 502, {"error": "bnder comment update failed",
                     "http": code, "detail": data}
    if delete:
        _delete_attachments(circle, con, tid, cid)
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

__all__ = ['ATTACH_MAX_BYTES', 'ATTACH_MAX_FILES', 'ATTACH_MAX_TOTAL', '_attachment_author', '_attachment_row', '_attachment_token_ok', '_attachments_by_ref', '_bnder_task', '_bnder_comment_text', '_comment_payload', '_comment_time', '_repair_bnder_attribution', '_split_attribution', '_delete_attachments', '_local_comment_payload', '_migrate_legacy', '_parse_attachments', '_store_attachments', 'comment_attachment_download', 'comment_attachment_link', 'comment_attachment_modify', 'comment_attachment_save_to_drive', 'comment_attachment_upload_chunk', 'comment_attachment_upload_finish', 'comment_attachment_upload_start', 'ATTACH_CHUNK_BYTES', 'ticket_comment_create', 'ticket_comment_modify', 'ticket_comments']
