#!/usr/bin/env python3
"""Generate per-function help GIFs and the PAGE_HELP fragment.

The GIFs are screenshots of the real frontend (frontend/index.html
+ frontend/*.js) rendered in headless Chrome against sample
data, with only a mouse cursor moving over the actual controls.
Nothing is drawn that the real screen does not have: no invented
chips, banners, option lists or ghost boxes (2026-12-28 user
report: the previous hand-drawn mock GIFs explained with shapes
that do not exist on the real screen). Help items are grouped by
function, not one per button (same-day user instruction).

    python3 deploy/make-help-gifs.py

Writes frontend/help/<lang>/<item>.gif for ja and en (stale
GIFs are removed): the GIFs match the display language, sample
data included (2026-12-28 user instruction), so the English
help shows the English screen. Also prints the PAGE_HELP JS
fragment (also /tmp/page-help.js) to paste into
frontend/*.js. Requires node and a Chrome/Chromium binary
(CHROME_BIN, or the Playwright cache).
"""
import datetime
import glob
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
JS_FILES = ["config.js", "app.js", "i18n.js", "board.js",
            "ticket.js", "people.js", "files.js", "main.js"]
HELP_DIR = ROOT / "frontend" / "help"
VIEW_W, VIEW_H = 960, 600
GIF_W, GIF_H = 720, 450

MENUS = ["board", "waiting", "timeline", "work", "people",
         "decisions", "files", "admin"]

BODIES = {
    "board": (
        "未着手／進行中／完了のステータス列で、いまの立ち位置が見えます。遅れ・期限間近・期限不明はカードの表示と絞り込みで分かります。「自分の作業」では自分の担当だけが出ます。チケットの作成・編集はポップアップで行います（Bnder TaskManagerと連携済みの場合はそちらにも反映されます）。",
        "To Do / In Progress / Done status columns show where things stand. Overdue, Due Soon and No Due Date show as card tags and filters. My Work shows only your tickets. Tickets are created and edited in a popup (also reflected in Bnder TaskManager where it is linked).",
    ),
    "waiting": (
        "誰かに担当をお願いしていて、返事を待っていることが並びます。ボードの状態ではなく、独立した項目です。合意が取れるまでは、その人の担当や遅れにはなりません。「自分の作業」では自分宛ての分だけが出ます。",
        "Things someone has been asked to take on, still awaiting their answer. This is its own item, not a board status. Until they agree, it is not their assignment or their delay. My Work shows only items addressed to you.",
    ),
    "timeline": (
        "ガントチャートで各作業の期間が見えます。マイルストーンはプロジェクトごとに1列で横並びです（◆、日付と名前のラベル付き、破線がその日付）。マイルストーンがまだ無いプロジェクトでも線が出て、線をクリックして追加できます。期限不明の作業は下に並びます。",
        "A Gantt chart of each period. Milestones sit one row per project, side by side (◆ with a date-and-name label, dashed line at its date). The line shows even for a project with no milestones yet; click it to add one. Tasks with no due date are listed below.",
    ),
    "work": (
        "プロジェクトごとに作業が並び、親チケットの下に子チケットが字下げして続きます。完了済みは畳んであります。「自分の作業」では、この端末だけに保存される個人タスクも使えます。",
        "Tasks are grouped by project, with children indented under their parent. Done items are folded away. In My Work there are also personal tasks saved on this device only.",
    ),
    "people": (
        "組織図はサークル名の下に代表者、その下にセクションごとにリーダーとメンバーが並びます。リーダーは1人で、複数人を上に置きたい場合はサブセクションを重ねます。タスクの割り当て状況では、担当数・遅れ・期限不明・担当依頼中の件数が名前の横に出ます。",
        "The organization chart shows the representative under the circle name, then each section with its leader and members. A section has one leader; nest subsections to put several people over a section. Task Assignments shows assigned, overdue, no-due-date and assignment-pending counts next to each name.",
    ),
    "decisions": (
        "設定されたフォーラムのスレッドだけが議題として並びます。会話から拾うのではなく、スレッドそのものが基準です。個人の未完了タスクにはしません。",
        "Only threads from the chosen forum are topics. They are not picked out of conversation, and they are not turned into personal tasks.",
    ),
    "files": (
        "そのサーバーに設定した共有ドライブのファイルが見えます。Googleログインは不要で、DiscordのActivityから開くと自動で認証されます。操作できるのはサーバーのメンバーだけです。未設定のサーバーでは「ファイル」ボタンがDisabledになります。",
        "Files in the shared drive set for this server. No Google login is needed; opening from the Discord Activity authenticates you automatically. Only server members can operate on files. Where no drive is set, the Files button is disabled.",
    ),
    "admin": (
        "管理者向けの設定はすべてこのタブに集まっています。タブ自体が管理者（管理者ロール保持者とサーバー管理者。管理者ロールが無いサーバーではサーバー管理者だけ）にだけ出ます。",
        "Every admin setting lives in this tab. The tab itself shows only to admins (admin-role holders and server administrators; only server administrators where there is no admin role).",
    ),
}

# Step DSL (executed in the real page by the Node/CDP driver):
#   {"to": <JS expr for element>, "click": True}  move cursor, click
#   {"to": <expr>}                                move cursor only
#   {"do": <JS>}                                  run JS, hold frame
#   {"drag": [<from expr>, <to expr>], "mid": <JS>, "do": <JS>}
#                                                 drag cursor; mid runs
#                                                 at drag start (real
#                                                 drop-target styling),
#                                                 do runs at drop
# Item: (gif, menu, scope, page, steps, ja, en)
def T(text, sel="button"):
    return f"__byText({json.dumps(sel)},{json.dumps(text, ensure_ascii=False)})"

