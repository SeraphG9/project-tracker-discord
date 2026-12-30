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

The archive is meant to be copied off the host (object storage such
as Cloudflare R2 / Backblaze B2, another server, local disk).  This
script only creates/verifies/restores it; see
docs/disaster-recovery.md for the off-host copy and failover plan.
"""
import argparse, hashlib, json, os, shutil, sqlite3, subprocess, sys
import tarfile, tempfile, time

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
    a = p.parse_args(argv)
    passphrase = os.environ.get("PT_BACKUP_PASSPHRASE", "")
    if not passphrase and os.environ.get("PT_BACKUP_PASSPHRASE_FILE"):
        with open(os.environ["PT_BACKUP_PASSPHRASE_FILE"]) as f:
            passphrase = f.read().strip()
    if a.restore:
        if not a.target:
            p.error("--restore needs --target")
        restore(a.restore, a.target, passphrase)
    else:
        create(a.app_dir, a.out_dir, a.keep, a.include_secrets,
               passphrase)


if __name__ == "__main__":
    main()
