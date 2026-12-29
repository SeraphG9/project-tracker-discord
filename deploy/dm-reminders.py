#!/usr/bin/env python3
"""Send Project Tracker's DM reminders, once a day from cron.

Where Bnder is introduced, its Task Manager already DMs about
task assignment, a deadline due within 12 hours, a missed
deadline, milestones and comments, so this sends only what
Bnder cannot cover (see DM reminders in backend/app.py):
assignment-pending items and assignments, sub assignees'
deadlines, and the main assignee of a ticket not yet in Bnder.
Where Bnder is not introduced for a server (no API key),
Project Tracker covers that share too: every assignee's
deadline and milestones here in the daily run, and assignment
and comment DMs at the moment they happen. One DM per person,
items listed with
a button each that launches the Activity straight to the item
(never a browser URL). A server whose admin turned DM
reminders off in
管理者設定 is skipped.

Run on the server (~/project-tracker/deploy/dm-reminders.py;
the bot token comes from ~/project-tracker/.env, never printed):

    0 0 * * * /usr/bin/python3 ~/project-tracker/deploy/dm-reminders.py >> ~/project-tracker/logs/dm-reminders.log 2>&1

Server time is UTC, so 00:00 UTC is 09:00 JST. --dry-run prints
who would get how many items and sends nothing; a circle slug
or guild ID argument limits the run to that circle.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
for cand in (os.path.join(HERE, "backend"),
             os.path.join(os.path.dirname(HERE), "backend")):
    if os.path.isfile(os.path.join(cand, "app.py")):
        sys.path.insert(0, cand)
        break

import app  # noqa: E402

def main(argv):
    dry_run = "--dry-run" in argv
    args = [a for a in argv if not a.startswith("--")]
    circles = []
    for a in args:
        slug = app.resolve_circle(a)
        if not slug:
            print(f"unknown circle: {a}")
            return 2
        circles.append(slug)
    if not circles:
        circles = list(app.CIRCLES)
    for circle in circles:
        r = app.run_dm_reminders(circle, dry_run=dry_run)
        print(f"{circle}: enabled={r['enabled']} people={r['people']} "
              f"items={r['items']} sent={r['sent']} failed={r['failed']}"
              + (" (dry run)" if dry_run else ""))
        for d in r["detail"]:
            if dry_run:
                print(f"  would DM {d['discord_id']}: {d['items']} item(s)")
            elif not d["ok"]:
                print(f"  DM failed {d['discord_id']}: {d['detail']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