ITEMS = [
    # ---- board: grouped by function ----
    ("board-filter", "board", "team", "board", [
        {"to": "document.querySelector('.filter-selects select')",
         "do": "__setSelect(document.querySelectorAll('.filter-selects select')[0],'p1')"},
        {"to": "document.querySelectorAll('.filter-selects select')[1]",
         "do": "__setSelect(document.querySelectorAll('.filter-selects select')[1],'1')"},
        {"to": T("遅れあり", ".chip"), "click": True},
        {"to": T("フィルタをクリア"), "click": True},
    ],
     "絞り込み：プロジェクト・セクション・メンバーのドロップダウンと、期間の絞り込み（すべて・遅れあり・期間中・7日以内・期限不明・担当未定）で絞れます。セクションは担当者の所属ではなく、チケットに付けたセクションで判定します。「フィルタをクリア」でまとめて解除できます。",
     "Filtering: the Project, Section and Member dropdowns plus the period filter (All / Overdue / In Period / Within 7 Days / No Due Date / Unassigned) narrow the board. Section is judged by the section set on each ticket, not by assignees' memberships. Clear Filters removes them all at once."),
    ("board-tickets", "board", "team", "board", [
        {"to": "document.querySelector('.kcard')", "click": True},
        {"do": "closeDetail(true)"},
        {"to": T("+ チケットを作成"), "click": True},
        {"do": "closeDetail(true)"},
        {"to": "__cardBtn('背景モデル作成','完了')", "click": True},
    ],
     "チケットの操作：カードをクリックするとポップアップで見て編集できます。「+ チケットを作成」で新しいチケットを作れます（タイトル・開始日・終了日・プロジェクトが必須、担当は未定でも可）。カードの「完了」ボタンでその場で完了にできます。",
     "Ticket Operations: click a card to view and edit it in a popup. New Ticket creates a ticket (title, start date, end date and project required; the assignee may stay unassigned). A card's Done button completes it on the spot."),
    ("board-drag", "board", "team", "board", [
        {"drag": ["__card('脚本の清書')", "document.querySelectorAll('.col')[1]"],
         "mid": "document.querySelectorAll('.col')[1].classList.add('drop-target')",
         "do": "DRAG_ID=1; dropOnColumn({preventDefault(){},currentTarget:document.querySelectorAll('.col')[1]},'in_progress')"},
        {"drag": ["__card('資料整理')", "__card('脚本の清書')"],
         "mid": "__card('脚本の清書').classList.add('drop-target')",
         "do": "DRAG_ID=6; dropOn({preventDefault(){},stopPropagation(){},currentTarget:__card('脚本の清書')},1)"},
    ],
     "ドラッグ：カードを別の列へドラッグするとステータスが変わります。タスクを別のタスクに重ねると子チケットになります（親子はこのアプリ上だけの設定です）。",
     "Dragging: drag a card to another column to change its status. Drop a task onto another task to make it a child (parent/child lives only in this app)."),
    ("ticket-edit", "board", "team", "board", [
        {"do": "openDetail(1)"},
        {"to": "document.querySelector('#ticketForm input[name=title]')"},
        {"to": "document.querySelector('#ticketForm select[name=main_assignee]')",
         "do": "document.querySelector('#ticketForm').scrollTop=0; __dlgScroll('select[name=main_assignee]')"},
        {"to": T("+ 副担当を追加")},
        {"to": "document.querySelector('#ticketForm select[name=project_id]')",
         "do": "__dlgScroll('select[name=project_id]')"},
        {"to": T("+ プロジェクトを追加")},
        {"to": "document.querySelector('#ticketForm select[name=section_id]')",
         "do": "__dlgScroll('select[name=section_id]')"},
        {"to": T("+ 子チケットを追加"),
         "do": "__dlgScroll('.subtasks')"},
        {"to": T("保存"),
         "do": "__dlgScroll('.tform-actions')"},
        {"do": "document.querySelector('#ticketForm input[name=title]').value='脚本の清書（改）'; closeDetail()"},
        {"to": "document.querySelector('#confirmDlg .confirm-cancel')", "click": True},
    ],
     "チケットの編集：ポップアップでタイトル・ステータス・開始日・終了日・説明を編集し、「保存」を押すと保存されます。Bnder TaskManagerと連携済みの場合はそちらにも反映されます。主担当は1人、副担当は「+ 副担当を追加」で複数人（このアプリ上だけの設定）。プロジェクト・セクション・親チケットもここで設定し、プロジェクトの追加・編集もポップアップからできます（追加・編集はマネージャーのみ）。子チケットは「+ 子チケットを追加」から作れます。必須項目が空のまま保存するとその欄が赤くなってシェイクし、保存していない変更があるまま閉じようとすると確認が出ます。",
     "Editing a Ticket: title, status, start/end dates and description are edited in the popup and saved (also reflected in Bnder TaskManager where it is linked). One main assignee, several sub assignees via Add Sub Assignee (only in this app). Project, section and parent ticket are set here too, and projects can be added/edited in the popup (managers only). Subtasks are added with Add Subtask. Saving with a required field empty turns it red and shakes it; closing with unsaved changes asks first."),
    ("ticket-comment", "board", "team", "board", [
        {"do": "openDetail(1)"},
        {"to": T("リンクを共有"), "click": True},
        {"to": "document.querySelector('#commentForm textarea')",
         "do": "__dlgScroll('#comments'); document.querySelector('#commentForm textarea').value='清書が終わったら教えてください。'"},
        {"to": T("コメントする"), "click": True},
        {"to": T("削除"), "do": "__dlgScroll('#ticketForm .tform-actions')", "click": True},
        {"to": "document.querySelector('#confirmDlg .confirm-ok')", "click": True},
    ],
     "コメント・リンク・削除：「リンクを共有」で、そのチケットを直接開くActivityのリンクを共有できます（ブラウザではURLをコピーします）。ポップアップの下でコメントを投稿でき、コメント番号をクリックするとそのコメントへのリンクを共有できます。「削除」は確認のうえ消えます（Bnder連携時はBnderからも消えます）。コメントはBnder未導入時もこのアプリに保存され、担当者と既存のコメント投稿者へDMが届きます。自分のコメントは編集でき、削除は本人と管理者ができます。コメントにはファイルを添付できます（1件1GBまで、10件まで）。添付ファイルはこのアプリに保存され、Bnder TaskManagerには反映されません。自分の添付は置き換えと削除ができ、削除は管理者もできます。「Driveへ保存」を押すと、宛先フォルダを選んで共有ドライブへ保存できます。",
     "Comments, Links, Deletion: Share Link shares an Activity link that opens the ticket directly (in a browser it copies the URL). Comments are posted at the bottom of the popup; clicking a comment number shares a link to that comment. Delete removes the ticket after confirmation (from Bnder too, where it is introduced). Comments are kept in this app where Bnder is not introduced, and assignees and previous commenters get a DM. You can edit your own comments; deletion is for the author and admins. Files can be attached to a comment (up to 10 files, 1GB each). Attachments are kept in this app and are not reflected in Bnder TaskManager. You can replace or delete your own attachments, and admins can delete them too. Save to Drive copies an attachment into a folder you choose in the shared drive."),
    # ---- waiting ----
    ("waiting-actions", "waiting", "team", "waiting", [
        {"to": T("タスクを引き受ける"), "click": True},
        {"do": "closeDetail(true)"},
        {"to": "__rowBtn('BGMの方向性','DMでリマインド')"},
        {"to": "__rowBtn('BGMの方向性','完了')", "click": True},
    ],
     "担当依頼中の操作：「タスクを引き受ける」で、自分が主担当になった状態でチケット作成画面が開きます。チケットが作られるとこの項目は自動で完了になります。チケットを作るまでもないものは「完了」で消せます。「DMでリマインド」で対象へ、担当依頼中へ直接起動するボタン付きのDMを送れます（Task Managerにはこの項目が無いため）。返事が無いまま2週間たつと、自動でもDMが届きます。",
     "Assignment Pending: Take This Task opens the ticket creation form with you already set as the main assignee; once the ticket is created, the item completes itself. Done clears an item that does not need a ticket. Remind by DM sends the person a DM with a button that launches the Activity straight to Assignment Pending (Task Manager has no such item). With no answer for 2 weeks, a DM also arrives automatically."),
    # ---- timeline ----
    ("timeline-bars", "timeline", "team", "timeline", [
        {"to": "document.querySelector('.g-bar')", "click": True},
        {"do": "closeDetail(true)"},
        {"drag": ["__bar('背景モデル作成')", "__barAt('背景モデル作成',90)"],
         "do": "__moveTicket(2,7)"},
        {"drag": ["__barEdge('背景モデル作成','end')", "__barAt('背景モデル作成',150)"],
         "do": "__moveTicketEnd(2,7)"},
    ],
     "バーの操作：バーをクリックするとポップアップでチケットを見て編集できます。バーをドラッグすると期間全体が動き、左端・右端をドラッグすると開始日・終了日だけが変わります。どちらも保存されます。Bnder TaskManagerと連携済みの場合はそちらにも反映されます。開始日が無いバーは終了日だけが動きます。",
     "Bars: click a bar to view and edit the ticket in a popup. Dragging a bar moves the whole period; dragging its left or right edge changes only the start or end date. Both are saved. Where Bnder TaskManager is linked, changes are also reflected there. A bar with no start date moves only its end date."),
    ("timeline-view", "timeline", "team", "timeline", [
        {"to": T("日"), "click": True},
        {"to": T("週"), "click": True},
        {"to": T("次へ →"), "click": True},
        {"to": T("今日へ"), "click": True},
        {"drag": ["__tlEmpty(0.35)", "__tlEmpty(0.12)"],
         "do": "document.querySelector('.tl-scroll').scrollLeft=260"},
    ],
     "表示の切り替え：「全体」「年」「月」「週」「日」のボタンで日付を見る単位を切り替えられます（細かい調整は「日」）。「前へ」「次へ」で表示する期間をずらし、「今日へ」で戻ります。チャートは横方向にスクロールでき、何もないところをドラッグしても横に動かせます。名前と日付の列は固定表示です。",
     "View Controls: the All / Year / Month / Week / Day buttons switch the scale dates are viewed at (Day for fine adjustments). Earlier / Later shift the visible window and Today brings it back. The chart scrolls sideways, and dragging an empty part pans it; the name and date columns stay fixed."),
    ("timeline-milestones", "timeline", "team", "timeline", [
        {"to": "document.querySelector('.g-ms-chip')", "click": True},
        {"do": "closeMilestoneChip(true)"},
        {"drag": ["document.querySelector('.g-ms')", "__msAt(90)"],
         "do": "__moveMilestone(1,7)"},
        {"to": "__msLineAt(0.72)", "click": True},
    ],
     "マイルストーン：◆やそのラベルをクリックすると、チップで名前と日付を編集できます。◆やラベルをドラッグすると日付だけが動きます。マイルストーンの線をクリックすると、その日付で追加するチップが出ます。どちらも保存されます。Bnder TaskManagerと連携済みの場合はそちらにも反映されます。Bnder未導入時は、前日と当日にマイルストーンのDMが代表者（未設定なら未完了チケットの主担当）へ届きます。",
     "Milestones: click a ◆ or its label to edit name and date in the chip; drag it to move just the date. Clicking a milestone line opens the chip to add one at that date. Both are saved. Where Bnder TaskManager is linked, changes are also reflected there. Where Bnder is not introduced, a milestone DM goes to the representative (or the undone tickets' main assignees) the day before and on the day."),
    # ---- work ----
    ("work-list", "work", "team", "work", [
        {"to": "document.querySelector('#work .row .linklike')", "click": True},
        {"do": "closeDetail(true)"},
        {"to": "document.querySelector('.filter-selects select')",
         "do": "__setSelect(document.querySelectorAll('.filter-selects select')[0],'p1')"},
        {"to": T("フィルタをクリア"), "click": True},
        {"to": "document.querySelector('#work details summary')", "click": True},
    ],
     "作業一覧：プロジェクトごとに並び、親チケットの下に子チケットが字下げして続きます。タイトルをクリックするとポップアップで見て編集できます。プロジェクト・セクション・メンバーと期間の絞り込みはボードと同じものが使えます。完了した作業は「完了済み」をクリックすると開きます。",
     "All Tasks: grouped by project, children indented under their parent. Click a title to view and edit it in a popup. The same project, section, member and period filters as the board apply. Click Done to unfold completed work."),
    ("personal-tasks", "work", "mine", "work", [
        {"to": "document.querySelector('.personal-add input')",
         "do": "document.querySelector('.personal-add input').value='自分のメモを整理する'; document.querySelector('#personal').scrollIntoView({block:'center'})"},
        {"to": T("追加"), "click": True},
        {"to": "document.querySelector('#personal input[type=checkbox]')", "click": True},
        {"to": "document.querySelector('#personal .linklike')", "click": True},
        {"to": "document.querySelector('#confirmDlg .confirm-ok')", "click": True},
    ],
     "個人タスク（「自分の作業」の作業一覧）：書いて「追加」で足せます。この端末だけに保存されます。チェックで完了に、×で削除できます（削除は確認が出ます）。",
     "Personal Tasks (in My Work's All Tasks): type one and Add it; they are saved on this device only. Check to complete, × to delete (with confirmation)."),
    # ---- people ----
    ("people-view", "people", "team", "people", [
        {"to": "__orgName('ゆき')", "click": True},
        {"do": "closeDetail(true); document.querySelector('#load').scrollIntoView()"},
        {"to": "__loadName('ゆき')", "click": True},
    ],
     "メンバーを見る：組織図の名前をクリックすると、その人の所属セクションと役割の一覧が開きます（そこの「ボードで見る」でその人のボードへ移ります）。タスクの割り当て状況の名前をクリックすると、ボード等のメンバーのドロップダウンがその人に設定されます。",
     "Viewing People: clicking a name in the organization chart opens their sections and roles (See on Board there goes to their board). Clicking a name in Task Assignments sets the Member dropdown on the board, timeline and work list to that person."),
    ("people-sections", "people", "team", "people", [
        {"to": T("+ セクションを追加"),
         "do": "document.querySelector('.org-add-outside').scrollIntoView({block:'center'})",
         "click": True},
        {"do": "closeDetail(true); window.scrollTo(0,0)"},
        {"to": "__sectionBtn('脚本','セクションを編集')", "click": True},
        {"do": "closeDetail(true); document.body.classList.add('org-dragging-section')"},
        {"drag": ["__sectionBox('音楽')", "__insertBand('Blender')"],
         "mid": "__insertBand('Blender').classList.add('drop-target')",
         "do": "document.body.classList.remove('org-dragging-section'); __moveSection(5,2)"},
    ],
     "セクションの管理（マネージャーのみ。マネージャーロールが無いサーバーではサーバー管理者）：組織図の欄外（図の下）の「+ セクションを追加」で作り、「セクションを編集」で名前・リーダー・親セクションと「ボードの絞り込みに出す」を変えられます。セクションの箱をドラッグすると配置を変えられます。別のセクションの箱や枝へ落とすとその下に入り、セクションとその下のセクションの間に現れる帯へ落とすと真ん中に入って中間セクションになり、箱の左右の端へ落とすと並び替わり、代表者の枠やその下の帯へ落とすと代表者の直下に入ります（サークル名へ落とすと最上位に戻ります）。",
     "Managing Sections (managers only; server administrators where there is no Manager role): Add Section below and outside the chart creates one; Edit Section changes name, leader, parent and Show in Board Filter. Dragging a section box rearranges it: onto another box or branch nests it, onto the band between a section and the sections under it makes it an intermediate section, onto a box's left/right edge reorders it, and onto the representative box or the band under it puts it directly under the representative (dropping on the circle name brings it back to the top level)."),
    ("people-members", "people", "team", "people", [
        {"drag": ["__memberBox('うみ')", "__sectionBox('音楽')"],
         "mid": "__sectionBox('音楽').classList.add('drop-target')",
         "do": "__moveMember('1005',5)"},
        {"drag": ["__memberBox('はる')", "__leaderBox('モデリング')"],
         "mid": "__leaderBox('モデリング').classList.add('drop-target')",
         "do": "__setLeader(3,'1003','はる')"},
        {"to": "__orgBtn('the representative','所属・役割を設定')", "click": True},
    ],
     "メンバーの配置：メンバーをセクションへドラッグするとそのセクションへ移ります。リーダーの枠や代表者の枠へドラッグするとリーダー／代表者が交代し、リーダーを別のセクションへ移すとリーダーを降ります。「所属・役割を設定」で自分のセクション（複数可）とセクション内での役割を付け替えられます。",
     "Placing Members: drag a member onto a section to move them there. Dragging onto the leader or representative slot changes who holds it; dragging a leader elsewhere steps them down. Set Section & Role changes your own sections (several allowed) and your role in each."),
    # ---- decisions ----
    ("decisions-topics", "decisions", "team", "decisions", [
        {"to": T("方向性の相談", ".linklike"), "click": True},
        {"to": T("Discordで開く", "a")},
        {"to": T("議題を編集"), "click": True},
        {"do": "closeDetail(true)"},
        {"to": T("+ 議題を作成"), "click": True},
    ],
     "議題を見る・作る・編集する：タイトルをクリックすると説明と画像がポップアップで出て、「Discordで開く」でそのスレッドをDiscordで開けます。「+ 議題を作成」でDiscordにスレッドを作れます（タイトル・説明が必須。タグ必須のフォーラムではタグも必須。画像は任意）。ポップアップの「議題を編集」でタイトル・説明・画像を変更できます（説明と画像は、このアプリから作成した議題だけ変更できます）。",
     "Topics: click a title to see its description and image in a popup, and Open in Discord to open that thread in Discord. Create Topic makes a real Discord thread (title and description required, tag too where the forum requires one; image optional). Edit Topic in the popup changes the title, description and image (description and image only for topics created from this app)."),
    ("decisions-state", "decisions", "team", "decisions", [
        {"to": "__rowBtn('方向性の相談','解決')", "click": True},
        {"to": "__rowBtn('見送った案','復活させる')", "click": True},
    ],
     "議題の振り分け：「解決」「ボツとしてマーク」で進行中の議題を振り分けられます。「復活させる」で解決・ボツになった議題を進行中に戻せます。",
     "Sorting Topics: Resolved / Mark as Dropped sorts an open topic. Revive brings a resolved or dropped topic back to open."),
    # ---- files ----
    ("files-browse", "files", "files", "board", [
        {"to": T("素材", ".linklike"), "click": True},
        {"to": T("共有ドライブ", ".linklike"), "click": True},
        {"to": "__rowBtn('資料.pdf','チェックアウトして編集')"},
        {"to": T("資料.pdf", "a")},
    ],
     "ファイルを見る・チェックアウトして編集する：行をクリックすると、フォルダは開き、ファイルはプレビューが出ます。上のパンくずで戻れます。画像・PDF・テキスト・音声・動画、Word・Excel・PowerPoint、Googleドキュメント等はこの画面の中でプレビューできます（100MBまで。Office系はまず簡易表示で開き、DriveでPDFに変換でき次第、実際のレイアウト表示に切り替わり、テキスト系はその場で編集してDriveへ保存できます）。「チェックアウトして編集」（フォルダは「フォルダごとチェックアウト」）を押すと、同じ画面で編集ページへ移ります。Discord Activityでは、編集ページの手順どおりにダウンロードしたファイルを選択すると、そのファイルが監視対象になり、保存のたびに自動で反映されます。4MB以上のファイルは変わった部分だけを送信し、Drive側が先に変わっていた場合は差分を適用せず上書きを確認します。監視は、その端末で選んだファイルだけが対象になります。ブラウザで編集ページを開いた場合は、保存先を選んで書き出し、拡張子に紐づけられたアプリで開いて保存すると、ページを開いている間はDriveへ自動で反映されます。フォルダごとチェックアウトでは中身を構造ごと書き出し、変更・新規ファイル・新規サブフォルダを反映します（削除は反映されません。1000件・合計2GBまで、100MB超のファイルとGoogleドキュメント等は書き出し対象外です）。終わったら「完了（チェックイン）」を押し、確認ダイアログで完了すると元のフォルダへ戻ります（一時コピーは削除されます）。「キャンセル（編集をやめる）」では未反映の変更を送らず、同じく元のフォルダへ戻ります。ページを閉じてしまった場合は、ファイル一覧の「編集を再開」から続きを開くか、「チェックイン」で解除できます。チェックアウト中は他の人は編集・置き換えできず（プレビューとダウンロードはできます）、名前変更・移動・ゴミ箱への移動は本人も含めできません。Drive側でも対象ファイル（フォルダの場合は配下の全ファイル）が読み取り専用になるため、Google DriveやDrive for Desktopから直接編集することもできません（チェックイン・キャンセル・強制解除・7日の自動解除で読み取り専用も解けます。ただし編集権限を持つ人はDrive側で読み取り専用を外すことができ、ゴミ箱への移動は読み取り専用でも止められません。Drive側で読み取り専用が外されていた場合や、対象（フォルダの場合は配下のファイル）がDrive側でゴミ箱へ移動された場合は、管理者の強制解除と同じ扱いになります（フォルダの場合は配下の1件でも該当したら全体を解除。ロックが解け、監視は終了しますが端末のファイルは残ります）。本人の反映保存で一時的に解除している間は、この判定の対象になりません）。ロックは7日で自動解除され、管理者はいつでも強制解除できます。本人がチェックインせずに解除された場合（管理者の強制解除、Drive側で読み取り専用が外された、Drive側でゴミ箱へ移動された、7日の自動解除）は、理由と対象・時刻を本人へDMで知らせ、編集ページにも理由が表示されます（この通知はDMリマインドの設定に関わらず送ります）。端末のファイルはそのまま残ります。ファイルから差し替えれば変更を適用出来ます。先に別の編集を適用している人がいる場合、その人の編集は消えてしまうため変更した人がいないか事前に確認する。実行系のファイルは開かずダウンロードだけです。",
     "Browsing and Checking Out Files: click a row to open a folder or preview a file; the breadcrumb above takes you back. Images, PDFs, text, audio, video, Word, Excel, PowerPoint and Google documents preview inside this page (up to 100MB; Office files open in a simplified view first and switch to the real layout once Drive has converted them to PDF, and text files can be edited there and saved back to Drive). Check Out and Edit (Check Out Folder for a folder) moves to the edit page in the same screen. In the Discord Activity, select the downloaded file by following the steps on the edit page; that file is then watched, and every save reflects automatically. For files of 4MB or more only the changed parts are sent, and if the Drive file changed first the difference is not applied and you are asked whether to overwrite. Watching covers only the file selected on that device. When the edit page is opened in a browser, choose where to save the file there, open it with the app associated with its extension and save, and the change reflects back to Drive automatically while that page stays open. Checking out a folder writes the whole tree out together and reflects changes, new files and new subfolders (deletions are not reflected; up to 1000 files / 2GB total, files over 100MB and Google documents are not written out). Finish with Finish (Check In) and confirm in the dialog to return to the original folder (the temporary copy is deleted). Cancel (Stop Editing) returns to the original folder the same way, without sending unreflected changes. If you closed that page, resume from the file list or check in there. While checked out, other people cannot edit or replace it (preview and download still work), and rename/move/trash are blocked for everyone. The file (for a folder, every file under it) is also made read-only in Drive itself, so it cannot be edited directly in Google Drive or Drive for Desktop either (check-in, cancel, force-release and the 7-day auto-release lift the read-only restriction too; note that anyone with editor rights can remove the read-only restriction in Drive, and trashing is not blocked by it. If the restriction is found removed in Drive, or the target (for a folder, a file under it) is found moved to Drive's trash, it is treated exactly like an admin force-release -- for a folder, even one file under it affected releases the whole lock; watching stops and the file on that device stays. The temporary lift during the owner's own reflected saves does not trigger this). Locks auto-release after 7 days, and an admin can force-release at any time. Whenever a checkout ends without the owner checking in (admin force-release, the read-only restriction removed in Drive, the target moved to Drive's trash, or the 7-day auto-release), the owner is told the reason, target and time by DM and on the edit page (this notice is sent regardless of the DM reminder setting); the file on that device stays as-is. You can apply your changes by replacing it from that file. If someone else has already applied a different edit, their edit will be lost, so please check beforehand whether anyone has made changes. Executable files only download."),
    ("files-organize", "files", "files", "board", [
        {"to": T("新規フォルダ")},
        {"to": T("アップロード", "label")},
        {"to": T("フォルダごとアップロード", "label")},
        {"to": "__rowBtn('資料.pdf','名前を変更')"},
        {"to": "__rowBtn('資料.pdf','移動')"},
        {"to": "__rowBtn('資料.pdf','置き換え')"},
        {"to": "__rowBtn('資料.pdf','ゴミ箱へ移動')"},
        {"to": T("再読み込み")},
    ],
     "ファイルの整理：「新規フォルダ」でフォルダを作り、「アップロード」で複数ファイルを、「フォルダごとアップロード」でフォルダ構造ごと追加できます（同名フォルダがあればその中へ合流し、空フォルダも作ります。端末からDriveへ直接送るので大きいファイルも可）。ファイル／フォルダをこの画面へドラッグ＆ドロップしても、いま開いているフォルダへ追加できます。複数ファイルは同時に4件まで並列で送ります。進捗パネルには全体（何件中何件・合計容量・速度・残り時間）と各ファイルの進捗が出て、失敗したファイルは理由付きで残り、他は続行します。各ファイルの「名前を変更」「移動」「置き換え」「ゴミ箱へ移動」で整理できます。「移動」では、フォルダを辿って宛先を選びます。削除はGoogle Driveと同じくゴミ箱への移動で、完全削除はしません。「再読み込み」で一覧を最新にできます。",
     "Organizing Files: New Folder creates a folder and Upload adds several files at once and Upload Folder adds a whole folder tree (merging into a same-name folder where one exists, empty folders included; sent straight from your device to Drive, so large files work too). Dragging files or folders onto this page also adds them to the folder you have open. Several files send in parallel, up to four at a time. The progress panel shows the overall count, total size, speed and time left plus each file; a failed file stays listed with its reason while the rest continue. Each file's Rename / Move / Replace / Move to Trash organizes it. Move lets you browse folders to choose the destination; delete moves to trash as in Google Drive, never permanently. Reload refreshes the list."),
    # ---- admin ----
    ("admin-members", "admin", "admin", "board", [
        {"to": "__adminBtn('メンバーとして数えるロール','設定')", "click": True},
        {"do": "closeDetail(true)"},
        {"to": "__adminBtn('ロールからインポート','ロールからインポート')", "click": True},
        {"to": "document.querySelector('#roleImportList input[type=checkbox]')", "click": True},
        {"do": "closeDetail(true); window.scrollTo(0,0)"},
        {"to": "__adminBtn('同一人物のアカウント','同一人物のアカウント')", "click": True},
    ],
     "メンバーまわりの設定：「メンバーとして数えるロール」で、メンバーとして数えるロールを選べます（未設定ではサーバーの全員）。「ロールからインポート」では必要なロールだけ選んでセクションとして取り込めます（ロール名がそのままセクション名になり、保持者がメンバーになります）。「同一人物のアカウント」では本アカウント（上）とサブアカウント（下）を手動で紐づけられます。名前では判定せず、サブアカウントで開いても本アカウントと同じ人物として動きます。",
     "Member Settings: Role Counted as Members chooses which role's holders count as members (not set means everyone in the server). Import from Roles turns chosen roles into sections named after the role, with their holders as members. Same-Person Accounts links a main account (top) and a subaccount (bottom) by hand, never by name; opening with the subaccount then behaves exactly as the main account."),
    ("admin-server", "admin", "admin", "board", [
        {"to": "__adminBtn('共有ドライブ設定','共有ドライブ設定')", "click": True},
        {"do": "closeDetail(true); window.scrollTo(0,0)"},
        {"to": "__adminBtn('拾うフォーラム','設定')", "click": True},
        {"do": "closeDetail(true); window.scrollTo(0,0)"},
        {"to": "__adminBtn('ロゴ','ロゴ')", "click": True},
        {"do": "closeDetail(true); window.scrollTo(0,document.body.scrollHeight)"},
        {"to": "__adminBtn('DMリマインド','無効にする')"},
    ],
     "サーバーまわりの設定：「共有ドライブ設定」で、そのサーバー専用の共有ドライブとナレッジベースURLを設定できます（空にすると未設定に戻り、ボタンがDisabledになります）。「拾うフォーラム」で、チームで相談に拾うフォーラムを変更できます。「ロゴ」で、ヘッダーのサークル名の横に出るロゴ画像を設定・変更できます。「Bnder設定」で、このサーバーのBnder APIキーを設定できます（空にすると未設定に戻ります）。「DMリマインド」で、Activityを直接起動するボタン付きDMの有効・無効を切り替えられます。Bnder連携時はTask Managerでまかなえない分（担当依頼中・副担当の期限・Bnder未連携チケットの主担当の期限）だけ、Bnder未導入時は担当割当・コメント・期限・マイルストーンも含めてProject Trackerが送ります。進捗確認botとは棲み分けてあり、同じ件で重ねて催促しません。",
     "Server Settings: Shared Drive Settings sets this server's shared drive and knowledge-base URL (empty means unset, and the buttons stay disabled). Forum to Pull From changes which forum Team Discussion topics come from. Logo sets the image shown in the header next to the circle name. Bnder Settings sets this server's Bnder API key (empty means unset). DM Reminders turns on or off the DMs with a button that launches the Activity straight to the item: only what Task Manager cannot cover where Bnder is introduced (assignment-pending, sub assignees' deadlines, the main assignee of a ticket not yet in Bnder), and assignments, comments, deadlines and milestones as well where it is not. It is divided from the progress-check bot so the same item is never nagged about twice."),
]

