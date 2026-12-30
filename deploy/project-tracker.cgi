#!/usr/bin/env python3
# CGI entry for shared hosting (the hosting provider): place under <docroot>/api/project-tracker/
# Backend + data live outside the docroot (PROJECT_TRACKER_HOME, default
# ~/project-tracker) so DB/source are not web-downloadable. chmod +x.
# Circle identifier is the numeric Discord guild ID (?circle=<guild_id>);
# internal slugs are accepted as a backward-compatible alias. The ID is an
# identifier only, not authentication. Discord Activity auth is enabled
# by DISCORD_CLIENT_ID / DISCORD_CLIENT_SECRET / SESSION_SECRET in
# ~/project-tracker/.env (outside docroot, chmod 600); unset = login
# disabled (local use only). Viewing requires Activity auth as a
# member of the server; browser login was abolished 2026-12-29.
import os, sys
HOME = os.environ.get("PROJECT_TRACKER_HOME", os.path.expanduser("~/project-tracker"))
sys.path.insert(0, os.path.join(HOME, "backend"))
os.environ.setdefault("DATA_DIR", os.path.join(HOME, "data"))
os.environ.setdefault("PROJECT_TRACKER_ENV", os.path.join(HOME, ".env"))
from wsgiref.handlers import CGIHandler
import gzip, json
from urllib.parse import parse_qs
import app as A

def wsgi(environ, start_response):
    path = environ.get("PATH_INFO", "/") or "/"
    q = parse_qs(environ.get("QUERY_STRING", ""))
    method = environ.get("REQUEST_METHOD", "GET")
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    body = environ["wsgi.input"].read(length) if length else b""
    headers = {}
    if environ.get("HTTP_ORIGIN"):
        headers["origin"] = environ["HTTP_ORIGIN"]
    if environ.get("HTTP_COOKIE"):
        headers["cookie"] = environ["HTTP_COOKIE"]
    if environ.get("HTTP_X_SIGNATURE_ED25519"):
        headers["x-signature-ed25519"] = environ["HTTP_X_SIGNATURE_ED25519"]
    if environ.get("HTTP_X_SIGNATURE_TIMESTAMP"):
        headers["x-signature-timestamp"] = environ["HTTP_X_SIGNATURE_TIMESTAMP"]
    if environ.get("HTTP_X_PT_SESSION"):
        headers["x-pt-session"] = environ["HTTP_X_PT_SESSION"]
    if environ.get("HTTP_X_EDIT_TOKEN"):
        headers["x-edit-token"] = environ["HTTP_X_EDIT_TOKEN"]
    if environ.get("HTTP_X_LAUNCH_RECORD_SECRET"):
        headers["x-launch-record-secret"] = \
            environ["HTTP_X_LAUNCH_RECORD_SECRET"]
    code, hdrs, obj = A.handle(method, path, q, headers, body)
    # obj is a dict (JSON) except file-open, which returns raw bytes
    # with its own Content-Type / Content-Disposition headers, and
    # large attachment downloads, which return a chunk iterator
    # with Content-Length already set (never held whole in memory).
    if obj is not None and not isinstance(obj, (bytes, dict, list, str)):
        reasons = {200: "OK", 404: "Not Found"}
        start_response(f"{code} {reasons.get(code, 'OK')}", list(hdrs))
        return obj
    data = obj if isinstance(obj, bytes) else \
        b"" if obj is None else json.dumps(obj, ensure_ascii=False).encode()
    # A 1000-ticket dashboard is a few hundred KB of JSON; gzip
    # cuts it to roughly a tenth. Only for JSON we generated.
    if not isinstance(obj, bytes) and len(data) > 4096 and \
            "gzip" in environ.get("HTTP_ACCEPT_ENCODING", ""):
        data = gzip.compress(data, 6)
        hdrs = list(hdrs) + [("Content-Encoding", "gzip"),
                             ("Vary", "Accept-Encoding")]
    reasons = {200: "OK", 201: "Created", 204: "No Content", 302: "Found",
               400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
               404: "Not Found", 413: "Payload Too Large",
               502: "Bad Gateway", 503: "Service Unavailable"}
    out = list(hdrs)
    if obj is not None and not any(
            k.lower() == "content-type" for k, _v in hdrs):
        out.append(("Content-Type", "application/json; charset=utf-8"))
    if not any(k.lower() == "content-length" for k, _v in out):
        out.append(("Content-Length", str(len(data))))
    start_response(f"{code} {reasons.get(code, 'OK')}", out)
    return [data]

CGIHandler().run(wsgi)
