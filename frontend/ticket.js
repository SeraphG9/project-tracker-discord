// Ticket popup form, comments, help.
function ticketForm(t,waitingId,forceNew,childrenHtml){
  const x=T[LANG], isNew=forceNew||!t;
  const dis=canEdit()?'':' disabled'; // view-only: read, not edit
  t=t||{title:'',start_date:today(),end_date:'',status:'todo',description:'',assignees:[]};
  const mainPerson=(t.assignees||[]).find(a=>(a.role||'main')==='main')||{};
  const mainSel=String(mainPerson.discord_id||'');
  const mainExtra=mainSel&&!rosterPeople().some(e=>String(e.discord_id)===mainSel)
    ?`<option value="${esc(mainSel)}" selected>${esc(mainPerson.member||mainSel)}</option>`:'';
  const subSel=(t.assignees||[]).filter(a=>a.role==='sub')
    .map(a=>String(a.discord_id||'')).filter(Boolean);
  // 主担当/副担当 stack vertically: side by side, the tall sub
  // list stretches the main dropdown to its height.
  // Required on creation: title, start/end dates, project.
  // Assignee is never forced (unassigned is a real state);
  // section, parent and description stay optional. Editing an
  // existing ticket only requires the title, so legacy tickets
  // without dates/project can still be edited.
  const req=isNew?' required':'', mark=isNew?reqMark():'';
  // Layout follows the Lychee Redmine issue form direction:
  // subject full width, then a two-column attribute table
  // (status/assignees/project on the left, dates/parent on
  // the right), description below, subtasks after it.
  return `<form id="ticketForm" class="tform ticket-form" novalidate data-waiting="${waitingId||''}">
    <label class="tf-subject"><span>${x.title}${reqMark()}</span><input name="title" required maxlength="1250" value="${esc(t.title)}"${dis}></label>
    <div class="tf-attrs">
      <div class="tf-col">
        <label><span>${x.status}</span><select name="status"${dis}>
          ${[['todo',x.stTodo],['in_progress',x.stDoing],['done',x.stDone]]
            .map(([v,l])=>`<option value="${v}"${(t.status===v||(v==='todo'&&t.status==='open'))?' selected':''}>${l}</option>`).join('')}
        </select></label>
        <label><span>${x.mainAssignee}</span><select name="main_assignee"${dis}><option value="">${x.noMain}</option>${mainExtra}${assigneeOptions(mainSel?[mainSel]:[],subSel)}</select></label>
        ${projectField(t,dis,isNew)}
        <label><span>${x.section} ${tip(bnderOn()?x.sectionNote:x.sectionNotePlain)}</span><select name="section_id"${dis}>${sectionOptions(t)}</select></label>
      </div>
      <div class="tf-col">
        <label><span>${x.start}${mark}</span><input type="date" name="start_date" value="${esc(t.start_date||'')}"${dis}${req}></label>
        <label><span>${x.end}${mark}</span><input type="date" name="end_date" value="${esc(t.end_date||'')}"${dis}${req}></label>
        <div class="sub-field"><span class="field-label">${x.subAssignees} ${tip(bnderOn()?x.assigneeNote:x.assigneeNotePlain)}</span>
          <div class="sub-field-body"><div id="subAssignees">${subSel.map((id,i)=>subAssigneeRow(id,[mainSel,...subSel.filter((_,j)=>j!==i)].filter(Boolean))).join('')}</div>
          ${editBtn(`<button type="button" class="add-sub" data-action="add-sub">+ ${x.addSubAssignee}</button>`)}</div>
        </div>
        <label><span>${x.parent} ${tip(bnderOn()?x.parentNote:x.parentNotePlain)}</span><select name="parent_id"${dis}>${parentOptions(t)}</select></label>
      </div>
    </div>
    ${t.description?`<div class="tf-desc-view"><span class="field-label">${x.description}</span><div class="md ticket-desc">${discordMarkdown(t.description)}</div></div>`:''}
    ${canEdit()?`<label class="tf-desc"><span>${t.description?'':x.description}</span><textarea name="description" rows="4" maxlength="2000" aria-label="${esc(x.description)}"${dis}>${esc(t.description||'')}</textarea></label>`:`<textarea name="description" hidden>${esc(t.description||'')}</textarea>`}
    ${childrenHtml||''}
    <div class="tform-actions">${editBtn(`<button type="submit" class="primary">${isNew?x.create:x.save}</button>`)}
         ${isNew?'':editBtn(`<button type="button" class="danger" onclick="deleteTicket(${t.id})">${x.del}</button>`)}
         <button type="button" onclick="closeDetail()">${x.close}</button></div>
    <p id="formResult" class="muted"></p>
  </form>`;
}
// Subtasks, Lychee Redmine style: a heading, then one
// "#number title" line per child. The heading (and the add
// button) shows even with no children yet, so a first child
// can be added from here.
function subtasksHtml(t){
  const kids=treeOrder(DATA.tickets.filter(k=>k.parent_id===t.id));
  return `<section class="subtasks"><div class="subtasks-head"><h3>${T[LANG].subtasks}</h3>`
    +editBtn(`<button type="button" class="add-subtask" onclick="openNewChild(${t.id})">+ ${T[LANG].addSubtask}</button>`)
    +'</div>'
    +(kids.length
      ? '<ul>'+kids.map(k=>`<li><button type="button" class="linklike" onclick="openDetail(${k.id})">${esc(titleOf(k))}</button>`
        +(k.status==='done'?` <span class="muted">(${T[LANG].stDone})</span>`:'')+'</li>').join('')+'</ul>'
      : '')
    +'</section>';
}
function openModal(html){
  const d=$('#detail');
  // Opening a popup must not move the page: remember the scroll
  // position and put it back if showing the dialog shifts it
  // (2026-12-28 user report: member/section editors jumped to
  // the page top).
  const sx=scrollX, sy=scrollY;
  if(!d.open) LAST_FOCUS=document.activeElement;
  d.innerHTML=`<button class="drawer-close" onclick="closeDetail()" aria-label="${T[LANG].close}">×</button>`+html;
  document.documentElement.classList.add('modal-open');
  if(!d.open) d.showModal();
  if(scrollX!==sx||scrollY!==sy) scrollTo(sx,sy);
  bindAssigneePickers(d.querySelector('#ticketForm'));
  snapshotModal();
  d.scrollTop=0;
  d.oncancel=ev=>{ev.preventDefault();closeDetail();}; // Esc
  d.onclick=ev=>{ // click on the backdrop closes the popup
    const r=d.getBoundingClientRect();
    if(ev.clientX<r.left||ev.clientX>r.right||ev.clientY<r.top||ev.clientY>r.bottom)
      closeDetail();
  };
  d.onclose=()=>{document.documentElement.classList.remove('modal-open');
    if(OPEN_TICKET){OPEN_TICKET=null;OPEN_COMMENT=null;setHash();}};
}
function closeModal(){const d=$('#detail');if(d&&d.open)d.close();}
// A ticket named by the launch destination / URL hash is opened
// as soon as it exists in DATA, retrying after the background
// refresh and auth reload (2026-12-29: opening once against the
// fast first paint silently did nothing when the ticket was
// not in that copy yet). Once opened (or closed by the person)
// it is not reopened by later refreshes.
let _hashTicketDone=false;
let _pendingDestChoices=null; // several reminder destinations
function tryOpenHashTicket(){
  if(_hashTicketDone||!DATA) return;
  if(_pendingDestChoices&&_pendingDestChoices.length>1){
    const choices=_pendingDestChoices; _pendingDestChoices=null;
    _hashTicketDone=true;
    showDestPicker(choices);
    return;
  }
  if(!HASH_TICKET){_hashTicketDone=true;return;}
  if(DATA.tickets.some(x=>x.id===HASH_TICKET)){
    _hashTicketDone=true;
    openDetail(HASH_TICKET,HASH_COMMENT);
  }
}
// The DM listed several items and Discord did not say which
// button was pressed: offer each destination by name instead
// of landing on the board with no ticket open.
function showDestPicker(dests){
  const d=$('#confirmDlg'), t=T[LANG];
  const label=dest=>{
    const m=/^ticket:(\d+)$/.exec(dest);
    if(m){const tk=DATA.tickets.find(x=>x.id===Number(m[1]));
      return tk?titleOf(tk):t.ticket+' '+m[1];}
    return dest==='waiting'?t.waiting:dest==='timeline'?t.timeline:t.board;
  };
  d.innerHTML=`<p class="confirm-msg">${esc(t.reminderPick)}</p>
    <div class="tform-actions" style="flex-direction:column;align-items:stretch">
      ${dests.map((dest,i)=>`<button type="button" class="dest-pick" data-i="${i}">${esc(label(dest))}</button>`).join('')}
      <button type="button" class="confirm-cancel">${esc(t.close)}</button>
    </div>`;
  const finish=()=>{if(d.open)d.close();
    if(!$('#detail').open)document.documentElement.classList.remove('modal-open');};
  d.querySelectorAll('.dest-pick').forEach(btn=>{
    btn.onclick=()=>{
      const dest=dests[Number(btn.dataset.i)]; finish();
      const m=/^ticket:(\d+)$/.exec(dest);
      if(m) openDetail(Number(m[1]));
      else{SCOPE='team';PAGE=dest==='waiting'?'waiting'
        :dest==='timeline'?'timeline':'board';setHash();render();}
    };
  });
  d.querySelector('.confirm-cancel').onclick=finish;
  d.oncancel=ev=>{ev.preventDefault();finish();};
  document.documentElement.classList.add('modal-open');
  d.showModal();
}
async function openDetail(id,commentNum){
  const t=DATA.tickets.find(x=>x.id===id);
  if(!t) return;
  if(OPEN_TICKET!==id&&!await confirmDiscard()) return;
  if(OPEN_TICKET!==id) pushNav();
  OPEN_TICKET=id; OPEN_COMMENT=commentNum||null; setHash();
  const proj=DATA.projects.find(p=>p.id===t.project_id);
  const where=[proj?proj.name:'',t.area||'',t.deliverable||''].filter(Boolean).join(' / ');
  openModal(`<div class="detail-head"><h2>${esc(titleOf(t))}</h2>
    <p class="meta">${where?esc(where)+' ・ ':''}${bnderTag(t)}
    <button type="button" class="btn-small" onclick="copyTicketLink(this)">${T[LANG].shareLink||T[LANG].copyLink}</button>
    ${parentLabel(t)?'<br>'+parentLabel(t):''}</p></div>`
     +ticketForm(t,null,false,subtasksHtml(t))
    +`<section class="comments" id="comments"><h3>${T[LANG].comments}</h3>
       <div id="commentList"><p class="muted">${T[LANG].loadingComments}</p></div>
       <form id="commentForm" class="comment-form" novalidate>
              <label class="comment-label"><span>${T[LANG].comments}</span>
              <textarea name="text" rows="3" maxlength="4000" placeholder="${T[LANG].commentPlaceholder}"${canEdit()?'':' disabled'}></textarea></label>
              <label class="comment-label"><span>${T[LANG].attachFile}</span>
              <input type="file" name="attachments" multiple${canEdit()?'':' disabled'} onchange="addCommentFiles(this)">
              <span class="muted">${T[LANG].attachNote}</span></label>
              <ul id="commentAttachList" class="comment-attachments"></ul>
              <div class="tform-actions">${editBtn(`<button type="submit" class="primary">${T[LANG].postComment}</button>`)}</div>
              <p id="commentResult" class="muted"></p></form>
     </section>`);
  const f=$('#ticketForm');
  f.onsubmit=async ev=>{ev.preventDefault();await saveTicket(id,f);};
  COMMENT_ATTACH_FILES=[];
  const cf=$('#commentForm');
  if(cf) cf.onsubmit=async ev=>{ev.preventDefault();await postComment(id,cf);};
  loadComments(id);
}
function openNew(waitingId,title,takeAsMine){
  OPEN_TICKET=null; OPEN_COMMENT=null;
  // A new ticket starts in the project being filtered to, if any.
  const projId=(PROJECT_FILTER&&PROJECT_FILTER!=='__none__')?PROJECT_FILTER:null;
  // タスクを引き受ける: the person who clicked is already the
  // main assignee when the creation form opens.
  const assignees=(takeAsMine&&meId())
    ?[{discord_id:meId(),member:meName(),role:'main'}]:[];
  openModal(`<div class="detail-head"><h2>${T[LANG].newTicket}</h2></div>`
    +ticketForm({title:title||'',start_date:today(),end_date:'',status:'todo',description:'',assignees,project_id:projId},waitingId,true));
  const f=$('#ticketForm');
  f.onsubmit=async ev=>{ev.preventDefault();await saveTicket(null,f);};
}
// New ticket as a child of the given parent: the parent select
// comes pre-set to that ticket.
async function openNewChild(parentId){
  const par=ticketById(parentId);
  if(!par) return;
  if(!await confirmDiscard()) return;
  OPEN_TICKET=null; OPEN_COMMENT=null;
  openModal(`<div class="detail-head"><h2>${T[LANG].addSubtask}</h2>
    <p class="meta">↳ ${T[LANG].childOf}: ${esc(titleOf(par))}</p></div>`
    +ticketForm({title:'',start_date:today(),end_date:'',status:'todo',
      description:'',assignees:[],parent_id:parentId,
      project_id:par.project_id||null,
      section_id:par.section_id||null},null,true));
  const f=$('#ticketForm');
  f.onsubmit=async ev=>{ev.preventDefault();await saveTicket(null,f);};
  const titleInput=f.querySelector('input[name="title"]');
  if(titleInput) titleInput.focus({preventScroll:true});
}
// Help is per menu (2026-12-28 user instruction): each menu
// heading carries its own ? ヘルプ button, opening that menu's
// explanation with one operation GIF per thing you can do
// (help/<lang>/<item>.gif, generated by
// deploy/make-help-gifs.py, which also generates the
// PAGE_HELP table below). Items are grouped by function, and
// each GIF is a screenshot sequence of this real screen, not
// a drawn mock. GIFs are per language (2026-12-28 user
// instruction): the English help shows the English screen,
// sample data included. GIFs load only when the popup opens.
const helpBtn=page=>`<button type="button" class="page-help" onclick="openHelp('${page}')" aria-label="${esc(T[LANG].help)}"><span class="help-q" aria-hidden="true">?</span>${T[LANG].help}</button>`;
const PAGE_HELP={
 board:{ja:{body:"未着手／進行中／完了のステータス列で、いまの立ち位置が見えます。遅れ・期限間近・期限不明はカードの表示と絞り込みで分かります。「自分の作業」では自分の担当だけが出ます。チケットの作成・編集はポップアップで行います（Bnder TaskManagerと連携済みの場合はそちらにも反映されます）。"},
  en:{body:"To Do / In Progress / Done status columns show where things stand. Overdue, Due Soon and No Due Date show as card tags and filters. My Work shows only your tickets. Tickets are created and edited in a popup (also reflected in Bnder TaskManager where it is linked)."},items:[
   ["board-filter","絞り込み：プロジェクト・セクション・メンバーのドロップダウンと、期間の絞り込み（すべて・遅れあり・期間中・7日以内・期限不明・担当未定）で絞れます。セクションは担当者の所属ではなく、チケットに付けたセクションで判定します。「フィルタをクリア」でまとめて解除できます。","Filtering: the Project, Section and Member dropdowns plus the period filter (All / Overdue / In Period / Within 7 Days / No Due Date / Unassigned) narrow the board. Section is judged by the section set on each ticket, not by assignees' memberships. Clear Filters removes them all at once."],
   ["board-tickets","チケットの操作：カードをクリックするとポップアップで見て編集できます。「+ チケットを作成」で新しいチケットを作れます（タイトル・開始日・終了日・プロジェクトが必須、担当は未定でも可）。カードの「完了」ボタンでその場で完了にできます。","Ticket Operations: click a card to view and edit it in a popup. New Ticket creates a ticket (title, start date, end date and project required; the assignee may stay unassigned). A card's Done button completes it on the spot."],
   ["board-drag","ドラッグ：カードを別の列へドラッグするとステータスが変わります。タスクを別のタスクに重ねると子チケットになります（親子はこのアプリ上だけの設定です）。","Dragging: drag a card to another column to change its status. Drop a task onto another task to make it a child (parent/child lives only in this app)."],
   ["ticket-edit","チケットの編集：ポップアップでタイトル・ステータス・開始日・終了日・説明を編集し、「保存」を押すと保存されます。Bnder TaskManagerと連携済みの場合はそちらにも反映されます。主担当は1人、副担当は「+ 副担当を追加」で複数人（このアプリ上だけの設定）。プロジェクト・セクション・親チケットもここで設定し、プロジェクトの追加・編集もポップアップからできます（追加・編集はマネージャーのみ）。子チケットは「+ 子チケットを追加」から作れます。必須項目が空のまま保存するとその欄が赤くなってシェイクし、保存していない変更があるまま閉じようとすると確認が出ます。","Editing a Ticket: title, status, start/end dates and description are edited in the popup and saved (also reflected in Bnder TaskManager where it is linked). One main assignee, several sub assignees via Add Sub Assignee (only in this app). Project, section and parent ticket are set here too, and projects can be added/edited in the popup (managers only). Subtasks are added with Add Subtask. Saving with a required field empty turns it red and shakes it; closing with unsaved changes asks first."],
   ["ticket-comment","コメント・リンク・削除：「リンクを共有」で、そのチケットを直接開くActivityのリンクを共有できます（ブラウザではURLをコピーします）。ポップアップの下でコメントを投稿でき、コメント番号をクリックするとそのコメントへのリンクを共有できます。「削除」は確認のうえ消えます（Bnder連携時はBnderからも消えます）。コメントはBnder未導入時もこのアプリに保存され、担当者と既存のコメント投稿者へDMが届きます。Bnder連携時は連携用アカウント名義でBnderへ投稿されるため、本文の先頭に実際の投稿者名が付きます（このアプリでは重ねて表示しません）。自分のコメントは編集でき、削除は本人と管理者ができます。コメントにはファイルを添付できます（1件1GBまで、10件まで）。添付ファイルはこのアプリに保存され、Bnder TaskManagerには反映されません。自分の添付は置き換えと削除ができ、削除は管理者もできます。添付ファイル名をクリックすると、ファイルタブと同じようにプレビューが出ます（プレビューできない形式はダウンロードされます）。「Driveへ保存」を押すと、宛先フォルダを選んで共有ドライブへ保存できます。","Comments, Links, Deletion: Share Link shares an Activity link that opens the ticket directly (in a browser it copies the URL). Comments are posted at the bottom of the popup; clicking a comment number shares a link to that comment. Delete removes the ticket after confirmation (from Bnder too, where it is introduced). Comments are kept in this app where Bnder is not introduced, and assignees and previous commenters get a DM. Where Bnder is linked, comments are posted to Bnder under the linking account, so the actual poster's name is added at the head of the text there (this app does not show it twice). You can edit your own comments; deletion is for the author and admins. Files can be attached to a comment (up to 10 files, 1GB each). Attachments are kept in this app and are not reflected in Bnder TaskManager. You can replace or delete your own attachments, and admins can delete them too. Clicking an attachment name previews it, the same as in the Files tab (formats that cannot preview download instead). Save to Drive copies an attachment into a folder you choose in the shared drive."],
  ]},
 waiting:{ja:{body:"誰かに担当をお願いしていて、返事を待っていることが並びます。ボードの状態ではなく、独立した項目です。合意が取れるまでは、その人の担当や遅れにはなりません。「自分の作業」では自分宛ての分だけが出ます。"},
  en:{body:"Things someone has been asked to take on, still awaiting their answer. This is its own item, not a board status. Until they agree, it is not their assignment or their delay. My Work shows only items addressed to you."},items:[
   ["waiting-actions","担当依頼中の操作：「タスクを引き受ける」で、自分が主担当になった状態でチケット作成画面が開きます。チケットが作られるとこの項目は自動で完了になります。チケットを作るまでもないものは「完了」で消せます。「DMでリマインド」で対象へ、担当依頼中へ直接起動するボタン付きのDMを送れます（Task Managerにはこの項目が無いため）。返事が無いまま2週間たつと、自動でもDMが届きます。","Assignment Pending: Take This Task opens the ticket creation form with you already set as the main assignee; once the ticket is created, the item completes itself. Done clears an item that does not need a ticket. Remind by DM sends the person a DM with a button that launches the Activity straight to Assignment Pending (Task Manager has no such item). With no answer for 2 weeks, a DM also arrives automatically."],
  ]},
 timeline:{ja:{body:"ガントチャートで各作業の期間が見えます。マイルストーンはプロジェクトごとに1列で横並びです（◆、日付と名前のラベル付き、破線がその日付）。マイルストーンがまだ無いプロジェクトでも線が出て、線をクリックして追加できます。期限不明の作業は下に並びます。"},
  en:{body:"A Gantt chart of each period. Milestones sit one row per project, side by side (◆ with a date-and-name label, dashed line at its date). The line shows even for a project with no milestones yet; click it to add one. Tasks with no due date are listed below."},items:[
   ["timeline-bars","バーの操作：バーをクリックするとポップアップでチケットを見て編集できます。バーをドラッグすると期間全体が動き、左端・右端をドラッグすると開始日・終了日だけが変わります。どちらも保存されます。Bnder TaskManagerと連携済みの場合はそちらにも反映されます。開始日が無いバーは終了日だけが動きます。","Bars: click a bar to view and edit the ticket in a popup. Dragging a bar moves the whole period; dragging its left or right edge changes only the start or end date. Both are saved. Where Bnder TaskManager is linked, changes are also reflected there. A bar with no start date moves only its end date."],
   ["timeline-view","表示の切り替え：「全体」「年」「月」「週」「日」のボタンで日付を見る単位を切り替えられます（細かい調整は「日」）。「前へ」「次へ」で表示する期間をずらし、「今日へ」で戻ります。チャートは横方向にスクロールでき、何もないところをドラッグしても横に動かせます。名前と日付の列は固定表示です。","View Controls: the All / Year / Month / Week / Day buttons switch the scale dates are viewed at (Day for fine adjustments). Earlier / Later shift the visible window and Today brings it back. The chart scrolls sideways, and dragging an empty part pans it; the name and date columns stay fixed."],
   ["timeline-milestones","マイルストーン：◆やそのラベルをクリックすると、チップで名前と日付を編集できます。◆やラベルをドラッグすると日付だけが動きます。マイルストーンの線をクリックすると、その日付で追加するチップが出ます。どちらも保存されます。Bnder TaskManagerと連携済みの場合はそちらにも反映されます。Bnder未導入時は、前日と当日にマイルストーンのDMが代表者（未設定なら未完了チケットの主担当）へ届きます。","Milestones: click a ◆ or its label to edit name and date in the chip; drag it to move just the date. Clicking a milestone line opens the chip to add one at that date. Both are saved. Where Bnder TaskManager is linked, changes are also reflected there. Where Bnder is not introduced, a milestone DM goes to the representative (or the undone tickets' main assignees) the day before and on the day."],
  ]},
 work:{ja:{body:"プロジェクトごとに作業が並び、親チケットの下に子チケットが字下げして続きます。完了済みは畳んであります。「自分の作業」では、この端末だけに保存される個人タスクも使えます。"},
  en:{body:"Tasks are grouped by project, with children indented under their parent. Done items are folded away. In My Work there are also personal tasks saved on this device only."},items:[
   ["work-list","作業一覧：プロジェクトごとに並び、親チケットの下に子チケットが字下げして続きます。タイトルをクリックするとポップアップで見て編集できます。プロジェクト・セクション・メンバーと期間の絞り込みはボードと同じものが使えます。完了した作業は「完了済み」をクリックすると開きます。","All Tasks: grouped by project, children indented under their parent. Click a title to view and edit it in a popup. The same project, section, member and period filters as the board apply. Click Done to unfold completed work."],
   ["personal-tasks","個人タスク（「自分の作業」の作業一覧）：書いて「追加」で足せます。この端末だけに保存されます。チェックで完了に、×で削除できます（削除は確認が出ます）。","Personal Tasks (in My Work's All Tasks): type one and Add it; they are saved on this device only. Check to complete, × to delete (with confirmation)."],
  ]},
 people:{ja:{body:"組織図はサークル名の下に代表者、その下にセクションごとにリーダーとメンバーが並びます。リーダーは1人で、複数人を上に置きたい場合はサブセクションを重ねます。タスクの割り当て状況では、担当数・遅れ・期限不明・担当依頼中の件数が名前の横に出ます。"},
  en:{body:"The organization chart shows the representative under the circle name, then each section with its leader and members. A section has one leader; nest subsections to put several people over a section. Task Assignments shows assigned, overdue, no-due-date and assignment-pending counts next to each name."},items:[
   ["people-view","メンバーを見る：組織図の名前をクリックすると、その人の所属セクションと役割の一覧が開きます（そこの「ボードで見る」でその人のボードへ移ります）。タスクの割り当て状況の名前をクリックすると、ボード等のメンバーのドロップダウンがその人に設定されます。","Viewing People: clicking a name in the organization chart opens their sections and roles (See on Board there goes to their board). Clicking a name in Task Assignments sets the Member dropdown on the board, timeline and work list to that person."],
   ["people-sections","セクションの管理（マネージャーのみ。マネージャーロールが無いサーバーではサーバー管理者）：組織図の欄外（図の下）の「+ セクションを追加」で作り、「セクションを編集」で名前・リーダー・親セクションと「ボードの絞り込みに出す」を変えられます。セクションの箱をドラッグすると配置を変えられます。別のセクションの箱や枝へ落とすとその下に入り、セクションとその下のセクションの間に現れる帯へ落とすと真ん中に入って中間セクションになり、箱の左右の端へ落とすと並び替わり、代表者の枠やその下の帯へ落とすと代表者の直下に入ります（サークル名へ落とすと最上位に戻ります）。","Managing Sections (managers only; server administrators where there is no Manager role): Add Section below and outside the chart creates one; Edit Section changes name, leader, parent and Show in Board Filter. Dragging a section box rearranges it: onto another box or branch nests it, onto the band between a section and the sections under it makes it an intermediate section, onto a box's left/right edge reorders it, and onto the representative box or the band under it puts it directly under the representative (dropping on the circle name brings it back to the top level)."],
   ["people-members","メンバーの配置：メンバーをセクションへドラッグするとそのセクションへ移ります。リーダーの枠や代表者の枠へドラッグするとリーダー／代表者が交代し、リーダーを別のセクションへ移すとリーダーを降ります。「所属・役割を設定」で自分のセクション（複数可）とセクション内での役割を付け替えられます。","Placing Members: drag a member onto a section to move them there. Dragging onto the leader or representative slot changes who holds it; dragging a leader elsewhere steps them down. Set Section & Role changes your own sections (several allowed) and your role in each."],
  ]},
 decisions:{ja:{body:"設定されたフォーラムのスレッドだけが議題として並びます。会話から拾うのではなく、スレッドそのものが基準です。個人の未完了タスクにはしません。"},
  en:{body:"Only threads from the chosen forum are topics. They are not picked out of conversation, and they are not turned into personal tasks."},items:[
   ["decisions-topics","議題を見る・作る・編集する：タイトルをクリックすると説明と画像がポップアップで出て、「Discordで開く」でそのスレッドをDiscordで開けます。「+ 議題を作成」でDiscordにスレッドを作れます（タイトル・説明が必須。タグ必須のフォーラムではタグも必須。画像は任意）。作成時に人やロールを選ぶと、その人たちが最初からスレッドメンバーになります。Discordの /discuss コマンドでも作れます（タイトル・本文・招待）。チケットは /assign コマンドでも作れます（タイトル・担当者だけ。プロジェクトと期間は後から設定します）。ポップアップの「議題を編集」でタイトル・説明・画像を変更できます（説明と画像は、このアプリから作成した議題だけ変更できます）。","Topics: click a title to see its description and image in a popup, and Open in Discord to open that thread in Discord. Create Topic makes a real Discord thread (title and description required, tag too where the forum requires one; image optional). People and roles chosen at creation become thread members from the start. The /discuss Discord command also creates one (title, body, invite), and /assign files a ticket with title and assignee only, leaving project and dates to set later. Edit Topic in the popup changes the title, description and image (description and image only for topics created from this app)."],
   ["decisions-state","議題の振り分け：「解決」「ボツとしてマーク」で進行中の議題を振り分けられます。「復活させる」で解決・ボツになった議題を進行中に戻せます。","Sorting Topics: Resolved / Mark as Dropped sorts an open topic. Revive brings a resolved or dropped topic back to open."],
  ]},
 files:{ja:{body:"そのサーバーに設定した共有ドライブのファイルが見えます。Googleログインは不要で、DiscordのActivityから開くと自動で認証されます。操作できるのはサーバーのメンバーだけです。未設定のサーバーでは「ファイル」ボタンがDisabledになります。"},
  en:{body:"Files in the shared drive set for this server. No Google login is needed; opening from the Discord Activity authenticates you automatically. Only server members can operate on files. Where no drive is set, the Files button is disabled."},items:[
   ["files-browse","ファイルを見る・チェックアウトして編集する：行をクリックすると、フォルダは開き、ファイルはプレビューが出ます。上のパンくずで戻れます。画像・PDF・テキスト・音声・動画、Word・Excel・PowerPoint、Googleドキュメント等はこの画面の中でプレビューできます（100MBまで。Office系はまず簡易表示で開き、DriveでPDFに変換でき次第、実際のレイアウト表示に切り替わり、テキスト系はその場で編集してDriveへ保存できます）。「チェックアウトして編集」（フォルダは「フォルダごとチェックアウト」）を押すと、同じ画面で編集ページへ移ります。Discord Activityでは、編集ページの手順どおりにダウンロードしたファイルを選択すると、そのファイルが監視対象になり、保存のたびに自動で反映されます。ファイルの大きさにかかわらず、変わった部分だけを送信し、Drive側が先に変わっていた場合は差分を適用せず上書きを確認します。監視は、その端末で選んだファイルだけが対象になります。ブラウザで編集ページを開いた場合は、保存先を選んで書き出し、拡張子に紐づけられたアプリで開いて保存すると、ページを開いている間はDriveへ自動で反映されます。フォルダごとチェックアウトでは中身を構造ごと書き出し、変更・新規ファイル・新規サブフォルダを反映します（削除は反映されません。1000件・合計2GBまで、100MB超のファイルとGoogleドキュメント等は書き出し対象外です）。終わったら「完了（チェックイン）」を押し、確認ダイアログで完了すると元のフォルダへ戻ります（一時コピーは削除されます）。「キャンセル（編集をやめる）」では未反映の変更を送らず、同じく元のフォルダへ戻ります。ページを閉じてしまった場合は、ファイル一覧の「編集を再開」から続きを開くか、「チェックイン」で解除できます。チェックアウト中は他の人は編集・置き換えできず（プレビューとダウンロードはできます）、名前変更・移動・ゴミ箱への移動は本人も含めできません。Drive側でも対象ファイル（フォルダの場合は配下の全ファイル）が読み取り専用になるため、Google DriveやDrive for Desktopから直接編集することもできません（チェックイン・キャンセル・強制解除・7日の自動解除で読み取り専用も解けます。ただし編集権限を持つ人はDrive側で読み取り専用を外すことができ、ゴミ箱への移動は読み取り専用でも止められません。Drive側で読み取り専用が外されていた場合や、対象（フォルダの場合は配下のファイル）がDrive側でゴミ箱へ移動された場合は、管理者の強制解除と同じ扱いになります（フォルダの場合は配下の1件でも該当したら全体を解除。ロックが解け、監視は終了しますが端末のファイルは残ります）。本人の反映保存で一時的に解除している間は、この判定の対象になりません）。ロックは7日で自動解除され、管理者はいつでも強制解除できます。本人がチェックインせずに解除された場合（管理者の強制解除、Drive側で読み取り専用が外された、Drive側でゴミ箱へ移動された、7日の自動解除）は、理由と対象・時刻を本人へDMで知らせ、編集ページにも理由が表示されます（この通知はDMリマインドの設定に関わらず送ります）。端末のファイルはそのまま残ります。ファイルから差し替えれば変更を適用出来ます。先に別の編集を適用している人がいる場合、その人の編集は消えてしまうため変更した人がいないか、事前に確認してください。実行系のファイルは開かずダウンロードだけです。","Browsing and Checking Out Files: click a row to open a folder or preview a file; the breadcrumb above takes you back. Images, PDFs, text, audio, video, Word, Excel, PowerPoint and Google documents preview inside this page (up to 100MB; Office files open in a simplified view first and switch to the real layout once Drive has converted them to PDF, and text files can be edited there and saved back to Drive). Check Out and Edit (Check Out Folder for a folder) moves to the edit page in the same screen. In the Discord Activity, select the downloaded file by following the steps on the edit page; that file is then watched, and every save reflects automatically. Whatever the file size, only the changed parts are sent, and if the Drive file changed first the difference is not applied and you are asked whether to overwrite. Watching covers only the file selected on that device. When the edit page is opened in a browser, choose where to save the file there, open it with the app associated with its extension and save, and the change reflects back to Drive automatically while that page stays open. Checking out a folder writes the whole tree out together and reflects changes, new files and new subfolders (deletions are not reflected; up to 1000 files / 2GB total, files over 100MB and Google documents are not written out). Finish with Finish (Check In) and confirm in the dialog to return to the original folder (the temporary copy is deleted). Cancel (Stop Editing) returns to the original folder the same way, without sending unreflected changes. If you closed that page, resume from the file list or check in there. While checked out, other people cannot edit or replace it (preview and download still work), and rename/move/trash are blocked for everyone. The file (for a folder, every file under it) is also made read-only in Drive itself, so it cannot be edited directly in Google Drive or Drive for Desktop either (check-in, cancel, force-release and the 7-day auto-release lift the read-only restriction too; note that anyone with editor rights can remove the read-only restriction in Drive, and trashing is not blocked by it. If the restriction is found removed in Drive, or the target (for a folder, a file under it) is found moved to Drive's trash, it is treated exactly like an admin force-release -- for a folder, even one file under it affected releases the whole lock; watching stops and the file on that device stays. The temporary lift during the owner's own reflected saves does not trigger this). Locks auto-release after 7 days, and an admin can force-release at any time. Whenever a checkout ends without the owner checking in (admin force-release, the read-only restriction removed in Drive, the target moved to Drive's trash, or the 7-day auto-release), the owner is told the reason, target and time by DM and on the edit page (this notice is sent regardless of the DM reminder setting); the file on that device stays as-is. You can apply your changes by replacing it from that file. If someone else has already applied a different edit, their edit will be lost, so please check beforehand whether anyone has made changes. Executable files only download."],
   ["files-organize","ファイルの整理：「新規フォルダ」でフォルダを作り、「アップロード」で複数ファイルを、「フォルダごとアップロード」でフォルダ構造ごと追加できます（同名フォルダがあればその中へ合流し、空フォルダも作ります。端末からDriveへ直接送るので大きいファイルも可）。ファイル／フォルダをこの画面へドラッグ＆ドロップしても、いま開いているフォルダへ追加できます。複数ファイルは同時に4件まで並列で送ります。進捗パネルには全体（何件中何件・合計容量・速度・残り時間）と各ファイルの進捗が出て、失敗したファイルは理由付きで残り、他は続行します。各ファイルの「名前を変更」「移動」「置き換え」「ゴミ箱へ移動」で整理できます。「移動」では、フォルダを辿って宛先を選びます。削除はGoogle Driveと同じくゴミ箱への移動で、完全削除はしません。「再読み込み」で一覧を最新にできます。","Organizing Files: New Folder creates a folder and Upload adds several files at once and Upload Folder adds a whole folder tree (merging into a same-name folder where one exists, empty folders included; sent straight from your device to Drive, so large files work too). Dragging files or folders onto this page also adds them to the folder you have open. Several files send in parallel, up to four at a time. The progress panel shows the overall count, total size, speed and time left plus each file; a failed file stays listed with its reason while the rest continue. Each file's Rename / Move / Replace / Move to Trash organizes it. Move lets you browse folders to choose the destination; delete moves to trash as in Google Drive, never permanently. Reload refreshes the list."],
  ]},
 admin:{ja:{body:"管理者向けの設定はすべてこのタブに集まっています。タブ自体が管理者（管理者ロール保持者とサーバー管理者。管理者ロールが無いサーバーではサーバー管理者だけ）にだけ出ます。"},
  en:{body:"Every admin setting lives in this tab. The tab itself shows only to admins (admin-role holders and server administrators; only server administrators where there is no admin role)."},items:[
   ["admin-members","メンバーまわりの設定：「メンバーとして数えるロール」で、メンバーとして数えるロールを選べます（未設定ではサーバーの全員）。「ロールからインポート」では必要なロールだけ選んでセクションとして取り込めます（ロール名がそのままセクション名になり、保持者がメンバーになります）。「同一人物のアカウント」では本アカウント（上）とサブアカウント（下）を手動で紐づけられます。名前では判定せず、サブアカウントで開いても本アカウントと同じ人物として動きます。","Member Settings: Role Counted as Members chooses which role's holders count as members (not set means everyone in the server). Import from Roles turns chosen roles into sections named after the role, with their holders as members. Same-Person Accounts links a main account (top) and a subaccount (bottom) by hand, never by name; opening with the subaccount then behaves exactly as the main account."],
   ["admin-server","サーバーまわりの設定：「共有ドライブ設定」で、そのサーバー専用の共有ドライブとナレッジベースURLを設定できます（空にすると未設定に戻り、ボタンがDisabledになります）。「拾うフォーラム」で、チームで相談に拾うフォーラムを変更できます。「ロゴ」で、ヘッダーのサークル名の横に出るロゴ画像を設定・変更できます。「Bnder設定」で、このサーバーのBnder APIキーを設定できます（空にすると未設定に戻ります）。「DMリマインド」で、Activityを直接起動するボタン付きDMの有効・無効を切り替えられます。Bnder連携時はTask Managerでまかなえない分（担当依頼中・副担当の期限・Bnder未連携チケットの主担当の期限）だけ、Bnder未導入時は担当割当・コメント・期限・マイルストーンも含めてProject Trackerが送ります。進捗確認botとは棲み分けてあり、同じ件で重ねて催促しません。","Server Settings: Shared Drive Settings sets this server's shared drive and knowledge-base URL (empty means unset, and the buttons stay disabled). Forum to Pull From changes which forum Team Discussion topics come from. Logo sets the image shown in the header next to the circle name. Bnder Settings sets this server's Bnder API key (empty means unset). DM Reminders turns on or off the DMs with a button that launches the Activity straight to the item: only what Task Manager cannot cover where Bnder is introduced (assignment-pending, sub assignees' deadlines, the main assignee of a ticket not yet in Bnder), and assignments, comments, deadlines and milestones as well where it is not. It is divided from the progress-check bot so the same item is never nagged about twice."],
  ]},
};
// Help text is stored as "見出し：文。文。" per function. It is
// rendered with a real heading (large serif) and one bullet per
// sentence, never as one dense paragraph at body size: the jump
// ratio between heading and body is what makes it scannable
// (2026-12-28 user report). The GIF URL carries the build, so a
// regenerated GIF is never shadowed by a cached older one under
// the same file name (the dummy-shape GIFs reused these names).

