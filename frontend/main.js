// Top-level render and startup.
function render(){
  const t=T[LANG], list=visibleTickets();
  $('#langLabel').textContent=LANG==='ja'?'English':'日本語';
  updateNavBtns();
  $('#circleName').textContent=LANG==='en'?(DATA.circle_name.name_en||DATA.circle_name.name):DATA.circle_name.name;
  renderCircleSwitch();
  const logoEl=$('#circleLogo');
  if(logoEl){
    if(DATA.logo&&DATA.logo.updated_at){
      logoEl.src=API_BASE+'/api/logo?circle='+encodeURIComponent(CIRCLE)
        +'&v='+encodeURIComponent(DATA.logo.updated_at);
      logoEl.hidden=false;
    }else{logoEl.hidden=true;logoEl.removeAttribute('src');}
  }
  renderAuth();
  if(NO_WAITING&&PAGE==='waiting') PAGE='board';
  const pages=(SCOPE==='files'||SCOPE==='admin'?[]:SCOPE==='team'
    ? [['board',t.board],['waiting',t.waiting],['timeline',t.timeline],['work',t.work],['people',t.people],['decisions',t.decisions]]
    : [['board',t.board],['waiting',t.waiting],['timeline',t.timeline],['work',t.work]])
    .filter(([id])=>!(NO_WAITING&&id==='waiting'));
  let body;
  try{body=SCOPE==='files'?pageFiles():SCOPE==='admin'?pageAdmin():{board:pageBoard,waiting:pageWaiting,timeline:pageTimeline,work:pageWork,people:pagePeople,decisions:pageDecisions}[PAGE](list);}
  catch(e){console.error(e);body=`<section class="card"><p class="muted">${esc(t.loadFailed)}: ${esc(e.message||e)}</p></section>`;}
  $('#detail').setAttribute('aria-label',t.ticket);
  $('#app').innerHTML=`
  <nav class="scopenav" aria-label="${esc(t.teamScope)} / ${esc(t.mineScope)}">
    <button class="${SCOPE==='team'?'on':''}" onclick="goScope('team')">${t.teamScope}</button>
    <button class="${SCOPE==='mine'?'on':''}" onclick="goScope('mine')">${t.mineScope}</button>
    ${(DATA.files&&DATA.files.enabled)
      ?`<button class="${SCOPE==='files'?'on':''}" onclick="goScope('files')">${t.filesScope}</button>`
      :`<span class="dis-wrap" data-tip="${esc(t.filesUnset)}"><button disabled>${t.filesScope}</button></span>`}
    ${isAdmin()?`<button class="${SCOPE==='admin'?'on':''}" onclick="goScope('admin')">${t.adminScope}</button>`:''}
    ${(DATA.files&&DATA.files.knowledge_base_url)
      ?`<a class="kb-link" href="${esc(DATA.files.knowledge_base_url)}" target="_blank" rel="noopener" onclick="return openKnowledgeBase(event,this)">↗ ${t.knowledgeBase}</a>`
      :`<span class="dis-wrap" data-tip="${esc(t.kbUnset)}"><button disabled>↗ ${t.knowledgeBase}</button></span>`}
  ${SCOPE==='files'||SCOPE==='admin'?'':editBtn(`<button class="newticket" onclick="openNew()">+ ${t.newTicket}</button>`)}</nav>
  <nav class="pagenav">${pages.map(([id,label])=>`<button class="${PAGE===id?'on':''}" onclick="goPage('${id}')">${label}</button>`).join('')}</nav>
  ${body}`;
  const tlSc=document.querySelector('.tl-scroll');
  if(tlSc) tlSc.scrollLeft=TL_SCROLL_LEFT;
}
// Circle switcher (2026-12-30 user instruction): only a
// launch with no server context (DM / My Apps) may switch
// circles; a server launch stays fixed to its server. The
// header circle name keeps its exact look either way --
// when switching is possible it only gains a pointer, and
// clicking it opens the dropdown. The list comes from
// /circles, which returns only registered circles the
// logged-in person belongs to, and every circle request
// re-checks membership server-side, so a circle the person
// is not in can never be opened from here.
let MY_CIRCLES=null,_myCirclesFor='',_myCirclesBusy=false;
function circleMenuEntries(){
  const entries=Object.assign({},MY_CIRCLES||{});
  if(CIRCLE&&DATA&&DATA.circle_name&&!entries[CIRCLE])
    entries[CIRCLE]={name:DATA.circle_name.name,
      name_en:DATA.circle_name.name_en};
  return entries;
}
async function loadMyCircles(){
  if(!CIRCLE_SWITCHABLE||_myCirclesBusy) return;
  const who=(AUTH&&AUTH.authenticated)
    ?String(AUTH.discord_id||''):'' ;
  if(!who||_myCirclesFor===who) return;
  _myCirclesBusy=true;
  try{
    const res=await fetch(API_BASE+'/circles',
      {credentials:'include'});
    if(res.ok){
      MY_CIRCLES=(await res.json()).circles||{};
      _myCirclesFor=who;
    }
  }catch(e){}finally{_myCirclesBusy=false;}
  renderCircleSwitch();
}
function buildCircleMenu(){
  const menu=$('#circleMenu'); if(!menu) return;
  const entries=circleMenuEntries();
  menu.innerHTML=Object.entries(entries).map(([gid,info])=>{
    const name=LANG==='en'?(info.name_en||info.name):info.name;
    const cur=String(gid)===String(CIRCLE);
    return `<button type="button" role="option" data-gid="${esc(gid)}" aria-selected="${cur}"><span>${esc(name||gid)}</span>${cur?`<span class="cur">${esc(T[LANG].currentCircle)}</span>`:''}</button>`;
  }).join('');
  menu.querySelectorAll('button').forEach(btn=>{
    btn.onclick=()=>switchCircle(btn.dataset.gid);});
}
function closeCircleMenu(){
  const menu=$('#circleMenu'), el=$('#circleName');
  if(menu) menu.hidden=true;
  if(el) el.removeAttribute('aria-expanded');
}
function toggleCircleMenu(){
  const menu=$('#circleMenu'), el=$('#circleName');
  if(!menu||!el||!el.classList.contains('switchable')) return;
  if(menu.hidden){
    buildCircleMenu();
    menu.hidden=false;
    el.setAttribute('aria-expanded','true');
  }else closeCircleMenu();
}
function renderCircleSwitch(){
  const el=$('#circleName'); if(!el) return;
  if(CIRCLE_SWITCHABLE) loadMyCircles();
  const on=!!(CIRCLE_SWITCHABLE
    &&Object.keys(circleMenuEntries()).length>1);
  el.classList.toggle('switchable',on);
  if(on){
    el.setAttribute('role','button');
    el.setAttribute('tabindex','0');
    el.setAttribute('aria-haspopup','listbox');
    el.title=T[LANG].switchCircle;
    const menu=$('#circleMenu');
    if(menu&&!menu.hidden) buildCircleMenu();
  }else{
    el.removeAttribute('role');
    el.removeAttribute('tabindex');
    el.removeAttribute('aria-haspopup');
    el.removeAttribute('title');
    closeCircleMenu();
  }
}
async function switchCircle(gid){
  closeCircleMenu();
  if(!gid||String(gid)===String(CIRCLE)) return;
  if(!await confirmDiscard()) return;
  const u=new URL(location.href);
  u.searchParams.set('circle',gid);
  u.searchParams.set('launch_choice','1');
  u.searchParams.delete('custom_id');
  u.searchParams.delete('guild_id');
  u.searchParams.delete('server_launch');
  // Same scope/page in the other circle; ticket and file
  // path IDs belong to this circle, so they do not carry.
  u.hash=(SCOPE==='files'||SCOPE==='admin')
    ?SCOPE:SCOPE+'/'+PAGE;
  location.href=u.toString();
}
const _circleNameEl=$('#circleName');
if(_circleNameEl){
  _circleNameEl.addEventListener('click',toggleCircleMenu);
  _circleNameEl.addEventListener('keydown',ev=>{
    if(ev.key==='Enter'||ev.key===' '){
      ev.preventDefault();toggleCircleMenu();
    }else if(ev.key==='Escape') closeCircleMenu();
  });
  document.addEventListener('click',ev=>{
    if(!ev.target.closest||!ev.target.closest('.circle-wrap'))
      closeCircleMenu();
  });
  document.addEventListener('keydown',ev=>{
    if(ev.key==='Escape') closeCircleMenu();});
}
window.addEventListener('hashchange',()=>{
  const [scope,page,ticketId,commentNum,filePath]=routeFromHash();
  const pathChanged=scope==='files'
    &&JSON.stringify(filePath)!==JSON.stringify(FILE_PATH);
  if(pathChanged){
    FILE_PATH=filePath;FILES_DATA=null;FILES_ERROR='';
    if(DATA)loadFiles();
  }
  if(scope!==SCOPE||page!==PAGE||pathChanged){
    SCOPE=scope;PAGE=page;if(DATA)render();
  }
  if(!DATA) return;
  if(ticketId&&ticketId!==OPEN_TICKET) openDetail(ticketId,commentNum);
  else if(ticketId&&commentNum&&commentNum!==OPEN_COMMENT){
    OPEN_COMMENT=commentNum;
    const el=document.getElementById('comment-'+commentNum);
    if(el){el.scrollIntoView({block:'center'});flash(el);}
  }
  else if(!ticketId&&OPEN_TICKET) closeDetail();
});
if(!document.querySelector('#app .skel'))$('#app').textContent=T[LANG].loading;
$('#langLabel').textContent=LANG==='ja'?'English':'日本語';
// Launch-destination calls need the authenticated person.
// If the session is not established yet (first DM launch, or
// /auth/me itself failed), authenticate once and retry instead
// of giving up with an empty picker (2026-12-30: existing DM
// buttons opened nothing).
async function launchApi(path,body){
  const call=()=>fetch(API_BASE+path,
    {method:'POST',credentials:'include',
     headers:{'Content-Type':'application/json'},
     body:JSON.stringify(body||{})});
  let res=await call();
  if(res.status===401&&IN_DISCORD&&await activityAuth())
    res=await call();
  return res;
}
async function consumeLaunchDestination(apply){
  try{
    const res=await launchApi('/launch-destination/consume',
      {apply:!!apply});
    if(!res.ok) return null;
    return (await res.json()).destination||null;
  }catch(e){return null;}
}
// Already-open Activity (2026-12-30 user instruction): pressing
// a Tracker link/button while the Activity is open only focuses
// the existing frame in Discord -- nothing reloads and no new
// custom_id arrives, so the open screen stayed where it was.
// The press itself is recorded server-side (interactions
// worker -> /launch-destination/record, source='press'), so
// the open screen polls for a fresh press and navigates
// itself. DM-send records (source='dm') never navigate an
// open screen: a DM arriving must not hijack what is being
// looked at. Polling is visible-only, plus an immediate check
// when the frame becomes visible/focused again, which is
// exactly when a button press brings it to the front.
const _launchBaseline=Math.floor(Date.now()/1000);
let _launchStamp='', _launchPolling=false, _linkStamp='';
function destHash(dest){
  const t=/^ticket:(\d+)(?::comment:(\d+))?$/.exec(dest||'');
  if(t) return 'team/board/ticket/'+t[1]
    +(t[2]?'/comment/'+t[2]:'');
  const p=/^page:(team|mine|files|admin)-([a-z]+)$/
    .exec(dest||'');
  if(p) return p[1]+'/'+p[2];
  return 'team/'+(dest==='waiting'||dest==='timeline'
    ?dest:'board');
}
async function applyLaunchDest(guildId,dest){
  if(String(guildId)!==String(CIRCLE)){
    const u=new URL(location.href);
    u.searchParams.set('circle',guildId);
    u.searchParams.set('launch_choice','1');
    u.searchParams.delete('custom_id');
    u.searchParams.delete('guild_id');
    // A server launch stays fixed even though this reload
    // drops guild_id; a DM/My Apps launch may switch.
    if(CIRCLE_SWITCHABLE) u.searchParams.delete('server_launch');
    else u.searchParams.set('server_launch','1');
    u.hash=destHash(dest);
    location.href=u.toString();
    return;
  }
  const t=/^ticket:(\d+)(?::comment:(\d+))?$/.exec(dest||'');
  if(t){
    const id=Number(t[1]), comment=t[2]?Number(t[2]):null;
    if(OPEN_TICKET===id&&OPEN_COMMENT===comment) return;
    SCOPE='team';PAGE='board';render();
    if(DATA&&DATA.tickets.some(x=>x.id===id))
      openDetail(id,comment);
    else{
      await reloadData(true);
      if(DATA&&DATA.tickets.some(x=>x.id===id))
        openDetail(id,comment);
    }
    return;
  }
  const p=/^page:(team|mine|files|admin)-([a-z]+)$/
    .exec(dest||'');
  const scope=p?p[1]:'team';
  const page=p?p[2]:(dest==='waiting'||dest==='timeline'
    ?dest:'board');
  if(SCOPE===scope&&PAGE===page&&!OPEN_TICKET) return;
  if(OPEN_TICKET&&!await confirmDiscard()) return;
  SCOPE=scope;PAGE=page;OPEN_TICKET=null;OPEN_COMMENT=null;
  closeModal();setHash();render();window.scrollTo(0,0);
  if(scope==='files'&&DATA) loadFiles();
}
async function pollLaunchDestination(focused,startup){
  // The startup check must not wait for visibility: a mobile
  // Activity frame can still report hidden while it loads,
  // and that check is what opens the shared ticket.
  if(!IN_DISCORD||_launchPolling||!DATA
     ||(!startup&&document.visibilityState!=='visible')) return;
  _launchPolling=true;
  try{
    const d=await consumeLaunchDestination(true);
    // A press record is this person's own, so one from just
    // before this frame loaded is the press that launched it
    // (mobile: guidance tap -> pinned message -> Launch
    // button, all before the frame exists). Three minutes
    // covers that walk without resurrecting an old press.
    if(d&&d.source==='press'
       &&(d.created_at||0)>=_launchBaseline-180){
      const stamp=d.created_at+'|'+d.dest+'|'+d.guild_id;
      if(stamp!==_launchStamp){
        _launchStamp=stamp;
        await applyLaunchDest(d.guild_id,d.dest);
        return;
      }
    }
    // Share-link clicks (2026-12-30 user report): a raw
    // activities link clicked while this screen is open only
    // focuses the frame -- no interaction is recorded and no
    // new custom_id arrives, so the screen never moved. Share
    // links therefore land on the public page first, which
    // records the click and redirects into Discord; that
    // redirect focuses this screen. Apply the click only on
    // that focus regain, never on the interval poll, so other
    // members viewing the same circle are not hijacked. The
    // startup check is the mobile route: the tap on the
    // guidance screen records the click, then the person
    // presses the pinned Launch button, so the click predates
    // this frame and no focus regain ever comes. The server
    // only returns clicks from the last ten minutes and
    // consumes the click as it hands it out. (When the
    // interactions worker forwarded the button press, the
    // click was already bound to this person above as a
    // press destination; this is the fallback for when it
    // could not.)
    if((focused||startup)&&CIRCLE){
      const res=await launchApi(
        '/launch-destination/link-clicks',{guild_id:CIRCLE});
      if(res.ok){
        const c=(await res.json()).destination;
        if(c&&(c.created_at||0)>=_launchBaseline-600){
          const stamp=c.created_at+'|'+c.dest+'|'+c.guild_id;
          if(stamp!==_linkStamp){
            _linkStamp=stamp;
            await applyLaunchDest(c.guild_id,c.dest);
          }
        }
      }
    }
  }catch(e){}finally{_launchPolling=false;}
}
if(IN_DISCORD){
  setInterval(()=>pollLaunchDestination(false),10000);
  document.addEventListener('visibilitychange',()=>{
    if(document.visibilityState==='visible')
      pollLaunchDestination(true);});
  window.addEventListener('focus',
    ()=>pollLaunchDestination(true));
}
// Old DM button, pending destination already consumed/expired
// and Discord did not hand over the custom_id: rebuild pickable
// choices from this person's reminder history on the server,
// and always offer the circle list -- never a dead end
// (2026-12-29 user report).
async function resolveLaunchChoices(){
  try{
    const res=await launchApi('/launch-destination/resolve',{});
    if(res.ok) return await res.json();
  }catch(e){}
  try{
    const res=await fetch(API_BASE+'/circles',
      {credentials:'include'});
    if(res.ok) return {choices:[],
      circles:(await res.json()).circles||{}};
  }catch(e){}
  return {choices:[],circles:{}};
}
function openLaunchChoice(guildId,dest){
  const u=new URL(location.href);
  u.searchParams.set('circle',guildId);
  // Mark this as the person's explicit pick and drop the
  // launch parameters: the reloaded page still has no
  // guild_id, so without the mark startup treated it as a
  // fresh DM launch, consumed/resolved again, and showed
  // the picker again instead of the chosen ticket
  // (2026-12-30: existing DM buttons could not be opened).
  u.searchParams.set('launch_choice','1');
  u.searchParams.delete('custom_id');
  u.searchParams.delete('guild_id');
  u.searchParams.delete('server_launch');
  u.hash=destHash(dest);
  location.href=u.toString();
}
function activityLaunchUrl(){
  const cid=(AUTH&&AUTH.client_id)||PT_CONFIG.discordClientId||'';
  if(!cid) return '';
  // Carry the destination, not just the circle: a shared
  // ticket/comment/page link opened in a plain browser lands
  // on the guidance screen, and its "open in Discord" link
  // used to launch the Activity on the board instead of the
  // linked ticket (2026-12-30 user report).
  let customId='';
  if(CIRCLE){
    const ticketId=HASH_TICKET||OPEN_TICKET;
    if(ticketId)
      customId='launch-project-tracker:'+CIRCLE+':ticket:'+ticketId
        +(HASH_COMMENT?':comment:'+HASH_COMMENT:'');
    else if(SCOPE==='team'&&(PAGE==='waiting'||PAGE==='timeline'))
      customId='launch-project-tracker:'+CIRCLE+':'+PAGE;
    else if(SCOPE!=='team'||PAGE!=='board')
      customId='launch-project-tracker:'+CIRCLE
        +':page:'+SCOPE+'-'+PAGE;
    else customId='launch-project-tracker:'+CIRCLE;
  }
  return 'https://discord.com/activities/'+encodeURIComponent(cid)
    +(customId?'?custom_id='+encodeURIComponent(customId):'');
}
function showOpenInDiscord(detail){
  const t=T[LANG];
  const mobileBrowser=/Android|iPhone|iPad|iPod/i
      .test(navigator.userAgent)
    ||(navigator.maxTouchPoints>1
       &&/Macintosh/.test(navigator.userAgent));
  // Mobile Discord does not start the Activity from a
  // discord.com/activities/<app> link: tapping it opens the
  // bot DM and nothing happens (2026-12-30 esora report,
  // after the tap-to-open fix below). A link to the pinned
  // launch-button message does open the app at that message,
  // and the button launches through an interaction, which
  // works on mobile. The shared destination is not lost:
  // the tap records the signed link click, and the freshly
  // launched screen applies it at startup.
  const launchMessage=(mobileBrowser&&AUTH
    &&AUTH.launch_message_url)||'';
  const url=launchMessage||activityLaunchUrl();
  const hint=(launchMessage&&!detail)
    ?t.openInDiscordHintMobile:(detail||t.openInDiscordHint);
  $('#app').innerHTML=`<div class="card"><h2>${esc(t.openInDiscord)}</h2>
    <p class="muted">${esc(hint)}</p>
    <div class="tform-actions">
      ${url?`<a id="open-in-discord" class="btn-small primary" href="${esc(url)}">${esc(t.openInDiscord)}</a>`:''}
      <button type="button" onclick="location.reload()">${esc(t.retryLoad)}</button>
    </div></div>`;
  // Record the signed share-link click (best effort): if the
  // Activity is already open, Discord only focuses it, and
  // the focused screen navigates itself from this record.
  const recordLinkClick=()=>{
    const lt=params.get('lt');
    if(!lt) return Promise.resolve();
    const body=JSON.stringify({token:lt});
    // sendBeacon survives the tap handing over to the Discord
    // app; a plain fetch started in the click handler can be
    // dropped when the browser page goes away, and then the
    // destination is lost with it (2026-12-30).
    try{
      if(navigator.sendBeacon&&navigator.sendBeacon(
          API_BASE+'/launch-destination/link-click',
          new Blob([body],{type:'application/json'})))
        return Promise.resolve();
    }catch(e){}
    return fetch(API_BASE+'/launch-destination/link-click',
      {method:'POST',keepalive:true,
       headers:{'Content-Type':'application/json'},
       body}).catch(()=>{});
  };
  // Mobile browsers (including Discord's in-app browser) only
  // hand a discord.com link to the Discord app on a real tap:
  // a script redirect stays in the browser, where the web
  // client cannot start the Activity and shows "failed to
  // start activity" (2026-12-30 esora report, after the
  // auto-redirect below landed). So on mobile, wait for the
  // tap on the button above instead of redirecting.
  if(url&&!IN_DISCORD&&mobileBrowser){
    const link=document.getElementById('open-in-discord');
    if(link) link.addEventListener('click',()=>{recordLinkClick();});
    return;
  }
  // Outside the Activity there is nothing to view here
  // (viewing requires Activity authentication), so go
  // straight to the Discord launch link, destination and
  // all, instead of waiting for a press (2026-12-30 user
  // instruction). Once per destination per tab: coming back
  // shows this screen with the link instead of looping.
  if(url&&!IN_DISCORD){
    let again=false;
    try{
      again=sessionStorage.getItem('pt-discord-redirect')===url;
      sessionStorage.setItem('pt-discord-redirect',url);
    }catch(e){}
    if(!again){
      // Record the signed share-link click first (bounded
      // wait). Fresh launches use the custom_id in the
      // redirect URL as before.
      if(params.get('lt')){
        Promise.race([
          recordLinkClick(),
          new Promise(r=>setTimeout(r,1500)),
        ]).then(()=>location.replace(url));
      }else location.replace(url);
    }
  }
}
function showCirclePicker(resolved){
  const t=T[LANG];
  const choices=(resolved&&resolved.choices)||[];
  const circles=(resolved&&resolved.circles)||{};
  const cname=c=>LANG==='en'?(c.circle_name_en||c.circle_name)
    :c.circle_name;
  $('#app').innerHTML=`<div class="card"><h2>${t.needCircle}</h2>
    <p class="muted">${esc(IN_DISCORD?t.circleUnknown:t.needCircleHint)}</p>
    ${choices.length?`<h3>${t.pickDestination}</h3>
    <div class="tform-actions" style="flex-direction:column;align-items:stretch">
      ${choices.map((c,i)=>`<button type="button" class="dest-pick" data-i="${i}">${esc(c.title||c.dest)}<span class="muted">（${esc(cname(c))}）</span></button>`).join('')}
    </div>`:''}
    <h3>${t.pickCircle}</h3>
    <div class="tform-actions" style="flex-direction:column;align-items:stretch">
      ${Object.entries(circles).map(([gid,info])=>`<button type="button" class="circle-pick" data-gid="${esc(gid)}">${esc(LANG==='en'?(info.name_en||info.name):info.name)}</button>`).join('')}
      <button type="button" onclick="location.reload()">${esc(t.retryLoad)}</button>
    </div></div>`;
  document.querySelectorAll('.dest-pick').forEach(btn=>{
    btn.onclick=()=>{const c=choices[Number(btn.dataset.i)];
      openLaunchChoice(c.guild_id,c.dest);};
  });
  document.querySelectorAll('.circle-pick').forEach(btn=>{
    btn.onclick=()=>openLaunchChoice(btn.dataset.gid,'board');
  });
}
(async()=>{
  let circle=CIRCLE;
  // DM-context launch: no guild_id on the URL. When Discord
  // also did not hand over the button's custom_id destination,
  // authenticate and consume the pending destination recorded
  // at DM send / button press time, so the button still lands
  // on its ticket and its circle (2026-12-29: this used to run
  // only when no circle was known at all, and a stale hash or
  // a multi-item DM lost the ticket).
  const dmLaunch=IN_DISCORD&&!_launchDest
    &&!_digits(params.get('guild_id'))
    &&!params.get('launch_choice');
  if(dmLaunch){
    try{
      const res=await fetch(API_BASE+'/auth/me',
        {credentials:'include'});
      if(res.ok) AUTH=await res.json();
    }catch(e){}
    // Authenticate even when /auth/me failed or carried no
    // client_id: the configured ID is enough to start, and
    // without a session the destination calls below 401.
    if(!AUTH||!AUTH.authenticated) await activityAuth();
    const dest=await consumeLaunchDestination(true);
    if(dest&&_digits(dest.guild_id)){
      // The recorded destination is fresher than any circle
      // a relaunched frame still carries in its URL, so it
      // wins even when they differ.
      circle=dest.guild_id;CIRCLE=circle;
      NO_WAITING=noWaitingFor(CIRCLE);
      const dests=(dest.dests&&dest.dests.length)
        ?dest.dests:[dest.dest];
      if(dests.length>1){
        SCOPE='team';PAGE='board';HASH_TICKET=null;
        _pendingDestChoices=dests;
      }else{
        const t=/^ticket:(\d+)(?::comment:(\d+))?$/
          .exec(dests[0]||'');
        const pg=/^page:(team|mine|files|admin)-([a-z]+)$/
          .exec(dests[0]||'');
        SCOPE=pg?pg[1]:'team';
        PAGE=pg?pg[2]:(dests[0]==='waiting'
          ||dests[0]==='timeline'?dests[0]:'board');
        HASH_TICKET=t?Number(t[1]):null;
        HASH_COMMENT=t&&t[2]?Number(t[2]):null;
      }
    }else{
      // No pending destination: an existing DM button whose
      // record was already consumed/deleted before records
      // were kept (2026-12-30 user report). Rebuild choices
      // from this person's reminder history right here --
      // also when a stale circle is on the URL, which used
      // to skip the picker and land on the board with no
      // ticket open.
      const resolved=await resolveLaunchChoices();
      const choices=resolved.choices||[];
      if(choices.length===1){
        circle=choices[0].guild_id;CIRCLE=circle;
        NO_WAITING=noWaitingFor(CIRCLE);
        const m=/^ticket:(\d+)$/.exec(choices[0].dest||'');
        SCOPE='team';
        PAGE=choices[0].dest==='waiting'?'waiting'
          :choices[0].dest==='timeline'?'timeline':'board';
        HASH_TICKET=m?Number(m[1]):null;HASH_COMMENT=null;
      }else if(choices.length>1||!circle){
        showCirclePicker(resolved);
        return;
      }
      // No choices and a known circle: fall through to the
      // board as before.
    }
  }
  if(!circle&&IN_DISCORD){
    // The SDK knows the launch guild even when the URL does
    // not carry guild_id; a DM launch has none (null), which
    // is exactly the old-reminder-button case.
    try{
      const sdk=await ensureDiscordSdk(6000);
      if(sdk&&_digits(String(sdk.guildId||''))){
        circle=String(sdk.guildId);CIRCLE=circle;
        CIRCLE_SWITCHABLE=false;
        NO_WAITING=noWaitingFor(CIRCLE);
      }
    }catch(e){}
  }
  if(!circle&&!IN_DISCORD){
    showOpenInDiscord();
    return;
  }
  if(!circle){
    const resolved=await resolveLaunchChoices();
    const choices=resolved.choices||[];
    if(choices.length===1){
      // Only one thing this button can mean: open it.
      circle=choices[0].guild_id;CIRCLE=circle;
      NO_WAITING=noWaitingFor(CIRCLE);
      const m=/^ticket:(\d+)$/.exec(choices[0].dest||'');
      SCOPE='team';
      PAGE=choices[0].dest==='waiting'?'waiting'
        :choices[0].dest==='timeline'?'timeline':'board';
      HASH_TICKET=m?Number(m[1]):null;HASH_COMMENT=null;
    }else{
      showCirclePicker(resolved);
      return;
    }
  }
  // Viewing requires Activity authentication as a server
  // member (2026-12-29 security review), so authenticate
  // before the first dashboard fetch inside Discord. In a
  // plain browser there is no login any more: the guidance
  // screen links into the Activity instead.
  if(IN_DISCORD){
    try{
      const res=await fetch(API_BASE+'/auth/me?circle='
        +encodeURIComponent(circle),{credentials:'include'});
      if(res.ok) AUTH=await res.json();
    }catch(e){}
    if(!AUTH||!AUTH.authenticated
       ||AUTH.roles_missing||AUTH.admin_info_missing)
      await activityAuth();
  }
  try{
    let res=await fetch(API_BASE+'/api/dashboard?fast=1&circle='+encodeURIComponent(circle),{credentials:'include'});
    if(res.status===401&&IN_DISCORD){
      // Token exchange may have succeeded while the session
      // cookie was shadowed/not yet retained: re-authenticate
      // once and retry before giving up (2026-12-29: this
      // showed only "読み込めませんでした / DiscordのActivity
      // から開いてください" inside the Activity itself).
      await res.json().catch(()=>({}));
      if(await activityAuth())
        res=await fetch(API_BASE+'/api/dashboard?fast=1&circle='+encodeURIComponent(circle),{credentials:'include'});
    }
    if(res.status===401||res.status===403){
      const data=await res.json().catch(()=>({}));
      if(data.auth) AUTH=data.auth;
      if(IN_DISCORD){
        // Inside the Activity, never relay the backend's
        // login_required detail ("DiscordのActivityから開いて
        // ください"): the person IS in the Activity, so that
        // wording only confuses (2026-12-29). Say auth failed
        // and why; a genuine not-a-member 403 keeps its detail.
        const detail=ACTIVITY_AUTH_DETAIL
          ?T[LANG].activityAuthFailed+' ('+ACTIVITY_AUTH_DETAIL+')'
          :(res.status===403&&data.detail
            ?data.detail
            :T[LANG].activityAuthFailed
             +' (session-cookie: not retained)');
        const heading=data.error==='circle_not_registered'
          ?T[LANG].setupRequired:T[LANG].loadFailed;
        $('#app').innerHTML=`<div class="card"><h2>${esc(heading)}</h2><p class="muted">${esc(detail)}</p><div class="tform-actions"><button type="button" onclick="location.reload()">${esc(T[LANG].activityRetry)}</button></div></div>`;
      }else showOpenInDiscord(
        data.error==='login_required'?null:data.detail);
      return;
    }
    if(!res.ok) throw new Error(res.status);
    DATA=await res.json();
  }catch(e){
    $('#app').innerHTML=`<div class="card"><h2>${T[LANG].loadFailed}</h2><p class="muted">${T[LANG].loadFailedHint}</p></div>`;return;
  }
  AUTH=DATA.auth||null;
  const sessionStale=!!(AUTH&&AUTH.authenticated
    &&(AUTH.roles_missing||AUTH.admin_info_missing));
  const needsAuth=IN_DISCORD&&AUTH&&AUTH.client_id
     &&(!AUTH.authenticated||sessionStale);
  if(needsAuth) ACTIVITY_AUTH_STATE='pending';
  // Team board is what you see first; My Work is its own tab group.
  $('#langBtn').onclick=()=>{LANG=LANG==='ja'?'en':'ja';
    const u=new URL(location.href);u.searchParams.set('lang',LANG);try{history.replaceState(null,'',u);}catch(e){}render();};
  render();
  tryOpenHashTicket();
  // A server launch whose URL lost guild_id is still a
  // server launch: the SDK knows the launch guild (null
  // for DM / My Apps), so fix the circle once it answers.
  if(CIRCLE_SWITCHABLE&&params.has('frame_id')){
    ensureDiscordSdk(6000).then(sdk=>{
      if(sdk&&_digits(String(sdk.guildId||''))){
        CIRCLE_SWITCHABLE=false;
        renderCircleSwitch();
      }
    }).catch(()=>{});
  }
  // Behind the first paint, in parallel: Activity auth (when the
  // session is missing/stale) and the Bnder/Discord refresh.
  // Editing and My Work appear as soon as auth lands; the banner
  // says authentication is in progress until then. The launch
  // destination clear also happens here, once authenticated.
  (async()=>{
    const jobs=[backgroundRefresh(false)];
    if(needsAuth) jobs.push((async()=>{
      if(await activityAuth()){
        await reloadData(true);
        if(!(AUTH&&AUTH.authenticated)){
          ACTIVITY_AUTH_STATE='failed';
          ACTIVITY_AUTH_DETAIL='session-cookie: not retained';
          render();
        }
      }else render();
    })());
    await Promise.all(jobs);
    // Authentication may only have landed in the jobs above;
    // the immediate startup check below then skipped, so run
    // it here too (the stamp guard makes a second run a no-op).
    if(IN_DISCORD&&AUTH&&AUTH.authenticated&&!_launchDest)
      await pollLaunchDestination(false,true);
    if(IN_DISCORD&&_launchDest&&AUTH&&AUTH.authenticated)
      await consumeLaunchDestination(false);
  })();
  // Fresh launch with no destination of its own -- the pinned
  // button (its custom_id names only the circle, so _launchDest
  // is null) or a plain server launch: this is the mobile
  // route from a shared link, so apply the destination bound
  // to this person at button-press time / recorded by the
  // guidance-screen tap right away, not after the background
  // refresh above, so the screen simply opens on the linked
  // ticket/comment (2026-12-30 user instruction). The previous
  // condition required _launchDest, which a pinned-button
  // launch never has, so this never ran on that route.
  if(IN_DISCORD&&AUTH&&AUTH.authenticated&&!_launchDest)
    pollLaunchDestination(false,true);
})();
