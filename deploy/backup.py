#!/usr/bin/env python3
"""Encrypted off-host-ready backup of Project Tracker state.

Creates one archive containing consistent SQLite snapshots (via the
SQLite backup API, safe while the CGI is serving), comment
attachments and a SHA-256 manifest.  Preview caches, edit/upload
sessions, locks and logs are regenerable or transient and excluded.
Secrets (.env, Google service-account key) are excluded unless
--include-secrets is given, which requires encryption.

Encryption uses `openssl enc -aes-256-cbc -pbkdf2` with the
passphrase taken from the PT_BACKUP_PASSPHRASE environment variable
(never from argv, so it does not show in `ps`).  Keep that passphrase
somewhere that survives the host (password manager); a backup whose
passphrase only exists on the same host is not a backup.

Usage:
  PT_BACKUP_PASSPHRASE=... python3 deploy/backup.py \
      --app-dir ~/project-tracker --out-dir ~/project-tracker-backups \
      --keep 14
  PT_BACKUP_PASSPHRASE=... python3 deploy/backup.py --restore \
      ARCHIVE.enc --target /path/to/new-app-dir

Off-host copy: when PT_R2_BUCKET / PT_R2_ACCESS_KEY_ID /
PT_R2_SECRET_ACCESS_KEY and PT_R2_ACCOUNT_ID (or PT_R2_ENDPOINT)
are set, the archive is uploaded to Cloudflare R2 (S3-compatible,
stdlib SigV4, no boto3), verified with HEAD, and older objects
under the prefix are pruned to --keep generations.  Settings are
read from the environment or from --env-file (default
~/project-tracker/.backup.env, KEY=VALUE lines, mode 600; keep the
passphrase and R2 secret there, never in the crontab).  With
--require-r2 a missing/failing upload exits nonzero so cron logs
show it instead of silently keeping only the local copy.
See docs/disaster-recovery.md for setup and the failover plan.
"""
import argparse, datetime, hashlib, hmac, json, os, shutil, sqlite3
import subprocess, sys, tarfile, tempfile, time
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