def fixture():
    today = datetime.date.today()
    d = lambda n: (today + datetime.timedelta(days=n)).isoformat()
    person = lambda name, uid, role="main", pending=False: {
        "member": name, "discord_id": uid, "role": role, "pending": pending}
    ticket = lambda **kw: {
        "id": 0, "title": "", "bnder_task_id": None, "status": "todo",
        "start_date": None, "end_date": None, "assignees": [],
        "project_id": "p1", "section_id": None, "parent_id": None,
        "area": "", "deliverable": "", "description": "", **kw}
    return {
        "bnder_configured": True,
        "circle_name": {"name": "サンプルサークル", "name_en": "Sample Circle"},
        "auth": {"authenticated": True, "is_member_of_circle": True,
                 "is_manager": True, "is_admin": True,
                 "manager_role_configured": True, "admin_role_configured": True,
                 "discord_id": "1001", "person_id": "1001",
                 "member_name": "the representative",
                 "user": {"global_name": "the representative", "username": "representative"}},
        "projects": [
            {"id": "p1", "name": "第1話制作", "deadline": d(40)},
            {"id": "p2", "name": "サークル運営・共通基盤", "deadline": None},
        ],
        "sections": [
            {"id": 1, "name": "脚本", "parent_id": None, "in_task_filter": True,
             "leader": {"name": "the representative", "discord_id": "1001"}},
            {"id": 2, "name": "Blender", "parent_id": None, "in_task_filter": False,
             "leader": None},
            {"id": 3, "name": "モデリング", "parent_id": 2, "in_task_filter": True,
             "leader": {"name": "ゆき", "discord_id": "1002"}},
            {"id": 4, "name": "アニメーション", "parent_id": 2, "in_task_filter": True,
             "leader": {"name": "そら", "discord_id": "1004"}},
            {"id": 5, "name": "音楽", "parent_id": None, "in_task_filter": True,
             "leader": {"name": "かぜ", "discord_id": "1006"}},
        ],
        "representative": {"name": "the representative", "discord_id": "1001"},
        "member_roster": [
            {"name": "the representative", "discord_id": "1001", "section_ids": [1, 5],
             "section_roles": {"1": "脚本", "5": "作曲"}, "role": ""},
            {"name": "ゆき", "discord_id": "1002", "section_ids": [3],
             "section_roles": {"3": "背景"}, "role": ""},
            {"name": "はる", "discord_id": "1003", "section_ids": [3],
             "section_roles": {}, "role": ""},
            {"name": "そら", "discord_id": "1004", "section_ids": [4],
             "section_roles": {"4": "原画"}, "role": ""},
            {"name": "うみ", "discord_id": "1005", "section_ids": [4],
             "section_roles": {}, "role": ""},
            {"name": "かぜ", "discord_id": "1006", "section_ids": [5],
             "section_roles": {}, "role": ""},
        ],
        "tickets": [
            ticket(id=1, title="脚本の清書", bnder_task_id=11, status="todo",
                   start_date=d(-6), end_date=d(-2), section_id=1,
                   assignees=[person("the representative", "1001")],
                   description="第1話の脚本を清書する。"),
            ticket(id=2, title="背景モデル作成", bnder_task_id=12, status="todo",
                   start_date=d(-3), end_date=d(9), section_id=3,
                   assignees=[person("ゆき", "1002"),
                              person("はる", "1003", "sub")]),
            ticket(id=3, title="カットアニメーション", bnder_task_id=13,
                   status="in_progress", start_date=d(-4), end_date=d(5),
                   section_id=4, assignees=[person("そら", "1004")]),
            ticket(id=4, title="BGM作成", bnder_task_id=14, status="in_progress",
                   start_date=d(-2), end_date=d(16), section_id=5,
                   assignees=[person("かぜ", "1006")]),
            ticket(id=5, title="絵コンテ作成", bnder_task_id=15, status="todo",
                   start_date=d(3), end_date=d(20), section_id=1,
                   parent_id=1, assignees=[person("the representative", "1001")]),
            ticket(id=6, title="資料整理", status="todo", project_id="p2"),
            ticket(id=7, title="告知文の下書き", bnder_task_id=16, status="done",
                   start_date=d(-14), end_date=d(-7), project_id="p2",
                   assignees=[person("the representative", "1001")]),
        ],
        "waiting": [
            {"id": 1, "title": "背景の追加カット", "member": "ゆき",
             "discord_id": "1002"},
            {"id": 2, "title": "BGMの方向性", "member": "かぜ",
             "discord_id": "1006"},
        ],
        "discussions": [
            {"id": "d1", "title": "方向性の相談", "state": "open",
             "description": "次の制作の方向性を相談するスレッドです。",
             "url": "https://discord.com/channels/111/222", "image_url": ""},
            {"id": "d2", "title": "決まったこと", "state": "resolved",
             "description": "", "url": "https://discord.com/channels/111/333",
             "image_url": ""},
            {"id": "d3", "title": "見送った案", "state": "rejected",
             "description": "", "url": "https://discord.com/channels/111/444",
             "image_url": ""},
        ],
        "discussion_forum": {"id": "f1", "name": "制作議論", "require_tag": True,
                             "tags": [{"id": "t1", "name": "相談"},
                                      {"id": "t2", "name": "連絡"}]},
        "discussion_forums": [{"id": "f1", "name": "制作議論"},
                              {"id": "f2", "name": "雑談"}],
        "milestones": [
            {"id": 1, "name": "ティーザー公開", "date": d(18), "project_id": "p1"},
        ],
        "files": {"enabled": True, "configured": True,
                  "knowledge_base_url": "https://example.com/team/"},
        "member_role_setting": {"role_id": "r1", "role_name": "メンバー",
                                "roles": [{"id": "r1", "name": "メンバー"},
                                          {"id": "r2", "name": "制作チーム"}]},
        "role_import": {"roles": [
            {"id": "r3", "name": "脚本", "member_count": 2, "managed": False,
             "linked": False, "section_id": 1, "section_name": "脚本"},
            {"id": "r4", "name": "モデリング", "member_count": 3,
             "managed": False, "linked": False, "section_id": 3,
             "section_name": "モデリング"},
            {"id": "r5", "name": "音楽", "member_count": 2, "managed": False,
             "linked": False, "section_id": 5, "section_name": "音楽"},
        ]},
        "identity_links": {"links": [], "candidates": [
            {"name": "the representative", "username": "representative", "discord_id": "1001"},
            {"name": "ゆき", "username": "yuki", "discord_id": "1002"},
            {"name": "ゆき（サブ）", "username": "yuki_sub", "discord_id": "1007"},
        ]},
        "drive_setting": {"root_id": "sample-drive-id",
                          "knowledge_base_url": "https://example.com/team/",
                          "service_account_email": "sample@example.iam.gserviceaccount.com"},
        "dm_reminder_setting": {"enabled": True},
        "bot_member_ids": [],
    }


