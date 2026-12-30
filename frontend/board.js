// Board / timeline / work list rendering, filters, dialogs, API.
const num=t=>t&&t.bnder_task_id?'#'+t.bnder_task_id+' ':'';
const titleOf=t=>num(t)+t.title;
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
// Discord Markdown rendering for descriptions and comments
// (2026-12-28 user instruction: interpret the text as Discord
// Markdown). Everything is HTML-escaped first; only the markup
// built here is emitted, links are http/https only. Mentions
// show names, not raw IDs: <@user> the member's name, <@&role>
// the role's name (DATA.mention_names from the backend).
function discordMarkdown(src){
  const names=(typeof DATA!=='undefined'&&DATA&&DATA.mention_names)||{};
  const users=names.users||{}, roles=names.roles||{};
  const forums={};
  ((typeof DATA!=='undefined'&&DATA&&DATA.discussion_forums)||[])
    .forEach(f=>{forums[f.id]=f.name;});
  const stash=[];
  const keep=html=>'\u0001'+(stash.push(html)-1)+'\u0002';
  let text=String(src??'').replace(/\r\n?/g,'\n');
  // Fenced code blocks first: no formatting inside.
  text=text.replace(/```[^\n`]*\n?([\s\S]*?)(?:```|$)/g,
    (m,code)=>'\n'+keep('<pre class="md-code"><code>'
      +esc(code.replace(/\n$/,''))+'</code></pre>')+'\n');
  const inline=s=>{
    s=esc(s);
    // Inline code, mentions, custom emoji, masked links are
    // stashed so emphasis rules cannot reach inside them.
    s=s.replace(/`([^`\n]+)`/g,(m,c)=>keep('<code>'+c+'</code>'));
    s=s.replace(/&lt;@&amp;(\d+)&gt;/g,(m,id)=>roles[id]
      ?keep('<span class="mention">@'+esc(roles[id])+'</span>'):m);
    s=s.replace(/&lt;@!?(\d+)&gt;/g,(m,id)=>users[id]
      ?keep('<span class="mention">@'+esc(users[id])+'</span>'):m);
    s=s.replace(/&lt;#(\d+)&gt;/g,(m,id)=>forums[id]
      ?keep('<span class="mention">#'+esc(forums[id])+'</span>'):m);
    s=s.replace(/&lt;a?:([A-Za-z0-9_]+):\d+&gt;/g,
      (m,n)=>keep('<span class="md-emoji">:'+esc(n)+':</span>'));
    s=s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
      (m,label,url)=>keep('<a href="'+url+'" target="_blank"'
        +' rel="noopener noreferrer">'+label+'</a>'));
    s=s.replace(/\|\|([\s\S]+?)\|\|/g,
      '<span class="md-spoiler" tabindex="0">$1</span>');
    s=s.replace(/\*\*\*([^*]+)\*\*\*/g,'<strong><em>$1</em></strong>');
    s=s.replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>');
    s=s.replace(/__([^_]+)__/g,'<u>$1</u>');
    s=s.replace(/~~([^~]+)~~/g,'<s>$1</s>');
    s=s.replace(/\*([^*\n]+)\*/g,'<em>$1</em>');
    s=s.replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,!?]|$)/g,'$1<em>$2</em>');
    s=s.replace(/(https?:\/\/[^\s<]+)/g,
      '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
    return s;
  };
  const out=[];
  let list=null; // 'ul' | 'ol' while inside a list
  const closeList=()=>{if(list){out.push('</'+list+'>');list=null;}};
  for(const line of text.split('\n')){
    const stashOnly=line.match(/^\u0001(\d+)\u0002$/);
    if(stashOnly){closeList();out.push(line);continue;}
    let m;
    if((m=line.match(/^(#{1,3})\s+(.*)$/))){
      closeList();
      out.push('<div class="md-h'+m[1].length+'">'+inline(m[2])+'</div>');
    }else if((m=line.match(/^-#\s+(.*)$/))){
      closeList();
      out.push('<div class="md-subtext">'+inline(m[1])+'</div>');
    }else if((m=line.match(/^>\s?(.*)$/))){
      closeList();
      out.push('<blockquote class="md-quote">'+inline(m[1])+'</blockquote>');
    }else if((m=line.match(/^\s*[-*]\s+(.*)$/))){
      if(list!=='ul'){closeList();out.push('<ul class="md-list">');list='ul';}
      out.push('<li>'+inline(m[1])+'</li>');
    }else if((m=line.match(/^\s*\d+[.)]\s+(.*)$/))){
      if(list!=='ol'){closeList();out.push('<ol class="md-list">');list='ol';}
      out.push('<li>'+inline(m[1])+'</li>');
    }else if(line.trim()===''){
      closeList();
    }else{
      closeList();
      out.push('<div class="md-line">'+inline(line)+'</div>');
    }
  }
  closeList();
  return out.join('')
    .replace(/\u0001(\d+)\u0002/g,(m,i)=>stash[Number(i)]||'');
}
// Explanations live in tooltips, not as always-visible text.
// One tooltip style everywhere (2026-12-28 user instruction):
// a single fixed bubble, so it is never clipped by the popup
// frame and never looks different from place to place. Hover or
// focus shows it; tapping a ? pins it, tapping again hides it.
const tip=text=>`<button type="button" class="tip" data-tip="${esc(text)}" aria-label="${esc(text)}" onclick="toggleTip(event,this)">?</button>`;
// Always-visible help is one short action-first sentence; the
// long explanation (limits, exceptions) folds into <details>
// (In-App Help Unslop Rules, docs/help-writing-rules.md).
// Inside the fold, one point per line: lines starting "1. "
// render as numbered steps (the edit page's form), the rest
// as bullets -- never one dense paragraph.
function detailHtml(detail){
  const lines=String(detail).split('\n').map(s=>s.trim()).filter(Boolean);
  let html='',i=0;
  while(i<lines.length){
    const steps=/^\d+\.\s/.test(lines[i]);
    const group=[];
    while(i<lines.length&&/^\d+\.\s/.test(lines[i])===steps)
      group.push(lines[i++].replace(/^\d+\.\s/,''));
    const tag=steps?'ol':'ul';
    html+=`<${tag} class="help-points${steps?' help-steps':''}">`
      +group.map(s=>`<li>${esc(s)}</li>`).join('')+`</${tag}>`;
  }
  return html;
}
const noteHtml=(short,detail)=>`<p class="muted help-note">${esc(short)}</p>`
  +(detail&&detail!==short
    ?`<details class="help-details"><summary>${esc(T[LANG].more)}</summary>${detailHtml(detail)}</details>`:'');
let TIP_EL=null, TIP_FOR=null, TIP_PINNED=false;
function showTip(el){
  const text=el&&el.dataset?el.dataset.tip:'';
  if(!text) return;
  if(!TIP_EL){
    TIP_EL=document.createElement('div');
    TIP_EL.id='tipBubble'; TIP_EL.setAttribute('role','tooltip');
  }
  TIP_EL.textContent=text;
  // Inside the dialog when the trigger is, so it sits in the
  // popup's top layer; fixed positioning escapes its clipping.
  (el.closest('dialog')||document.body).appendChild(TIP_EL);
  TIP_FOR=el;
  TIP_EL.classList.add('on');
  const r=el.getBoundingClientRect(), bw=TIP_EL.offsetWidth, bh=TIP_EL.offsetHeight;
  const left=Math.max(8,Math.min(r.left+r.width/2-bw/2,innerWidth-bw-8));
  let top=r.top-bh-8;
  if(top<8) top=r.bottom+8;
  TIP_EL.style.left=left+'px'; TIP_EL.style.top=top+'px';
}
function hideTip(){
  if(TIP_EL) TIP_EL.classList.remove('on');
  TIP_FOR=null; TIP_PINNED=false;
}
function toggleTip(ev,el){
  ev.preventDefault(); ev.stopPropagation();
  if(TIP_FOR===el&&TIP_PINNED){hideTip();return;}
  showTip(el); TIP_PINNED=true;
}
document.addEventListener('mouseover',ev=>{
  const el=ev.target.closest?ev.target.closest('[data-tip]'):null;
  if(el&&el!==TIP_FOR&&!TIP_PINNED) showTip(el);
});
document.addEventListener('mouseout',ev=>{
  const el=ev.target.closest?ev.target.closest('[data-tip]'):null;
  if(el&&el===TIP_FOR&&!TIP_PINNED) hideTip();
});
document.addEventListener('focusin',ev=>{
  const el=ev.target.closest?ev.target.closest('[data-tip]'):null;
  if(el&&!TIP_PINNED) showTip(el);
});
document.addEventListener('focusout',()=>{if(!TIP_PINNED)hideTip();});
document.addEventListener('click',ev=>{
  if(!ev.target.closest||!ev.target.closest('.tip')) hideTip();
});
addEventListener('scroll',()=>hideTip(),true);
addEventListener('resize',()=>hideTip());
const today=()=>new Date().toLocaleDateString('sv-SE');
const daysBetween=(a,b)=>Math.round((new Date(b)-new Date(a))/864e5);
const personLink=(name,id)=>`<button class="linklike" onclick="event.stopPropagation();goMember(this.dataset.name,this.dataset.id)" data-name="${esc(name)}" data-id="${esc(id||'')}">${esc(name)}</button>`;
// Pending assignees are marked with the plain words 担当依頼中, nothing mechanical.
// 主担当/副担当 are app-only (Bnder free plan cannot hold multiple
// assignees); shown plainly as 主担当 X / 副担当 Y, Z.
const people=t=>{
  if(!t.assignees.length)
    return `<button class="linklike muted" onclick="event.stopPropagation();setFilter('unassigned');goPage('board')">${T[LANG].unassigned}</button>`;
  const one=a=>personLink(a.member,a.discord_id)
    +(a.pending&&!NO_WAITING?` <span class="muted">(${T[LANG].waiting})</span>`:'');
  const main=t.assignees.filter(a=>(a.role||'main')==='main');
  const subs=t.assignees.filter(a=>a.role==='sub');
  const parts=[];
  if(main.length) parts.push(`${T[LANG].mainAssignee} `+main.map(one).join(', '));
  if(subs.length) parts.push(`${T[LANG].subAssignees.split('（')[0].split(' (')[0]} `+subs.map(one).join(', '));
  return parts.join(' / ');
};
// A person is their Discord user ID. Name matching is only a fallback
// for roster entries that have no ID yet (never for the logged-in user).
const isPerson=(a,id,name)=>id?String(a.discord_id||'')===String(id):(!a.discord_id&&a.member===name);
const ticketFor=(t,id,name)=>t.assignees.some(a=>isPerson(a,id,name));
const agreedFor=(t,id,name)=>t.assignees.some(a=>isPerson(a,id,name)&&!a.pending);
const pendingFor=(t,id,name)=>t.assignees.some(a=>isPerson(a,id,name)&&a.pending);
const dateLabel=t=>{
  if(!t.end_date) return `<span class="muted">${T[LANG].unknown}</span>`;
  const late=t.end_date<today()&&t.status!=='done';
  return `${esc(t.start_date||'')}〜<span class="${late?'overdue':''}">${esc(t.end_date)}</span>`;
};
const member=()=>MEMBER;
// The person, not the account: logging in with a linked
// subaccount is logging in as its main account.
const meId=()=>(AUTH&&AUTH.authenticated&&(AUTH.person_id||AUTH.discord_id))?String(AUTH.person_id||AUTH.discord_id):'';
const meName=()=>(AUTH&&(AUTH.member_name||(AUTH.user&&(AUTH.user.global_name||AUTH.user.username))))||'';
const statusLabel=s=>({todo:T[LANG].stTodo,open:T[LANG].stTodo,
  in_progress:T[LANG].stDoing,done:T[LANG].stDone}[s]||s||'');

// Parent/child is app-only (Bnder gates it behind premium).
// Indexes rebuilt whenever DATA is replaced: with ~1000 tickets
// the old find/filter-per-card rendering was O(n^2).
let _idxFor=null,_byId=new Map(),_childCount=new Map(),_children=new Map();
function ticketIndex(){
  if(_idxFor===DATA) return;
  _idxFor=DATA; _byId=new Map(); _childCount=new Map(); _children=new Map();
  for(const t of DATA.tickets||[]){
    _byId.set(t.id,t);
    if(t.parent_id){
      if(!_children.has(t.parent_id)) _children.set(t.parent_id,[]);
      _children.get(t.parent_id).push(t);
      if(t.status!=='done')
        _childCount.set(t.parent_id,(_childCount.get(t.parent_id)||0)+1);
    }
  }
}
const ticketById=id=>{ticketIndex();return _byId.get(id);};
const childrenOf=id=>{ticketIndex();
  return (_children.get(id)||[]).filter(t=>t.status!=='done');};
function depthOf(t){let d=0,cur=t,seen=new Set();
  while(cur&&cur.parent_id&&!seen.has(cur.id)){seen.add(cur.id);cur=ticketById(cur.parent_id);if(cur)d++;}
  return d;}
function isDescendant(id,ancestorId){let cur=ticketById(id),seen=new Set();
  while(cur&&cur.parent_id&&!seen.has(cur.id)){seen.add(cur.id);
    if(cur.parent_id===ancestorId)return true;cur=ticketById(cur.parent_id);}
  return false;}
// Tree order within a list: children follow their parent when both
// are present; the rest keep their original order.
function treeOrder(list){
  const ids=new Set(list.map(t=>t.id)), out=[], placed=new Set();
  const kids=new Map();
  for(const t of list){
    if(t.parent_id&&ids.has(t.parent_id)){
      if(!kids.has(t.parent_id)) kids.set(t.parent_id,[]);
      kids.get(t.parent_id).push(t);
    }
  }
  const place=t=>{if(placed.has(t.id))return;placed.add(t.id);out.push(t);
    (kids.get(t.id)||[]).forEach(place);};
  list.filter(t=>!t.parent_id||!ids.has(t.parent_id)).forEach(place);
  list.forEach(place);
  return out;
}
const parentLabel=t=>{const par=t.parent_id?ticketById(t.parent_id):null;
  return par?`<span class="muted">↳ ${T[LANG].childOf}: <button class="linklike" onclick="event.stopPropagation();openDetail(${par.id})">${esc(titleOf(par))}</button></span>`:'';};
const childrenLabel=t=>{ticketIndex();const n=_childCount.get(t.id)||0;
  return n?`<span class="muted">${T[LANG].children} ${n}${T[LANG].items}</span>`:'';};
// Drag a task onto another task to make it that task's child.
let DRAG_ID=null;
function dragStart(ev,id){DRAG_ID=id;ev.dataTransfer.effectAllowed='move';
  try{ev.dataTransfer.setData('text/plain',String(id));}catch(e){}}
function dragOver(ev){ev.preventDefault();ev.dataTransfer.dropEffect='move';
  ev.currentTarget.classList.add('drop-target');}
function dragLeave(ev){if(ev.relatedTarget&&ev.currentTarget.contains(ev.relatedTarget))return;
  ev.currentTarget.classList.remove('drop-target','drop-target-branch','drop-before','drop-after');}
async function dropOn(ev,targetId){
  ev.preventDefault();ev.currentTarget.classList.remove('drop-target');
  const id=DRAG_ID||Number(ev.dataTransfer.getData('text/plain'));DRAG_ID=null;
  if(!id||id===targetId)return;
  if(!canEdit()){showMessage(T[LANG].loginToEdit);return;}
  if(isDescendant(targetId,id)){showMessage(T[LANG].cycle);return;}
  try{await apiPost('/api/tickets/'+id+'/update',{parent_id:targetId});
    await reloadData();}
  catch(e){showMessage(T[LANG].failed+': '+e.message);}
}
// Board columns are statuses (未着手 / 進行中 / 完了), nothing
// else: overdue and no-due-date are a different axis (dates), so
// they show as card tags and filter chips, never as columns --
// an overdue todo is still a todo. Dropping a card on a column
// sets that status (reflected to Bnder like a popup save).
// Dropping on a card still makes it that card's child (dropOn
// stops propagation, so the column never sees that drop).
async function setTicketStatus(id,status){
  if(!canEdit()){showMessage(T[LANG].loginToEdit);return;}
  const before=ticketById(id);
  const prev=before?(before.status==='open'?'todo':before.status):null;
  try{await apiPost('/api/tickets/'+id+'/update',{status});
    await reloadData();
    // The card's 完了 button changes state in one press with no
    // confirmation; offer an immediate undo (2026-12-29 review).
    if(status==='done'&&prev&&prev!=='done')
      showUndoToast(id,prev,before?titleOf(before):'');}
  catch(e){showMessage(T[LANG].failed+': '+e.message);}
}
let _undoTimer=null;
function showUndoToast(id,prev,title){
  const t=T[LANG];
  document.querySelector('.undo-toast')?.remove();
  const box=document.createElement('div');
  box.className='undo-toast'; box.setAttribute('role','status');
  box.innerHTML=`<span>${esc(t.markedDone.replace('%s',title))}</span>`
    +`<button type="button">${esc(t.undo)}</button>`;
  box.querySelector('button').onclick=async()=>{
    box.remove();
    try{await apiPost('/api/tickets/'+id+'/update',{status:prev});
      await reloadData();}
    catch(e){showMessage(T[LANG].failed+': '+e.message);}};
  document.body.appendChild(box);
  clearTimeout(_undoTimer);
  _undoTimer=setTimeout(()=>box.remove(),8000);
}
async function dropOnColumn(ev,key){
  ev.preventDefault();ev.currentTarget.classList.remove('drop-target');
  const id=DRAG_ID||Number(ev.dataTransfer.getData('text/plain'));DRAG_ID=null;
  if(!id) return;
  const t=ticketById(id);
  if(!t) return;
  const cur=t.status==='open'?'todo':t.status;
  if(cur!==key) await setTicketStatus(id,key);
}
const dragAttrs=id=>canEdit()
  ? ` draggable="true" ondragstart="dragStart(event,${id})" ondragover="dragOver(event)" ondragleave="dragLeave(event)" ondrop="dropOn(event,${id})"`
  : '';

// Next tasks: agreed assignments only, overdue first, then by due
// date, no-date last. A rule anyone can explain; no hidden score.
function nextTasks(id,name){
  return DATA.tickets.filter(t=>t.status!=='done'&&agreedFor(t,id,name))
    .sort((a,b)=>(a.end_date||'9999')<(b.end_date||'9999')?-1:1).slice(0,3);
}
function nextTags(t){
  const tags=[];
  if(t.end_date&&t.end_date<today()) tags.push(['red',`${T[LANG].overdue} ${daysBetween(t.end_date,today())}${LANG==='ja'?'日':'d'}`]);
  else if(t.end_date&&daysBetween(today(),t.end_date)<=7) tags.push(['',`${T[LANG].dueSoon} ${esc(t.end_date)}`]);
  if(!t.end_date) tags.push(['',T[LANG].unknown]);
  return tags;
}
const periodState=t=>{
  if(t.status==='done') return 'done';
  if(!t.end_date) return 'nodate';
  if(t.end_date<today()) return 'overdue';
  if(t.start_date&&t.start_date>today()) return 'later';
  return 'now';
};
function passesFilter(t){
  switch(FILTER){
    case 'overdue': return periodState(t)==='overdue';
    case 'now': return periodState(t)==='now';
    case 'unassigned': return !t.assignees.length;
    case 'nodate': return !t.end_date;
    case 'soon': return t.end_date&&t.end_date>=today()&&daysBetween(today(),t.end_date)<=7;
    default: return true;
  }
}
// Section filter: narrow to that section's work (team and
// My Work alike).
// The classification lives on the ticket itself (section_id, set
// in the ticket popup), never on its assignees: a person who
// belongs to several sections (music and script, say) must not
// pull their script work into the music view. A child ticket
// with no section of its own follows its parent's. Org-only
// sections (in_task_filter false: a Blender parent grouping
// モデリング/アニメーション, an advisors subsection) have no
// work of their own, so they get no filter chip and cannot
// classify a ticket; the work sections show plain, no tree marks.
const taskSections=()=>orderedSections()
  .filter(sec=>sec.in_task_filter!==false);
const mySectionIds=()=>{
  const me=(DATA.member_roster||[]).find(e=>meId()&&String(e.discord_id||'')===meId());
  return me?(me.section_ids||[]):[];
};
function ticketSectionId(t){
  const seen=new Set();
  let cur=t;
  while(cur&&!seen.has(cur.id)){
    if(cur.section_id) return Number(cur.section_id);
    seen.add(cur.id);
    cur=cur.parent_id?ticketById(cur.parent_id):null;
  }
  return null;
}
function passesSection(t){
  if(!SECTION_FILTER) return true;
  const taskIds=new Set(taskSections().map(sec=>sec.id));
  const wanted=(SECTION_FILTER==='mine'?mySectionIds()
    :[Number(SECTION_FILTER)]).filter(id=>taskIds.has(id));
  if(!wanted.length) return false;
  const sid=ticketSectionId(t);
  return sid!==null&&wanted.includes(sid);
}
// Project filter (team and My Work alike): narrow to one
// project's tickets. The project/section dropdowns sit beside
// the board (and on the timeline / work list, which share the
// same filter row); the すべて / 遅れあり status chips carry
// neither project nor section names.
function passesProject(t){
  if(!PROJECT_FILTER) return true;
  const known=new Set((DATA.projects||[]).map(p=>p.id));
  if(PROJECT_FILTER==='__none__') return !known.has(t.project_id);
  return t.project_id===PROJECT_FILTER;
}
// Member filter: a dropdown beside the project/section ones,
// holding the same MEMBER/MEMBER_ID state a member-name click
// sets -- clicking a name only sets that dropdown, it does not
// navigate or raise a separate filter banner (2026-12-28 user
// instruction). Options are the roster plus anyone assigned (or
// asked) who is not on it, so a clicked name always has an entry
// to show as selected. A person is their Discord ID; name-only
// entries (no ID yet) stay separate, matching isPerson.
const passesMember=t=>!MEMBER&&!MEMBER_ID||ticketFor(t,MEMBER_ID,MEMBER);
const visibleTickets=()=>DATA.tickets.filter(t=>{
  // My Work ignores the member filter (no such control there;
  // a member chosen on the team side must not silently narrow
  // your own work).
  if(SCOPE==='mine') return !!meId()&&ticketFor(t,meId(),meName())&&passesFilter(t)&&passesSection(t)&&passesProject(t);
  return passesMember(t)&&passesFilter(t)&&passesSection(t)&&passesProject(t);
});
function memberFilterOptions(){
  const seen=new Set(), out=[];
  const bots=new Set((DATA.bot_member_ids||[]).map(String));
  const add=(name,id)=>{
    name=String(name||'').trim(); id=String(id||'');
    if(!name&&!id) return;
    if(id&&bots.has(id)) return;
    const value=id?'id:'+id:'name:'+name;
    if(seen.has(value)) return;
    seen.add(value); out.push({name:name||id,id,value});
  };
  for(const e of DATA.member_roster||[]) add(e.name,e.discord_id);
  for(const t of DATA.tickets) for(const a of t.assignees) add(a.member,a.discord_id);
  for(const w of DATA.waiting||[])
    if(w.member&&!w.member.includes(' / ')) add(w.member,w.discord_id);
  add(MEMBER,MEMBER_ID);
  return out;
}
const memberFilterValue=()=>MEMBER_ID?'id:'+MEMBER_ID:(MEMBER?'name:'+MEMBER:'');
function setFilter(f){FILTER=f;render();}
function setSectionFilter(f){SECTION_FILTER=f;render();}
function setProjectFilter(f){PROJECT_FILTER=f;render();}
function setMemberFilter(value){
  const opt=memberFilterOptions().find(o=>o.value===value);
  MEMBER=opt?opt.name:''; MEMBER_ID=opt?opt.id:'';
  render();
}
// フィルタをクリア: every filter at once -- period chips,
// project, section and member dropdowns.
function clearFilters(){
  FILTER='all'; PROJECT_FILTER=''; SECTION_FILTER='';
  MEMBER=''; MEMBER_ID='';
  render();
}
function flash(el){if(!el)return;el.scrollIntoView({behavior:'smooth',block:'center'});el.classList.remove('flash');void el.offsetWidth;el.classList.add('flash');}
let NAV_STACK=[], NAV_APPLYING=false;
function pushNav(){
  if(NAV_APPLYING) return;
  const cur={scope:SCOPE,page:PAGE,ticket:OPEN_TICKET,comment:OPEN_COMMENT};
  const last=NAV_STACK[NAV_STACK.length-1];
  if(last&&JSON.stringify(last)===JSON.stringify(cur)) return;
  NAV_STACK.push(cur); if(NAV_STACK.length>50) NAV_STACK.shift();
  updateNavBtns();
}

// Server invite link in the header (right of Reload): a
// read-only field plus a copy button. The link itself comes
// from the dashboard payload (bot-created, 7-day expiry,
// refreshed server-side; or an admin's manual fallback).
// Hidden entirely when the server has no invite link.
function renderInvite(){
  const box=document.querySelector('#inviteBox');
  if(!box) return;
  const url=(typeof DATA!=='undefined'&&DATA&&DATA.invite_url)||'';
  if(!url){box.innerHTML='';return;}
  const t=T[LANG];
  const cur=box.querySelector('input');
  if(cur&&cur.value===url&&box.dataset.lang===LANG) return;
  box.dataset.lang=LANG;
  box.innerHTML=`<span class="invite-box"><label for="inviteUrl">${esc(t.inviteLink)}</label>`
    +`<input id="inviteUrl" type="text" readonly value="${esc(url)}" onclick="this.select()">`
    +`<button type="button" class="headbtn" id="inviteCopyBtn" onclick="copyInvite()">${esc(t.copyLink)}</button></span>`;
}
async function copyInvite(){
  const input=document.querySelector('#inviteUrl');
  const btn=document.querySelector('#inviteCopyBtn');
  if(!input||!btn) return;
  const t=T[LANG];
  let ok=false;
  try{await navigator.clipboard.writeText(input.value);ok=true;}
  catch(e){
    input.focus();input.select();
    try{ok=document.execCommand('copy');}catch(_){}
  }
  btn.textContent=ok?t.copied:t.copyFailed;
  setTimeout(()=>{btn.textContent=t.copyLink;},2000);
}
function updateNavBtns(){
  const b=document.querySelector('#backBtn');
  if(b){b.disabled=!NAV_STACK.length;
    b.textContent=LANG==='ja'?'← 戻る':'← Back';}
  const r=document.querySelector('#reloadBtn');
  if(r) r.textContent=LANG==='ja'?'↻ 再読み込み':'↻ Reload';
  renderInvite();
}
function goBack(){
  const prev=NAV_STACK.pop(); updateNavBtns();
  if(!prev) return;
  NAV_APPLYING=true;
  SCOPE=prev.scope; PAGE=prev.page; OPEN_TICKET=null; OPEN_COMMENT=null;
  closeModal(); setHash(); render(); window.scrollTo(0,0);
  if(prev.ticket) openDetail(prev.ticket,prev.comment);
  NAV_APPLYING=false; updateNavBtns();
}
async function reloadApp(){
  // New build available? Full reload picks it up through the
  // version.json loader. Otherwise refresh data (and re-auth in
  // Discord if the session is missing) without leaving the page.
  try{
    const r=await fetch('version.json',{cache:'no-store'});
    const d=r.ok?await r.json():null;
    if(d&&d.version&&window.PROJECT_TRACKER_BUILD
       &&String(d.version)!==String(window.PROJECT_TRACKER_BUILD)){
      location.reload(); return;
    }
  }catch(e){}
  await reloadData();
  if(IN_DISCORD&&(!(AUTH&&AUTH.authenticated)
     ||AUTH.roles_missing||AUTH.admin_info_missing))
    await retryActivityAuth();
  backgroundRefresh(true);
}
function goPage(p){pushNav();PAGE=p;OPEN_TICKET=null;OPEN_COMMENT=null;closeModal();setHash();render();window.scrollTo(0,0);}
function goScope(scope){
  pushNav();
  SCOPE=scope; OPEN_TICKET=null; OPEN_COMMENT=null; closeModal();
  if(scope==='mine'&&!MINE_PAGES.includes(PAGE)) PAGE='board';
  if(scope==='files'||scope==='admin') PAGE='board';
  setHash(); render(); window.scrollTo(0,0);
}
function goMember(name,id){MEMBER=name;MEMBER_ID=id||'';render();}
function goMemberBoard(name,id){pushNav();MEMBER=name;MEMBER_ID=id||'';SCOPE='team';PAGE='board';OPEN_TICKET=null;OPEN_COMMENT=null;closeModal();setHash();render();window.scrollTo(0,0);}
function clearMember(){MEMBER='';MEMBER_ID='';render();}
function goProject(pid){pushNav();PAGE='work';OPEN_TICKET=null;OPEN_COMMENT=null;closeModal();setHash();
  if(SCOPE==='team'&&!visibleTickets().some(x=>x.project_id===pid)){FILTER='all';MEMBER='';MEMBER_ID='';}
  render();flash(document.getElementById('project-'+pid));}
function ticketRow(t){
  const proj=DATA.projects.find(p=>p.id===t.project_id);
  const depth=depthOf(t);
  return `<div class="row" id="ticket-${t.id}" style="margin-left:${depth*22}px"${dragAttrs(t.id)}><div><div class="t">${depth?'↳ ':''}<button class="linklike" onclick="openDetail(${t.id})">${esc(titleOf(t))}</button> ${childrenLabel(t)}</div>
    <div class="meta">${[proj?`<button class="linklike" onclick="goProject('${esc(proj.id)}')">${esc(proj.name)}</button>`:'',
      esc([t.area||'',t.deliverable||''].filter(Boolean).join(' / ')),
      people(t),parentLabel(t)].filter(Boolean).join(' ・ ')}</div></div>
    <div class="right">${dateLabel(t)}<br><span class="muted">${esc(statusLabel(t.status))}</span></div></div>`;
}
// Render caps: 1000 tickets must not become 1000 DOM cards on
// first paint. Each column/list shows the first chunk (overdue
// first on the board) and a button for the rest; filters narrow
// further. Counts in headings stay the real totals.
const RENDER_CHUNK=60;
let BOARD_SHOWN={},WORK_SHOWN=RENDER_CHUNK,TL_SHOWN=200;
function showMoreBoard(key){BOARD_SHOWN[key]=(BOARD_SHOWN[key]||RENDER_CHUNK)+RENDER_CHUNK;render();}
function showMoreWork(){WORK_SHOWN+=RENDER_CHUNK*2;render();}
function showMoreTimeline(){TL_SHOWN+=200;render();}
const moreBtn=(shown,total,onclick)=>shown<total
  ?`<button type="button" class="btn-small" onclick="${onclick}">${T[LANG].showMore.replace('%s',total-shown)}</button>`:'';
function board(list){
  // Status columns only. Within a column, overdue first, then by
  // due date, no-date last (children still follow their parent
  // when both are in the column).
  const cols=[['todo',T[LANG].stTodo],['in_progress',T[LANG].stDoing],['done',T[LANG].stDone]];
  const statusOf=t=>t.status==='open'?'todo':t.status;
  return `<div class="board-scroll"><div class="board">`+cols.map(([key,label])=>{
    const cards=treeOrder(list.filter(t=>statusOf(t)===key).slice()
      .sort((a,b)=>{
        const ao=a.end_date&&a.end_date<today()?0:1;
        const bo=b.end_date&&b.end_date<today()?0:1;
        if(ao!==bo) return ao-bo;
        return (a.end_date||'9999')<(b.end_date||'9999')?-1:1;
      }));
    const shown=BOARD_SHOWN[key]||RENDER_CHUNK;
    return `<div class="col"${canEdit()?` ondragover="dragOver(event)" ondragleave="dragLeave(event)" ondrop="dropOnColumn(event,'${key}')"` :''}><h4>${label} <span class="n">${cards.length}</span></h4>`+
      cards.slice(0,shown).map(t=>{const depth=depthOf(t);
        const tags=key==='done'?[]:nextTags(t);
        // Card button is complete only; other status changes
        // happen in the ticket popup (or by dragging columns).
        const actions=key==='done'?''
          : editBtn(`<button type="button" class="btn-small" onclick="event.stopPropagation();setTicketStatus(${t.id},'done')">${T[LANG].complete}</button>`);
        return `<div class="kcard" role="button" tabindex="0" onclick="openDetail(${t.id})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openDetail(${t.id})}" style="margin-left:${depth*14}px"${dragAttrs(t.id)}><span class="t">${depth?'↳ ':''}${esc(titleOf(t))}</span>
        <span class="meta">${people(t)}${childrenLabel(t)?' ・ '+childrenLabel(t):''}</span>
        ${parentLabel(t)?`<span class="meta">${parentLabel(t)}</span>`:''}
        <span class="meta">${dateLabel(t)}${tags.length?' '+tags.map(([cls,label])=>`<span class="tag ${cls}">${esc(label)}</span>`).join(''):''}</span>
        ${actions}</div>`;}).join('')
      +moreBtn(shown,cards.length,`showMoreBoard('${key}')`)+'</div>';
  }).join('')+'</div></div>';
}
// Assignment Pending: its own page, same level as the board.
// Enumeration only: title and who it is with. Every row has a
// タスクを引き受ける button first (2026-12-28 user instruction):
// it opens the ticket creation form with the clicker already
// set as main assignee, linked to the item so the item
// completes itself when the ticket is created. The 完了 button
// after it clears items too small for a ticket.
function waitingItems(mode){
  if(NO_WAITING) return [];
  return mode==='mine'
    ? (DATA.waiting||[]).filter(w=>meId()&&String(w.discord_id||'')===meId())
    : (DATA.waiting||[]).filter(w=>!MEMBER&&!MEMBER_ID
        ||(MEMBER_ID&&String(w.discord_id||'')===String(MEMBER_ID))
        ||(MEMBER&&(w.member||'').includes(MEMBER)));
}
function pageWaiting(){
  const t=T[LANG];
  const waiting=waitingItems(SCOPE);
  return `${loginBanner()}
  <section class="card" id="waiting"><h2>${t.waiting} <span class="n">${waiting.length}</span> ${helpBtn('waiting')}</h2>
    ${waiting.length?`<table class="waiting-table"><thead><tr>
        <th>${t.title}</th><th>${t.askedOf}</th><th>${t.actions}</th></tr></thead><tbody>`
      +waiting.map(w=>`<tr><td class="waiting-title">${esc(w.title)}</td>
        <td class="waiting-who">${esc(w.member||'')}${w.last_reminded_at?`<div class="muted">${t.lastReminded} ${esc(new Date(w.last_reminded_at*1000).toLocaleDateString(LANG==='en'?'en-US':'ja-JP',{month:'numeric',day:'numeric'}))}</div>`:''}</td>
        <td><div class="waiting-actions">
          ${editBtn(`<button type="button" onclick="openNew(${w.id},this.dataset.title,true)" data-title="${esc(w.title)}">${t.takeTask}</button>`)}
          ${editBtn(`<button type="button" onclick="completeWaiting(${w.id})">${t.complete}</button>`)}
          ${editBtn(w.discord_id
            ?`<button type="button" onclick="remindWaiting(${w.id})">${t.remindDm}</button>`
            :`<button type="button" disabled data-tip="${esc(t.remindDmNoId)}" onclick="toggleTip(event,this)">${t.remindDm}</button>`)}
        </div></td></tr>`).join('')+'</tbody></table>'
      :`<p class="muted">${t.none}</p>`}
  </section>`;
}
async function completeWaiting(id){
  if(!canEdit()){showMessage(T[LANG].loginToEdit);return;}
  try{await apiPost('/api/waiting/'+id+'/complete',{});await reloadData();}
  catch(e){showMessage(T[LANG].failed+': '+e.message);}
}
// Manual DM reminder for one assignment-pending item: Bnder has
// no ticket for it, so Task Manager cannot remind about it. The
// server enforces the per-server switch and a 1-day guard.
async function remindWaiting(id){
  const t=T[LANG];
  if(!canEdit()){showMessage(t.loginToEdit);return;}
  try{
    await apiPost('/api/waiting/'+id+'/remind',{});
    showMessage(t.remindedDm);
    await reloadData();
  }catch(e){await showMessage(t.failed+': '+e.message);}
}
// Workload count icons, each in its bar segment's colour:
// ticket = assigned, circled ! = overdue, circled ? = no due
// date, document = assignment pending.
const LOAD_ICONS={
 assigned:'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 8a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-2a2 2 0 0 0 0-4Z"/><path d="M13 6v2M13 11v2M13 16v2"/></svg>',
 late:'<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.5"/></svg>',
 nodate:'<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.2 9.2a2.9 2.9 0 0 1 5.6 1c0 1.9-2.8 2.4-2.8 4.3M12 17.5v.5"/></svg>',
 pending:'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h8l4 4v14H6Z"/><path d="M14 3v4h4M9 12h6M9 16h6"/></svg>'};
const loadCount=(kind,count,label)=>
  `<span class="load-count load-count-${kind}" role="img" aria-label="${esc(label)}：${count}" title="${esc(label)}：${count}">${LOAD_ICONS[kind]}<span class="load-num">${count}</span></span>`;
function workload(){
  // Assigned (agreed) and assignment-pending are separate numbers, so
  // "N assigned, M of them overdue, and K more being asked of them"
  // is visible at a glance. Pending includes pending assignments and
  // assignment-pending items addressed to that person. No-due-date
  // tickets are counted on both sides: a pending assignment with no
  // deadline is still a ticket with no deadline (a member's three
  // were invisible while nodate only counted agreed assignments).
  // Overdue stays agreed-only -- an unagreed ask is not their delay.
  const t=T[LANG], rows=new Map();
  const entry=(key,name,id)=>{if(!rows.has(key))rows.set(key,{name,id,assigned:0,late:0,nodate:0,pending:0,nodatePending:0});return rows.get(key);};
  for(const x of DATA.tickets.filter(v=>v.status!=='done')){
    if(!x.assignees.length){
      const e=entry('unassigned',t.unassigned,''); e.assigned++;
      if(periodState(x)==='overdue') e.late++;
      if(!x.end_date) e.nodate++;
      continue;
    }
    for(const a of x.assignees){
      if(a.discord_id&&(DATA.bot_member_ids||[]).map(String).includes(String(a.discord_id))) continue;
      const e=entry(a.discord_id?String(a.discord_id):'name:'+a.member,a.member,a.discord_id||'');
      if(a.pending&&!NO_WAITING){e.pending++; if(!x.end_date) e.nodatePending++;}
      else {e.assigned++; if(periodState(x)==='overdue') e.late++; if(!x.end_date) e.nodate++;}
    }
  }
  const rosterName=id=>{const e=(DATA.member_roster||[]).find(x=>String(x.discord_id||'')===String(id));return e?e.name:'';};
  for(const w of NO_WAITING?[]:(DATA.waiting||[])){
    if(w.discord_id) entry(String(w.discord_id),w.member||rosterName(w.discord_id),String(w.discord_id)).pending++;
    else if(w.member&&!w.member.includes(' / ')) entry('name:'+w.member,w.member,'').pending++;
  }
  const list=[...rows.values()].filter(e=>e.assigned||e.pending)
    .sort((a,b)=>((a.name===t.unassigned)-(b.name===t.unassigned))
      ||(b.assigned+b.pending)-(a.assigned+a.pending)||b.late-a.late);
  if(!list.length) return `<p class="muted">${t.none}</p>`;
  const max=Math.max(...list.map(e=>e.assigned+e.pending),1);
  return list.map(e=>{
    const nameHtml=e.name===t.unassigned
      ? `<button class="linklike muted" onclick="clearMember();setFilter('unassigned');goPage('board')">${esc(e.name)}</button>`
      : personLink(e.name||e.id,e.id);
    // Icon counts sit between the name and the bar, each in its
    // segment's colour, in a fixed-width column so the bar always
    // starts at the same place: ticket = assigned, circled ! =
    // overdue, circled ? = no due date (assigned + pending, so
    // a member's pending no-date tickets show), document =
    // assignment pending.
    const nodateTotal=e.nodate+e.nodatePending;
    const label=`${t.assigned}：${e.assigned}${t.items}　${t.overdue}：${e.late}${t.items}　${t.colNoDate}：${nodateTotal}${t.items}`
      +(NO_WAITING?'':`　${t.pendingPlus}：${e.pending}${t.items}`);
    const counts=loadCount('assigned',e.assigned,t.assigned)
      +loadCount('late',e.late,t.overdue)
      +loadCount('nodate',nodateTotal,t.colNoDate)
      +(NO_WAITING?'':loadCount('pending',e.pending,t.pendingPlus));
    const dated=Math.max(e.assigned-e.late-e.nodate,0);
    return `<div class="load-row"><div>${nameHtml}</div>
    <div class="load-counts">${counts}</div>
    <div class="load-track" tabindex="0" role="button" aria-label="${esc(label)}" data-tip="${esc(label)}" onclick="toggleTip(event,this)"><div class="load-bar" style="width:${dated/max*100}%"></div>${e.late?`<div class="load-late" style="left:${dated/max*100}%;width:${e.late/max*100}%"></div>`:''}${e.nodate?`<div class="load-nodate" style="left:${(dated+e.late)/max*100}%;width:${e.nodate/max*100}%"></div>`:''}${e.pending?`<div class="load-pending" style="left:${e.assigned/max*100}%;width:${e.pending/max*100}%"></div>`:''}</div></div>`;
  }).join('');
}
// ---- Timeline (Gantt): draggable bars, click-chosen scale ----
// Scale units (2026-12-28 user instruction): 全体 / 年 / 月 / 週 / 日,
// chosen by clicking the unit buttons, so a drag can be adjusted
// as finely as the unit allows. Dragging a bar moves the whole
// period; dragging its left / right edge changes only the start /
// end date; dragging a milestone diamond moves its date. A plain
// click still opens the ticket popup / milestone chip. Saving
// goes through the same update as the popup, Bnder included.
const TL_UNITS={day:{days:14,step:7,back:2},week:{days:56,step:28,back:7},
  month:{days:182,step:91,back:30},year:{days:365,step:182,back:60}};
// Dates as UTC day numbers, so arithmetic never crosses a
// timezone boundary. A bar's right edge is the day after the end
// date (the end date itself is inside the period).
const dnum=s=>Date.parse(s+'T00:00:00Z')/864e5;
const dstr=n=>new Date(n*864e5).toISOString().slice(0,10);
function tlWindow(list,showMilestones){
  if(TL_UNIT==='all'){
    const ns=[dnum(today())];
    for(const t of list){
      if(t.start_date) ns.push(dnum(t.start_date));
      if(t.end_date) ns.push(dnum(t.end_date)+1);
    }
    if(showMilestones) for(const m of DATA.milestones||[])
      if(m.date) ns.push(dnum(m.date));
    let lo=Math.min(...ns), hi=Math.max(...ns);
    const pad=Math.max(2,Math.round((hi-lo)*.03));
    lo-=pad; hi+=pad;
    if(hi-lo<14){const c=(lo+hi)/2;lo=Math.floor(c-7);hi=lo+14;}
    return {min:lo,days:hi-lo};
  }
  const u=TL_UNITS[TL_UNIT];
  return {min:TL_START?dnum(TL_START):dnum(today())-u.back,days:u.days};
}
function tlSetUnit(unit){
  if(unit===TL_UNIT) return;
  // Keep the date at the centre of the window in view.
  if(unit!=='all'&&TL_VIEW)
    TL_START=dstr(Math.round(TL_VIEW.min+TL_VIEW.days/2
      -TL_UNITS[unit].days/2));
  TL_UNIT=unit; TL_SCROLL_LEFT=0; render();
}
function tlShift(dir){
  if(TL_UNIT==='all'||!TL_VIEW) return;
  TL_START=dstr(TL_VIEW.min+dir*TL_UNITS[TL_UNIT].step);
  TL_SCROLL_LEFT=0; render();
}
function tlToday(){TL_START=null;TL_SCROLL_LEFT=0;render();}
// Axis ticks at the unit's grain: days, Mondays, month starts,
// or year starts when the whole span is years long.
function tlTicks(min,days){
  const out=[], max=min+days;
  const push=(n,label)=>{if(n>=min&&n<max)out.push({n,label});};
  const md=n=>dstr(n).slice(5).replace('-','/');
  if(days<=21){
    for(let n=min;n<max;n++) push(n,md(n));
  }else if(days<=130){
    // Mondays. Day number 0 (1970-01-01) was a Thursday, so
    // (n+3)%7 is the days since Monday.
    let n=min-(((min+3)%7)+7)%7;
    for(;n<max;n+=7) push(n,md(n));
  }else if(days<=800){
    const d=new Date(min*864e5); d.setUTCDate(1);
    while(d.getTime()/864e5<max){
      const n=d.getTime()/864e5;
      push(n,dstr(n).slice(0,7));
      d.setUTCMonth(d.getUTCMonth()+1);
    }
  }else{
    for(let y=new Date(min*864e5).getUTCFullYear();;y++){
      const n=Date.UTC(y,0,1)/864e5;
      if(n>=max) break;
      push(n,String(y));
    }
  }
  return out;
}
const tlBarStyle=(s,e)=>{ // s null = no start date, fade from the edge
  const l=s===null?0:(s-TL_VIEW.min)/TL_VIEW.days*100;
  const r=(e+1-TL_VIEW.min)/TL_VIEW.days*100;
  if(r<=0) return 'left:0;width:14px';
  if(l>=100) return 'left:calc(100% - 14px);width:14px';
  const cl=Math.max(0,l), cr=Math.min(100,r);
  return `left:${cl}%;width:max(${Math.max(cr-cl,0)}%,14px)`;
};
let TL_SUPPRESS=false;
function tlBarClick(ev,id){
  if(TL_SUPPRESS){TL_SUPPRESS=false;return;}
  openDetail(id);
}
function tlMsClick(ev,id){
  ev.stopPropagation();
  if(TL_SUPPRESS){TL_SUPPRESS=false;return;}
  openMilestoneEditor(id,null,null,ev);
}
// Shared pointer drag: paint(deltaDays) redraws while dragging,
// drop(deltaDays) saves on release. A press that never travels
// 4px stays a click, so the popup still opens.
function tlDrag(ev,paint,drop){
  if(!canEdit()||(ev.button!==undefined&&ev.button>0)) return;
  const el=ev.currentTarget, track=el.closest('.g-track'),
    row=el.closest('.g-row');
  if(!track||!TL_VIEW) return;
  const tw=track.getBoundingClientRect().width;
  if(!tw) return;
  ev.preventDefault();
  const x0=ev.clientX;
  let dragging=false, delta=0;
  // Keep the row's HTML5 parent-child drag out of this gesture.
  if(row) row.draggable=false;
  document.body.classList.add('tl-dragging-body');
  try{el.setPointerCapture(ev.pointerId);}catch(e){}
  const move=e2=>{
    const dx=e2.clientX-x0;
    if(!dragging&&Math.abs(dx)<4) return;
    if(!dragging){dragging=true;hideTip();el.classList.add('tl-dragging');}
    delta=Math.round(dx/tw*TL_VIEW.days);
    paint(delta);
  };
  const finish=save=>{
    removeEventListener('pointermove',move);
    removeEventListener('pointerup',up);
    removeEventListener('pointercancel',cancel);
    if(row) row.draggable=true;
    el.classList.remove('tl-dragging');
    document.body.classList.remove('tl-dragging-body');
    if(dragging){
      TL_SUPPRESS=true;
      setTimeout(()=>{TL_SUPPRESS=false;},350);
      if(save) drop(delta); else paint(0);
    }
  };
  const up=()=>finish(true), cancel=()=>finish(false);
  addEventListener('pointermove',move);
  addEventListener('pointerup',up);
  addEventListener('pointercancel',cancel);
}
function tlBarDown(ev,id){
  const t=ticketById(id);
  if(!t||!canEdit()) return;
  const edge=ev.target&&ev.target.dataset?ev.target.dataset.edge:'';
  const mode=edge||(t.start_date?'move':'end');
  const bar=ev.currentTarget, row=bar.closest('.g-row');
  const datesEl=row?row.querySelector('.g-dates'):null;
  const origStart=t.start_date?dnum(t.start_date):null,
    origEnd=dnum(t.end_date);
  let next=null;
  const paint=delta=>{
    let s=origStart, e=origEnd;
    if(mode==='move'){s+=delta;e+=delta;}
    else if(mode==='start') s=Math.min(origStart+delta,origEnd);
    else e=origStart===null?origEnd+delta
      :Math.max(origEnd+delta,origStart);
    next={s,e};
    bar.style.cssText=tlBarStyle(s,e);
    bar.classList.toggle('late',dstr(e)<today());
    if(datesEl){
      datesEl.textContent=s===null
        ?`${T[LANG].noStart} 〜${dstr(e).slice(5)}`
        :`${dstr(s).slice(5)}〜${dstr(e).slice(5)}`;
      datesEl.classList.toggle('overdue',dstr(e)<today());
    }
  };
  tlDrag(ev,paint,async()=>{
    if(!next||(next.s===origStart&&next.e===origEnd)) return;
    const payload={end_date:dstr(next.e)};
    if(next.s!==null) payload.start_date=dstr(next.s);
    if(next.s!==null) t.start_date=payload.start_date;
    t.end_date=payload.end_date;
    try{await apiPost('/api/tickets/'+id+'/update',payload);}
    catch(err){showMessage(T[LANG].failed+': '+err.message);}
    await reloadData();
  });
}
function tlMsDown(ev,id){
  ev.stopPropagation();
  const m=(DATA.milestones||[]).find(x=>x.id===id);
  if(!m||!canEdit()) return;
  const orig=dnum(m.date);
  let next=orig;
  const row=ev.currentTarget.closest('.g-row');
  const paint=delta=>{
    next=orig+delta;
    const p=Math.max(0,Math.min(100,
      (next-TL_VIEW.min)/TL_VIEW.days*100));
    if(row) row.querySelectorAll(`[data-ms="${id}"]`)
      .forEach(el=>{el.style.left=p+'%';});
    const guide=document.querySelector(`[data-guide="${id}"]`);
    if(guide) guide.style.left='calc(var(--g-name) + var(--g-gap)'
      +' + (100% - var(--g-name) - var(--g-dates)'
      +` - 2*var(--g-gap))*${p/100})`;
    const chip=row?row.querySelector(`.g-ms-chip[data-ms="${id}"]`):null;
    if(chip){
      chip.classList.toggle('flip',p>68);
      chip.textContent=`${dstr(next).slice(5).replace('-','/')} ${m.name}`;
    }
  };
  tlDrag(ev,paint,async()=>{
    if(next===orig) return;
    m.date=dstr(next);
    try{await apiPost('/api/milestones/'+id,
      {name:m.name,date:m.date,project_id:m.project_id});}
    catch(err){showMessage(T[LANG].failed+': '+err.message);}
    await reloadData();
  });
}
// Horizontal scrolling: the chart canvas is wider than the
// viewport (except 全体, which fits the whole span), so it
// scrolls sideways with the scrollbar / trackpad / shift+wheel.
// Dragging an empty part of the chart pans that scroll position
// (mouse/pen; touch keeps the native scroll gesture). Bars,
// milestones and buttons keep their own drag/click, and a pan
// that travelled suppresses the click it ends on (e.g. adding a
// milestone on its line).
function tlScrollSave(el){TL_SCROLL_LEFT=el.scrollLeft;}
function tlPanDown(ev){
  if(ev.button!==undefined&&ev.button>0) return;
  if(ev.pointerType==='touch') return;
  if(ev.target.closest('button,a,input,select,textarea')) return;
  const sc=ev.currentTarget;
  if(sc.scrollWidth<=sc.clientWidth) return;
  const x0=ev.clientX, left0=sc.scrollLeft;
  let panning=false;
  const rows=[...sc.querySelectorAll('.g-row[draggable="true"]')];
  rows.forEach(r=>{r.draggable=false;});
  const move=e2=>{
    const dx=e2.clientX-x0;
    if(!panning&&Math.abs(dx)<4) return;
    if(!panning){panning=true;hideTip();
      sc.classList.add('tl-panning');
      document.body.classList.add('tl-dragging-body');}
    sc.scrollLeft=left0-dx;
  };
  const finish=()=>{
    removeEventListener('pointermove',move);
    removeEventListener('pointerup',finish);
    removeEventListener('pointercancel',finish);
    rows.forEach(r=>{r.draggable=true;});
    sc.classList.remove('tl-panning');
    document.body.classList.remove('tl-dragging-body');
    TL_SCROLL_LEFT=sc.scrollLeft;
    if(panning){
      TL_SUPPRESS=true;
      setTimeout(()=>{TL_SUPPRESS=false;},350);
    }
  };
  addEventListener('pointermove',move);
  addEventListener('pointerup',finish);
  addEventListener('pointercancel',finish);
}
function timeline(list,showMilestones){
  const t=T[LANG];
  const datedAll=treeOrder(list.filter(x=>x.end_date&&x.status!=='done')
    .sort((a,b)=>a.end_date<b.end_date?-1:1));
  const dated=datedAll.slice(0,TL_SHOWN);
  // No early "none" return: with no dated tickets and no
  // milestones yet, the chart (and each project's milestone
  // line, which is how the first milestone is added) must
  // still show (2026-12-28 user report).
  const view=tlWindow(list,showMilestones);
  TL_VIEW=view;
  const min=view.min, days=view.days, max=min+days;
  const posN=n=>Math.min(100,Math.max(0,(n-min)/days*100));
  const todayLine=`<div class="g-today" style="left:${posN(dnum(today()))}%"></div>`;
  const ticks=tlTicks(min,days);
  const gridLeft=p=>'calc(var(--g-name) + var(--g-gap)'
    +' + (100% - var(--g-name) - var(--g-dates)'
    +` - 2*var(--g-gap))*${p/100})`;
  const grid=ticks.map(tk=>
    `<span class="g-grid" style="left:${gridLeft(posN(tk.n))}"></span>`).join('');
  const editable=canEdit();
  const bar=x=>{
    const end=dnum(x.end_date),
      start=x.start_date?dnum(x.start_date):null;
    const late=x.end_date<today();
    const label=start===null
      ?`${t.noStart} 〜${esc(x.end_date.slice(5))}`
      :`${esc(x.start_date.slice(5))}〜${esc(x.end_date.slice(5))}`;
    const cls='g-bar'+(late?' late':'')+(start===null?' open':'')
      +(editable?' editable':'');
    const handles=editable
      ?(start===null?''
          :'<span class="g-handle g-handle-l" data-edge="start"></span>')
        +'<span class="g-handle g-handle-r" data-edge="end"></span>'
      :'';
    const depth=depthOf(x);
    return `<div class="g-row"${dragAttrs(x.id)}><div class="g-name" style="padding-left:${depth*16}px">${depth?'↳ ':''}<button class="linklike" onclick="openDetail(${x.id})">${esc(titleOf(x))}</button>${childrenLabel(x)?' '+childrenLabel(x):''}</div>
     <div class="g-track">${todayLine}<button type="button" class="${cls}" aria-label="${esc(titleOf(x))} ${label}" data-tip="${esc(titleOf(x))} ${label}" onpointerdown="tlBarDown(event,${x.id})" onclick="tlBarClick(event,${x.id})" style="${tlBarStyle(start,end)}">${handles}</button></div>
     <div class="g-dates ${late?'overdue':''}">${label}</div></div>`;
  };
  const nodate=treeOrder(list.filter(x=>!x.end_date&&x.status!=='done'));
  // Milestones, after Lychee Redmine's Gantt: one row per project,
  // its milestones side by side along the row -- filled diamonds on
  // the project's line, "date + name" labels by the diamonds, and a
  // dashed guide dropping from each diamond through the chart so
  // the buffer to each bar can be read at a glance. Clicking the
  // line opens the add chip with the clicked date filled in;
  // clicking a milestone edits its name and date, dragging the
  // diamond or its label moves the date. Both save to Bnder (see
  // milestone_create / milestone_update in the backend).
  const milestones=(showMilestones?(DATA.milestones||[]):[])
    .filter(m=>m.date&&dnum(m.date)>=min&&dnum(m.date)<max)
    .sort((a,b)=>a.date<b.date?-1:1);
  const msMark=(m,i)=>{
    const p=posN(dnum(m.date)), flip=p>68;
    const md=m.date.slice(5).replace('-','/');
    return `<button type="button" class="g-ms clickable" data-ms="${m.id}" aria-label="${esc(m.name)} ${esc(m.date)}" data-tip="${esc(m.name)} ${esc(m.date)}" onpointerdown="tlMsDown(event,${m.id})" onclick="tlMsClick(event,${m.id})" style="left:${p}%"></button>`
      +`<button type="button" class="g-ms-chip${flip?' flip':''}${i%2?' low':''}" data-ms="${m.id}" onpointerdown="tlMsDown(event,${m.id})" onclick="tlMsClick(event,${m.id})" style="left:${p}%">${esc(md)} ${esc(m.name)}</button>`;
  };
  const msRow=proj=>{
    const own=milestones.filter(m=>m.project_id===proj.id);
    return `<div class="g-row g-ms-row"><div class="g-name g-ms-name"><button class="linklike" onclick="goProject('${esc(proj.id)}')">◆ ${esc(proj.name)}</button></div>
     <div class="g-track g-ms-track" data-tip="${esc(t.addMilestone)}" onclick="milestoneLineClick(event,'${esc(proj.id)}','${dstr(min)}','${dstr(max)}')">${todayLine}<span class="g-ms-line"></span>${own.map(msMark).join('')}</div>
     <div class="g-dates">${own.map(m=>esc(m.date.slice(5))).join(' / ')}</div></div>`;
  };
  const msRows=showMilestones?(DATA.projects||[]).map(msRow).join(''):'';
  const guides=milestones.map(m=>
    `<span class="g-ms-guide" data-guide="${m.id}" style="left:${gridLeft(posN(dnum(m.date)))}"></span>`).join('');
  const unitBtn=(u,label)=>`<button type="button" class="btn-small${TL_UNIT===u?' on':''}" aria-pressed="${TL_UNIT===u}" onclick="tlSetUnit('${u}')">${label}</button>`;
  const navDis=TL_UNIT==='all'?' disabled':'';
  // Canvas wider than the viewport so the chart scrolls
  // sideways; 全体 fits the whole span, so it stays 100%.
  const tlW={all:100,year:160,month:180,week:200,day:220}[TL_UNIT];
  return `<div class="gantt"><div class="tl-head"><span class="tl-range">${dstr(min)} 〜 ${dstr(max-1)}</span>
   <span class="tl-units" role="group" aria-label="${esc(t.timeline)}">${unitBtn('all',t.tlAll)}${unitBtn('year',t.tlYear)}${unitBtn('month',t.tlMonth)}${unitBtn('week',t.tlWeek)}${unitBtn('day',t.tlDay)}</span>
   <span class="tl-nav"><button type="button" class="btn-small" onclick="tlShift(-1)"${navDis}>← ${t.prev}</button>
   <button type="button" class="btn-small" onclick="tlToday()"${navDis}>${t.backToday}</button>
   <button type="button" class="btn-small" onclick="tlShift(1)"${navDis}>${t.nextWin} →</button></span></div>
   <div class="tl-scroll" onpointerdown="tlPanDown(event)" onscroll="tlScrollSave(this)"><div class="tl-canvas" style="width:${tlW}%">
   <div class="axis"><div class="g-name"></div><div class="ticks${ticks.length>10?' ticks-dense':''}">${ticks.map(tk=>`<span style="left:${posN(tk.n)}%">${esc(tk.label)}</span>`).join('')}</div><div class="g-dates"></div></div>
   <div class="g-body">${grid}${guides}`+
   msRows+
   dated.map(bar).join('')+'</div></div></div>'
   +moreBtn(dated.length,datedAll.length,'showMoreTimeline()')
   +(nodate.length?`<h3>${t.unknown} <span class="muted">${nodate.length}${t.items}</span></h3>`
     +nodate.slice(0,RENDER_CHUNK*2).map(ticketRow).join('')
     +(nodate.length>RENDER_CHUNK*2?`<p class="muted">${t.showingOf.replace('%s',RENDER_CHUNK*2).replace('%s',nodate.length)}</p>`:''):'')
   +'</div>';
}


// ---- Required fields & confirmations (2026-12-28 instruction) ----
// Required labels carry a red *必須 mark. Trying to save with a
// required field unfilled shakes that field and turns its input
// area red instead of the browser's native bubble (forms carry
// novalidate). Deleting, and closing a popup with unsaved
// changes, ask in an in-app confirm popup.
const reqMark=()=>` <span class="req-mark">${T[LANG].requiredMark}</span>`;
function shakeField(el){
  if(!el) return;
  el.classList.remove('shake'); void el.offsetWidth;
  el.classList.add('shake');
  setTimeout(()=>el.classList.remove('shake'),600);
}
function markInvalid(el,bad){
  el.classList.toggle('field-invalid',!!bad);
  if(bad) el.setAttribute('aria-invalid','true');
  else el.removeAttribute('aria-invalid');
}
// Validate a form's [required] fields (plus any extra fields the
// caller names). Unfilled fields go red and shake; the first one
// takes focus. Returns true when everything is filled.
function validateRequired(form,extra){
  if(!form) return true;
  const fields=[...form.querySelectorAll('[required]:not([disabled])'),
    ...(extra||[])];
  const bad=[];
  for(const el of fields){
    const empty=el.type==='checkbox'?!el.checked:!String(el.value??'').trim();
    markInvalid(el,empty);
    if(empty) bad.push(el);
  }
  if(!bad.length) return true;
  bad.forEach(shakeField);
  bad[0].focus({preventScroll:false});
  return false;
}
// Clear the red mark as soon as a field is filled in.
document.addEventListener('input',ev=>{
  const el=ev.target;
  if(el.classList&&el.classList.contains('field-invalid')
     &&String(el.value??'').trim()) markInvalid(el,false);
});
document.addEventListener('change',ev=>{
  const el=ev.target;
  if(el.classList&&el.classList.contains('field-invalid')
     &&String(el.value??'').trim()) markInvalid(el,false);
});
// In-app confirm popup (a second dialog, so it can sit above the
// ticket popup). Resolves true only when the OK button is used;
// Esc, the backdrop and the cancel button all resolve false.
function showConfirm(message,okLabel,danger){
  const _panel=document.getElementById('uploadPanel');
  if(_panel)_panel.style.visibility='hidden';
  return new Promise(resolve=>{
    const d=$('#confirmDlg'), t=T[LANG];
    d.innerHTML=`<p class="confirm-msg">${esc(message)}</p>
      <div class="tform-actions">
        <button type="button" class="confirm-cancel">${t.cancel}</button>
        <button type="button" class="confirm-ok ${danger?'danger':'primary'}">${esc(okLabel||t.close)}</button>
      </div>`;
    let done=false;
    const finish=v=>{if(done)return;done=true;if(d.open)d.close();
      if(_panel)_panel.style.visibility='';
      if(!$('#detail').open)document.documentElement.classList.remove('modal-open');
      resolve(v);};
    d.querySelector('.confirm-cancel').onclick=()=>finish(false);
    d.querySelector('.confirm-ok').onclick=()=>finish(true);
    d.oncancel=ev=>{ev.preventDefault();finish(false);};
    d.onclick=ev=>{
      const r=d.getBoundingClientRect();
      if(ev.clientX<r.left||ev.clientX>r.right
         ||ev.clientY<r.top||ev.clientY>r.bottom) finish(false);
    };
    document.documentElement.classList.add('modal-open');
    d.showModal();
    d.querySelector('.confirm-cancel').focus({preventScroll:true});
  });
}
// In-app input/select popup, same dialog as showConfirm.
// window.prompt()/showMessage() are silently disabled inside the
// Discord Activity iframe (no allow-modals), so file rename /
// move / new-folder appeared to do nothing there
// (2026-12-29 user report). Never use prompt/alert for these.
// Resolves the entered string, or null when cancelled.
function showFieldDialog({message,label,value,options,okLabel}){
  return new Promise(resolve=>{
    const d=$('#confirmDlg'), t=T[LANG];
    const field=options
      ?`<select class="confirm-field">${options.map(o=>
          `<option value="${esc(o.id)}">${esc(o.name)}</option>`).join('')}</select>`
      :`<input class="confirm-field" type="text" value="${esc(value||'')}">`;
    d.innerHTML=`<form class="tform confirm-form">
      <p class="confirm-msg">${esc(message)}</p>
      <label>${esc(label)}${field}</label>
      <div class="tform-actions">
        <button type="button" class="confirm-cancel">${t.cancel}</button>
        <button type="submit" class="confirm-ok primary">${esc(okLabel||t.savePlain)}</button>
      </div></form>`;
    let done=false;
    const finish=v=>{if(done)return;done=true;if(d.open)d.close();
      if(!$('#detail').open)document.documentElement.classList.remove('modal-open');
      resolve(v);};
    d.querySelector('.confirm-cancel').onclick=()=>finish(null);
    d.querySelector('.confirm-form').onsubmit=ev=>{
      ev.preventDefault();
      finish(d.querySelector('.confirm-field').value);};
    d.oncancel=ev=>{ev.preventDefault();finish(null);};
    d.onclick=ev=>{
      const r=d.getBoundingClientRect();
      if(ev.clientX<r.left||ev.clientX>r.right
         ||ev.clientY<r.top||ev.clientY>r.bottom) finish(null);
    };
    document.documentElement.classList.add('modal-open');
    d.showModal();
    const f=d.querySelector('.confirm-field');
    f.focus({preventScroll:true});
    if(f.select)f.select();
  });
}
const showMessage=message=>showConfirm(message,T[LANG].close,false);
// Unsaved-changes tracking for the popup: snapshot every control
// when the popup opens, compare when something tries to close or
// replace it. Programmatic fills (project editor) refresh their
// own baseline entries so they do not count as user edits.
let MODAL_BASELINE=null;
const controlValue=el=>el.type==='checkbox'||el.type==='radio'
  ?String(el.checked)
  :el.type==='file'?String((el.files&&el.files[0]&&el.files[0].name)||'')
  :String(el.value??'');
const modalControls=()=>{const d=$('#detail');
  return d?[...d.querySelectorAll('input,select,textarea')]:[];};
function snapshotModal(){
  MODAL_BASELINE=new Map(modalControls().map(el=>[el,controlValue(el)]));
}
function modalDirty(){
  const d=$('#detail');
  if(!d||!d.open||!MODAL_BASELINE) return false;
  const controls=modalControls();
  if(controls.length!==MODAL_BASELINE.size) return true;
  return controls.some(el=>!MODAL_BASELINE.has(el)
    ||MODAL_BASELINE.get(el)!==controlValue(el));
}
// Ask before discarding unsaved popup edits. Resolves true when
// it is safe to close/replace the popup.
async function confirmDiscard(){
  if(!modalDirty()) return true;
  return showConfirm(T[LANG].confirmClose,T[LANG].discardClose,false);
}

// Clicking a project's milestone line: the date at the click
// position becomes the new milestone's initial date.
function milestoneLineClick(ev,projectId,min,max){
  if(TL_SUPPRESS){TL_SUPPRESS=false;return;}
  if(!canEdit()){showMessage(T[LANG].loginToEdit);return;}
  const rect=ev.currentTarget.getBoundingClientRect();
  const f=Math.min(1,Math.max(0,(ev.clientX-rect.left)/rect.width));
  const d=new Date(new Date(min).getTime()+f*(new Date(max)-new Date(min)));
  openMilestoneEditor(null,projectId,d.toLocaleDateString('sv-SE'),ev);
}
// Milestone add/edit is a small chip that pops up above the
// clicked line / diamond, not a modal popup (2026-12-28 user
// instruction). Name and date are edited and saved in the chip;
// saving writes through to Bnder as before.
let MS_CHIP=null;
function closeMilestoneChip(){
  if(MS_CHIP){MS_CHIP.remove();MS_CHIP=null;}
  document.removeEventListener('mousedown',msChipOutside,true);
  document.removeEventListener('keydown',msChipKey,true);
}
function msChipOutside(ev){
  if(MS_CHIP&&!MS_CHIP.contains(ev.target)&&MS_CHIP._requestClose) MS_CHIP._requestClose();
}
function msChipKey(ev){ if(ev.key==='Escape'&&MS_CHIP&&MS_CHIP._requestClose) MS_CHIP._requestClose(); }
function openMilestoneEditor(id,projectId,date,ev){
  const t=T[LANG];
  const m=id?(DATA.milestones||[]).find(x=>x.id===id):null;
  if(id&&!m) return;
  if(!canEdit()){showMessage(t.loginToEdit);return;}
  closeMilestoneChip(); hideTip();
  const chip=document.createElement('div');
  chip.className='ms-edit-chip';
  chip.innerHTML=`<form id="milestoneForm" novalidate>
    <div class="ms-edit-head"><span>◆ ${m?t.editMilestone:t.addMilestone}</span>
      <button type="button" class="ms-edit-close" aria-label="${esc(t.close)}">×</button></div>
    <label><span>${t.milestoneName}${reqMark()}</span><input name="name" maxlength="32" required
      value="${esc(m?m.name:'')}"></label>
    <label><span>${t.date}${reqMark()}</span><input name="date" type="date" required
      value="${esc(m?m.date:(date||today()))}"></label>
    <div class="tform-actions">
      <button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" class="ms-edit-cancel">${t.close}</button></div>
    <p id="milestoneResult" class="muted"></p>
  </form>`;
  document.body.appendChild(chip);
  MS_CHIP=chip;
  // Above the clicked point, clamped into the viewport; below it
  // only when there is no room above.
  const cx=ev?ev.clientX:innerWidth/2, cy=ev?ev.clientY:innerHeight/2;
  const w=chip.offsetWidth, h=chip.offsetHeight;
  chip.style.left=Math.max(8,Math.min(cx-w/2,innerWidth-w-8))+'px';
  chip.style.top=(cy-h-12>=8?cy-h-12:Math.min(cy+14,innerHeight-h-8))+'px';
  const chipBaseline=[...chip.querySelectorAll('input')]
    .map(el=>controlValue(el)).join('\n');
  const requestCloseChip=async()=>{
    const now=[...chip.querySelectorAll('input')]
      .map(el=>controlValue(el)).join('\n');
    if(now!==chipBaseline
       &&!await showConfirm(t.confirmClose,t.discardClose,false)) return;
    closeMilestoneChip();
  };
  chip.querySelector('.ms-edit-close').onclick=requestCloseChip;
  chip.querySelector('.ms-edit-cancel').onclick=requestCloseChip;
  chip._requestClose=requestCloseChip;
  document.addEventListener('mousedown',msChipOutside,true);
  document.addEventListener('keydown',msChipKey,true);
  const nameInput=chip.querySelector('input[name="name"]');
  if(nameInput) nameInput.focus({preventScroll:true});
  chip.querySelector('#milestoneForm').onsubmit=async e2=>{
    e2.preventDefault();
    const out=chip.querySelector('#milestoneResult'), f=e2.target;
    if(!validateRequired(f)){out.textContent=t.requiredMissing;return;}
    try{
      await apiPost(m?'/api/milestones/'+m.id:'/api/milestones',
        {name:f.name.value.trim(),date:f.date.value,
         project_id:m?m.project_id:projectId});
      closeMilestoneChip(); await reloadData();
    }catch(e){ if(out) out.textContent=t.failed+': '+e.message; }
  };
}

// ---- Popup: ticket detail / edit ----
// A modal, not a sidebar: wider, easier to read and write in.
// Only what a person needs: title, status, period, assignees,
// description, subtasks, comments. Nothing mechanical.
const canEdit=()=>!!(AUTH&&AUTH.authenticated&&AUTH.is_member_of_circle);
// Discord-backed actions stay visible when logged out, disabled, with
// a hover tooltip saying login is required (2026-12-28 instruction).
// The wrapper span carries the tooltip: a disabled button itself
// receives no mouse events.
const editBtn=html=>canEdit()?html
  :`<span class="dis-wrap" data-tip="${esc(T[LANG].loginRequired)}">${html.replace('<button','<button disabled')}</span>`;
const bnderOn=()=>!!(DATA&&DATA.bnder_configured);
const bnderTag=t=>t.bnder_task_id
  ? `<span class="muted">${T[LANG].bnderLinked}${esc(t.bnder_task_id)}</span>`
  : bnderOn()?`<span class="muted">${T[LANG].bnderUnlinked}</span>`:'';
async function apiPost(path,payload){
  const circle=CIRCLE;
  const res=await fetch(API_BASE+path+'?circle='+encodeURIComponent(circle),
    {method:'POST',credentials:'include',
     headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  const data=await res.json().catch(()=>({}));
  if(!res.ok){
    const e=new Error(data.detail||data.error||res.status);
    e.status=res.status; e.code=data.error||'';
    throw e;
  }
  return data;
}
// Dashboard fetches can finish out of order (a background
// refresh started before a save may return after it): only the
// newest fetch may replace DATA, so a stale copy never makes a
// just-saved edit look reverted.
let _dataSeq=0,_dataApplied=0;
function applyDashboard(data,seq){
  if(seq<_dataApplied) return false;
  _dataApplied=seq; DATA=data;
  if(typeof DATA.no_waiting==='boolean') NO_WAITING=DATA.no_waiting;
  // A dashboard fetched just before Activity auth landed must
  // not flip the page back to unauthenticated.
  if(DATA.auth&&(DATA.auth.authenticated||!(AUTH&&AUTH.authenticated)))
    AUTH=DATA.auth;
  renderInvite();
  return true;
}
// True while a re-render would destroy something in progress:
// typing in the page, an unsubmitted personal task, or a drag.
// (The ticket popup is a <dialog> outside #app, so rendering
// behind it never touches its inputs.)
function pageBusy(){
  const ae=document.activeElement;
  if(ae&&/^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName)
     &&ae.closest&&ae.closest('#app')) return true;
  const personal=document.querySelector('#personal input[name="task"]');
  if(personal&&personal.value) return true;
  return !!(typeof DRAG_ID!=='undefined'&&DRAG_ID)
    ||!!(typeof ORG_DRAG!=='undefined'&&ORG_DRAG);
}
async function reloadData(keepBusy){
  // Fast dashboard: DB + caches only, no Bnder/Discord fetches
  // on the server, so edits and first paint never wait on them.
  const circle=CIRCLE, seq=++_dataSeq;
  const res=await fetch(API_BASE+'/api/dashboard?fast=1&circle='+encodeURIComponent(circle),
    {credentials:'include'});
  if(res.ok) applyDashboard(await res.json(),seq);
  if(!(keepBusy&&pageBusy())) render();
  tryOpenHashTicket();
}
// Behind the first paint: Bnder pull + Discord roster/threads/
// roles refresh on the server, then swap in the fresh dashboard.
// Skips the re-render while the person is typing in the page or
// has a ticket popup open with unsaved edits; DATA still updates
// so the next render is current.
let _bgRefresh=null;
function backgroundRefresh(force){
  if(_bgRefresh) return _bgRefresh;
  _bgRefresh=(async()=>{
    try{
      await fetch(API_BASE+'/api/refresh?circle='+encodeURIComponent(CIRCLE)
        +(force?'&force=1':''),{method:'POST',credentials:'include'});
      const y=window.scrollY, seq=++_dataSeq;
      const res=await fetch(API_BASE+'/api/dashboard?fast=1&circle='
        +encodeURIComponent(CIRCLE),{credentials:'include'});
      if(res.ok) applyDashboard(await res.json(),seq);
      if(!pageBusy()){render();window.scrollTo(0,y);}
      tryOpenHashTicket();
    }catch(e){/* first paint already usable; next reload retries */}
    finally{_bgRefresh=null;}
  })();
  return _bgRefresh;
}
function rosterPeople(){
  const seen=new Set(), roster=[];
  for(const e of DATA.member_roster||[]){
    if(!e.discord_id||seen.has(String(e.discord_id))) continue;
    seen.add(String(e.discord_id)); roster.push(e);
  }
  return roster;
}
// People already chosen elsewhere (main assignee, other sub
// dropdowns) are excluded from the candidates.
function assigneeOptions(selectedIds,excludeIds){
  const excl=new Set((excludeIds||[]).map(String));
  return rosterPeople().filter(e=>!excl.has(String(e.discord_id)))
    .map(e=>`<option value="${esc(e.discord_id)}"${selectedIds.includes(String(e.discord_id))?' selected':''}>${esc(e.name)}</option>`).join('');
}
// One sub-assignee dropdown. The add button appends another one;
// each dropdown excludes everyone already selected (main + subs).
function subAssigneeRow(value,excludeIds){
  const x=T[LANG];
  return `<div class="sub-row"><select name="sub_assignees"${canEdit()?"":" disabled"}>`
    +`<option value=""${value?'':' selected'}>${x.selectPerson}</option>`
    +assigneeOptions(value?[value]:[],excludeIds)
    +`</select>`
    +editBtn(`<button type="button" class="sub-remove" data-action="remove-sub" aria-label="${esc(x.removeSubAssignee)}" title="${esc(x.removeSubAssignee)}">×</button>`)
    +'</div>';
}
function refreshSubAssignees(f){
  const main=f.querySelector('select[name="main_assignee"]');
  const mainId=main?main.value:'';
  const selects=[...f.querySelectorAll('select[name="sub_assignees"]')];
  const taken=new Set(mainId?[mainId]:[]);
  for(const sel of selects){ // clear duplicates / main conflict
    if(sel.value&&taken.has(sel.value)) sel.value='';
    if(sel.value) taken.add(sel.value);
  }
  for(const sel of selects){
    const others=[...taken].filter(id=>id!==sel.value);
    sel.innerHTML=`<option value=""${sel.value?'':' selected'}>${T[LANG].selectPerson}</option>`
      +assigneeOptions(sel.value?[sel.value]:[],others);
  }
  if(main){ // main candidates also exclude chosen subs
    const subs=[...taken].filter(id=>id!==mainId);
    main.innerHTML=`<option value=""${mainId?'':' selected'}>${T[LANG].noMain}</option>`
      +assigneeOptions(mainId?[mainId]:[],subs);
  }
  const add=f.querySelector('[data-action="add-sub"]');
  if(add) add.disabled=!rosterPeople().some(e=>!taken.has(String(e.discord_id)));
}
function bindAssigneePickers(f){
  if(!f||f.dataset.pickersBound) return;
  f.dataset.pickersBound='1';
  f.addEventListener('change',ev=>{
    if(ev.target.name==='main_assignee'||ev.target.name==='sub_assignees')
      refreshSubAssignees(f);
  });
  f.addEventListener('click',ev=>{
    const btn=ev.target.closest('[data-action]');
    if(!btn||btn.disabled) return;
    if(btn.dataset.action==='add-sub'){
      const box=f.querySelector('#subAssignees');
      if(!box) return;
      box.insertAdjacentHTML('beforeend',subAssigneeRow('',[]));
      refreshSubAssignees(f);
      const last=box.querySelector('.sub-row:last-child select');
      if(last) last.focus();
    }else if(btn.dataset.action==='remove-sub'){
      const row=btn.closest('.sub-row');
      if(row) row.remove();
      refreshSubAssignees(f);
    }
  });
  refreshSubAssignees(f);
}
function parentOptions(t){
  const cur=t&&t.parent_id?String(t.parent_id):'';
  const candidates=treeOrder(DATA.tickets.filter(x=>x.status!=='done'
    &&(!t||(x.id!==t.id&&!isDescendant(x.id,t.id)))));
  return `<option value=""${cur?'':' selected'}>${T[LANG].parentNone}</option>`
    +candidates.map(x=>`<option value="${x.id}"${String(x.id)===cur?' selected':''}>${'　'.repeat(depthOf(x))}${esc(titleOf(x))}</option>`).join('');
}
function sectionOptions(t){
  const cur=t&&t.section_id?Number(t.section_id):null;
  const secs=taskSections();
  // Keep a legacy org-only classification visible (and clearable)
  // instead of silently dropping it on save.
  if(cur&&!secs.some(sec=>sec.id===cur)){
    const legacy=(DATA.sections||[]).find(sec=>sec.id===cur);
    if(legacy) secs.push(legacy);
  }
  return `<option value=""${cur?'':' selected'}>${T[LANG].sectionUnset}</option>`
    +secs.map(sec=>`<option value="${esc(sec.id)}"${sec.id===cur?' selected':''}>${esc(sec.name)}</option>`).join('');
}
function projectOptions(t){
  const cur=t&&t.project_id?String(t.project_id):'';
  return `<option value=""${cur?'':' selected'}>${T[LANG].noProject}</option>`
    +(DATA.projects||[]).map(p=>`<option value="${esc(p.id)}"${String(p.id)===cur?' selected':''}>${esc(p.name)}</option>`).join('');
}
// Project create/edit lives inside the ticket popup (user
// instruction): a small inline editor under the project picker,
// so unsaved ticket edits are not lost by opening another modal.
// Creating/editing a project is structural (manager / server
// admin, like sections); picking an existing one is a ticket edit.
const projectManagerText=()=>AUTH&&AUTH.manager_role_configured
  ?T[LANG].projectManagerOnly:T[LANG].projectManagerOnlyServerAdmin;
const projectBtn=html=>isManager()?html
  :`<span class="dis-wrap" data-tip="${esc(canEdit()?projectManagerText():T[LANG].loginRequired)}">${html.replace('<button','<button disabled')}</span>`;
function projectField(t,dis,required){
  const x=T[LANG];
  return `<div class="sub-field"><span class="field-label">${x.project}${required?reqMark():''} ${tip(bnderOn()?x.projectNote:x.projectNotePlain)}</span>
    <select name="project_id"${dis}${required?' required':''}>${projectOptions(t)}</select>
    <div class="tform-actions">
      ${projectBtn(`<button type="button" class="btn-small" onclick="toggleProjectEditor(this,'new')">+ ${x.addProject}</button>`)}
      ${projectBtn(`<button type="button" class="btn-small" onclick="toggleProjectEditor(this,'edit')">${x.editProject}</button>`)}
    </div>
    <div class="project-editor" hidden>
      <label><span>${x.projectName}${reqMark()}</span><input name="project_name" maxlength="32" onkeydown="if(event.key==='Enter'){event.preventDefault();saveProjectEditor(this);}"></label>
      <label>${x.projectDeadline}<input type="date" name="project_deadline"></label>
      <div class="tform-actions">
        <button type="button" class="btn-small" onclick="saveProjectEditor(this)">${x.saveProject}</button>
        <button type="button" class="btn-small" onclick="this.closest('.project-editor').hidden=true">${x.close}</button>
      </div>
      <p class="muted project-editor-result"></p>
    </div></div>`;
}
function toggleProjectEditor(btn,mode){
  const f=btn.closest('form'); if(!f) return;
  const ed=f.querySelector('.project-editor'); if(!ed) return;
  const sel=f.querySelector('select[name="project_id"]');
  const nameIn=ed.querySelector('input[name="project_name"]');
  const dateIn=ed.querySelector('input[name="project_deadline"]');
  const out=ed.querySelector('.project-editor-result');
  if(mode==='edit'){
    const proj=(DATA.projects||[]).find(p=>String(p.id)===String(sel.value));
    if(!proj){if(out)out.textContent=T[LANG].noProject;ed.hidden=false;return;}
    ed.dataset.projectId=proj.id;
    nameIn.value=proj.name||''; dateIn.value=proj.deadline||'';
  }else{
    ed.dataset.projectId='';
    nameIn.value=''; dateIn.value='';
  }
  if(out)out.textContent='';
  ed.hidden=false;
  // The programmatic fill is the new baseline, not a user edit.
  if(MODAL_BASELINE) for(const el of [nameIn,dateIn])
    MODAL_BASELINE.set(el,controlValue(el));
  nameIn.focus({preventScroll:true});
}
async function saveProjectEditor(el){
  const f=el.closest('form'); if(!f) return;
  const ed=f.querySelector('.project-editor');
  const out=ed.querySelector('.project-editor-result');
  const name=ed.querySelector('input[name="project_name"]').value.trim();
  const deadline=ed.querySelector('input[name="project_deadline"]').value||null;
  if(!name){
    const nameIn=ed.querySelector('input[name="project_name"]');
    markInvalid(nameIn,true); shakeField(nameIn);
    nameIn.focus({preventScroll:false});
    if(out)out.textContent=T[LANG].requiredMissing;return;
  }
  const pid=ed.dataset.projectId||'';
  try{
    const data=await apiPost(pid?'/api/projects/'+encodeURIComponent(pid)+'/update':'/api/projects',
      {name,deadline});
    await reloadData();
    // Refresh the picker in place; the rest of the ticket form
    // (unsaved edits included) stays as it is.
    const sel=f.querySelector('select[name="project_id"]');
    const chosen=data.project?String(data.project.id):sel.value;
    sel.innerHTML=projectOptions({project_id:chosen});
    sel.value=chosen;
    ed.hidden=true;
    if(MODAL_BASELINE){
      MODAL_BASELINE.set(sel,controlValue(sel));
      for(const el of ed.querySelectorAll('input'))
        MODAL_BASELINE.set(el,controlValue(el));
    }
    const res=f.querySelector('#formResult');
    if(res)res.textContent=data.warning||T[LANG].projectSaved;
  }catch(e){if(out)out.textContent=T[LANG].failed+': '+e.message;}
}
