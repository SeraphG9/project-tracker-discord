#!/usr/bin/env python3
"""Post and pin the Project Tracker launch button in a text channel.

Run on the server after the Project Tracker bot has joined the guild
and can view/send/pin in the target channel. Reads
~/project-tracker/.env; prints no secrets.

The button's MESSAGE_COMPONENT interaction (type 3) goes to the
Interactions Endpoint, which answers LAUNCH_ACTIVITY (type 12),
so the Activity opens in this text channel without joining a
voice call. The button's custom_id carries the guild identifier
from the start -- "launch-project-tracker:<guild_id>", derived
from the channel itself -- and the endpoint checks it against
the interaction's guild_id. Discord also puts guild_id on the
Activity launch URL, which the frontend uses as the circle, so
each server's button opens that server's board.
"""
import json
import os
import sys
import urllib.error
import urllib.request

CHANNEL_ID = sys.argv[1] if len(sys.argv) > 1 else "1586999884819734558"
CUSTOM_ID_PREFIX = "launch-project-tracker"
MESSAGE_CONTENT = (
    "# プロジェクト管理ツール『Project Tracker』\n"
    "Bnder TaskManagerと連携した独自のプロジェクト管理ツールです。\n"
    "チームや自分の今やるべきことを見渡して管理することができます。"
    "アプリ上でタスクやフォーラムの作成・編集も可能です。"
    "あらかじめ設定したGoogleドライブのフォルダのファイルの"
    "作成・編集・削除もできます。"
)

env = {}
path = os.path.expanduser("~/project-tracker/.env")
for line in open(path, encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")

token = env.get("DISCORD_BOT_TOKEN", "")
if not token:
    sys.exit("DISCORD_BOT_TOKEN missing in .env")


def call(method, url, body=None):
    request = urllib.request.Request(
        url,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Bot " + token,
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (https://agent.meta.ai, 1.0)",
        },
    )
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


def has_launch_button(message, custom_id):
    for row in message.get("components") or []:
        for component in row.get("components") or []:
            if component.get("custom_id") == custom_id:
                return True
    return False


base = f"https://discord.com/api/v10/channels/{CHANNEL_ID}"

status, channel = call("GET", base)
if status != 200:
    sys.exit(
        f"cannot access channel {CHANNEL_ID}: HTTP {status} "
        f"{channel.get('message', channel)}; invite the Project Tracker "
        "bot to the guild and grant it access to this channel first"
    )
guild_id = channel.get("guild_id")
if not guild_id:
    sys.exit(f"channel {CHANNEL_ID} has no guild_id; "
             "the launch button belongs in a guild text channel")
custom_id = f"{CUSTOM_ID_PREFIX}:{guild_id}"
print("channel", channel.get("id"), channel.get("name"),
      "guild", guild_id, "custom_id", custom_id)

status, pins = call("GET", f"{base}/messages/pins?limit=50")
if status == 200:
    for item in pins.get("items") or []:
        message = item.get("message") or {}
        if has_launch_button(message, custom_id):
            message_id = message.get("id")
            if message.get("content") != MESSAGE_CONTENT:
                status, result = call(
                    "PATCH", f"{base}/messages/{message_id}",
                    {"content": MESSAGE_CONTENT},
                )
                if status != 200:
                    sys.exit(
                        f"update failed for pinned {message_id}: "
                        f"HTTP {status} {result.get('message', result)}"
                    )
                print("updated pinned:", message_id)
            else:
                print("already pinned:", message_id)
            raise SystemExit(0)
else:
    print("pin lookup failed", status, pins.get("message", pins))

status, message = call("POST", f"{base}/messages", {
    "content": MESSAGE_CONTENT,
    "components": [{
        "type": 1,
        "components": [{
            "type": 2,
            "style": 1,
            "label": "起動",
            "custom_id": custom_id,
        }],
    }],
    "allowed_mentions": {"parse": []},
})
if status not in (200, 201):
    sys.exit(f"post failed: HTTP {status} {message.get('message', message)}")

message_id = message["id"]
print("posted", message_id)

status, result = call("PUT", f"{base}/messages/pins/{message_id}")
if status == 404:
    # Older API route, kept as a fallback.
    status, result = call("PUT", f"{base}/pins/{message_id}")
if status not in (200, 201, 204):
    sys.exit(
        f"posted {message_id} but pin failed: HTTP {status} "
        f"{result.get('message', result)}"
    )
print("pinned", message_id)