STUB_JS = r"""
window.__state = __FIXTURE__;
window.__comments = [{number:1, author_name:'ゆき',
  created_at:new Date().toISOString(), text:'確認しました。'}];
window.__files = {
  '': [{id:'folder1', name:'素材', mimeType:'application/vnd.google-apps.folder',
        modifiedTime:new Date().toISOString()},
       {id:'file1', name:'資料.pdf', mimeType:'application/pdf',
        modifiedTime:new Date().toISOString(), size:1234567},
       {id:'file2', name:'背景.blend', mimeType:'application/octet-stream',
        modifiedTime:new Date().toISOString(), size:45678901}],
  'folder1': [{id:'file3', name:'テクスチャ.png', mimeType:'image/png',
        modifiedTime:new Date().toISOString(), size:234567}],
};
try{localStorage.setItem('pt-personal-111-1001', JSON.stringify(
  [{id:1,title:'素材フォルダを見直す',done:false}]));}catch(e){}
Object.defineProperty(navigator,'clipboard',
  {value:{writeText:async()=>{}}, configurable:true});
const __json = data => new Response(JSON.stringify(data),
  {status:200, headers:{'Content-Type':'application/json'}});
window.fetch = async (url, opts={}) => {
  const u = String(url), method = opts.method || 'GET';
  const body = opts.body ? JSON.parse(opts.body) : {};
  const S = window.__state;
  if (u.includes('/api/bnder/sync')) return __json({});
  if (u.includes('/api/dashboard')) return __json(structuredClone(S));
  if (u.includes('/api/files?')) {
    const m = u.match(/folder_id=([^&]+)/);
    return __json({files: window.__files[m ? decodeURIComponent(m[1]) : ''] || []});
  }
  let m;
  if ((m = u.match(/\/api\/tickets\/(\d+)\/comments/))) {
    if (method === 'POST') window.__comments.push({
      number: window.__comments.length + 1, author_name: 'the representative',
      created_at: new Date().toISOString(), text: body.text});
    return __json({linked: true, comments: window.__comments});
  }
  if ((m = u.match(/\/api\/tickets\/(\d+)\/update/))) {
    const t = S.tickets.find(x => x.id === Number(m[1]));
    if (t) Object.assign(t, body);
    return __json({});
  }
  if ((m = u.match(/\/api\/tickets\/(\d+)\/delete/))) {
    S.tickets = S.tickets.filter(x => x.id !== Number(m[1]));
    return __json({});
  }
  if (u.includes('/api/tickets')) {
    S.tickets.push({id: 99, title: body.title || '', bnder_task_id: 99,
      status: body.status || 'todo', start_date: body.start_date,
      end_date: body.end_date, assignees: [], project_id: body.project_id,
      section_id: body.section_id, parent_id: body.parent_id,
      area: '', deliverable: '', description: body.description || ''});
    if (body.waiting_id)
      S.waiting = S.waiting.filter(w => w.id !== body.waiting_id);
    return __json({});
  }
  if ((m = u.match(/\/api\/waiting\/(\d+)\/complete/))) {
    S.waiting = S.waiting.filter(w => w.id !== Number(m[1]));
    return __json({});
  }
  if ((m = u.match(/\/api\/discussions\/([^/]+)\/update/))) {
    const d = S.discussions.find(x => x.id === m[1]);
    if (d) { d.title = body.title; d.description = body.description; }
    return __json({});
  }
  if ((m = u.match(/\/api\/discussions\/([^/]+)\/state/))) {
    const d = S.discussions.find(x => x.id === m[1]);
    if (d) d.state = body.state;
    return __json({});
  }
  if ((m = u.match(/\/api\/milestones\/(\d+)/))) {
    const ms = S.milestones.find(x => x.id === Number(m[1]));
    if (ms) Object.assign(ms, body);
    return __json({});
  }
  return __json({});
};
// --- helpers for the GIF driver (not part of the app) ---
window.__byText = (sel, text, root=document) =>
  [...root.querySelectorAll(sel)].find(e => e.textContent.trim() === text)
  || [...root.querySelectorAll(sel)].find(e => e.textContent.includes(text));
window.__card = title => [...document.querySelectorAll('.kcard')]
  .find(e => e.textContent.includes(title));
window.__cardBtn = (title, label) =>
  [...window.__card(title).querySelectorAll('button')]
    .find(e => e.textContent.trim() === label);
window.__rowBtn = (title, label) => {
  const row = [...document.querySelectorAll('.row, .waiting-table tr')]
    .find(e => e.textContent.includes(title));
  return [...row.querySelectorAll('button, label')]
    .find(e => e.textContent.trim() === label);
};
window.__setSelect = (sel, value) => {
  sel.value = value;
  sel.dispatchEvent(new Event('change', {bubbles: true}));
};
window.__dlgScroll = sel => {
  const el = document.querySelector('#detail ' + sel);
  if (el) el.scrollIntoView({block: 'center'});
};
window.__bar = title => [...document.querySelectorAll('.g-row')]
  .find(e => e.textContent.includes(title))?.querySelector('.g-bar');
window.__barEdge = (title, edge) =>
  window.__bar(title).querySelector('[data-edge=' + edge + ']');
window.__barAt = (title, dx) => {
  const r = window.__bar(title).getBoundingClientRect();
  return {x: r.left + r.width / 2 + dx, y: r.top + r.height / 2};
};
window.__msAt = dx => {
  const r = document.querySelector('.g-ms').getBoundingClientRect();
  return {x: r.left + r.width / 2 + dx, y: r.top + r.height / 2};
};
window.__msLineAt = f => {
  const r = document.querySelector('.g-ms-track').getBoundingClientRect();
  return {x: r.left + r.width * f, y: r.top + 34};
};
window.__tlEmpty = f => {
  const r = document.querySelector('.tl-scroll').getBoundingClientRect();
  return {x: r.left + r.width * f, y: r.bottom - 26};
};
const __shiftDate = (s, days) => {
  const d = new Date(s + 'T00:00:00Z');
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
};
window.__moveTicket = (id, days) => {
  const t = window.__state.tickets.find(x => x.id === id);
  t.start_date = __shiftDate(t.start_date, days);
  t.end_date = __shiftDate(t.end_date, days);
  reloadData();
};
window.__moveTicketEnd = (id, days) => {
  const t = window.__state.tickets.find(x => x.id === id);
  t.end_date = __shiftDate(t.end_date, days);
  reloadData();
};
window.__moveMilestone = (id, days) => {
  const m = window.__state.milestones.find(x => x.id === id);
  m.date = __shiftDate(m.date, days);
  reloadData();
};
window.__orgName = name => [...document.querySelectorAll('.org .linklike')]
  .find(e => e.textContent.trim() === name);
window.__loadName = name => [...document.querySelectorAll('#load .linklike')]
  .find(e => e.textContent.trim() === name);
window.__sectionBox = name => [...document.querySelectorAll('.org-section')]
  .find(e => e.textContent.includes(name));
window.__sectionBtn = (name, label) =>
  [...window.__sectionBox(name).querySelectorAll('button')]
    .find(e => e.textContent.trim() === label);
window.__insertBand = name => [...document.querySelectorAll('.org-insert-zone')]
  .find(e => e.textContent.includes(name));
window.__memberBox = name => [...document.querySelectorAll('.org-member')]
  .find(e => e.textContent.includes(name));
window.__leaderBox = name => {
  const branch = [...document.querySelectorAll('.org-branch')]
    .find(e => e.querySelector(':scope > .org-section')?.textContent.includes(name));
  return branch.querySelector('.org-leader');
};
window.__orgBtn = (name, label) => {
  const box = [...document.querySelectorAll('.org-representative, .org-member, .org-leader')]
    .find(e => e.textContent.includes(name));
  return [...box.querySelectorAll('button')]
    .find(e => e.textContent.trim() === label);
};
window.__moveSection = (id, parentId) => {
  window.__state.sections.find(s => s.id === id).parent_id = parentId;
  reloadData();
};
window.__moveMember = (uid, sectionId) => {
  const e = window.__state.member_roster.find(x => x.discord_id === uid);
  e.section_ids = [sectionId];
  reloadData();
};
window.__setLeader = (sectionId, uid, name) => {
  window.__state.sections.find(s => s.id === sectionId).leader =
    {name, discord_id: uid};
  reloadData();
};
window.__adminBtn = (sectionTitle, label) => {
  const sec = [...document.querySelectorAll('section.card')]
    .find(e => e.querySelector('h2')?.textContent.trim() === sectionTitle);
  return [...sec.querySelectorAll('button')]
    .find(e => e.textContent.trim() === label);
};
window.__cursor = (x, y) => {
  let el = document.getElementById('__helpCursor');
  if (!el) {
    el = document.createElement('div');
    el.id = '__helpCursor';
    el.innerHTML = '<svg width="22" height="30" viewBox="0 0 22 30">'
      + '<path d="M2 1 L2 24 L8 18 L12 28 L16 26 L12 17 L20 17 Z" '
      + 'fill="#fff" stroke="#1b1815" stroke-width="1.6"/></svg>';
    el.style.cssText = 'position:fixed;z-index:99999;pointer-events:none;'
      + 'filter:drop-shadow(1px 2px 2px rgba(0,0,0,.35))';
    document.body.appendChild(el);
  }
  el.style.left = x + 'px';
  el.style.top = y + 'px';
};
"""