// Structured help (2026-12-29 user instruction): overview /
// basic operations / advanced / limits & cautions /
// troubleshooting, one point per bullet, limits never buried
// inside a long sentence. Every page uses this structure at
// the same granularity (files first, then the rest the same
// day). Specs are preserved from the previous text --
// reorganized, not shortened away. This constant is
// hand-maintained in this file; deploy/make-help-gifs.py
// regenerates only the PAGE_HELP table above and the GIFs.
const HELP_STRUCTURED={
 board:{
  ja:[
   ["概要",[
     "未着手／進行中／完了のステータス列で、いまの立ち位置が見えます。",
     "遅れ・期限間近・期限不明はカードの表示と絞り込みで分かります。",
     "「自分の作業」では自分の担当だけが出ます。",
     "チケットの作成・編集はポップアップで行います。",
     "Bnder TaskManagerと連携済みの場合はそちらにも反映されます。",
   ],null],
   ["基本操作：絞り込み",[
     "プロジェクト・セクション・メンバーのドロップダウンで絞れます。",
     "期間の絞り込みは、すべて・遅れあり・期間中・7日以内・期限不明・担当未定です。",
     "「フィルタをクリア」でまとめて解除できます。",
   ],"board-filter"],
   ["基本操作：チケットの操作",[
     "カードをクリックするとポップアップで見て編集できます。",
     "「+ チケットを作成」で新しいチケットを作れます。",
     "カードの「完了」ボタンでその場で完了にできます。",
   ],"board-tickets"],
   ["基本操作：ドラッグ",[
     "カードを別の列へドラッグするとステータスが変わります。",
     "タスクを別のタスクに重ねると子チケットになります。",
   ],"board-drag"],
   ["基本操作：チケットの編集",[
     "ポップアップでタイトル・ステータス・開始日・終了日・説明を編集できます。",
     "「保存」を押すと保存されます。",
     "Bnder TaskManagerと連携済みの場合はそちらにも反映されます。",
     "プロジェクト・セクション・親チケットもここで設定します。",
   ],"ticket-edit"],
   ["基本操作：コメント・リンク・削除",[
     "「リンクを共有」で、そのチケットを直接開くActivityのリンクを共有できます（ブラウザではURLをコピーします）。",
     "ポップアップの下でコメントを投稿できます。",
     "コメント番号をクリックすると、そのコメントへのリンクを共有できます。",
     "「削除」では確認のうえチケットが消えます。",
     "Bnder連携時はBnderからも消えます。",
     "コメントはBnder未導入時もこのアプリに保存され、担当者と既存のコメント投稿者へDMが届きます。",
     "添付ファイル名をクリックすると、ファイルタブと同じようにプレビューが出ます。",
     "プレビューできない形式はダウンロードされます。",
   ],"ticket-comment"],
   ["応用機能：副担当・プロジェクト・子チケット",[
     "主担当は1人、副担当は「+ 副担当を追加」で複数人設定できます。",
     "プロジェクトの追加・編集もポップアップからできます。",
     "子チケットは「+ 子チケットを追加」から作れます。",
   ],null],
   ["制限・注意事項",[
     "セクションの絞り込みは、担当者の所属ではなく、チケットに付けたセクションで判定します。",
     "チケット作成の必須項目はタイトル・開始日・終了日・プロジェクトです。",
     "担当は未定でもかまいません。",
     "親子はこのアプリ上だけの設定です。",
     "副担当はこのアプリ上だけの設定です。",
     "プロジェクトの追加・編集はマネージャーのみです。",
     "自分のコメントは編集でき、コメントの削除は本人と管理者ができます。",
     "コメントにはファイルを添付できます（1件1GBまで、10件まで）。",
     "添付ファイルはこのアプリに保存され、Bnder TaskManagerには反映されません。",
     "自分の添付は置き換えと削除ができ、削除は管理者もできます。",
     "「Driveへ保存」を押すと、宛先フォルダを選んで共有ドライブへ保存できます。",
     "添付のプレビューは100MBまでです。",
     "Bnder連携時、コメントは連携用アカウント名義でBnderへ投稿されるため、本文の先頭に実際の投稿者名が付きます。",
     "このアプリでは投稿者名を重ねて表示しません。",
   ],null],
   ["トラブル対応",[
     "必須項目が空のまま保存すると、その欄が赤くなってシェイクします。",
     "保存していない変更があるまま閉じようとすると、確認が出ます。",
   ],null],
  ],
  en:[
   ["Overview",[
     "To Do / In Progress / Done status columns show where things stand.",
     "Overdue, Due Soon and No Due Date show as card tags and filters.",
     "My Work shows only your tickets.",
     "Tickets are created and edited in a popup.",
     "Where Bnder TaskManager is linked, changes are also reflected there.",
   ],null],
   ["Basic Operations: Filtering",[
     "The Project, Section and Member dropdowns narrow the board.",
     "The period filter is All / Overdue / In Period / Within 7 Days / No Due Date / Unassigned.",
     "Clear Filters removes them all at once.",
   ],"board-filter"],
   ["Basic Operations: Ticket Operations",[
     "Click a card to view and edit it in a popup.",
     "New Ticket creates a ticket.",
     "A card's Done button completes it on the spot.",
   ],"board-tickets"],
   ["Basic Operations: Dragging",[
     "Drag a card to another column to change its status.",
     "Drop a task onto another task to make it a child.",
   ],"board-drag"],
   ["Basic Operations: Editing a Ticket",[
     "Title, status, start/end dates and description can be edited in the popup.",
     "Press Save to save your changes.",
     "Where Bnder TaskManager is linked, changes are also reflected there.",
     "Project, section and parent ticket are set here too.",
   ],"ticket-edit"],
   ["Basic Operations: Comments, Links, Deletion",[
     "Share Link shares an Activity link that opens the ticket directly (in a browser it copies the URL).",
     "Comments are posted at the bottom of the popup.",
     "Clicking a comment number shares a link to that comment.",
     "Delete removes the ticket after confirmation.",
     "Where Bnder is introduced, it is deleted from Bnder too.",
     "Comments are kept in this app where Bnder is not introduced, and assignees and previous commenters get a DM.",
     "Clicking an attachment name previews it, the same as in the Files tab.",
     "Formats that cannot preview download instead.",
   ],"ticket-comment"],
   ["Advanced: Sub Assignees, Projects and Subtasks",[
     "There is one main assignee, and several sub assignees can be set with Add Sub Assignee.",
     "Projects can also be added and edited in the popup.",
     "Subtasks are added with Add Subtask.",
   ],null],
   ["Limits and Cautions",[
     "Section filtering is judged by the section set on each ticket, not by assignees' memberships.",
     "Creating a ticket requires a title, start date, end date and project.",
     "The assignee may stay unassigned.",
     "Parent/child lives only in this app.",
     "Sub assignees live only in this app.",
     "Adding and editing projects is for managers only.",
     "You can edit your own comments; comment deletion is for the author and admins.",
     "Files can be attached to a comment (up to 10 files, 1GB each).",
     "Attachments are kept in this app and are not reflected in Bnder TaskManager.",
     "You can replace or delete your own attachments, and admins can delete them too.",
     "Save to Drive copies an attachment into a folder you choose in the shared drive.",
     "Attachment previews work up to 100MB.",
     "Where Bnder is linked, comments are posted to Bnder under the linking account, so the actual poster's name is added at the head of the text there.",
     "This app does not show the poster's name twice.",
   ],null],
   ["Troubleshooting",[
     "Saving with a required field empty turns it red and shakes it.",
     "Closing with unsaved changes asks first.",
   ],null],
  ],
 },
 waiting:{
  ja:[
   ["概要",[
     "誰かに担当をお願いしていて、返事を待っていることが並びます。",
     "ボードの状態ではなく、独立した項目です。",
     "合意が取れるまでは、その人の担当や遅れにはなりません。",
     "「自分の作業」では自分宛ての分だけが出ます。",
   ],null],
   ["基本操作：担当依頼中の操作",[
     "「タスクを引き受ける」で、自分が主担当になった状態でチケット作成画面が開きます。",
     "チケットが作られると、この項目は自動で完了になります。",
     "チケットを作るまでもないものは「完了」で消せます。",
     "「DMでリマインド」で対象へ、担当依頼中へ直接起動するボタン付きのDMを送れます（Task Managerにはこの項目が無いため）。",
   ],"waiting-actions"],
   ["制限・注意事項",[
     "返事が無いまま2週間たつと、自動でもDMが届きます。",
   ],null],
  ],
  en:[
   ["Overview",[
     "Things someone has been asked to take on, still awaiting their answer, are listed here.",
     "This is its own item, not a board status.",
     "Until they agree, it is not their assignment or their delay.",
     "My Work shows only items addressed to you.",
   ],null],
   ["Basic Operations: Assignment Pending",[
     "Take This Task opens the ticket creation form with you already set as the main assignee.",
     "Once the ticket is created, the item completes itself.",
     "Done clears an item that does not need a ticket.",
     "Remind by DM sends the person a DM with a button that launches the Activity straight to Assignment Pending (Task Manager has no such item).",
   ],"waiting-actions"],
   ["Limits and Cautions",[
     "With no answer for 2 weeks, a DM also arrives automatically.",
   ],null],
  ],
 },
 timeline:{
  ja:[
   ["概要",[
     "ガントチャートで各作業の期間が見えます。",
     "マイルストーンはプロジェクトごとに1列で横並びです。",
     "マイルストーンは◆で示され、日付と名前のラベルが付き、破線がその日付を示します。",
     "マイルストーンがまだ無いプロジェクトでも線が出ます。",
     "期限不明の作業は下に並びます。",
   ],null],
   ["基本操作：バーの操作",[
     "バーをクリックするとポップアップでチケットを見て編集できます。",
     "バーをドラッグすると期間全体が動きます。",
     "左端・右端をドラッグすると開始日・終了日だけが変わります。",
     "どちらも保存されます。Bnder TaskManagerと連携済みの場合はそちらにも反映されます。",
   ],"timeline-bars"],
   ["基本操作：表示の切り替え",[
     "「全体」「年」「月」「週」「日」のボタンで日付を見る単位を切り替えられます（細かい調整は「日」）。",
     "「前へ」「次へ」で表示する期間をずらせます。",
     "「今日へ」で表示する期間が戻ります。",
     "チャートは横方向にスクロールできます。",
     "何もないところをドラッグしても横に動かせます。",
     "名前と日付の列は固定表示です。",
   ],"timeline-view"],
   ["基本操作：マイルストーン",[
     "◆やそのラベルをクリックすると、チップで名前と日付を編集できます。",
     "◆やラベルをドラッグすると日付だけが動きます。",
     "マイルストーンの線をクリックすると、その日付で追加するチップが出ます。",
     "どちらも保存されます。Bnder TaskManagerと連携済みの場合はそちらにも反映されます。",
   ],"timeline-milestones"],
   ["制限・注意事項",[
     "開始日が無いバーは終了日だけが動きます。",
     "Bnder未導入時は、前日と当日にマイルストーンのDMが代表者（未設定なら未完了チケットの主担当）へ届きます。",
   ],null],
  ],
  en:[
   ["Overview",[
     "A Gantt chart shows each period.",
     "Milestones sit one row per project, side by side.",
     "Milestones are shown as ◆ with a date-and-name label, with a dashed line at their date.",
     "The line shows even for a project with no milestones yet.",
     "Tasks with no due date are listed below.",
   ],null],
   ["Basic Operations: Bars",[
     "Click a bar to view and edit the ticket in a popup.",
     "Dragging a bar moves the whole period.",
     "Dragging its left or right edge changes only the start or end date.",
     "Both are saved. Where Bnder TaskManager is linked, changes are also reflected there.",
   ],"timeline-bars"],
   ["Basic Operations: View Controls",[
     "The All / Year / Month / Week / Day buttons switch the scale dates are viewed at (Day for fine adjustments).",
     "Earlier / Later shift the visible window.",
     "Today brings the visible window back.",
     "The chart scrolls sideways.",
     "Dragging an empty part also pans it sideways.",
     "The name and date columns stay fixed.",
   ],"timeline-view"],
   ["Basic Operations: Milestones",[
     "Click a ◆ or its label to edit its name and date in the chip.",
     "Drag a ◆ or its label to move just the date.",
     "Clicking a milestone line opens the chip to add one at that date.",
     "Both are saved. Where Bnder TaskManager is linked, changes are also reflected there.",
   ],"timeline-milestones"],
   ["Limits and Cautions",[
     "A bar with no start date moves only its end date.",
     "Where Bnder is not introduced, a milestone DM goes to the representative (or the undone tickets' main assignees) the day before and on the day.",
   ],null],
  ],
 },
 work:{
  ja:[
   ["概要",[
     "プロジェクトごとに作業が並びます。",
     "親チケットの下に子チケットが字下げして続きます。",
     "完了済みは畳んであります。",
     "「自分の作業」では、この端末だけに保存される個人タスクも使えます。",
   ],null],
   ["基本操作：作業一覧",[
     "タイトルをクリックするとポップアップで見て編集できます。",
     "プロジェクト・セクション・メンバーと期間の絞り込みはボードと同じものが使えます。",
     "完了した作業は「完了済み」をクリックすると開きます。",
   ],"work-list"],
   ["基本操作：個人タスク（「自分の作業」の作業一覧）",[
     "書いて「追加」で足せます。",
     "チェックで完了にできます。",
     "×で削除できます（削除は確認が出ます）。",
   ],"personal-tasks"],
   ["制限・注意事項",[
     "個人タスクはこの端末だけに保存されます。",
   ],null],
  ],
  en:[
   ["Overview",[
     "Tasks are grouped by project.",
     "Children are indented under their parent.",
     "Done items are folded away.",
     "In My Work there are also personal tasks saved on this device only.",
   ],null],
   ["Basic Operations: All Tasks",[
     "Click a title to view and edit it in a popup.",
     "The same project, section, member and period filters as the board apply.",
     "Click Done to unfold completed work.",
   ],"work-list"],
   ["Basic Operations: Personal Tasks (in My Work's All Tasks)",[
     "Type one and Add it.",
     "Check to complete it.",
     "× deletes it (with confirmation).",
   ],"personal-tasks"],
   ["Limits and Cautions",[
     "Personal tasks are saved on this device only.",
   ],null],
  ],
 },
 people:{
   ja:[
    ["概要",[
      "組織図は、サークル名の下に代表者、その下にセクションごとにリーダーとメンバーが並びます。",
      "タスクの割り当て状況では、担当数・遅れ・期限不明・担当依頼中の件数が名前の横に出ます。",
    ],null],
    ["基本操作：メンバーを見る",[
      "組織図の名前をクリックすると、その人の所属セクションと役割の一覧が開きます。",
      "そこの「ボードで見る」で、その人のボードへ移ります。",
      "タスクの割り当て状況の名前をクリックすると、ボード等のメンバーのドロップダウンがその人に設定されます。",
    ],"people-view"],
    ["基本操作：セクションの管理（マネージャーのみ）",[
      "組織図の欄外（図の下）の「+ セクションを追加」で、セクションを作れます。",
      "「セクションを編集」で、名前・リーダー・親セクションと「ボードの絞り込みに出す」を変えられます。",
      "セクションの箱をドラッグすると、配置を変えられます。",
      "別のセクションの箱や枝へ落とすと、その下に入ります。",
      "セクションとその下のセクションの間に現れる帯へ落とすと、真ん中に入って中間セクションになります。",
      "箱の左右の端へ落とすと、並び替わります。",
      "代表者の枠やその下の帯へ落とすと、代表者の直下に入ります。",
      "サークル名へ落とすと、最上位に戻ります。",
    ],"people-sections"],
    ["基本操作：メンバーの配置",[
      "メンバーをセクションへドラッグすると、そのセクションへ移ります。",
      "リーダーの枠や代表者の枠へドラッグすると、リーダー／代表者が交代します。",
      "リーダーを別のセクションへ移すと、リーダーを降ります。",
      "「所属・役割を設定」で、自分のセクション（複数可）とセクション内での役割を付け替えられます。",
    ],"people-members"],
    ["制限・注意事項",[
      "リーダーは1人です。複数人を上に置きたい場合は、サブセクションを重ねます。",
      "セクションの管理はマネージャーのみです。マネージャーロールが無いサーバーではサーバー管理者です。",
    ],null],
   ],
   en:[
    ["Overview",[
      "The organization chart shows the representative under the circle name, then each section with its leader and members.",
      "Task Assignments shows assigned, overdue, no-due-date and assignment-pending counts next to each name.",
    ],null],
    ["Basic Operations: Viewing People",[
      "Clicking a name in the organization chart opens their sections and roles.",
      "See on Board there goes to their board.",
      "Clicking a name in Task Assignments sets the Member dropdown on the board, timeline and work list to that person.",
    ],"people-view"],
    ["Basic Operations: Managing Sections (Managers Only)",[
      "Add Section, below and outside the chart, creates a section.",
      "Edit Section changes the name, leader, parent and Show in Board Filter.",
      "Dragging a section box rearranges it.",
      "Dropping it onto another section's box or branch nests it under that section.",
      "Dropping it onto the band between a section and the sections under it makes it an intermediate section.",
      "Dropping it onto a box's left or right edge reorders it.",
      "Dropping it onto the representative box or the band under it puts it directly under the representative.",
      "Dropping it on the circle name brings it back to the top level.",
    ],"people-sections"],
    ["Basic Operations: Placing Members",[
      "Drag a member onto a section to move them there.",
      "Dragging onto the leader or representative slot changes who holds it.",
      "Dragging a leader to another section steps them down as leader.",
      "Set Section & Role changes your own sections (several allowed) and your role in each.",
    ],"people-members"],
    ["Limits and Cautions",[
      "A section has one leader. Nest subsections to put several people over a section.",
      "Managing sections is for managers only; server administrators where there is no Manager role.",
    ],null],
   ],
  },
  decisions:{
   ja:[
    ["概要",[
      "設定されたフォーラムのスレッドだけが、議題として並びます。",
      "会話から拾うのではなく、スレッドそのものが基準です。",
      "個人の未完了タスクにはしません。",
    ],null],
    ["基本操作：議題を見る・作る・編集する",[
      "タイトルをクリックすると、説明と画像がポップアップで出ます。",
      "「Discordで開く」で、そのスレッドをDiscordで開けます。",
      "「+ 議題を作成」で、Discordにスレッドを作れます。",
      "ポップアップの「議題を編集」で、タイトル・説明・画像を変更できます。",
    ],"decisions-topics"],
    ["基本操作：議題の振り分け",[
      "「解決」「ボツとしてマーク」で、進行中の議題を振り分けられます。",
      "「復活させる」で、解決・ボツになった議題を進行中に戻せます。",
    ],"decisions-state"],
    ["制限・注意事項",[
      "議題の作成では、タイトル・説明が必須です。",
      "タグ必須のフォーラムでは、タグも必須です。",
      "画像は任意です。",
      "説明と画像は、このアプリから作成した議題だけ変更できます。",
    ],null],
   ],
   en:[
    ["Overview",[
      "Only threads from the chosen forum are topics.",
      "They are not picked out of conversation; the thread itself is the basis.",
      "They are not turned into personal tasks.",
    ],null],
    ["Basic Operations: Viewing, Creating and Editing Topics",[
      "Click a title to see its description and image in a popup.",
      "Open in Discord opens that thread in Discord.",
      "Create Topic makes a real Discord thread.",
      "Edit Topic in the popup changes the title, description and image.",
    ],"decisions-topics"],
    ["Basic Operations: Sorting Topics",[
      "Resolved / Mark as Dropped sorts an open topic.",
      "Revive brings a resolved or dropped topic back to open.",
    ],"decisions-state"],
    ["Limits and Cautions",[
      "Creating a topic requires a title and description.",
      "Where the forum requires a tag, a tag is required too.",
      "The image is optional.",
      "Description and image can be changed only for topics created from this app.",
    ],null],
   ],
  },
  admin:{
   ja:[
    ["概要",[
      "管理者向けの設定は、すべてこのタブに集まっています。",
      "タブ自体は、管理者（管理者ロール保持者とサーバー管理者）にだけ出ます。",
      "管理者ロールが無いサーバーでは、サーバー管理者だけに出ます。",
    ],null],
    ["基本操作：メンバーまわりの設定",[
      "「メンバーとして数えるロール」で、メンバーとして数えるロールを選べます。",
      "「ロールからインポート」では、必要なロールだけ選んでセクションとして取り込めます。",
      "ロール名がそのままセクション名になり、保持者がメンバーになります。",
      "「同一人物のアカウント」では、本アカウント（上）とサブアカウント（下）を手動で紐づけられます。",
      "サブアカウントで開いても、本アカウントと同じ人物として動きます。",
    ],"admin-members"],
    ["基本操作：サーバーまわりの設定",[
      "「共有ドライブ設定」で、そのサーバー専用の共有ドライブとナレッジベースURLを設定できます。",
      "「拾うフォーラム」で、チームで相談に拾うフォーラムを変更できます。",
      "「ロゴ」で、ヘッダーのサークル名の横に出るロゴ画像を設定・変更できます。",
      "「Bnder設定」で、このサーバーのBnder APIキーを設定できます。",
      "「DMリマインド」で、Activityを直接起動するボタン付きDMの有効・無効を切り替えられます。",
      "「デバッグ」で、画面の状態と直近のエラーを表示してコピーできます。",
    ],"admin-server"],
    ["制限・注意事項",[
      "「メンバーとして数えるロール」が未設定では、サーバーの全員がメンバーとして数えられます。",
      "「同一人物のアカウント」は、名前では判定しません。",
      "共有ドライブ設定を空にすると未設定に戻り、ボタンがDisabledになります。",
      "Bnder APIキーを空にすると、未設定に戻ります。",
      "Bnder連携時は、Task Managerでまかなえない分（担当依頼中・副担当の期限・Bnder未連携チケットの主担当の期限）だけをProject Trackerが送ります。",
      "Bnder未導入時は、担当割当・コメント・期限・マイルストーンも含めてProject Trackerが送ります。",
      "進捗確認botとは棲み分けてあり、同じ件で重ねて催促しません。",
    ],null],
   ],
   en:[
    ["Overview",[
      "Every admin setting lives in this tab.",
      "The tab itself shows only to admins (admin-role holders and server administrators).",
      "Where there is no admin role, it shows only to server administrators.",
    ],null],
    ["Basic Operations: Member Settings",[
      "Role Counted as Members chooses which role's holders count as members.",
      "Import from Roles turns chosen roles into sections.",
      "The role name becomes the section name, and its holders become members.",
      "Same-Person Accounts links a main account (top) and a subaccount (bottom) by hand.",
      "Opening with the subaccount behaves exactly as the main account.",
    ],"admin-members"],
    ["Basic Operations: Server Settings",[
      "Shared Drive Settings sets this server's shared drive and knowledge-base URL.",
      "Forum to Pull From changes which forum Team Discussion topics come from.",
      "Logo sets the image shown in the header next to the circle name.",
      "Bnder Settings sets this server's Bnder API key.",
      "DM Reminders turns on or off the DMs with a button that launches the Activity straight to the item.",
      "Debug shows the screen state and recent errors, ready to copy.",
    ],"admin-server"],
    ["Limits and Cautions",[
      "Where Role Counted as Members is not set, everyone in the server counts as a member.",
      "Same-Person Accounts are never judged by name.",
      "Emptying the shared drive settings means unset, and the buttons stay disabled.",
      "Emptying the Bnder API key means unset.",
      "Where Bnder is introduced, Project Tracker sends only what Task Manager cannot cover (assignment-pending, sub assignees' deadlines, and the main assignee of a ticket not yet in Bnder).",
      "Where Bnder is not introduced, Project Tracker also sends assignments, comments, deadlines and milestones.",
      "It is divided from the progress-check bot so the same item is never nagged about twice.",
    ],null],
   ],
  },
 files:{
  ja:[
   ["概要",[
     "そのサーバーに設定した共有ドライブのファイルが見えます。",
     "Googleログインは不要です。DiscordのActivityから開くと自動で認証されます。",
     "操作できるのはサーバーのメンバーだけです。",
     "未設定のサーバーでは「ファイル」ボタンがDisabledになります。",
   ],null],
   ["基本操作：ファイルを見る",[
     "行をクリックすると、フォルダは開き、ファイルはプレビューが出ます。",
     "上のパンくずで戻れます。",
     "画像・PDF・テキスト・音声・動画、Word・Excel・PowerPoint、Googleドキュメント等はこの画面の中でプレビューできます（100MBまで）。",
     "Office系はまず簡易表示で開き、DriveでPDFに変換でき次第、実際のレイアウト表示に切り替わります。",
     "テキスト系はその場で編集してDriveへ保存できます。",
     "実行系のファイルは開かずダウンロードだけです。",
   ],"files-browse"],
   ["基本操作：ファイルの整理",[
     "「新規フォルダ」でフォルダを作れます。",
     "「アップロード」で複数ファイルを、「フォルダごとアップロード」でフォルダ構造ごと追加できます。同名フォルダがあればその中へ合流し、空フォルダも作ります。",
     "端末からDriveへ直接送るので、大きいファイルも追加できます。",
     "ファイル／フォルダをこの画面へドラッグ＆ドロップしても、いま開いているフォルダへ追加できます。",
     "複数ファイルは同時に4件まで並列で送ります。",
     "進捗パネルには全体（何件中何件・合計容量・速度・残り時間）と各ファイルの進捗が出ます。失敗したファイルは理由付きで残り、他は続行します。",
     "各ファイルの「名前を変更」「移動」「置き換え」「ゴミ箱へ移動」で整理できます。「移動」では、フォルダを辿って宛先を選びます。",
     "削除はGoogle Driveと同じくゴミ箱への移動で、完全削除はしません。",
     "「再読み込み」で一覧を最新にできます。",
   ],"files-organize"],
   ["応用機能：チェックアウトして編集する",[
     "「チェックアウトして編集」（フォルダは「フォルダごとチェックアウト」）を押すと、同じ画面で編集ページへ移ります。",
     "Discord Activityでは、編集ページの手順どおりにダウンロードしたファイルを選択すると、そのファイルが監視対象になり、保存のたびに自動で反映されます。監視は、その端末で選んだファイルだけが対象になります。",
     "ブラウザで編集ページを開いた場合は、保存先を選んで書き出し、拡張子に紐づけられたアプリで開いて保存すると、ページを開いている間はDriveへ自動で反映されます。",
     "フォルダごとチェックアウトでは中身を構造ごと書き出し、変更・新規ファイル・新規サブフォルダを反映します。",
     "ファイルの大きさにかかわらず、保存のたびに変わった部分だけを送信します。差分が大きい場合は全体を送信します。",
     "終わったら「完了（チェックイン）」を押し、確認ダイアログで完了すると元のフォルダへ戻ります。一時コピーは削除されます。",
     "「キャンセル（編集をやめる）」では未反映の変更を送らず、同じく元のフォルダへ戻ります。",
   ],null],
   ["制限・注意事項",[
     "プレビューは100MBまでです。100MB超のファイルは開けません。",
     "フォルダごとチェックアウトで反映されるのは変更・新規ファイル・新規サブフォルダだけです。削除は反映されません。",
     "フォルダごとチェックアウトは1000件・合計2GBまでです。100MB超のファイルとGoogleドキュメント等は書き出し対象外です。",
     "チェックアウト中は、他の人は編集・置き換えできません（プレビューとダウンロードはできます）。",
     "チェックアウト中は、名前変更・移動・ゴミ箱への移動は本人も含めできません。",
     "チェックアウト中はDrive側でも対象ファイル（フォルダの場合は配下の全ファイル）が読み取り専用になります。Google DriveやDrive for Desktopから直接編集することもできません。",
     "読み取り専用は、チェックイン・キャンセル・強制解除・7日の自動解除で解けます。",
     "ただし編集権限を持つ人はDrive側で読み取り専用を外すことができ、ゴミ箱への移動は読み取り専用でも止められません。",
     "ロックは7日で自動解除されます。管理者はいつでも強制解除できます。",
     "Drive側が先に変わっていた場合は差分を適用せず、上書きするか確認します。",
   ],null],
   ["トラブル対応",[
     "編集ページを閉じてしまった場合は、ファイル一覧の「編集を再開」から続きを開くか、「チェックイン」で解除できます。",
     "Drive側で読み取り専用が外されていた場合や、対象（フォルダの場合は配下のファイル）がDrive側でゴミ箱へ移動された場合は、管理者の強制解除と同じ扱いになります。フォルダの場合は配下の1件でも該当したら全体を解除します。ロックが解け、監視は終了しますが、端末のファイルは残ります。",
     "本人の反映保存で一時的に読み取り専用を解除している間は、この判定の対象になりません。",
     "本人がチェックインせずに解除された場合（管理者の強制解除、Drive側で読み取り専用が外された、Drive側でゴミ箱へ移動された、7日の自動解除）は、理由と対象・時刻を本人へDMで知らせ、編集ページにも理由が表示されます。この通知はDMリマインドの設定に関わらず送ります。",
     "解除されても端末のファイルはそのまま残ります。ファイルから差し替えれば変更を適用できます。",
     "先に別の編集を適用している人がいる場合、その人の編集は消えてしまうため、変更した人がいないか事前に確認してください。",
   ],null],
  ],
  en:[
   ["Overview",[
     "Files in the shared drive set for this server.",
     "No Google login is needed; opening from the Discord Activity authenticates you automatically.",
     "Only server members can operate on files.",
     "Where no drive is set, the Files button is disabled.",
   ],null],
   ["Basic Operations: Browsing Files",[
     "Click a row to open a folder or preview a file.",
     "The breadcrumb above takes you back.",
     "Images, PDFs, text, audio, video, Word, Excel, PowerPoint and Google documents preview inside this page (up to 100MB).",
     "Office files open in a simplified view first and switch to the real layout once Drive has converted them to PDF.",
     "Text files can be edited there and saved back to Drive.",
     "Executable files only download.",
   ],"files-browse"],
   ["Basic Operations: Organizing Files",[
     "New Folder creates a folder.",
     "Upload adds several files at once and Upload Folder adds a whole folder tree, merging into a same-name folder where one exists, empty folders included.",
     "Files are sent straight from your device to Drive, so large files work too.",
     "Dragging files or folders onto this page also adds them to the folder you have open.",
     "Several files send in parallel, up to four at a time.",
     "The progress panel shows the overall count, total size, speed and time left plus each file. A failed file stays listed with its reason while the rest continue.",
     "Each file's Rename / Move / Replace / Move to Trash organizes it.",
     "Delete moves to trash as in Google Drive, never permanently.",
     "Reload refreshes the list.",
   ],"files-organize"],
   ["Advanced: Checking Out and Editing",[
     "Check Out and Edit (Check Out Folder for a folder) moves to the edit page in the same screen.",
     "In the Discord Activity, select the downloaded file by following the steps on the edit page; that file is then watched, and every save reflects automatically. Watching covers only the file selected on that device.",
     "When the edit page is opened in a browser, choose where to save the file there, open it with the app associated with its extension and save, and the change reflects back to Drive automatically while that page stays open.",
     "Checking out a folder writes the whole tree out together and reflects changes, new files and new subfolders.",
     "Whatever the file size, each save sends only the changed parts; when most of the file changed, the whole file is sent.",
     "Finish with Finish (Check In) and confirm in the dialog to return to the original folder. The temporary copy is deleted.",
     "Cancel (Stop Editing) returns to the original folder the same way, without sending unreflected changes.",
   ],null],
   ["Limits and Cautions",[
     "Previews are up to 100MB. Files over 100MB cannot be opened here.",
     "Checking out a folder reflects only changes, new files and new subfolders. Deletions are not reflected.",
     "Checking out a folder covers up to 1000 files / 2GB total. Files over 100MB and Google documents are not written out.",
     "While checked out, other people cannot edit or replace it (preview and download still work).",
     "While checked out, rename, move and trash are blocked for everyone, including the owner.",
     "While checked out, the file (for a folder, every file under it) is also made read-only in Drive itself, so it cannot be edited directly in Google Drive or Drive for Desktop either.",
     "The read-only restriction lifts on check-in, cancel, force-release and the 7-day auto-release.",
     "Note that anyone with editor rights can remove the read-only restriction in Drive, and trashing is not blocked by it.",
     "Locks auto-release after 7 days, and an admin can force-release at any time.",
     "If the Drive file changed first, the difference is not applied and you are asked whether to overwrite.",
   ],null],
   ["Troubleshooting",[
     "If you closed the edit page, resume from the file list or check in there.",
     "If the read-only restriction is found removed in Drive, or the target (for a folder, a file under it) is found moved to Drive's trash, it is treated exactly like an admin force-release. For a folder, even one file under it affected releases the whole lock; watching stops and the file on that device stays.",
     "The temporary lift during the owner's own reflected saves does not trigger this.",
     "Whenever a checkout ends without the owner checking in (admin force-release, the read-only restriction removed in Drive, the target moved to Drive's trash, or the 7-day auto-release), the owner is told the reason, target and time by DM and on the edit page. This notice is sent regardless of the DM reminder setting.",
     "The file on that device stays as-is. You can apply your changes by replacing it from that file.",
     "If someone else has already applied a different edit, their edit will be lost, so please check beforehand whether anyone has made changes.",
   ],null],
  ],
 },
};
function helpSentences(text){
  if(LANG==='ja')
    return text.split(/(?<=。)/).map(s=>s.trim()).filter(Boolean);
  return text.replace(/e\.g\./g,'e.g\u0001')
    .split(/(?<=\.)\s+/).map(s=>s.replace(/e\.g\u0001/g,'e.g.').trim())
    .filter(Boolean);
}
function openHelp(page){
  const h=PAGE_HELP[page]; if(!h) return;
  const t=T[LANG];
  const label={board:t.board,waiting:t.waiting,timeline:t.timeline,work:t.work,
    people:t.people,decisions:t.decisions,files:t.filesScope,
    admin:t.adminScope}[page];
  const build=encodeURIComponent(window.PROJECT_TRACKER_BUILD||'');
  const structured=HELP_STRUCTURED[page]&&HELP_STRUCTURED[page][LANG];
  if(structured){
    const sections=structured.map(([heading,points,gif])=>{
      // Operation sections are procedures: numbered steps, the
      // edit page's form. Overview / limits / troubleshooting
      // stay bullets, one point per line.
      const steps=/^(基本操作|応用機能|Basic Operations|Advanced)/.test(heading);
      const tag=steps?'ol':'ul';
      return `<section class="help-item"><h3>${esc(heading)}</h3>`
      +`<${tag} class="help-points${steps?' help-steps':''}">${points.map(pt=>
        `<li>${esc(pt)}</li>`).join('')}</${tag}>`
      +(gif?`<img class="help-gif" loading="lazy" src="help/${LANG}/${gif}.gif?v=${build}" alt="${esc(heading)}">`:'')
      +'</section>';}).join('');
    openModal(`<div class="detail-head"><h2>${esc(label)} — ${t.help}</h2></div>`
      +sections
      +`<div class="tform-actions"><button type="button" onclick="closeDetail()">${t.close}</button></div>`);
    return;
  }
  const items=h.items.map(([gif,ja,en])=>{
    const text=LANG==='ja'?ja:en;
    const cut=text.indexOf(LANG==='ja'?'：':':');
    const title=cut>0?text.slice(0,cut):text;
    const rest=cut>0?text.slice(cut+1):'';
    const sents=helpSentences(rest);
    const bullets=sents.slice(0,1)
      .map(s=>`<li>${esc(s)}</li>`).join('');
    const more=sents.slice(1);
    return `<section class="help-item"><h3>${esc(title)}</h3>`
      +`<ul class="help-points">${bullets}</ul>`
      +(more.length?`<details class="help-details"><summary>${esc(t.more)}</summary><ul class="help-points">${more.map(s=>`<li>${esc(s)}</li>`).join('')}</ul></details>`:'')
      +`<img class="help-gif" loading="lazy" src="help/${LANG}/${gif}.gif?v=${build}" alt="${esc(title)}"></section>`;
  }).join('');
  const introSents=helpSentences(h[LANG].body);
  const intro=introSents.slice(0,1)
    .map(s=>`<li>${esc(s)}</li>`).join('')
    +(introSents.length>1
      ?`</ul><details class="help-details"><summary>${esc(t.more)}</summary><ul class="help-points">${introSents.slice(1).map(s=>`<li>${esc(s)}</li>`).join('')}</ul></details><ul class="help-points help-intro">`:'');
  openModal(`<div class="detail-head"><h2>${esc(label)} — ${t.help}</h2></div>
    <section class="help-item help-overview"><h3>${esc(t.helpOverview)}</h3>
    <ul class="help-points help-intro">${intro}</ul></section>
    <h3 class="help-section-head">${esc(t.helpBasic)}</h3>
    ${items}
    <div class="tform-actions"><button type="button" onclick="closeDetail()">${t.close}</button></div>`);
}
async function closeDetail(force){
  if(!force&&!await confirmDiscard()) return;
  MODAL_BASELINE=null;
  closeModal();
  if(OPEN_TICKET){OPEN_TICKET=null;OPEN_COMMENT=null;setHash();}
  if(LAST_FOCUS&&LAST_FOCUS.focus)LAST_FOCUS.focus({preventScroll:true});
}
// Copying inside the Discord Activity frame (2026-12-29 user
// report: the copy button did nothing): the async clipboard API
// is denied there, and the old fallback appended its textarea to
// <body> -- outside the modal <dialog>, whose top layer makes
// everything behind it unfocusable, so execCommand('copy')
// silently failed while the button still said "copied". The
// fallback now lives inside the open dialog, success is checked,
// and if copying is impossible the link is shown selected for
// manual copying instead of pretending it worked.
// The topmost open dialog owns the top layer; copy helpers
// must live inside it. The external-link fallback is
// #confirmDlg, not #detail, so appending to #detail/body put
// the textarea behind the modal and copy silently failed
// (2026-12-30 user report: copy button did nothing).
function topDialog(){
  const open=document.querySelectorAll('dialog[open]');
  return open.length?open[open.length-1]:null;
}
async function copyText(text,btn){
  let ok=false;
  try{await navigator.clipboard.writeText(text);ok=true;}
  catch(e){
    const host=topDialog()||document.body;
    // Reuse the fallback dialog's own field when it already
    // holds this link: selecting it and copying is the path
    // that works inside the modal.
    const field=host.querySelector
      ?host.querySelector('input.confirm-field'):null;
    if(field&&field.value===text){
      field.focus();field.select();
      field.setSelectionRange(0,text.length);
      try{ok=document.execCommand('copy');}catch(_){ok=false;}
    }else{
      const ta=document.createElement('textarea');ta.value=text;
      ta.setAttribute('readonly','');
      ta.style.cssText='position:fixed;top:0;left:0;opacity:0';
      host.appendChild(ta);ta.focus();ta.select();
      ta.setSelectionRange(0,text.length);
      try{ok=document.execCommand('copy');}catch(_){ok=false;}
      ta.remove();
    }
    if(ok&&btn&&btn.focus)btn.focus({preventScroll:true});
  }
  if(btn){
    const old=btn.textContent;
    btn.textContent=ok?T[LANG].copied:T[LANG].copyFailed;
    setTimeout(()=>{btn.textContent=old;},ok?1600:4000);
  }
  if(!ok) showCopyFallback(text);
  return ok;
}
function showCopyFallback(text){
  const host=topDialog()||document.body;
  const field=host.querySelector
    ?host.querySelector('input.confirm-field'):null;
  if(field&&field.value===text){
    field.focus();field.select();
    field.setSelectionRange(0,text.length);
    return;
  }
  let box=host.querySelector('.copy-fallback');
  if(!box){
    box=document.createElement('p');box.className='copy-fallback';
    box.innerHTML=`<label>${esc(T[LANG].copyFailed)}<input readonly></label>`;
    host.appendChild(box);
  }
  const input=box.querySelector('input');
  input.value=text;input.focus();input.select();
}
// The shareable link is the public page, never the Activity frame
// URL (discordsays.com, useless outside Discord): inside Discord
// build the GitHub Pages URL with this circle attached.
const pageUrl=()=>IN_DISCORD
  ?((DATA&&DATA.frontend_url)||PT_CONFIG.frontendUrl
    ||'https://example.github.io/project-tracker/')
    +'?circle='
    +encodeURIComponent(CIRCLE||'')+hashFor()
  :location.href.split('#')[0]+hashFor();
