"""Client debug reports (2026-12-30 user consultation).

The app only runs inside the Discord Activity, so the admin
cannot open DevTools to diagnose a dead button or a failed
API call. The frontend captures errors (window error,
unhandled rejection, console.error, failed API calls) into a
small ring buffer and posts batches here; an admin reads
them back in 管理者設定 -> デバッグ, together with the current
screen state, and can copy the whole thing as text.

Security shape: reports are accepted only from an
authenticated member of the circle they are filed under,
reads only from an admin of that same circle (a circle A
admin cannot read circle B reports), anonymous viewing is
not revived, and the client redacts tokens before sending
(the server additionally truncates every field and caps
count/size, pruning old rows, so the endpoint cannot be
used as free storage)."""
from core import *
import re as _re

DEBUG_MAX_ENTRIES = 20          # per batch
DEBUG_MAX_BYTES = 64 * 1024     # per batch, as stored
DEBUG_KEEP_PER_CIRCLE = 200     # rows kept per circle
DEBUG_FIELD_MAX = 2000          # chars per text field

_TOKENISH = _re.compile(
    r"(token|secret|password|access_token|refresh_token)"
    r"([\"'=:\s]+)[^\"'\s,&}]+", _re.I)


def _clean(value):
    text = str(value or "")[:DEBUG_FIELD_MAX]
    return _TOKENISH.sub(r"\1\2[redacted]", text)


def _debug_db():
    con = _identity_db()
    con.execute(
        "CREATE TABLE IF NOT EXISTS debug_reports("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,circle TEXT,"
        "discord_id TEXT,created_at INTEGER,payload TEXT)")
    con.commit()
    return con


def debug_report(circle, discord_id, fields):
    """Store one batch from an authenticated member. The
    caller (routing) has already checked membership of this
    circle; here only shape and caps are enforced."""
    entries = fields.get("entries")
    if not isinstance(entries, list) or not entries:
        return 400, {"error": "entries is required"}
    clean = []
    for e in entries[:DEBUG_MAX_ENTRIES]:
        if not isinstance(e, dict):
            continue
        clean.append({
            "ts": int(e.get("ts") or 0),
            "type": _clean(e.get("type"))[:40],
            "message": _clean(e.get("message")),
            "stack": _clean(e.get("stack")),
            "context": _clean(e.get("context")),
            "build": _clean(e.get("build"))[:40],
            "scope": _clean(e.get("scope"))[:40],
            "page": _clean(e.get("page"))[:40],
        })
    if not clean:
        return 400, {"error": "entries is required"}
    payload = json.dumps(clean, ensure_ascii=False)
    if len(payload.encode("utf-8")) > DEBUG_MAX_BYTES:
        payload = json.dumps(clean[:5], ensure_ascii=False)
    con = _debug_db()
    con.execute(
        "INSERT INTO debug_reports(circle,discord_id,"
        "created_at,payload) VALUES(?,?,?,?)",
        (circle, str(discord_id or ""), int(time.time()),
         payload))
    con.execute(
        "DELETE FROM debug_reports WHERE circle=? AND id NOT IN"
        " (SELECT id FROM debug_reports WHERE circle=?"
        "  ORDER BY id DESC LIMIT ?)",
        (circle, circle, DEBUG_KEEP_PER_CIRCLE))
    con.commit()
    con.close()
    return 200, {"ok": True, "stored": len(clean)}


def debug_reports(circle, limit=50):
    """Recent reports for one circle, newest first. The
    caller checks the reader is an admin of this circle."""
    limit = max(1, min(int(limit or 50), 200))
    con = _debug_db()
    rows_out = []
    for r in con.execute(
            "SELECT id,discord_id,created_at,payload"
            " FROM debug_reports WHERE circle=?"
            " ORDER BY id DESC LIMIT ?", (circle, limit)):
        try:
            entries = json.loads(r["payload"] or "[]")
        except ValueError:
            entries = []
        rows_out.append({
            "id": r["id"], "discord_id": r["discord_id"],
            "created_at": r["created_at"], "entries": entries})
    con.close()
    return 200, {"reports": rows_out}


__all__ = ["debug_report", "debug_reports"]