DRIVER_JS = r"""
const fs = require('fs');
const path = require('path');
const [planPath, outDir, chromeBin, harnessUrl] = process.argv.slice(2);
const plan = JSON.parse(fs.readFileSync(planPath, 'utf8'));
const {spawn} = require('child_process');
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function main() {
  const profile = fs.mkdtempSync(path.join(require('os').tmpdir(), 'help-chrome-'));
  const chrome = spawn(chromeBin, [
    '--headless=new', '--disable-gpu', '--no-sandbox',
    '--remote-debugging-port=0', '--user-data-dir=' + profile,
    '--window-size=960,600', 'about:blank',
  ], {stdio: 'ignore'});
  let wsUrl = null;
  for (let i = 0; i < 100 && !wsUrl; i++) {
    await sleep(100);
    try {
      const port = fs.readFileSync(path.join(profile, 'DevToolsActivePort'), 'utf8')
        .split('\n')[0].trim();
      const res = await fetch(`http://127.0.0.1:${port}/json/list`);
      const targets = await res.json();
      const page = targets.find(t => t.type === 'page');
      if (page) wsUrl = page.webSocketDebuggerUrl;
    } catch (e) {}
  }
  if (!wsUrl) throw new Error('chrome DevTools endpoint not found');
  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let seq = 0;
  const pending = new Map();
  ws.onmessage = ev => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const {res, rej} = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) rej(new Error(JSON.stringify(msg.error)));
      else res(msg.result);
    }
  };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq;
    pending.set(id, {res, rej});
    ws.send(JSON.stringify({id, method, params}));
  });
  const evaluate = async expr => {
    const r = await send('Runtime.evaluate', {
      expression: expr, awaitPromise: true, returnByValue: true});
    if (r.exceptionDetails)
      throw new Error(expr + ' -> ' +
        (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    return r.result.value;
  };
  // Step actions may return a promise that only resolves after a
  // later click (the unsaved-changes confirm), so race them
  // against a timeout instead of awaiting them forever.
  const evaluateDo = async expr => {
    const err = await evaluate(`new Promise(res => {
      let done = false;
      const fin = e => { if (!done) { done = true;
        res(e ? String(e && e.message || e) : ''); } };
      try {
        const v = eval(${JSON.stringify('PLACEHOLDER')});
        if (v && v.then) v.then(() => fin(''), fin); else fin('');
      } catch (e) { fin(e); }
      setTimeout(() => fin(''), 900);
    })`.replace('PLACEHOLDER', JSON.stringify(expr).slice(1, -1)));
    if (err) throw new Error(expr + ' -> ' + err);
  };
  await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride',
    {width: 960, height: 600, deviceScaleFactor: 1, mobile: false});

  let cursor = {x: 70, y: 540};
  const frames = [];
  async function shot(duration) {
    await evaluate(`__cursor(${cursor.x},${cursor.y})`);
    const r = await send('Page.captureScreenshot', {format: 'png'});
    frames.push({png: r.data, duration});
  }
  async function pointOf(expr) {
    const p = await evaluate(`(() => {
      const v = (${expr});
      if (!v) return null;
      if (typeof v.x === 'number') return v;
      v.scrollIntoView({block: 'center', inline: 'nearest'});
      const r = v.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2};
    })()`);
    if (!p) throw new Error('target not found: ' + expr);
    await sleep(60);
    // Re-read after scrolling settles.
    const p2 = await evaluate(`(() => {
      const v = (${expr});
      if (!v || typeof v.x === 'number') return v;
      const r = v.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2};
    })()`);
    return p2 || p;
  }
  async function moveTo(p, n = 3) {
    const from = {...cursor};
    for (let i = 1; i <= n; i++) {
      cursor = {x: from.x + (p.x - from.x) * i / n,
                y: from.y + (p.y - from.y) * i / n};
      await send('Input.dispatchMouseEvent',
        {type: 'mouseMoved', x: cursor.x, y: cursor.y});
      await shot(i === n ? 650 : 110);
    }
  }
  async function clickAt(p) {
    await send('Input.dispatchMouseEvent',
      {type: 'mousePressed', x: p.x, y: p.y, button: 'left', clickCount: 1});
    await send('Input.dispatchMouseEvent',
      {type: 'mouseReleased', x: p.x, y: p.y, button: 'left', clickCount: 1});
    await sleep(320);
  }

  for (const item of plan) {
    frames.length = 0;
    cursor = {x: 70, y: 540};
    await send('Page.navigate', {url: harnessUrl + '&h=' + item.gif + item.hash});
    for (let i = 0; i < 100; i++) {
      await sleep(100);
      if (await evaluate("!!document.querySelector('.scopenav')")) break;
    }
    await sleep(250);
    await shot(700);
    for (const step of item.steps) {
      if (step.drag) {
        const from = await pointOf(step.drag[0]);
        await moveTo(from, 2);
        if (step.mid) await evaluateDo(step.mid);
        const to = await pointOf(step.drag[1]);
        await moveTo(to, 4);
        if (step.do) { await evaluateDo(step.do); await sleep(320); }
        await shot(800);
        continue;
      }
      if (step.to) {
        if (step.do) await evaluateDo(step.do);
        const p = await pointOf(step.to);
        await moveTo(p, 3);
        if (step.click) {
          await clickAt(p);
          await shot(800);
        }
      } else if (step.do) {
        await evaluateDo(step.do);
        await sleep(320);
        await shot(800);
      }
    }
    if (frames.length) frames[frames.length - 1].duration = 1500;
    const dir = path.join(outDir, item.gif);
    fs.mkdirSync(dir, {recursive: true});
    frames.forEach((f, i) => {
      fs.writeFileSync(path.join(dir, String(i).padStart(3, '0') + '.png'),
        Buffer.from(f.png, 'base64'));
    });
    fs.writeFileSync(path.join(dir, 'durations.json'),
      JSON.stringify(frames.map(f => f.duration)));
    console.log(item.gif, frames.length, 'frames');
  }
  ws.close();
  chrome.kill();
}
main().catch(e => { console.error(e); process.exit(1); });
"""