// Share links are the public page with a signed destination
// token, not a raw discord.com/activities link: clicking an
// activities link while the Activity is already open only
// focuses the existing frame (no interaction, no new
// custom_id), so the open screen never moved to the ticket
// (2026-12-30 user report). The public page records the
// signed click, redirects into Discord, and the focused
// screen navigates itself; a fresh launch still lands on
// the ticket through the redirect's custom_id. Falls back
// to the plain page URL when the token cannot be issued.
async function shareTicketLink(btn,commentNum){
  if(OPEN_TICKET&&CIRCLE){
    try{
      const dest='ticket:'+OPEN_TICKET
        +(commentNum?':comment:'+commentNum:'');
      const data=await apiPost(
        '/launch-destination/link-token',{dest});
      if(data&&data.token){
        const base=pageUrl().split('#')[0];
        const sep=base.includes('?')?'&':'?';
        copyText(base+sep+'lt='+encodeURIComponent(data.token)
          +hashFor(),btn);
        return;
      }
    }catch(e){console.error('link token failed',e);}
  }
  copyText(pageUrl(),btn);
}
function copyTicketLink(btn){shareTicketLink(btn);}
// Clicking a comment number points the address bar at that comment
// and copies the link.
function commentLink(n,btn){
  OPEN_COMMENT=n; setHash();
  shareTicketLink(btn,n);
  const el=document.getElementById('comment-'+n);
  if(el){el.scrollIntoView({behavior:'smooth',block:'center'});flash(el);}
}
const commentDate=v=>v?new Date(v).toLocaleString(LANG==='ja'?'ja-JP':'en-GB',
  {year:'numeric',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):'';
let COMMENTS=[];
function renderComments(data){
  const box=$('#commentList'); if(!box) return;
  const list=(data&&data.comments)||[];
  COMMENTS=list;
  // Editing is the author's own; deleting is the author's or an
  // admin's (2026-12-29). The API enforces the same rule.
  const mine=c=>canEdit()&&meId()&&String(c.author_id||'')===meId();
  box.innerHTML=(data&&!data.linked&&!data.local?`<p class="muted">${T[LANG].commentsUnlinked}</p>`:'')
    +(list.length?list.map(c=>`<article class="comment" id="comment-${c.number}">
        <p class="comment-head"><button type="button" class="comment-num" onclick="commentLink(${c.number},this)" data-tip="${T[LANG].shareLink||T[LANG].copyLink}">#${c.number}</button>
        <span class="comment-author">${esc(c.author_name||'')}</span>
        <span class="muted">${esc(commentDate(c.created_at))}</span>
        ${mine(c)?`<button type="button" class="btn-small" onclick="editComment(${c.number})">${T[LANG].editComment}</button>`:''}
        ${(mine(c)||(canEdit()&&isAdmin()))?`<button type="button" class="btn-small danger" onclick="deleteComment(${c.number})">${T[LANG].deleteComment}</button>`:''}</p>
        <div class="comment-body md">${discordMarkdown(c.text)}</div>
        ${(c.attachments&&c.attachments.length)?`<ul class="comment-attachments">${c.attachments.map(a=>`<li><button type="button" class="btn-small" data-id="${a.id}" data-name="${esc(a.name)}" data-size="${esc(a.size||'')}" onclick="openCommentAttachment(this)">${esc(a.name)}</button> <span class="muted">${esc(fmtSize(a.size))}</span> <button type="button" class="btn-small" onclick="downloadCommentAttachment(${a.id})">${T[LANG].downloadFile}</button>${(canEdit()&&DATA.files&&DATA.files.enabled&&DATA.files.configured)?` <button type="button" class="btn-small" onclick="saveAttachmentToDrive(${a.id})">${T[LANG].saveToDrive}</button>`:''}${mine(c)?` <label class="btn-small" style="cursor:pointer">${T[LANG].replaceFile}<input type="file" hidden onchange="replaceCommentAttachment(${a.id},this)"></label>`:''}${(mine(c)||(canEdit()&&isAdmin()))?` <button type="button" class="btn-small danger" data-name="${esc(a.name)}" onclick="deleteCommentAttachment(${a.id},this)">${T[LANG].deleteComment}</button>`:''}</li>`).join('')}</ul>`:''}</article>`).join('')
      :`<p class="muted">${T[LANG].noComments}</p>`);
  if(OPEN_COMMENT){
    const el=document.getElementById('comment-'+OPEN_COMMENT);
    if(el){el.scrollIntoView({block:'center'});flash(el);}
  }
}
async function loadComments(id){
  try{
    const circle=CIRCLE;
    const res=await fetch(API_BASE+'/api/tickets/'+id+'/comments?circle='
      +encodeURIComponent(circle),{credentials:'include'});
    if(!res.ok) throw new Error(res.status);
    if(OPEN_TICKET===id) renderComments(await res.json());
  }catch(e){
    const box=$('#commentList');
    if(box&&OPEN_TICKET===id) box.innerHTML=`<p class="muted">${T[LANG].failed}: ${esc(e.message)}</p>`;
  }
}
// fmtSize lives in files.js (one global scope across the plain
// scripts: redeclaring it here made files.js fail to parse, so
// pickDriveFolder and the whole file tab silently did nothing
// -- 2026-12-30 user report on Save to Drive).
// Comment attachments accumulate across picks (2026-12-30
// user report: choosing a second file replaced the first,
// because a file input holds only its latest selection).
// The chosen files live here; the input is cleared after
// each pick so the same file can be picked again too.
let COMMENT_ATTACH_FILES=[];
const ATTACH_MAX_FILES=10, ATTACH_MAX_BYTES=1024*1024*1024;
function addCommentFiles(input){
  const picked=[...(input.files||[])];
  input.value='';
  const out=$('#commentResult');
  for(const file of picked){
    if(COMMENT_ATTACH_FILES.length>=ATTACH_MAX_FILES
       ||file.size>ATTACH_MAX_BYTES){
      if(out)out.textContent=T[LANG].attachTooLarge;
      continue;
    }
    COMMENT_ATTACH_FILES.push(file);
  }
  renderCommentAttachList();
}
function removeCommentFile(i){
  COMMENT_ATTACH_FILES.splice(i,1);
  renderCommentAttachList();
}
function renderCommentAttachList(){
  const list=$('#commentAttachList');
  if(!list) return;
  list.innerHTML=COMMENT_ATTACH_FILES.map((f,i)=>
    `<li>${esc(f.name)} <span class="muted">${esc(fmtSize(f.size))}</span> <button type="button" class="btn-small" onclick="removeCommentFile(${i})">${T[LANG].attachRemove}</button></li>`).join('');
}
// Chunked upload (4MB raw chunks): a Nitro-size (1GB) file is
// many small requests, never one giant base64 body.
async function uploadCommentAttachment(ticketId,file,onProgress){
  const sess=await apiPost('/api/tickets/'+ticketId
    +'/comments/attachments/upload',
    {name:file.name,size:file.size});
  const chunk=sess.chunk_size||4*1024*1024;
  let offset=0;
  while(offset<file.size){
    const end=Math.min(offset+chunk,file.size);
    const res=await fetch(API_BASE+'/api/tickets/'+ticketId
      +'/comments/attachments/upload-chunk?circle='
      +encodeURIComponent(CIRCLE)+'&upload_id='
      +encodeURIComponent(sess.upload_id)+'&offset='+offset,
      {method:'POST',credentials:'include',
       headers:{'Content-Type':'application/octet-stream'},
       body:file.slice(offset,end)});
    const data=await res.json().catch(()=>({}));
    if(!res.ok) throw new Error(data.detail||data.error||res.status);
    offset=(typeof data.received==='number')?data.received:end;
    if(onProgress) onProgress(offset,file.size);
  }
  await apiPost('/api/tickets/'+ticketId
    +'/comments/attachments/upload-finish',
    {upload_id:sess.upload_id});
  return sess.upload_id;
}
async function replaceCommentAttachment(aid,input){
  const file=input.files&&input.files[0]; input.value='';
  if(!file) return;
  if(file.size>ATTACH_MAX_BYTES){
    showMessage(T[LANG].attachTooLarge);return;}
  try{
    const uploadId=await uploadCommentAttachment(OPEN_TICKET,file);
    const data=await apiPost('/api/tickets/'+OPEN_TICKET
      +'/comments/attachments/'+aid+'/replace',
      {attachment_upload:uploadId});
    renderComments(data);
  }catch(e){showMessage(T[LANG].failed+': '+e.message);}
}
async function deleteCommentAttachment(aid,btn){
  if(!await showConfirm(T[LANG].confirmDeleteAttachment,
                         T[LANG].deleteComment,true)) return;
  try{
    const data=await apiPost('/api/tickets/'+OPEN_TICKET
      +'/comments/attachments/'+aid+'/delete',{confirm:true});
    renderComments(data);
  }catch(e){showMessage(T[LANG].failed+': '+e.message);}
}
async function saveAttachmentToDrive(aid){
  const t=T[LANG];
  try{
    const dest=await pickDriveFolder({title:t.saveToDrive,
      startPath:[]});
    if(!dest) return;
    await apiPost('/api/tickets/'+OPEN_TICKET
      +'/comments/attachments/'+aid+'/save-to-drive',
      {parent_id:dest.id});
    FILES_DATA=null;
    await showMessage(t.savedToDrive+'（'+dest.name+'）');
  }catch(e){showMessage(t.failed+': '+e.message);}
}
async function downloadCommentAttachment(aid){
  try{
    const data=await apiPost('/api/tickets/'+OPEN_TICKET
      +'/comments/attachments/'+aid+'/link',{});
    if(await openExternal(data.url))
      await showMessage(T[LANG].downloadStarted);
  }catch(e){showMessage(T[LANG].failed+': '+e.message);}
}
async function postComment(id,f){
  const out=$('#commentResult');
  const text=f.text.value.trim();
  const chosen=COMMENT_ATTACH_FILES.slice();
  if(!text&&!chosen.length){
    if(out)out.textContent=T[LANG].requiredMissing;return;}
  if(chosen.length>ATTACH_MAX_FILES
     ||chosen.some(x=>x.size>ATTACH_MAX_BYTES)){
    if(out)out.textContent=T[LANG].attachTooLarge;return;}
  try{
    const uploads=[];
    for(let i=0;i<chosen.length;i++){
      const file=chosen[i];
      uploads.push(await uploadCommentAttachment(id,file,
        (sent,total)=>{
          if(out)out.textContent=T[LANG].attachUploading
            .replace('%s',(i+1)+'/'+chosen.length+' '
              +fmtSize(sent)+' / '+fmtSize(total));
        }));
    }
    const data=await apiPost('/api/tickets/'+id+'/comments',
      {text,attachment_uploads:uploads});
    COMMENT_ATTACH_FILES=[]; renderCommentAttachList();
    f.reset(); if(MODAL_BASELINE)MODAL_BASELINE.set(f.text,''); renderComments(data);
    const list=data.comments||[];
    if(list.length){
      const el=document.getElementById('comment-'+list[list.length-1].number);
      if(el) el.scrollIntoView({behavior:'smooth',block:'center'});
    }
    reloadData();
  }catch(e){if(out)out.textContent=T[LANG].failed+': '+e.message;}
}
function editComment(n){
  const c=COMMENTS.find(x=>x.number===n); if(!c) return;
  const el=document.getElementById('comment-'+n); if(!el) return;
  const body=el.querySelector('.comment-body'); if(!body) return;
  body.innerHTML=`<form class="comment-edit-form" novalidate>
    <textarea rows="3" maxlength="4000" required>${esc(c.text)}</textarea>
    <div class="tform-actions">
      <button type="button" onclick="loadComments(OPEN_TICKET)">${T[LANG].cancelEdit}</button>
      <button type="submit" class="primary">${T[LANG].saveComment}</button></div>
    <p class="muted comment-edit-result"></p></form>`;
  const f=body.querySelector('form');
  f.querySelector('textarea').focus();
  f.onsubmit=async ev=>{
    ev.preventDefault();
    const text=f.querySelector('textarea').value.trim();
    const out=f.querySelector('.comment-edit-result');
    if(!text){out.textContent=T[LANG].requiredMissing;return;}
    try{
      const data=await apiPost('/api/tickets/'+OPEN_TICKET
        +'/comments/update',{comment_id:c.id,text});
      renderComments(data);
    }catch(e){out.textContent=T[LANG].failed+': '+e.message;}
  };
}
async function deleteComment(n){
  const c=COMMENTS.find(x=>x.number===n); if(!c) return;
  if(!await showConfirm(T[LANG].confirmDeleteComment,
                         T[LANG].deleteComment,true)) return;
  try{
    const data=await apiPost('/api/tickets/'+OPEN_TICKET
      +'/comments/delete',{comment_id:c.id,confirm:true});
    renderComments(data);
  }catch(e){showMessage(T[LANG].failed+': '+e.message);}
}
let _savingTicket=false;
async function saveTicket(id,f){
  if(_savingTicket) return; // double submit would create twice
  const out0=$('#formResult');
  if(!validateRequired(f)){
    if(out0)out0.textContent=T[LANG].requiredMissing;return;
  }
  const startEl=f.querySelector('input[name="start_date"]');
  const endEl=f.querySelector('input[name="end_date"]');
  if(startEl&&endEl&&startEl.value&&endEl.value&&endEl.value<startEl.value){
    markInvalid(endEl,true); // no shake: shake is for unfilled required fields only
    endEl.focus({preventScroll:false});
    if(out0)out0.textContent=T[LANG].dateOrder;return;
  }
  const fd=new FormData(f);
  const payload={title:fd.get('title'),status:fd.get('status'),
    start_date:fd.get('start_date')||null,end_date:fd.get('end_date')||null,
    description:fd.get('description')||'',
    parent_id:fd.get('parent_id')?Number(fd.get('parent_id')):null,
    project_id:fd.get('project_id')||null,
    section_id:fd.get('section_id')?Number(fd.get('section_id')):null,
    main_assignee_id:fd.get('main_assignee')||null,
    sub_assignee_ids:[...new Set(fd.getAll('sub_assignees').filter(Boolean))].filter(id=>id!==fd.get('main_assignee'))};
  if(f.dataset.waiting) payload.waiting_id=Number(f.dataset.waiting);
  const out=$('#formResult');
  _savingTicket=true;
  try{
    if(id==null) await apiPost('/api/tickets',payload);
    else await apiPost('/api/tickets/'+id+'/update',payload);
    closeDetail(true);await reloadData();
  }catch(e){if(out)out.textContent=T[LANG].failed+': '+e.message;}
  finally{_savingTicket=false;}
}
async function deleteTicket(id){
  if(!await showConfirm(bnderOn()?T[LANG].confirmDelete:T[LANG].confirmDeletePlain,T[LANG].del,true)) return;
  try{
    await apiPost('/api/tickets/'+id+'/delete',{confirm:true});
    closeDetail(true);await reloadData();
  }catch(e){showMessage(T[LANG].failed+': '+e.message);}
}
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDetail();});

// Discord login: API identifies the visitor from the session cookie.
