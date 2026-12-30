#!/usr/bin/env python3
"""Register the Project Tracker slash commands (global).

/project-tracker-setup installs the launch button; /assign
files a ticket (title + assignee only) and /discuss starts a
topic (title + body, inviting named people/roles) without
launching the Activity.

Run on the server (reads ~/project-tracker/.env; prints no
secrets). Idempotent: creates each command if missing, patches
it if present, and never touches the PRIMARY_ENTRY_POINT
command. Global commands appear in every server the app is
installed in; who may actually run them (setup: server
administrator / 管理者 role; assign/discuss: the member-role
gate) is enforced by the origin, so no
default_member_permissions is set -- a 管理者 role holder
without Administrator must still be able to run setup.
"""
import json
import os
import sys
import urllib.error
import urllib.request

COMMANDS = [
    {
        "name": "project-tracker-setup",
        "description": "Project Trackerをこのサーバーに設置します"
                       "（説明と起動ボタンをこのチャンネルに投稿）",
        "type": 1,
        "contexts": [0],            # guild channels only
        "integration_types": [0],   # guild install
    },
    {
        "name": "assign",
        "description": "Project Trackerにチケットを作成します"
                       "（詳細は後からTrackerで設定）",
        "type": 1,
        "contexts": [0],
        "integration_types": [0],
        "options": [
            {"name": "title", "description": "チケットのタイトル",
             "type": 3, "required": True, "max_length": 500},
            {"name": "assignee",
             "description": "担当者（省略すると担当未定）",
             "type": 6, "required": False},
        ],
    },
    {
        "name": "discuss",
        "description": "議題のスレッドを作成します",
        "type": 1,
        "contexts": [0],
        "integration_types": [0],
        "options": [
            {"name": "title", "description": "スレッドタイトル",
             "type": 3, "required": True, "max_length": 100},
            {"name": "body", "description": "議題の内容",
             "type": 3, "required": True, "max_length": 2000},
            {"name": "invite",
             "description": "最初からスレッドに入れる人やロール"
                            "（@で指定、複数可）",
             "type": 3, "required": False, "max_length": 500},
        ],
    },
]

env = {}
path = os.path.expanduser("~/project-tracker/.env")
for line in open(path, encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")

app_id = env.get("DISCORD_CLIENT_ID", "")
token = env.get("DISCORD_BOT_TOKEN", "")
if not app_id or not token:
    sys.exit("DISCORD_CLIENT_ID / DISCORD_BOT_TOKEN missing in .env")


def call(method, url, body=None):
    request = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Bot " + token,
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (https://agent.meta.ai, 1.0)",
        })
    try:
        with urllib.request.urlopen(request) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as error:
        raw = error.read().decode(errors="replace")
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {"message": raw[:500]}
        return error.code, payload


base = f"https://discord.com/api/v10/applications/{app_id}/commands"
status, commands = call("GET", base)
if status != 200:
    sys.exit(f"list commands failed: HTTP {status} "
             f"{commands.get('message', commands)}")
for command in COMMANDS:
    existing = [c for c in commands
                if c.get("name") == command["name"]
                and c.get("type") == 1]
    if existing:
        command_id = existing[0]["id"]
        status, result = call("PATCH", f"{base}/{command_id}", command)
        action = "updated"
    else:
        status, result = call("POST", base, command)
        action = "created"
    if status not in (200, 201):
        sys.exit(f"{action} {command['name']} failed: HTTP {status} "
                 f"{result.get('message', result)}")
    print(action, result.get("id"), result.get("name"))
print("global commands can take a while to appear in every server")