EXCLUDE_DIRS = {"preview-cache", "comment-attachment-uploads"}
EXCLUDE_FILES = {"google-service-account.json", "interactions.log",
                 "edit_sessions.json", "upload_sessions.json",
                 "file_locks.json", "pending_lifts.json",
                 "delta_sessions.json"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot_db(src, dst):
    con = sqlite3.connect("file:%s?mode=ro" % src, uri=True)
    try:
        out = sqlite3.connect(dst)
        try:
            con.backup(out)
        finally:
            out.close()
    finally:
        con.close()
    chk = sqlite3.connect("file:%s?mode=ro" % dst, uri=True)
    try:
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        chk.close()
    if ok != "ok":
        raise RuntimeError("integrity_check failed for %s: %s" % (src, ok))


def collect(app_dir, stage, include_secrets):
    data = os.path.join(app_dir, "data")
    if not os.path.isdir(data):
        raise RuntimeError("no data directory under %s" % app_dir)
    files = []
    for root, dirs, names in os.walk(data):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for name in names:
            if name in EXCLUDE_FILES or name.endswith(("-wal", "-shm")):
                continue
            src = os.path.join(root, name)
            rel = os.path.relpath(src, app_dir)
            dst = os.path.join(stage, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if name.endswith(".db"):
                snapshot_db(src, dst)
            else:
                shutil.copy2(src, dst)
            files.append(rel)
    if include_secrets:
        for name in (".env", os.path.join("data",
                                          "google-service-account.json")):
            src = os.path.join(app_dir, name)
            if os.path.isfile(src):
                dst = os.path.join(stage, name)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                files.append(name)
    manifest = {"created_at": int(time.time()),
                "include_secrets": bool(include_secrets),
                "files": {rel: sha256(os.path.join(stage, rel))
                          for rel in sorted(files)}}
    with open(os.path.join(stage, "MANIFEST.json"), "w") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    return manifest


def openssl(args, passphrase):
    env = dict(os.environ, PT_BACKUP_PASSPHRASE=passphrase)
    subprocess.run(["openssl"] + args, check=True, env=env,
                   capture_output=True)


def create(app_dir, out_dir, keep, include_secrets, passphrase):
    if include_secrets and not passphrase:
        raise RuntimeError("--include-secrets requires "
                           "PT_BACKUP_PASSPHRASE")
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    suffix = ".tar.gz.enc" if passphrase else ".tar.gz"
    final = os.path.join(out_dir, "project-tracker-%s%s" % (stamp, suffix))
    with tempfile.TemporaryDirectory() as tmp:
        stage = os.path.join(tmp, "stage")
        os.makedirs(stage)
        manifest = collect(app_dir, stage, include_secrets)
        plain = os.path.join(tmp, "backup.tar.gz")
        with tarfile.open(plain, "w:gz") as tar:
            tar.add(stage, arcname=".")
        if passphrase:
            openssl(["enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                     "-in", plain, "-out", final,
                     "-pass", "env:PT_BACKUP_PASSPHRASE"], passphrase)
        else:
            shutil.copy2(plain, final)
    os.chmod(final, 0o600)
    # Retention: keep the newest `keep` archives of either kind.
    archives = sorted(
        (os.path.join(out_dir, n) for n in os.listdir(out_dir)
         if n.startswith("project-tracker-")
         and (n.endswith(".tar.gz") or n.endswith(".tar.gz.enc"))),
        key=os.path.getmtime)
    for old in archives[:-keep] if keep > 0 else []:
        os.remove(old)
    print(json.dumps({"archive": final, "bytes": os.path.getsize(final),
                      "files": len(manifest["files"]),
                      "encrypted": bool(passphrase)}))
    return final


def restore(archive, target, passphrase):
    if os.path.exists(target) and os.listdir(target):
        raise RuntimeError("target %s is not empty; refusing" % target)
    os.makedirs(target, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        plain = archive
        if archive.endswith(".enc"):
            if not passphrase:
                raise RuntimeError("encrypted archive needs "
                                   "PT_BACKUP_PASSPHRASE")
            plain = os.path.join(tmp, "backup.tar.gz")
            openssl(["enc", "-d", "-aes-256-cbc", "-pbkdf2",
                     "-in", archive, "-out", plain,
                     "-pass", "env:PT_BACKUP_PASSPHRASE"], passphrase)
        with tarfile.open(plain) as tar:
            members = tar.getmembers()
            for m in members:
                dest = os.path.normpath(os.path.join(target, m.name))
                if not dest.startswith(os.path.normpath(target)):
                    raise RuntimeError("unsafe path in archive: %s" % m.name)
            tar.extractall(target)
    with open(os.path.join(target, "MANIFEST.json")) as f:
        manifest = json.load(f)
    bad = [rel for rel, digest in manifest["files"].items()
           if sha256(os.path.join(target, rel)) != digest]
    if bad:
        raise RuntimeError("checksum mismatch: %s" % ", ".join(bad))
    for rel in manifest["files"]:
        if rel.endswith(".db"):
            con = sqlite3.connect(
                "file:%s?mode=ro" % os.path.join(target, rel), uri=True)
            try:
                ok = con.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                con.close()
            if ok != "ok":
                raise RuntimeError("integrity_check failed: %s" % rel)
    print(json.dumps({"restored_to": target,
                      "files": len(manifest["files"]),
                      "include_secrets": manifest["include_secrets"]}))

# --- Cloudflare R2 (S3-compatible) upload, stdlib only -------------

def load_env_file(path):
    """KEY=VALUE lines into os.environ (existing values win)."""
    if not path or not os.path.isfile(path):
        return False
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(),
                                  value.strip().strip("'\""))
    return True


def r2_config():
    bucket = os.environ.get("PT_R2_BUCKET", "")
    access = os.environ.get("PT_R2_ACCESS_KEY_ID", "")
    secret = os.environ.get("PT_R2_SECRET_ACCESS_KEY", "")
    endpoint = os.environ.get("PT_R2_ENDPOINT", "")
    account = os.environ.get("PT_R2_ACCOUNT_ID", "")
    if not endpoint and account:
        endpoint = "https://%s.r2.cloudflarestorage.com" % account
    if not (bucket and access and secret and endpoint):
        return None
    return {"bucket": bucket, "access": access, "secret": secret,
            "endpoint": endpoint.rstrip("/"),
            "prefix": os.environ.get("PT_R2_PREFIX",
                                     "project-tracker/")}


def _sigv4(cfg, method, url, payload_hash, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amzdate = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = now.strftime("%Y%m%d")
    parts = urllib.parse.urlsplit(url)
    canonical_uri = urllib.parse.quote(parts.path, safe="/~")
    query = sorted(urllib.parse.parse_qsl(parts.query,
                                           keep_blank_values=True))
    canonical_qs = "&".join(
        "%s=%s" % (urllib.parse.quote(k, safe="~"),
                   urllib.parse.quote(v, safe="~")) for k, v in query)
    headers = {"host": parts.netloc, "x-amz-content-sha256":
               payload_hash, "x-amz-date": amzdate}
    canonical_headers = "".join("%s:%s\n" % (k, headers[k])
                                for k in sorted(headers))
    signed = ";".join(sorted(headers))
    canonical = "\n".join([method, canonical_uri, canonical_qs,
                           canonical_headers, signed, payload_hash])
    scope = "%s/auto/s3/aws4_request" % datestamp
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amzdate, scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])

    def sign(key, msg):
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k = sign(("AWS4" + cfg["secret"]).encode(), datestamp)
    k = sign(k, "auto"); k = sign(k, "s3"); k = sign(k, "aws4_request")
    signature = hmac.new(k, to_sign.encode(),
                         hashlib.sha256).hexdigest()
    headers["Authorization"] = (
        "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, "
        "Signature=%s" % (cfg["access"], scope, signed, signature))
    return headers


def _r2_request(cfg, method, key="", query="", body=None,
                payload_hash=None):
    url = "%s/%s/%s" % (cfg["endpoint"], cfg["bucket"],
                         urllib.parse.quote(key, safe="/~"))
    if query:
        url += "?" + query
    if payload_hash is None:
        payload_hash = hashlib.sha256(body or b"").hexdigest()
    headers = _sigv4(cfg, method, url, payload_hash)
    req = urllib.request.Request(url, data=body, method=method,
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.status, resp.headers, resp.read()


def r2_upload(cfg, archive, keep):
    """PUT one archive, HEAD-verify size, prune to `keep` objects."""
    key = cfg["prefix"] + os.path.basename(archive)
    size = os.path.getsize(archive)
    last = None
    for attempt in range(3):
        try:
            with open(archive, "rb") as f:
                body = f.read()
            _r2_request(cfg, "PUT", key, body=body)
            _st, headers, _b = _r2_request(
                cfg, "HEAD", key,
                payload_hash=hashlib.sha256(b"").hexdigest())
            remote = int(headers.get("Content-Length", "-1"))
            if remote != size:
                raise RuntimeError("R2 size mismatch: local %d "
                                   "remote %d" % (size, remote))
            break
        except Exception as exc:  # retry transient network/5xx
            last = exc
            if attempt < 2:
                time.sleep(5 * (attempt + 1))
    else:
        raise RuntimeError("R2 upload failed: %s" % last)
    pruned = []
    if keep > 0:
        query = urllib.parse.urlencode(
            {"list-type": "2", "prefix": cfg["prefix"]})
        _st, _h, data = _r2_request(cfg, "GET", "", query=query)
        root = ET.fromstring(data)
        ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
        keys = sorted(
            (el.text for el in root.findall(".//s3:Key", ns)
             if el.text and el.text.rsplit("/", 1)[-1]
             .startswith("project-tracker-")),
            reverse=True)  # timestamped names sort chronologically
        for old in keys[keep:]:
            _r2_request(cfg, "DELETE", old)
            pruned.append(old)
    return {"r2_key": key, "r2_bytes": size, "r2_pruned": pruned}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--app-dir", default=os.path.expanduser(
        "~/project-tracker"))
    p.add_argument("--out-dir", default=os.path.expanduser(
        "~/project-tracker-backups"))
    p.add_argument("--keep", type=int, default=14)
    p.add_argument("--include-secrets", action="store_true")
    p.add_argument("--restore", metavar="ARCHIVE")
    p.add_argument("--target")
    p.add_argument("--env-file", default=os.path.expanduser(
        "~/project-tracker/.backup.env"))
    p.add_argument("--require-r2", action="store_true",
                   help="fail if R2 upload is not configured/done")
    p.add_argument("--upload", metavar="ARCHIVE",
                   help="upload an existing archive to R2 only")
    a = p.parse_args(argv)
    load_env_file(a.env_file)
    passphrase = os.environ.get("PT_BACKUP_PASSPHRASE", "")
    if not passphrase and os.environ.get("PT_BACKUP_PASSPHRASE_FILE"):
        with open(os.environ["PT_BACKUP_PASSPHRASE_FILE"]) as f:
            passphrase = f.read().strip()
    if a.restore:
        if not a.target:
            p.error("--restore needs --target")
        restore(a.restore, a.target, passphrase)
        return
    archive = a.upload or create(a.app_dir, a.out_dir, a.keep,
                                 a.include_secrets, passphrase)
    cfg = r2_config()
    if cfg is None:
        msg = {"r2": "skipped (PT_R2_* not configured)"}
        print(json.dumps(msg))
        if a.require_r2:
            raise RuntimeError(msg["r2"])
        return
    print(json.dumps(r2_upload(cfg, archive, a.keep)))


if __name__ == "__main__":
    main()
