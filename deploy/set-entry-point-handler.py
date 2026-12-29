#!/usr/bin/env python3
"""Switch the Activity Entry Point command to APP_HANDLER so
Discord stops posting a launch message in the channel every time
someone opens Project Tracker. Run once on the server, after
DISCORD_PUBLIC_KEY is in ~/project-tracker/.env, the Interactions
Endpoint URL is saved in the Developer Portal, and
DISCORD_BOT_TOKEN (Project Tracker app's bot token) is in .env.
Reads ~/project-tracker/.env; prints no secrets."""
import json, os, sys, urllib.request

env = {}
path = os.path.expanduser("~/project-tracker/.env")
for line in open(path, encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
app_id = env.get("DISCORD_CLIENT_ID", "")
token = env.get("DISCORD_BOT_TOKEN", "")
if not app_id or not token:
    sys.exit("DISCORD_CLIENT_ID / DISCORD_BOT_TOKEN missing in .env")
if not env.get("DISCORD_PUBLIC_KEY"):
    sys.exit("DISCORD_PUBLIC_KEY missing in .env; set it and the "
             "Interactions Endpoint URL first, or launching breaks")

def call(method, url, body=None):
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bot " + token,
                 "Content-Type": "application/json",
                 "User-Agent": "DiscordBot (https://agent.meta.ai, 1.0)"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"{}")

base = f"https://discord.com/api/v10/applications/{app_id}/commands"
cmds = call("GET", base)
entry = [c for c in cmds if c.get("type") == 4]
if not entry:
    sys.exit("no PRIMARY_ENTRY_POINT command found")
for c in entry:
    print(c["id"], c["name"], "handler", c.get("handler"))
    if c.get("handler") != 1:
        call("PATCH", f"{base}/{c['id']}", {"handler": 1})
        print(" -> handler set to 1 (APP_HANDLER)")
print("done: launches now go to the Interactions endpoint, "
      "which answers LAUNCH_ACTIVITY and posts nothing")
