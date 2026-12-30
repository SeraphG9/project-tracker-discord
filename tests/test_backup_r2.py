"""Stub tests for deploy/backup.py R2 upload (no network)."""
import hashlib, io, os, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "deploy"))
import backup

fails = []
def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        fails.append(name)

# env-file loading: existing environment wins, quotes stripped
with tempfile.TemporaryDirectory() as tmp:
    envf = os.path.join(tmp, ".backup.env")
    with open(envf, "w") as f:
        f.write("# comment\nPT_R2_BUCKET='my-bucket'\n"
                "PT_R2_PREFIX=project-tracker/\n")
    os.environ.pop("PT_R2_BUCKET", None)
    os.environ["PT_R2_PREFIX"] = "preset/"
    check("env file loads", backup.load_env_file(envf))
    check("env file value", os.environ["PT_R2_BUCKET"] == "my-bucket")
    check("env file no override",
          os.environ["PT_R2_PREFIX"] == "preset/")
    del os.environ["PT_R2_BUCKET"], os.environ["PT_R2_PREFIX"]

# config: incomplete -> None; account id builds endpoint
for k in list(os.environ):
    if k.startswith("PT_R2_"):
        del os.environ[k]
check("r2 unconfigured", backup.r2_config() is None)
os.environ.update(PT_R2_BUCKET="b", PT_R2_ACCESS_KEY_ID="ak",
                  PT_R2_SECRET_ACCESS_KEY="sk",
                  PT_R2_ACCOUNT_ID="acct123")
cfg = backup.r2_config()
check("r2 endpoint from account",
      cfg["endpoint"] == "https://acct123.r2.cloudflarestorage.com")
check("r2 default prefix", cfg["prefix"] == "project-tracker/")

# SigV4 header shape (deterministic given fixed time)
import datetime
now = datetime.datetime(2026, 12, 30, 4, 17,
                        tzinfo=datetime.timezone.utc)
h = backup._sigv4(cfg, "PUT",
                  cfg["endpoint"] + "/b/project-tracker/x.tar.gz.enc",
                  hashlib.sha256(b"data").hexdigest(), now=now)
check("sigv4 auth header",
      h["Authorization"].startswith(
          "AWS4-HMAC-SHA256 Credential=ak/20261230/auto/s3/"
          "aws4_request, SignedHeaders=host;x-amz-content-sha256;"
          "x-amz-date, Signature="))
check("sigv4 signature hex",
      len(h["Authorization"].rsplit("=", 1)[1]) == 64)

# upload flow with a fake transport: PUT, HEAD verify, list, prune
calls = []
class FakeResp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status, self.headers, self._body = status, headers or {}, body
    def read(self):
        return self._body
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False

archive_bytes = b"archive-content"
listing = (b'<?xml version="1.0"?><ListBucketResult '
           b'xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
           b"<Contents><Key>project-tracker/project-tracker-"
           b"20261230-041700.tar.gz.enc</Key></Contents>"
           b"<Contents><Key>project-tracker/project-tracker-"
           b"20261229-041700.tar.gz.enc</Key></Contents>"
           b"<Contents><Key>project-tracker/project-tracker-"
           b"20261228-041700.tar.gz.enc</Key></Contents>"
           b"<Contents><Key>kft/kft-backup.tar.gz</Key></Contents>"
           b"</ListBucketResult>")

def fake_urlopen(req, timeout=None):
    calls.append((req.get_method(), req.full_url))
    if req.get_method() == "HEAD":
        return FakeResp(headers={
            "Content-Length": str(len(archive_bytes))})
    if req.get_method() == "GET":
        return FakeResp(body=listing)
    return FakeResp()

real_urlopen = backup.urllib.request.urlopen
backup.urllib.request.urlopen = fake_urlopen
try:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(
            tmp, "project-tracker-20261230-041700.tar.gz.enc")
        with open(path, "wb") as f:
            f.write(archive_bytes)
        result = backup.r2_upload(cfg, path, keep=2)
finally:
    backup.urllib.request.urlopen = real_urlopen

methods = [m for m, _u in calls]
check("upload put+head+list+delete",
      methods == ["PUT", "HEAD", "GET", "DELETE"])
check("upload key", result["r2_key"] ==
      "project-tracker/project-tracker-20261230-041700.tar.gz.enc")
check("prune oldest only, kft untouched",
      result["r2_pruned"] == [
          "project-tracker/project-tracker-20261228-041700.tar.gz.enc"]
      and "kft" not in calls[-1][1])

print("FAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