def find_chrome():
    env = os.environ.get("CHROME_BIN")
    if env:
        return env
    for name in ("chromium", "chromium-browser", "google-chrome", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    cache = pathlib.Path.home() / ".cache" / "ms-playwright"
    for pattern in ("chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell",
                    "chromium-*/chrome-linux64/chrome"):
        hits = sorted(glob.glob(str(cache / pattern)))
        if hits:
            return hits[-1]
    raise SystemExit("Chrome/Chromium not found; set CHROME_BIN")


# English GIFs: the same steps, fixture and stub with every
# Japanese UI label and sample-data string swapped for its
# English counterpart (UI labels match frontend/*.js's T.en;
# sample titles/names are translated so the whole screen reads
# in English). Longest match first, so e.g. 今日へ is replaced
# before 日. The ja/en help texts in ITEMS are not touched.
EN_TEXT = {
    "遅れあり": "Overdue",
    "フィルタをクリア": "Clear Filters",
    "+ チケットを作成": "+ New Ticket",
    "背景モデル作成": "Background Modeling",
    "完了": "Done",
    "脚本の清書（改）": "Script Cleanup (Revised)",
    "脚本の清書": "Script Cleanup",
    "資料整理": "Organizing Materials",
    "+ 副担当を追加": "+ Add Sub Assignee",
    "+ プロジェクトを追加": "+ Add Project",
    "+ 子チケットを追加": "+ Add Subtask",
    "保存": "Save",
    "リンクを共有": "Share Link",
    "清書が終わったら教えてください。":
        "Let me know when the cleanup is done.",
    "コメントする": "Comment",
    "削除": "Delete",
    "タスクを引き受ける": "Take This Task",
    "BGMの方向性": "BGM Direction",
    "次へ →": "Later →",
    "今日へ": "Today",
    "週": "Week",
    "日": "Day",
    "自分のメモを整理する": "Organize my notes",
    "追加": "Add",
    "ゆき（サブ）": "Yuki (Sub)",
    "ゆき": "Yuki",
    "+ セクションを追加": "+ Add Section",
    "セクションを編集": "Edit Section",
    "音楽": "Music",
    "うみ": "Umi",
    "はる": "Haru",
    "モデリング": "Modeling",
    "所属・役割を設定": "Set Section & Role",
    "方向性の相談": "Direction Discussion",
    "Discordで開く": "Open in Discord",
    "議題を編集": "Edit Topic",
    "+ 議題を作成": "+ Create Topic",
    "解決": "Resolved",
    "見送った案": "Dropped Idea",
    "復活させる": "Revive",
    "素材": "Materials",
    "共有ドライブ設定": "Shared Drive Settings",
    "共有ドライブ": "Shared Drive",
    "資料.pdf": "Materials.pdf",
    "新規フォルダ": "New Folder",
    "チェックアウトして編集": "Check Out and Edit",
    "フォルダごとチェックアウト": "Check Out Folder",
    "フォルダごとアップロード": "Upload Folder",
    "アップロード": "Upload",
    "名前を変更": "Rename",
    "ゴミ箱へ移動": "Move to Trash",
    "移動": "Move",
    "置き換え": "Replace",
    "再読み込み": "Reload",
    "メンバーとして数えるロール": "Role Counted as Members",
    "ロールからインポート": "Import from Roles",
    "同一人物のアカウント": "Same-Person Accounts",
    "拾うフォーラム": "Forum to Pull From",
    "設定": "Settings",
    "ロゴ": "Logo",
    "DMでリマインド": "Remind by DM",
    "DMリマインド": "DM Reminders",
    "無効にする": "Turn Off",
    "サンプルサークル": "Sample Circle",
    "第1話制作": "Episode 1 Production",
    "サークル運営・共通基盤": "Circle Operations & Shared Base",
    "第1話の脚本を清書する。": "Clean up the episode 1 script.",
    "脚本": "Script",
    "アニメーション": "Animation",
    "そら": "Sora",
    "かぜ": "Kaze",
    "作曲": "Composition",
    "背景の追加カット": "Extra Background Cuts",
    "背景.blend": "background.blend",
    "背景": "Background",
    "原画": "Key Animation",
    "カットアニメーション": "Cut Animation",
    "BGM作成": "BGM Production",
    "絵コンテ作成": "Storyboard Production",
    "告知文の下書き": "Announcement Draft",
    "次の制作の方向性を相談するスレッドです。":
        "A thread to talk about the direction of the next production.",
    "決まったこと": "Decided Things",
    "制作議論": "Production Discussion",
    "制作チーム": "Production Team",
    "相談": "Discussion",
    "連絡": "Notices",
    "雑談": "Chat",
    "ティーザー公開": "Teaser Release",
    "メンバー": "Members",
    "確認しました。": "Got it, thanks.",
    "素材フォルダを見直す": "Review the materials folder",
    "テクスチャ.png": "texture.png",
    "素材": "Materials",
}


def en_text(s):
    for ja in sorted(EN_TEXT, key=len, reverse=True):
        s = s.replace(ja, EN_TEXT[ja])
    return s


def localize(obj, lang):
    if lang == "ja":
        return obj
    if isinstance(obj, str):
        return en_text(obj)
    if isinstance(obj, list):
        return [localize(x, lang) for x in obj]
    if isinstance(obj, dict):
        return {k: localize(v, lang) for k, v in obj.items()}
    return obj


def harness_html(lang):
    index = (ROOT / "frontend" / "index.html").read_text()
    style = index[index.index("<style>"):index.index("</style>") + len("</style>")]
    body = index[index.index("<body>") + len("<body>"):index.index("<script>")]
    stub = STUB_JS.replace(
        "__FIXTURE__",
        json.dumps(localize(fixture(), lang), ensure_ascii=False))
    if lang != "ja":
        stub = en_text(stub)
    return (f"<!DOCTYPE html><html lang=\"{lang}\"><head><meta charset=\"utf-8\">"
            "<title>Project Tracker</title>" + style + "</head><body>" + body
            + "<script>" + stub + "</script>"
            + "".join(f"<script src=\"{n}\"></script>" for n in JS_FILES)
            + "</body></html>")


def js_fragment():
    out = ["const PAGE_HELP={"]
    for menu in MENUS:
        ja_body, en_body = BODIES[menu]
        out.append(f" {menu}:{{ja:{{body:{json.dumps(ja_body, ensure_ascii=False)}}},")
        out.append(f"  en:{{body:{json.dumps(en_body, ensure_ascii=False)}}},items:[")
        for gif, m, _scope, _page, _steps, ja, en in ITEMS:
            if m != menu:
                continue
            out.append("   [" + ",".join(
                json.dumps(x, ensure_ascii=False) for x in (gif, ja, en)) + "],")
        out.append("  ]},")
    out.append("};")
    return "\n".join(out)


def main():
    chrome = find_chrome()
    with tempfile.TemporaryDirectory(prefix="help-gifs-") as tmp:
        tmp = pathlib.Path(tmp)
        for _n in JS_FILES:
            shutil.copy(ROOT / "frontend" / _n, tmp / _n)
        (tmp / "driver.js").write_text(DRIVER_JS)
        for lang in ("ja", "en"):
            (tmp / f"index-{lang}.html").write_text(harness_html(lang))
            plan = [{"gif": gif, "hash": f"#{scope}/{page}",
                     "steps": localize(steps, lang)}
                    for gif, _menu, scope, page, steps, _ja, _en in ITEMS]
            (tmp / f"plan-{lang}.json").write_text(
                json.dumps(plan, ensure_ascii=False))
            url = ((tmp / f"index-{lang}.html").as_uri()
                   + f"?circle=111&lang={lang}")
            subprocess.run(["node", str(tmp / "driver.js"),
                            str(tmp / f"plan-{lang}.json"),
                            str(tmp / f"frames-{lang}"), chrome, url],
                           check=True)
            out_dir = HELP_DIR / lang
            out_dir.mkdir(parents=True, exist_ok=True)
            keep = set()
            for gif, _menu, _scope, _page, _steps, _ja, _en in ITEMS:
                frame_dir = tmp / f"frames-{lang}" / gif
                durations = json.loads(
                    (frame_dir / "durations.json").read_text())
                images = []
                for png in sorted(frame_dir.glob("*.png")):
                    img = Image.open(png).convert("RGB").resize(
                        (GIF_W, GIF_H), Image.LANCZOS)
                    images.append(img.quantize(
                        colors=160, method=Image.MEDIANCUT))
                out = out_dir / f"{gif}.gif"
                images[0].save(out, save_all=True,
                               append_images=images[1:],
                               duration=durations, loop=0, optimize=True)
                keep.add(out.name)
                print(lang, gif, len(images), "frames",
                      out.stat().st_size // 1024, "KB")
            for stale in out_dir.glob("*.gif"):
                if stale.name not in keep:
                    stale.unlink()
                    print("removed stale", lang, stale.name)
        # Pre-language layout: flat help/<item>.gif.
        for stale in HELP_DIR.glob("*.gif"):
            stale.unlink()
            print("removed stale (flat)", stale.name)
    fragment = js_fragment()
    pathlib.Path("/tmp/page-help.js").write_text(fragment)
    print(fragment)


if __name__ == "__main__":
    main()
