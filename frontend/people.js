// Discord auth, org chart, people/decisions/admin pages, personal tasks.
let DISCORD_SDK=null; // set once the Activity SDK is ready
let ACTIVITY_AUTH_STATE=''; // '' | 'pending' | 'failed' (Discord only)
let ACTIVITY_AUTH_DETAIL=''; // stage + safe error, shown in the banner
function renderAuth(){
  const t=T[LANG], box=$('#authBox');
  if(!AUTH||!AUTH.authenticated){box.innerHTML='';return;}
  const u=AUTH.user||{};
  box.innerHTML=`${u.avatar_url?`<img src="${esc(u.avatar_url)}" alt="">`:''}<span>${esc(meName())}</span>`
    +(IN_DISCORD?'':`<button class="logout" onclick="logout()">${t.logout}</button>`);
}
async function logout(){
  cacheSessionToken(''); cacheActivityToken('');
  try{await fetch(API_BASE+'/auth/logout',{method:'POST',credentials:'include'});}catch(e){}
  location.reload();
}
// Discord Activity auto-authentication: SDK authorize -> code ->
// our API exchanges it server-side (client secret stays on
// the hosting provider) and sets the session cookie -> SDK authenticate.
// No explicit login step for the person.
//
// Once authenticate() has succeeded, the Discord client keeps
// that state for the life of the Activity instance -- across
// iframe reloads too -- and a second authorize() is refused
// with "Already authenticated" (2026-12-29: dashboard 401 ->
// re-auth -> authorize refused, and every reload after that
// failed the same way). So authorize runs at most once per
// frame, concurrent callers share one attempt, and recovery
// from a lost/shadowed session cookie goes through the access
// token cached in sessionStorage: the API re-issues the cookie
// from it (POST /auth/activity-session) without authorize.
let ACTIVITY_AUTH_PROMISE=null; // the one in-flight attempt
let ACTIVITY_SDK_AUTHENTICATED=false; // authenticate() done here
const ACTIVITY_TOKEN_KEY='pt_activity_access_token';
function cachedActivityToken(){
  try{return sessionStorage.getItem(ACTIVITY_TOKEN_KEY)||'';}
  catch(e){return '';}
}
function cacheActivityToken(token){
  try{
    if(token) sessionStorage.setItem(ACTIVITY_TOKEN_KEY,token);
    else sessionStorage.removeItem(ACTIVITY_TOKEN_KEY);
  }catch(e){}
}
const alreadyAuthenticated=e=>
  /already authenticated/i.test(String((e&&e.message)||e||''));
async function postActivityAuth(path,payload){
  const res=await fetch(API_BASE+path+'?circle='
    +encodeURIComponent(CIRCLE),
    {method:'POST',credentials:'include',
     headers:{'Content-Type':'application/json'},
     body:JSON.stringify(payload)});
  const text=await res.text();
  let data={};
  try{data=JSON.parse(text);}catch(e){
    // An HTML page here means the request never reached the API
    // (Cloudflare bot challenge in front of the API host).
    throw new Error('HTTP '+res.status+' non-JSON response'
      +' (Cloudflare challenge?)');
  }
  if(data.session_token) cacheSessionToken(data.session_token);
  if(!res.ok)
    throw new Error('HTTP '+res.status+' '
      +[data.stage,data.error_code,data.detail||data.error]
        .filter(Boolean).join(' '));
  return data;
}
async function sdkAuthenticate(sdk,token){
  try{
    const auth=await sdk.commands.authenticate(
      {access_token:token});
    if(!auth) throw new Error('authenticate returned null');
  }catch(e){
    // Already authenticated in this Activity instance (e.g.
    // the frame reloaded): that is the state we wanted.
    if(!alreadyAuthenticated(e)) throw e;
  }
  ACTIVITY_SDK_AUTHENTICATED=true;
}
async function activityAuthOnce(){
  // /auth/me may have failed or returned no client_id; the
  // configured client ID is enough to start the handshake.
  if(!AUTH||!AUTH.client_id)
    AUTH=Object.assign({},AUTH,
      {client_id:PT_CONFIG.discordClientId||''});
  if(!AUTH.client_id) return false;
  ACTIVITY_AUTH_STATE='pending'; ACTIVITY_AUTH_DETAIL='';
  let stage='sdk-ready';
  try{
    const cached=cachedActivityToken();
    if(cached){
      // Recovery without authorize: re-issue the session
      // cookie from the token already held, then make sure
      // the SDK side is authenticated (a no-op refusal when
      // this instance already is).
      stage='session-restore';
      try{
        const data=await postActivityAuth('/auth/activity-session',
          {access_token:cached});
        if(data.auth) AUTH=data.auth;
        // The SDK needs frame_id in the URL; without it (lost
        // on a same-origin navigation) the restored session is
        // enough to use the app, so do not touch the SDK.
        if(params.has('frame_id')){
          stage='authenticate';
          await sdkAuthenticate(await ensureDiscordSdk(15000),
                                cached);
        }
        ACTIVITY_AUTH_STATE='';
        return true;
      }catch(e){
        // A dead token (expired/revoked) falls through to a
        // fresh authorize; anything else is reported as-is
        // unless authorize can still run.
        if(!/HTTP 401/.test(String((e&&e.message)||e))) throw e;
        cacheActivityToken('');
      }
    }
    if(!params.has('frame_id'))
      throw new Error(LANG==='ja'
        ?'Activityを閉じて開き直してください'
        :'Close and reopen the Activity');
    const sdk=await ensureDiscordSdk(15000);
    stage='authorize';
    let code;
    try{
      ({code}=await sdk.commands.authorize({
        client_id:AUTH.client_id,
        response_type:'code',
        state:'',
        prompt:'none',
        scope:['identify','guilds','guilds.members.read'],
      }));
    }catch(e){
      if(!alreadyAuthenticated(e)) throw e;
      // Authenticated in the client but no token cached here
      // (authenticated before this recovery existed, then the
      // frame reloaded): authorize can never run again in
      // this instance. If the session cookie is in fact
      // valid, that is enough; otherwise only closing and
      // reopening the Activity starts a fresh instance.
      ACTIVITY_SDK_AUTHENTICATED=true;
      try{
        const res=await fetch(API_BASE+'/auth/me?circle='
          +encodeURIComponent(CIRCLE),{credentials:'include'});
        if(res.ok){
          const me=await res.json();
          if(me&&me.authenticated){
            AUTH=me;ACTIVITY_AUTH_STATE='';return true;
          }
        }
      }catch(_e){}
      throw new Error(LANG==='ja'
        ?'Activityを閉じて開き直してください'
        :'Close and reopen the Activity');
    }
    stage='token-exchange';
    const data=await postActivityAuth('/auth/activity-token',{code});
    if(!data.access_token)
      throw new Error('token-exchange: no access_token');
    cacheActivityToken(data.access_token);
    stage='authenticate';
    await sdkAuthenticate(sdk,data.access_token);
    if(data.auth) AUTH=data.auth;
    ACTIVITY_AUTH_STATE='';
    return true;
  }catch(e){
    ACTIVITY_AUTH_STATE='failed';
    const msg=(e&&(e.message||e.code))||String(e);
    ACTIVITY_AUTH_DETAIL=stage+': '+String(msg).slice(0,200);
    console.error('activity auth failed',ACTIVITY_AUTH_DETAIL);
    return false;
  }
}
function activityAuth(){
  if(!IN_DISCORD) return Promise.resolve(false);
  // Single-flight: startup, the dashboard-401 retry and the
  // background refresh can all ask at once; they must share
  // the one authorize this Activity instance allows.
  if(!ACTIVITY_AUTH_PROMISE){
    ACTIVITY_AUTH_PROMISE=activityAuthOnce()
      .finally(()=>{ACTIVITY_AUTH_PROMISE=null;});
  }
  return ACTIVITY_AUTH_PROMISE;
}
async function retryActivityAuth(){
  if(await activityAuth()){
    await reloadData(true);
    if(IN_DISCORD&&!(AUTH&&AUTH.authenticated)){
      ACTIVITY_AUTH_STATE='failed';
      ACTIVITY_AUTH_DETAIL='session-cookie: not retained';
    }
  }
  render();
}
// Inside the Discord Activity a plain target=_blank link does
// nothing: external URLs must go through the SDK, which opens
// them in the device's browser (2026-12-28: the knowledge-base
// button appeared dead). In a browser this is never called.
// The SDK instance is shared: auto-auth only runs when there is
// no session yet, but external links need the SDK even when a
// retained session skipped authentication entirely.

// The SDK takes its RPC target origin from document.referrer,
// assuming the first document Discord loaded. After in-frame
// navigation (file list -> edit.html -> back) the referrer is
// our own discordsays page, so every postMessage to the Discord
// client is addressed to our own origin and silently dropped:
// handshake never answers and openExternalLink times out with
// no confirmation modal (2026-12-30 user report, PC + mobile).
// Our own origin can never be the Discord client, so fall back
// to '*' (what the SDK itself uses with no referrer) and send
// the handshake again to the corrected target.
function fixSdkSourceOrigin(sdk){
  try{
    if(sdk&&sdk.sourceOrigin&&sdk.sourceOrigin!=='*'
        &&new URL(sdk.sourceOrigin).origin===location.origin){
      sdk.sourceOrigin='*';
      if(typeof sdk.handshake==='function')sdk.handshake();
    }
  }catch(e){}
}
let DISCORD_SDK_PROMISE=null; // the one SDK instance, ever
let DISCORD_SDK_IS_READY=false;
let DISCORD_SDK_STARTED_AT=0;
function ensureDiscordSdk(timeoutMs){
  // The SDK constructor throws without frame_id; on the
  // discordsays host with the query lost there is no SDK to
  // talk to, and callers fall back (cached-token session
  // restore, manual external-link copy) instead.
  if(!IN_DISCORD||!params.has('frame_id'))
    return Promise.resolve(null);
  if(!DISCORD_SDK_PROMISE){
    DISCORD_SDK_STARTED_AT=Date.now();
    DISCORD_SDK_PROMISE=(async()=>{
      // Single-file bundle: the SDK's own module tree contains a
      // _virtual/ directory, which GitHub Pages (Jekyll) does not
      // serve, so importing discord-sdk/index.mjs fails in Discord.
      if(!window.DiscordSDK){
        await new Promise((resolve,reject)=>{
          const s=document.createElement('script');
          s.src='discord-sdk.bundle.js?v='
            +encodeURIComponent(window.PROJECT_TRACKER_BUILD||'');
          s.onload=resolve;
          s.onerror=()=>reject(new Error('sdk load failed'));
          document.head.appendChild(s);
        });
      }
      const sdk=new window.DiscordSDK(
        (AUTH&&AUTH.client_id)||PT_CONFIG.discordClientId||'');
      fixSdkSourceOrigin(sdk);
      DISCORD_SDK=sdk;
      // Never create a second instance: the Discord client
      // handshakes once per frame, so a replacement instance's
      // ready() never resolves (2026-12-29: "sdk ready timeout"
      // on Edit on Device after the first attempt was dropped).
      // ready() itself is re-callable; it returns at once once
      // the client has answered.
      sdk.ready().then(()=>{DISCORD_SDK_IS_READY=true;},
        ()=>{});
      return sdk;
    })().catch(e=>{
      // Only a bundle-load failure may retry; once an instance
      // exists it is kept for the life of the frame.
      if(!DISCORD_SDK) DISCORD_SDK_PROMISE=null;
      throw e;
    });
  }
  const ready=DISCORD_SDK_PROMISE.then(sdk=>sdk.ready().then(()=>{
    DISCORD_SDK_IS_READY=true;return sdk;}));
  if(!timeoutMs) return ready;
  return Promise.race([ready,
    new Promise((_,rej)=>setTimeout(
      ()=>rej(new Error('sdk ready timeout')),timeoutMs))]);
}
// Start the handshake as soon as the app loads inside Discord,
// even when a retained session skips auto-auth: creating the
// SDK lazily on the first external-link click (minutes after
// launch) is the path that timed out.
if(IN_DISCORD) ensureDiscordSdk().catch(()=>{});
function showExternalLinkFallback(url,message){
  const d=$('#confirmDlg'), t=T[LANG];
  // Never show the raw SDK error ("openExternalLink
  // timeout" and friends); it only goes to the console.
  d.innerHTML=`<p class="confirm-msg">${esc(message||t.externalOpenFailed)}</p>
    <p><a class="confirm-link" target="_blank" rel="noopener">${esc(t.openInBrowser||t.copyLink)}</a></p>
    <label>${esc(t.copyLink)}<input class="confirm-field" readonly></label>
    <div class="tform-actions">
      <button type="button" class="confirm-copy">${esc(t.copyLink)}</button>
      <button type="button" class="confirm-ok primary">${esc(t.close)}</button>
    </div>`;
  const link=d.querySelector('.confirm-link');
  if(link)link.href=url;
  const input=d.querySelector('input');
  input.value=url;
  d.querySelector('.confirm-copy').onclick=ev=>
    copyText(url,ev.currentTarget);
  const finish=()=>{if(d.open)d.close();
    if(!$('#detail').open)
      document.documentElement.classList.remove('modal-open');};
  d.querySelector('.confirm-ok').onclick=finish;
  d.oncancel=ev=>{ev.preventDefault();finish();};
  d.onclick=ev=>{
    const r=d.getBoundingClientRect();
    if(ev.clientX<r.left||ev.clientX>r.right
       ||ev.clientY<r.top||ev.clientY>r.bottom) finish();
  };
  document.documentElement.classList.add('modal-open');
  if(!d.open)d.showModal();
  input.focus({preventScroll:true});input.select();
}
function hideExternalLinkFallback(){
  const d=$('#confirmDlg');
  const input=d.querySelector('input.confirm-field');
  if(d.open&&input&&input.value){
    d.close();
    if(!$('#detail').open)
      document.documentElement.classList.remove('modal-open');
  }
}
// Returns true when the link was handed to the device browser.
// Inside Discord, any SDK failure falls back to showing the
// link for manual copying instead of a raw English error, so
// the person is never stuck (2026-12-29 user report).
async function openExternal(url){
  if(!IN_DISCORD){
    // Anchor click, not window.open: the signed URL arrives
    // after an awaited fetch, and popup blockers drop a
    // window.open that late (desktop and mobile alike). An
    // attachment response downloads without navigating away.
    const a=document.createElement('a');
    a.href=url;a.rel='noopener';
    document.body.appendChild(a);a.click();a.remove();
    return true;
  }
  let fallbackTimer=null;
  try{
    // The handshake starts at load, so by click time a
    // not-ready SDK is not going to answer: fail fast to the
    // manual-link fallback instead of another long wait.
    const sdk=await ensureDiscordSdk(
      DISCORD_SDK_IS_READY
        ||Date.now()-DISCORD_SDK_STARTED_AT>10000?1000:6000);
    if(!sdk||!sdk.commands||!sdk.commands.openExternalLink)
      throw new Error('openExternalLink unavailable');
    // The person may be reading Discord's confirmation
    // modal, so wait for it; but if nothing answers within
    // 10s, show the link fallback while the attempt
    // continues, so nobody waits on a dead button (PC and
    // mobile alike). Success closes the fallback again.
    fallbackTimer=setTimeout(()=>showExternalLinkFallback(
      url,T[LANG].externalOpenWaiting),10000);
    const result=await Promise.race([
      sdk.commands.openExternalLink({url}),
      new Promise((_,rej)=>setTimeout(
        ()=>rej(new Error('openExternalLink timeout')),120000))]);
    clearTimeout(fallbackTimer);
    if(result&&result.opened===false)
      throw new Error('openExternalLink declined');
    hideExternalLinkFallback();
    return true;
  }catch(e){
    clearTimeout(fallbackTimer);
    console.error('openExternal failed',e);
    // Last resort before the manual link: a plain popup works
    // in some Discord clients even when the SDK path does not.
    try{
      const w=window.open(url,'_blank','noopener');
      if(w){hideExternalLinkFallback();return true;}
    }catch(_){}
    showExternalLinkFallback(url);
    return false;
  }
}
// Every external link inside the Activity goes through the SDK:
// a plain target=_blank (Markdown links, "Discordで開く", the
// knowledge-base button) and a plain external navigation both
// do nothing in the Discord frame. Same-origin links (privacy /
// terms) navigate in-frame as before, keeping the Activity
// parameters so those pages can use the SDK too. Links with
// their own handler (file open, knowledge base) preventDefault
// first and are left alone here.
document.addEventListener('click',event=>{
  if(!IN_DISCORD||event.defaultPrevented
      ||event.metaKey||event.ctrlKey||event.shiftKey) return;
  const a=event.target&&event.target.closest
    ?event.target.closest('a[href]'):null;
  if(!a) return;
  const href=a.getAttribute('href')||'';
  if(!href||href.startsWith('#')) return;
  let url;
  try{url=new URL(a.href);}catch(e){return;}
  if(url.origin===location.origin){
    if(/\.html$/.test(url.pathname)&&!url.search&&location.search){
      event.preventDefault();
      location.href=url.pathname+location.search;
    }
    return;
  }
  if(url.protocol!=='http:'&&url.protocol!=='https:') return;
  event.preventDefault();
  openExternal(url.href);
});
function openKnowledgeBase(event,link){
  if(!IN_DISCORD) return true;
  event.preventDefault();
  openExternal(link.href);
  return false;
}
function loginBanner(){
  if(AUTH&&AUTH.authenticated) return '';
  const t=T[LANG];
  const msg=IN_DISCORD
    ? (ACTIVITY_AUTH_STATE==='failed'?t.activityAuthFailed:t.activityAuthing)
    : t.loginHint;
  const detail=(IN_DISCORD&&ACTIVITY_AUTH_STATE==='failed'
      &&ACTIVITY_AUTH_DETAIL)
    ? ` <span class="muted">(${esc(ACTIVITY_AUTH_DETAIL)})</span>` : '';
  const retry=(IN_DISCORD&&ACTIVITY_AUTH_STATE==='failed')
    ? ` <button onclick="retryActivityAuth()">${t.activityRetry}</button>` : '';
  const openBtn=!IN_DISCORD&&activityLaunchUrl()
    ? ` <a class="btn-small primary" href="${esc(activityLaunchUrl())}">${esc(t.openInDiscord)}</a>` : '';
  return `<section class="loginbar"><span>${msg}${detail}</span>${retry}${openBtn}</section>`;
}
// Org chart: circle -> representative -> section -> section
// leader (one person) -> members, with subsections nested as
// deep as needed to show who is over whom. The representative
// sits under the circle name and is changed by drag like any
// other slot -- no special powers. Each section is a branch: the
// section name, its leader under it (no leader row at all until
// one is set in the section editor), then the members, each
// with their role within that section. A
// person may belong to several sections and appears in each.
// People in no section sit in a final セクション未所属 branch --
// everyone is listed the same way, having no open ticket right now
// does not split anyone off. Creating/editing sections is for
// holders of the Discord マネージャー role; where no such role
// is configured, server administrators may do it instead (the
// API decides: AUTH.is_manager already carries that fallback,
// and AUTH.manager_role_configured says which wording applies).
// Everyone else sets only their own assignments. All of it lives
// only in this app, never synced to Bnder or Discord.
const isManager=()=>!!(AUTH&&AUTH.authenticated&&AUTH.is_manager);
const isAdmin=()=>!!(AUTH&&AUTH.authenticated&&AUTH.is_admin);
const managerOnlyText=()=>AUTH&&AUTH.manager_role_configured
  ?T[LANG].managerOnly:T[LANG].managerOnlyServerAdmin;
const adminOnlyText=()=>AUTH&&AUTH.admin_role_configured
  ?T[LANG].adminOnly:T[LANG].adminOnlyServerAdmin;
const managerBtn=html=>isManager()?html
  :`<span class="dis-wrap" data-tip="${esc(canEdit()?managerOnlyText():T[LANG].loginRequired)}">${html.replace('<button','<button disabled')}</span>`;
const orgEditBtn=(e,html)=>(isManager()
    ||(canEdit()&&meId()&&String(e.discord_id||'')===meId()))?html
  :`<span class="dis-wrap" data-tip="${esc(canEdit()?T[LANG].ownOnly:T[LANG].loginRequired)}">${html.replace('<button','<button disabled')}</span>`;
function orgChartCard(){
  const t=T[LANG], roster=DATA.member_roster||[], sections=DATA.sections||[];
  if(!roster.length&&!sections.length) return '';
  const byKey=new Map(roster.map(e=>[String(e.discord_id||('name:'+e.name)),e]));
  const roleIn=(e,secId)=>secId?((e.section_roles||{})[secId]||''):(e.role||'');
  const memberHead=(e,secId)=>`<div class="org-member-head">`
    +orgNameBtn(e)
    +(meId()&&String(e.discord_id||'')===meId()?` <span class="muted">(${t.you})</span>`:'')
    +(roleIn(e,secId)?` <span class="org-member-role">${esc(roleIn(e,secId))}</span>`:'')
    +'</div>';
  const memberBox=(e,secId)=>`<div class="org-member"${orgDragAttrs(e,secId)}>`
    +memberHead(e,secId)
    +orgEditBtn(e,`<button type="button" class="org-edit" data-name="${esc(e.name)}" data-id="${esc(e.discord_id||'')}" onclick="openMemberOrgEditor(this)">${t.editMemberOrg}</button>`)
    +'</div>';
  const leaderOf=sec=>{
    const l=sec.leader||(sec.leaders&&sec.leaders[0])||null;
    return l?(byKey.get(String(l.discord_id||('name:'+l.name)))
         ||{name:l.name,discord_id:l.discord_id,section_roles:{}}):null;
  };
  const branch=(sec,idx,sibs)=>{
    const members=roster.filter(e=>(e.section_ids||[]).includes(sec.id));
    const leader=leaderOf(sec);
    const rest=members.filter(e=>!leader
      ||String(e.discord_id||('name:'+e.name))
        !==String(leader.discord_id||('name:'+leader.name)));
    const subs=sections.filter(x=>x.parent_id===sec.id);
    // The whole section box drags (managers only), not just the
    // ⠿ handle: dragging the box is what people try first, and a
    // handle-only drag read as "cannot move" (2026-12-28).
    return `<div class="org-branch${sec.parent_id?' org-subbranch':''}"${orgDropAttrs(sec.id,'branch')}>
      <div class="org-section${sec.parent_id?' org-subsection':''}"${orgDropAttrs(sec.id,'member')}${isManager()?` draggable="true" data-drag-section="${esc(sec.id)}" ondragstart="orgSectionDragStart(event,this)" ondragend="orgSectionDragEnd(event)"`:''}>`
      +(isManager()?`<span class="org-drag">⠿</span>`:'')
      +`<span>${esc(sec.name)}</span>`
      +managerBtn(`<button type="button" class="org-edit" data-id="${esc(sec.id)}" onclick="openSectionEditor(this)">${t.editSection}</button>`)
      +managerBtn(`<button type="button" class="org-edit" data-parent="${esc(sec.id)}" onclick="openSectionEditor(null,null,{parentId:Number(this.dataset.parent)})">+ ${t.subsection}</button>`)
      +`</div>`
      +(leader?`<div class="org-leader"${orgDropAttrs(sec.id,'leader')}><span class="org-leader-label">${t.leader}</span><div class="org-leader-row">`
               +memberHead(leader,sec.id)
               // Leaders get the same 所属・役割 button as members:
               // without it, someone whose only section is the one
               // they lead had nowhere to set their role.
               +orgEditBtn(leader,`<button type="button" class="org-edit" data-name="${esc(leader.name)}" data-id="${esc(leader.discord_id||'')}" onclick="openMemberOrgEditor(this)">${t.editMemberOrg}</button>`)
               +`<span class="org-drag"${orgDragAttrs(leader,sec.id,true)}>⠿</span></div></div>`:'')
      +`<div class="org-members"${orgDropAttrs(sec.id,'member')}>${rest.map(e=>memberBox(e,sec.id)).join('')}</div>`
      // The band sits between this section and its subsections:
      // dropping a section there inserts it in the middle (the
      // subsections move under it). Dropping on the section box
      // or branch instead nests alongside the subsections.
      +`<div class="org-insert-zone" data-band-parent="${esc(sec.id)}" data-current-label="${esc(t.currentHere)}"${orgDropAttrs(sec.id,'insert')}>${esc((subs.length?t.dropMiddle:t.dropBetween).replace('%s',sec.name))}</div>`
      +(subs.length?`<div class="org-subbranches">${subs.map(branch).join('')}</div>`:'')
      +`</div>`;
  };
  const unassigned=roster.filter(e=>!(e.section_ids||[]).length);
  // No セクション未所属 branch at all when nobody is unassigned.
  const unassignedBranch=(unassigned.length?`<div class="org-branch">
      <div class="org-section org-section-none"${orgDropAttrs(0,'member')}><span>${t.unassignedSection}</span></div>
      <div class="org-members org-members-plain"${orgDropAttrs(0,'member')}>${unassigned.map(e=>memberBox(e,null)).join('')}</div>
    </div>`:'');
  // Add Section sits outside the chart (below it), not as a
  // branch in the tree: inside the chart it read as an existing
  // section (2026-12-28 user).
  const addSectionBtn=`<div class="org-add-outside">`
    +managerBtn(`<button type="button" class="org-edit" onclick="openSectionEditor()">+ ${t.addSection}</button>`)
    +`</div>`;
  const rep0=DATA.representative
    ? (byKey.get(String(DATA.representative.discord_id
        ||('name:'+DATA.representative.name)))
       ||{name:DATA.representative.name,
          discord_id:DATA.representative.discord_id,section_roles:{}})
    : null;
  const repBox=`<div class="org-representative"${orgDropAttrs(-2,'representative')}>`
    +`<span class="org-leader-label">${t.representative}</span>`
    +`<span class="org-rep-drop-hint">${t.dropUnderRep}</span>`
    +(rep0?memberHead(rep0,null)
           +orgEditBtn(rep0,`<button type="button" class="org-edit" data-name="${esc(rep0.name)}" data-id="${esc(rep0.discord_id||'')}" onclick="openMemberOrgEditor(this)">${t.editMemberOrg}</button>`)
           +(isManager()?`<span class="org-drag"${orgDragAttrs(rep0,null,false,true)}>⠿</span>`:'')
         :`<span class="muted">${t.representativeUnset}</span>`)
    +'</div>';
  return `<section class="card" id="members"><h2>${t.orgChart} ${helpBtn('people')}</h2>
    <div class="org"><div class="org-tree"><div class="org-root"${orgDropAttrs(-1,'section-root')}>${esc((DATA.circle_name&&(LANG==='en'?(DATA.circle_name.name_en||DATA.circle_name.name):DATA.circle_name.name))||t.members)}</div>
    ${repBox}
    <div class="org-insert-zone org-insert-root" data-band-parent="" data-current-label="${esc(t.currentHere)}"${orgDropAttrs(-1,'insert-root')}>${t.dropUnderRep}</div>
    <div class="org-branches"${orgDropAttrs(-1,'section-root')}>${sections.filter(x=>!x.parent_id).map(branch).join('')}${unassignedBranch}</div></div></div>${addSectionBtn}</section>`;
}

// Org chart drag & drop: drag a member onto a section to move
// them there, onto the leader slot to make them the leader (the
// old leader stays a member; a section with no leader has no
// leader slot -- set the first leader in the section editor),
// onto セクション未所属 to remove the
// assignment (stepping down if they led it). New sections are
// made with the Add section button, not by dragging. Managers
// may drag anyone; everyone else only their own box, and leader
// drops are manager-only.
let ORG_DRAG=null;
const canDragOrg=e=>isManager()
  ||(canEdit()&&meId()&&String(e.discord_id||'')===meId());
const orgNameBtn=e=>`<button class="linklike" onclick="event.stopPropagation();openMemberRoles(this)" data-name="${esc(e.name)}" data-id="${esc(e.discord_id||'')}">${esc(e.name)}</button>`;
function orgDragAttrs(e,secId,leader,representative){
  if(!canDragOrg(e)) return '';
  return ` draggable="true" ondragstart="orgDragStart(event,this)"`
    +` data-drag-name="${esc(e.name)}" data-drag-id="${esc(e.discord_id||'')}"`
    +` data-drag-from="${secId||''}" data-drag-leader="${leader?'1':''}"`
    +` data-drag-representative="${representative?'1':''}"`;
}
function orgDropAttrs(secId,kind){
  return ` ondragenter="orgDragOver(event,${secId},'${kind}')" ondragover="orgDragOver(event,${secId},'${kind}')" ondragleave="dragLeave(event)"`
    +` ondrop="orgDrop(event,${secId},'${kind}')"`;
}
// Sections themselves drag too (manager-only, whole section
// box): drop on another section's box/branch to nest under it
// alongside its subsections, on the band between a section and
// its subsections to go in the middle (the subsections move
// under the dropped section -- an intermediate section, e.g.
// アドバイザー between Blender and モデリング/アニメーション),
// on the left/right edge of a section box to reorder beside it,
// on the representative box or the band under it to go directly
// under the representative (the other top-level sections move
// under it -- an intermediate section at the root), and on the
// circle name / branches area to bring it back to the top level
// alongside the others. No ◀ ▶ buttons (2026-12-28 user:
// drag as it is, no added buttons). A section cannot go under
// itself or under one of its own subsections (no cycles; the
// backend rejects those too).
let ORG_LAST_DROP=null;
function orgSectionDragStart(ev,el){
  ORG_DRAG={section:Number(el.dataset.dragSection)};
  ORG_LAST_DROP=null;
  document.body.classList.add('org-dragging-section');
  // A band where dropping would change nothing says so instead
  // of silently doing nothing (2026-12-28 user report): the top
  // band for a section already at the top, and a parent's band
  // when the section already sits there with no sibling
  // subsections to go over. When siblings exist, the parent's
  // band stays live -- dropping there is exactly how the
  // section goes in the middle over them.
  const secs=DATA.sections||[];
  const sec=secs.find(x=>x.id===ORG_DRAG.section);
  const cur=sec?(sec.parent_id||null):null;
  document.querySelectorAll('.org-insert-zone').forEach(z=>{
    const bp=z.dataset.bandParent?Number(z.dataset.bandParent):null;
    const adoptable=secs.filter(x=>(x.parent_id||null)===bp
      &&x.id!==ORG_DRAG.section).length;
    if(bp===cur&&!adoptable){z.classList.add('org-insert-current');
      z.dataset.origText=z.textContent;
      z.textContent=z.textContent+'（'+z.dataset.currentLabel+'）';}
  });
  ev.dataTransfer.effectAllowed='move';
  try{ev.dataTransfer.setData('text/plain','section:'+ORG_DRAG.section);}catch(e){}
}
function orgSectionDragEnd(ev){
  document.body.classList.remove('org-dragging-section');
  document.querySelectorAll('.drop-target,.drop-target-branch,.drop-before,.drop-after')
    .forEach(el=>el.classList.remove('drop-target','drop-target-branch','drop-before','drop-after'));
  document.querySelectorAll('.org-insert-current').forEach(z=>{
    z.classList.remove('org-insert-current');
    if(z.dataset.origText)z.textContent=z.dataset.origText;});
  // If the browser accepted the drop (dropEffect 'move') but the
  // drop handler never ran, finish the move from the last valid
  // dragover target instead of silently doing nothing.
  const d=ORG_DRAG, last=ORG_LAST_DROP;
  ORG_DRAG=null; ORG_LAST_DROP=null;
  if(d&&d.section&&last&&Date.now()-last.at<3000
     &&ev.dataTransfer&&ev.dataTransfer.dropEffect==='move')
    moveSectionTo(d.section,last.secId,last.kind);
}
async function moveSectionTo(sectionId,secId,kind){
  const t=T[LANG];
  if(!isManager()){showMessage(managerOnlyText());return;}
  if(!orgSectionDropValid(secId,kind,sectionId)) return;
  const sec=(DATA.sections||[]).find(x=>x.id===sectionId);
  if(!sec) return;
  try{
    if(kind==='representative'||kind==='insert-root'){
      // Directly under the representative: this section becomes
      // the one top-level section and the other top-level
      // sections move under it (an intermediate section at the
      // root, e.g. マネジメント directly under the representative with the
      // other sections below it). Dropping on the circle name
      // or the branches area still just brings a section back
      // to the top level alongside the others.
      await apiPost('/api/sections/'+sec.id+'/move',
        {insert_under_root:true});
    }else if(kind==='insert'){
      // In the middle: under secId, with secId's other
      // subsections moving under this section (one backend call,
      // so the hierarchy never sits half-moved).
      await apiPost('/api/sections/'+sec.id+'/move',
        {insert_under_id:secId});
    }else if(kind==='before'||kind==='after'){
      await apiPost('/api/sections/'+sec.id+'/move',
        kind==='before'?{before_id:secId}:{after_id:secId});
    }else{
      const parent=orgSectionDropParent(secId,kind);
      if((sec.parent_id||null)===parent) return;
      const leader=sec.leader||(sec.leaders&&sec.leaders[0])||null;
      await apiPost('/api/sections/'+sec.id,
        {name:sec.name,parent_id:parent,
         leader_discord_id:leader?(leader.discord_id||''):'',
         leader_name:leader?(leader.name||''):''});
    }
    await reloadData();
  }catch(e){await showMessage(t.failed+': '+e.message);}
}
const orgSectionDropParent=(secId,kind)=>
  (kind==='section-root'||kind==='representative'
   ||kind==='insert-root'||secId===0)?null:secId;
function orgSectionDropValid(secId,kind,dragId){
  const id=dragId||(ORG_DRAG&&ORG_DRAG.section);
  if(!id) return true;
  const parent=orgSectionDropParent(secId,kind);
  if(parent===null) return true;
  return parent!==id&&!sectionDescendantIds(id).has(parent);
}
function orgDragStart(ev,el){
  ORG_DRAG={name:el.dataset.dragName,id:el.dataset.dragId,
    from:el.dataset.dragFrom?Number(el.dataset.dragFrom):null,
    leader:el.dataset.dragLeader==='1',
    representative:el.dataset.dragRepresentative==='1'};
  ev.dataTransfer.effectAllowed='move';
  try{ev.dataTransfer.setData('text/plain',ORG_DRAG.name);}catch(e){}
}
function orgDragOver(ev,secId,kind){
  // Dragging a section to the left/right edge of another
  // section's box reorders it beside that section; the middle
  // of the box nests under it. (Member drags keep 'member'.)
  if(ORG_DRAG&&ORG_DRAG.section&&kind==='member'
     &&ev.currentTarget.classList.contains('org-section')
     &&secId&&secId!==ORG_DRAG.section){
    const r=ev.currentTarget.getBoundingClientRect();
    const x=r.width?(ev.clientX-r.left)/r.width:0.5;
    if(x<0.22) kind='before';
    else if(x>0.78) kind='after';
  }
  // Invalid section drops (own descendant etc.) get no highlight
  // and no preventDefault, so the browser shows them as refused.
  if(ORG_DRAG&&ORG_DRAG.section&&!orgSectionDropValid(secId,kind)){
    ORG_LAST_DROP=null; return;
  }
  if((kind==='section-root'||kind==='insert-root')
     &&!(ORG_DRAG&&ORG_DRAG.section)) return;
  ev.preventDefault();ev.stopPropagation();
  if(ORG_DRAG&&ORG_DRAG.section
     &&ev.currentTarget.classList.contains('org-insert-current')){
    ev.dataTransfer.dropEffect='none'; ORG_LAST_DROP=null; return;
  }
  ev.dataTransfer.dropEffect='move';
  if(ORG_DRAG&&ORG_DRAG.section)
    ORG_LAST_DROP={secId,kind,at:Date.now()};
  document.querySelectorAll('.drop-target,.drop-target-branch,.drop-before,.drop-after')
    .forEach(el=>{if(el!==ev.currentTarget)
      el.classList.remove('drop-target','drop-target-branch','drop-before','drop-after');});
  ev.currentTarget.classList.remove('drop-target','drop-target-branch','drop-before','drop-after');
  ev.currentTarget.classList.add(kind==='branch'?'drop-target-branch'
    :kind==='before'?'drop-before':kind==='after'?'drop-after':'drop-target');}
async function orgDrop(ev,secId,kind){
  ev.preventDefault();ev.stopPropagation();
  ev.currentTarget.classList.remove('drop-target','drop-target-branch','drop-before','drop-after');
  document.body.classList.remove('org-dragging-section');
  const d=ORG_DRAG,last=ORG_LAST_DROP;ORG_DRAG=null;ORG_LAST_DROP=null;
  if(!d) return;
  const t=T[LANG];
  if(d.section){
    await moveSectionTo(d.section,last?last.secId:secId,
                        last?last.kind:kind);
    return;
  }
  if(kind==='section-root'||kind==='insert-root') return;
  if((kind==='leader'||kind==='representative')&&!isManager()){
    showMessage(managerOnlyText());return;}
  if(kind==='representative'){
    // Change of representative by drag; memberships unchanged.
    try{
      await apiPost('/api/representative',
        {discord_id:d.id,name:d.name});
      await reloadData();
    }catch(e){await showMessage(t.failed+': '+e.message);}
    return;
  }
  const entry=(DATA.member_roster||[]).find(e=>d.id&&String(e.discord_id||'')===d.id)
    ||(DATA.member_roster||[]).find(e=>e.name===d.name)||{};
  const sections=DATA.sections||[];
  const target=sections.find(s=>s.id===secId);
  // Assignments after the move: dropping on a section moves the
  // person from the source section to the target (other sections
  // kept); dropping on 未所属 removes the source assignment.
  let assignments=(entry.section_ids||[]).map(id=>({section_id:id,
    role:(entry.section_roles||{})[id]||''}));
  if(secId===0){
    assignments=assignments.filter(a=>a.section_id!==d.from);
  }else if(!assignments.some(a=>a.section_id===secId)){
    assignments=assignments.filter(a=>a.section_id!==d.from);
    assignments.push({section_id:secId,role:''});
  }
  try{
    if(kind==='leader'&&target){
      // Dropping on the leader slot replaces the one leader; the
      // old leader stays a member of the section.
      const cur=target.leader||(target.leaders&&target.leaders[0]);
      if(!(cur&&String(cur.discord_id||'')===String(d.id||'')
           &&(d.id||cur.name===d.name)))
        await apiPost('/api/sections/'+secId,
          {name:target.name,parent_id:target.parent_id||null,
           leader_discord_id:d.id,leader_name:d.name});
    }
    // Stepping down: the leader dragged out of their section (to
    // 未所属 or another section) leaves the section leaderless,
    // and no leader row is shown until one is set again.
    if(d.leader&&d.from&&d.from!==secId){
      const old=sections.find(s=>s.id===d.from);
      if(old)
        await apiPost('/api/sections/'+d.from,
          {name:old.name,parent_id:old.parent_id||null,
           leader_discord_id:'',leader_name:''});
    }
    // The representative dragged elsewhere steps down from the
    // representative slot (manager-only drag, like the leader).
    if(d.representative)
      await apiPost('/api/representative',{discord_id:'',name:''});
    await apiPost('/api/members/section',
      {discord_id:d.id,name:d.name,assignments});
    await reloadData();
  }catch(e){await showMessage(t.failed+': '+e.message);}
}
// Clicking a member in the org chart lists their roles: every
// section they belong to, their role in it, and sections they lead.
function openMemberRoles(btn){
  const t=T[LANG], name=btn.dataset.name, id=btn.dataset.id||'';
  const entry=(DATA.member_roster||[]).find(e=>id&&String(e.discord_id||'')===id)
    ||(DATA.member_roster||[]).find(e=>e.name===name)||{};
  const sections=DATA.sections||[];
  const isLeaderOf=s=>{const l=s.leader||(s.leaders&&s.leaders[0]);
    return !!(l&&id&&String(l.discord_id||'')===id);};
  const isRep=DATA.representative&&id
    &&String(DATA.representative.discord_id||'')===id;
  const rows=orderedSections().filter(s=>(entry.section_ids||[]).includes(s.id)
      ||isLeaderOf(s))
    .map(s=>{
      const isLeader=isLeaderOf(s);
      const role=(entry.section_roles||{})[s.id]||'';
      return `<li>${'　'.repeat(s._depth||0)}${s._depth?'└ ':''}${esc(s.name)}${isLeader?` — ${t.leader}`:''}`
        +(role?`（${esc(role)}）`:'')+'</li>';
    }).join('');
  openModal(`<div class="detail-head"><h2>${esc(name)} — ${t.rolesOf}</h2></div>`
    +(isRep?`<p>${t.representative}</p>`:'')
    +(entry.role?`<p>${t.role}: ${esc(entry.role)}</p>`:'')
    +(rows?`<ul class="role-list">${rows}</ul>`:`<p class="muted">${t.unassignedSection}</p>`)
    +`<div class="tform-actions">`
    +`<button type="button" class="primary" data-name="${esc(name)}" data-id="${esc(id)}" onclick="closeDetail();goMemberBoard(this.dataset.name,this.dataset.id)">${t.seeBoard}</button>`
    +orgEditBtn({name,discord_id:id},`<button type="button" data-name="${esc(name)}" data-id="${esc(id)}" onclick="openMemberOrgEditor(this)">${t.editMemberOrg}</button>`)
    +`<button type="button" onclick="closeDetail()">${t.close}</button></div>`);
}
function orderedSections(){
  // Depth-first, subsections nested as deep as they go; _depth is
  // how far down the hierarchy each section sits. Orphans (parent
  // gone) and any cycle leftovers are appended at depth 0.
  const secs=DATA.sections||[], out=[], seen=new Set();
  const walk=(sec,depth)=>{
    if(seen.has(sec.id)) return;
    seen.add(sec.id);
    out.push({...sec,_depth:depth});
    secs.filter(x=>x.parent_id===sec.id)
      .forEach(x=>walk(x,depth+1));
  };
  secs.filter(x=>!x.parent_id).forEach(x=>walk(x,0));
  secs.forEach(x=>walk(x,0));
  return out;
}
function sectionDescendantIds(id){
  const secs=DATA.sections||[], out=new Set(), stack=[id];
  while(stack.length){
    const cur=stack.pop();
    for(const x of secs)
      if(x.parent_id===cur&&!out.has(x.id)){out.add(x.id);stack.push(x.id);}
  }
  return out;
}
function openMemberOrgEditor(btn){
  const t=T[LANG], name=btn.dataset.name, id=btn.dataset.id||'';
  const entry=(DATA.member_roster||[]).find(e=>String(e.discord_id||'')===id&&id)
    ||(DATA.member_roster||[]).find(e=>e.name===name)||{};
  const mine=new Set(entry.section_ids||[]);
  const known=[...new Set((DATA.member_roster||[])
    .flatMap(e=>[e.role||'',...Object.values(e.section_roles||{})])
    .map(r=>(r||'').trim()).filter(Boolean))].sort();
  openModal(`<div class="detail-head"><h2>${esc(name)} — ${t.section} / ${t.role}</h2></div>
  <form id="memberOrgForm" class="tform" novalidate>
    ${orderedSections().map(sec=>`<label class="org-assign">
      <input type="checkbox" name="sec_${esc(sec.id)}"${mine.has(sec.id)?' checked':''}> ${'　'.repeat(sec._depth||0)}${sec._depth?'└ ':''}${esc(sec.name)}
      <input name="role_${esc(sec.id)}" maxlength="60" list="roleList"
        placeholder="${esc(t.roleInSection)}" value="${esc((entry.section_roles||{})[sec.id]||'')}"></label>`).join('')
      ||`<p class="muted">${t.none}</p>`}
    <datalist id="roleList">${known.map(r=>`<option value="${esc(r)}">`).join('')}</datalist>
    <div class="tform-actions">
      <button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
    <p id="memberOrgResult" class="muted"></p>
  </form>`);
  $('#memberOrgForm').onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#memberOrgResult'), f=ev.target;
    const assignments=(DATA.sections||[])
      .filter(sec=>f['sec_'+sec.id]&&f['sec_'+sec.id].checked)
      .map(sec=>({section_id:sec.id,role:f['role_'+sec.id].value.trim()}));
    try{
      await apiPost('/api/members/section',{discord_id:id,name,assignments});
      closeDetail(true); await reloadData();
    }catch(e){ if(out) out.textContent=t.failed+': '+e.message; }
  };
}
function openSectionEditor(btn,presetLeader,opts){
  const t=T[LANG];
  const sec=btn?(DATA.sections||[]).find(s=>String(s.id)===btn.dataset.id):null;
  const leader=sec?(sec.leader||(sec.leaders&&sec.leaders[0])||null)
    :(presetLeader&&presetLeader.discord_id?presetLeader:null);
  const leaderId=leader?String(leader.discord_id||''):'';
  // Parent may be any section except this one and its own
  // subsections, so subsections can nest as deep as needed.
  const banned=sec?sectionDescendantIds(sec.id):new Set();
  if(sec) banned.add(sec.id);
  const parentOpts=orderedSections().filter(x=>!banned.has(x.id))
    .map(x=>`<option value="${esc(x.id)}"${(sec?sec.parent_id:(opts&&opts.parentId))===x.id?' selected':''}>${'　'.repeat(x._depth||0)}${x._depth?'└ ':''}${esc(x.name)}</option>`).join('');
  // Making this section an intermediate one (e.g. アドバイザー
  // between Blender and モデリング/アニメーション): tick the
  // sections to move under it. Ancestors, descendants, itself
  // and sections already under it cannot be adopted.
  const ancestors=new Set();
  for(let cur=sec&&sec.parent_id;cur;){
    ancestors.add(cur);
    const up=(DATA.sections||[]).find(x=>x.id===cur);
    cur=up?up.parent_id:null;
  }
  const adoptOpts=orderedSections().filter(x=>!banned.has(x.id)
      &&!ancestors.has(x.id)&&(!sec||x.parent_id!==sec.id))
    .map(x=>`<label class="org-assign"><input type="checkbox" name="adopt_${esc(x.id)}"> ${'　'.repeat(x._depth||0)}${x._depth?'└ ':''}${esc(x.name)}</label>`).join('');
  openModal(`<div class="detail-head"><h2>${sec?t.editSection:t.addSection}</h2></div>
  <form id="sectionForm" class="tform" novalidate>
    <label><span>${t.sectionName}${reqMark()}</span><input name="name" maxlength="60" required
      placeholder="${esc(t.sectionPlaceholder)}" value="${esc(sec?sec.name:'')}"></label>
    <label>${t.parentSection}<select name="parent_id">
      <option value="">${t.noParent}</option>
      ${parentOpts}
    </select></label>
    <label class="org-assign"><input type="checkbox" name="in_task_filter"${!sec||sec.in_task_filter!==false?' checked':''}> ${t.inTaskFilter}</label>
    ${adoptOpts?`<div><span class="field-label">${t.adoptSections}</span>${adoptOpts}</div>`:''}
    <label>${t.leader}<select name="leader_discord_id">
      <option value=""${leaderId?'':' selected'}>${t.leaderUnset}</option>
      ${assigneeOptions(leaderId?[leaderId]:[],[])}
    </select></label>
    <div class="tform-actions">
      <button type="submit" class="primary">${t.savePlain}</button>
      ${sec?`<button type="button" id="sectionDelete">${t.deleteSection}</button>`:''}
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
    <p id="sectionResult" class="muted"></p>
  </form>`);
  const out=$('#sectionResult');
  const form=$('#sectionForm');
  form.onsubmit=async ev=>{
    ev.preventDefault();
    const f=ev.target;
    if(!validateRequired(f)){out.textContent=t.requiredMissing;return;}
    const lid=f.leader_discord_id.value;
    const e=(DATA.member_roster||[])
      .find(x=>String(x.discord_id||'')===lid);
    try{
      const saved=await apiPost(sec?'/api/sections/'+sec.id:'/api/sections',
        {name:f.name.value.trim(),
         leader_discord_id:lid,leader_name:e?e.name:'',
         parent_id:f.parent_id.value?Number(f.parent_id.value):null,
         in_task_filter:!!f.in_task_filter.checked});
      const newId=sec?sec.id:saved.id;
      for(const x of (DATA.sections||[])){
        if(!f['adopt_'+x.id]||!f['adopt_'+x.id].checked) continue;
        const xl=x.leader||(x.leaders&&x.leaders[0])||null;
        await apiPost('/api/sections/'+x.id,
          {name:x.name,parent_id:newId,
           leader_discord_id:xl?(xl.discord_id||''):'',
           leader_name:xl?(xl.name||''):'',
           in_task_filter:x.in_task_filter!==false});
      }
      // Dragged in from the representative slot: stepping down
      // from representative happens only once creation succeeds.
      if(opts&&opts.fromRepresentative)
        await apiPost('/api/representative',{discord_id:'',name:''});
      closeDetail(true); await reloadData();
    }catch(e){ if(out) out.textContent=t.failed+': '+e.message; }
  };
  const del=$('#sectionDelete');
  if(del) del.onclick=async ()=>{
    if(!await showConfirm(t.confirmDeleteSection,t.deleteSection,true)) return;
    try{
      await apiPost('/api/sections/'+sec.id+'/delete',{});
      closeDetail(true); await reloadData();
    }catch(e){ if(out) out.textContent=t.failed+': '+e.message; }
  };
}
function filterChips(){
  const t=T[LANG];
  // Period filters first (all / overdue / in period / within
  // 7 days / no due date), then the assignee one last.
  const filters=[['all',t.fAll],['overdue',t.fOverdue],['now',t.fNow],['soon',t.fSoon],['nodate',t.fNoDate],['unassigned',t.fUnassigned]];
  const sections=taskSections();
  const mineTask=mySectionIds().some(id=>sections.some(sec=>sec.id===id));
  const projects=DATA.projects||[];
  const hasNoProject=DATA.tickets.some(x=>!projects.some(p=>p.id===x.project_id));
  const opt=(value,label,current)=>
    `<option value="${esc(value)}"${value===current?' selected':''}>${esc(label)}</option>`;
  // No member filter in My Work: it is already only your own
  // work, so choosing a member there is meaningless
  // (2026-12-30 user instruction). Team keeps it.
  const showMember=SCOPE!=='mine';
  const members=showMember?memberFilterOptions():[];
  const memberValue=showMember?memberFilterValue():'';
  const anyFilter=FILTER!=='all'||!!PROJECT_FILTER||!!SECTION_FILTER||!!memberValue;
  const dropdowns=`<div class="filter-selects">`
    +`<label>${t.project}<select aria-label="${esc(t.project)}" onchange="setProjectFilter(this.value)">`
    +opt('',t.allProjects,PROJECT_FILTER)
    +projects.map(p=>opt(p.id,p.name,PROJECT_FILTER)).join('')
    +(hasNoProject?opt('__none__',t.noProject,PROJECT_FILTER):'')
    +'</select></label>'
    +`<label>${t.section}<select aria-label="${esc(t.section)}" onchange="setSectionFilter(this.value)"${sections.length?'':' disabled'}>`
    +opt('',t.allSections,SECTION_FILTER)
    +(mineTask?opt('mine',t.mySection,SECTION_FILTER):'')
    +sections.map(sec=>opt(String(sec.id),sec.name,SECTION_FILTER)).join('')
    +'</select></label>'
    +(showMember
      ?`<label>${t.member}<select aria-label="${esc(t.member)}" onchange="setMemberFilter(this.value)">`
        +opt('',t.allMembers,memberValue)
        +members.map(m=>opt(m.value,m.name,memberValue)).join('')
        +'</select></label>'
      :'')
    +`<button type="button" class="btn-small" onclick="clearFilters()"${anyFilter?'':' disabled'}>${t.clearFilters}</button></div>`;
  const chips=`<div class="chips">${filters.map(([f,label])=>`<button class="chip ${FILTER===f?'on':''}" onclick="setFilter('${f}')">${label}</button>`).join('')}</div>`;
  // Phone width: tabs + filters filled most of the first
  // screen, so the filter row collapses there (open on wider
  // screens, and whenever a filter is active so it stays
  // visible that the list is narrowed).
  const open=window.innerWidth>640||anyFilter;
  return `<details class="filter-details"${open?' open':''}>`
    +`<summary>${esc(t.filtersLabel)}${anyFilter?' ●':''}</summary>`
    +dropdowns+chips+'</details>';
}
function pageBoard(list){
  const t=T[LANG];
  return `${loginBanner()}
  ${filterChips()}
  <section class="card" id="board"><h2>${t.board} ${helpBtn('board')}</h2>
    ${board(list)}
  </section>`;
}
function pageTimeline(list){
  return `${loginBanner()}${filterChips()}<section class="card" id="timeline"><h2>${T[LANG].timeline} ${helpBtn('timeline')}</h2>${timeline(list,true)}</section>`;
}
function pageWork(list){
  const t=T[LANG];
  const open=list.filter(x=>x.status!=='done'), done=list.filter(x=>x.status==='done');
  // Tickets with no project (or a project that no longer exists)
  // get their own group at the end instead of vanishing.
  const known=new Set((DATA.projects||[]).map(p=>p.id));
  const groups=[...(DATA.projects||[]),
    ...(open.some(x=>!known.has(x.project_id))
      ? [{id:'__none__',name:t.noProject}] : [])];
  let workRendered=0;
  const workTotal=open.length;
  return `${loginBanner()}${filterChips()}<section class="card" id="work"><h2>${t.work} ${helpBtn('work')}</h2>
    ${groups.map(p=>{
      const own=p.id==='__none__'
        ? open.filter(x=>!known.has(x.project_id))
        : open.filter(x=>x.project_id===p.id);
      if(!own.length) return '';
      // Parents are shown too, children indented under them. A parent
      // often lives under another project (Bnder: default) while its
      // children sit in the production project; without pulling the
      // parent in, the list is just orphaned ↳ rows. Ancestors are
      // included as context rows even when filtered out themselves.
      const expanded=new Map(own.map(x=>[x.id,x]));
      for(const x of own){
        let cur=x, seen=new Set();
        while(cur&&cur.parent_id&&!seen.has(cur.id)){
          seen.add(cur.id);
          cur=ticketById(cur.parent_id);
          if(cur&&cur.status!=='deleted') expanded.set(cur.id,cur);
        }
      }
      const ts=treeOrder([...expanded.values()]);
      const budget=Math.max(WORK_SHOWN-workRendered,0);
      workRendered+=Math.min(ts.length,budget);
      return `<h3 id="project-${esc(p.id)}">${esc(p.name)} <span class="muted">${own.length}${t.items}</span></h3>`+ts.slice(0,budget).map(ticketRow).join('');
    }).join('')||`<p class="muted">${t.none}</p>`}
    ${moreBtn(Math.min(WORK_SHOWN,workTotal),workTotal,'showMoreWork()')}
    ${done.length?`<details><summary>${t.doneFold} ${done.length}${t.items}</summary>${treeOrder(done).slice(0,RENDER_CHUNK*2).map(ticketRow).join('')}${done.length>RENDER_CHUNK*2?`<p class="muted">${t.showingOf.replace('%s',RENDER_CHUNK*2).replace('%s',done.length)}</p>`:''}</details>`:''}
    </section>${SCOPE==='mine'?personalSection():''}`;
}
function pagePeople(){
  const t=T[LANG], m=member();
  const mine=(m||MEMBER_ID)?nextTasks(MEMBER_ID,m):[];
  return `
    ${m||MEMBER_ID?`<section class="card next" id="next">
      <p class="sub">${esc(m)} <button type="button" class="btn-small" onclick="clearMember()">× ${t.clear}</button></p>
      ${mine.map(ticketRow).join('')||`<p class="muted">${t.none}</p>`}
    </section>`:''}
    ${orgChartCard()}
    <section class="card" id="load"><h2>${t.load}</h2>
      <p class="sub load-legend"><span class="load-count load-count-assigned">${LOAD_ICONS.assigned}</span>${t.assigned}　<span class="load-count load-count-late">${LOAD_ICONS.late}</span>${t.overdue}　<span class="load-count load-count-nodate">${LOAD_ICONS.nodate}</span>${t.colNoDate}${NO_WAITING?'':`　<span class="load-count load-count-pending">${LOAD_ICONS.pending}</span>${t.pendingPlus}`}</p>
      ${workload()}</section>`;
}
// Team Discussion in the same table style as Assignment
// Pending (2026-12-28 user instruction): title / actions columns,
// actions in their own cell, instead of bullet rows with inline
// buttons. The three states stay as groups.
function pageDecisions(){
  const t=T[LANG], items=DATA.discussions||[];
  const btn=(d,state,label)=>editBtn(
    `<button type="button" onclick="discussionState('${d.id}','${state}')">${label}</button>`);
  const row=d=>`<tr><td class="waiting-title"><button type="button" class="linklike" onclick="openDiscussion('${d.id}')">${esc(d.title)}</button></td>
        <td><div class="waiting-actions">
          ${d.state==='open' ? btn(d,'resolved',t.discResolve)+btn(d,'rejected',t.discReject)
                             : btn(d,'open',t.discRevive)}
        </div></td></tr>`;
  const group=(state,label)=>{
    const list=items.filter(d=>d.state===state);
    return `<h3>${label} <span class="n">${list.length}</span></h3>`
      +(list.length?`<table class="waiting-table"><thead><tr>
        <th>${t.title}</th><th>${t.actions}</th></tr></thead><tbody>`
        +list.map(row).join('')+'</tbody></table>'
        :`<p class="muted">${t.none}</p>`);
  };
  return `<section class="card" id="decisions"><h2>${t.decisions} ${helpBtn('decisions')}</h2>
      <div class="tform-actions">${editBtn(`<button type="button" class="primary" onclick="openCreateTopic()">+ ${t.createTopic}</button>`)}</div>
      <p class="sub">${t.discForum}: ${esc((DATA.discussion_forum||{}).name||'')}</p>
      ${group('open',t.discOpen)}
      ${group('resolved',t.discResolved)}
      ${group('rejected',t.discRejected)}
    </section>`;
}
// Thread title opens a popup: title, description, image, and the
// link into Discord itself.
function openDiscussion(id){
  const t=T[LANG], d=(DATA.discussions||[]).find(x=>x.id===id);
  if(!d) return;
  const btn=(state,label)=>' '+editBtn(
    `<button type="button" class="btn-small" onclick="discussionState('${d.id}','${state}')">${label}</button>`);
  openModal(`<div class="detail-head"><h2>${esc(d.title)}</h2>
    <p class="meta"><a href="${esc(d.url)}" target="_blank" rel="noopener">${t.openInDiscord}</a></p></div>
    ${d.image_url?`<img class="disc-image" src="${esc(d.image_url)}" alt="">`:''}
    ${d.description?`<div class="disc-desc md">${discordMarkdown(d.description)}</div>`:''}
    <div class="tform-actions">${editBtn(`<button type="button" onclick="openEditTopic('${d.id}')">${t.editTopic}</button>`)}
      ${d.state==='open'
      ? btn('resolved',t.discResolve)+btn('rejected',t.discReject)
      : btn('open',t.discRevive)}
      <button type="button" onclick="closeDetail()">${t.close}</button></div>`);
}
async function topicImagePayload(file){
  if(!file) return null;
  if(file.size>8*1024*1024) throw new Error('image > 8MB');
  return {name:file.name,content_type:file.type,
    data_base64:await new Promise((res,rej)=>{
      const r=new FileReader();
      r.onload=()=>res(String(r.result).split(',')[1]||'');
      r.onerror=rej; r.readAsDataURL(file);})};
}
// Edit a forum topic's title, description and image; the save
// writes through to the Discord thread itself (backend
// discussion_update). Description/image only work on topics
// this app's bot created -- Discord will not let a bot edit a
// person's message -- and the form says so up front.
function openEditTopic(id){
  const t=T[LANG], d=(DATA.discussions||[]).find(x=>x.id===id);
  if(!d) return;
  openModal(`<div class="detail-head"><h2>${t.editTopic}</h2></div>
  <form id="topicEditForm" class="tform" novalidate>
    ${noteHtml(t.topicEditShort,t.topicEditNote)}
    <ol class="form-steps">
    <li><label><span>${t.topicTitle}${reqMark()}</span><input name="title" required maxlength="100" value="${esc(d.title)}"></label></li>
    <li><label><span>${t.description}${reqMark()}</span><textarea name="description" rows="5" maxlength="2000" required>${esc(d.description||'')}</textarea></label>
    ${d.image_url?`<img class="disc-image" src="${esc(d.image_url)}" alt="">`:''}
    <label>${t.topicImageReplace}<input type="file" name="image" accept="image/*"></label>
    ${d.image_url?`<label><input type="checkbox" name="remove_image"> ${t.removeTopicImage}</label>`:''}</li>
    <li><div class="tform-actions"><button type="submit" class="primary">${t.saveTopic}</button>
      <button type="button" onclick="backToDiscussion('${d.id}')">${t.cancel}</button></div></li>
    </ol>
    <p id="topicEditResult" class="muted"></p>
  </form>`);
  $('#topicEditForm').onsubmit=async ev=>{
    ev.preventDefault();
    const f=ev.target, out=$('#topicEditResult');
    if(!validateRequired(f)){out.textContent=t.requiredMissing;return;}
    const payload={title:f.title.value.trim(),
      description:f.description.value.trim(),
      remove_image:!!(f.remove_image&&f.remove_image.checked)};
    try{
      const image=await topicImagePayload(
        f.image.files&&f.image.files[0]);
      if(image) payload.image=image;
      await apiPost('/api/discussions/'+encodeURIComponent(d.id)+'/update',payload);
      closeDetail(true); await reloadData();
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}
async function backToDiscussion(id){
  if(await confirmDiscard()) openDiscussion(id);
}
function openCreateTopic(){
  const t=T[LANG];
  const forum=DATA.discussion_forum||{}, tags=forum.tags||[];
  const tagField=tags.length
    ? `<label><span>${t.topicTag}${forum.require_tag?reqMark():''}</span>`
      +`<select name="tag_id"${forum.require_tag?' required':''}>`
      +`<option value="">${t.selectTag}</option>`
      +tags.map(tag=>`<option value="${esc(tag.id)}">${esc(tag.name)}</option>`).join('')
      +'</select></label>' : '';
  // Invitees (2026-12-30): chosen people and holders of chosen
  // roles become thread members from the start, same as the
  // /discuss slash command's invite option.
  const bots=new Set((DATA.bot_member_ids||[]).map(String));
  const people=(DATA.member_roster||[])
    .filter(e=>e.discord_id&&!bots.has(String(e.discord_id)));
  const roles=DATA.invite_roles||[];
  const checkList=(name,items,label)=>items.length
    ? `<fieldset class="invite-list"><legend>${label}</legend>`
      +items.map(x=>`<label><input type="checkbox" name="${name}" value="${esc(x.id)}"> ${esc(x.name)}</label>`).join('')
      +'</fieldset>' : '';
  const inviteField=(people.length||roles.length)
    ? `<details class="invite-field"><summary>${t.topicInvite}</summary>`
      +`<p class="sub">${t.topicInviteNote}</p>`
      +checkList('invite_user_ids',
        people.map(e=>({id:e.discord_id,name:e.name})),
        t.topicInvitePeople)
      +checkList('invite_role_ids',roles,t.topicInviteRoles)
      +'</details>' : '';
  openModal(`<div class="detail-head"><h2>${t.createTopic}</h2></div>
  <form id="topicForm" class="tform" novalidate>
    <label><span>${t.topicTitle}${reqMark()}</span><input name="title" required maxlength="100"></label>
    <label><span>${t.description}${reqMark()}</span><textarea name="description" rows="5" maxlength="2000" required></textarea></label>
    ${tagField}
    ${inviteField}
    <label>${t.topicImage}<input type="file" name="image" accept="image/*"></label>
    <div class="tform-actions"><button type="submit" class="primary">${t.createTopicBtn}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
    <p id="topicResult" class="muted"></p>
  </form>`);
  $('#topicForm').onsubmit=async ev=>{
    ev.preventDefault();
    const f=ev.target, out=$('#topicResult');
    if(!validateRequired(f)){out.textContent=t.requiredMissing;return;}
    const payload={title:f.title.value.trim(),description:f.description.value.trim()};
    if(f.tag_id&&f.tag_id.value) payload.tag_id=f.tag_id.value;
    const checked=name=>[...f.querySelectorAll(
      `input[name="${name}"]:checked`)].map(x=>x.value);
    payload.invite_user_ids=checked('invite_user_ids');
    payload.invite_role_ids=checked('invite_role_ids');
    try{
      const image=await topicImagePayload(
        f.image.files&&f.image.files[0]);
      if(image) payload.image=image;
    }catch(e){out.textContent=t.failed+': '+e.message;return;}
    try{
      await apiPost('/api/discussions/create',payload);
      closeDetail(true); await reloadData();
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}
// Admin settings, gathered in their own tab next to Files
// (2026-12-28 user instruction): every admin-only setting lives
// here and nowhere else -- which role counts as members, role
// import, same-person accounts, the shared drive / knowledge
// base, and which forum topics are pulled from. The tab itself
// only shows for admins, and the API only sends these settings
// to admins.
function pageAdmin(){
  const t=T[LANG];
  if(!isAdmin()) return `<section class="card"><h2>${t.adminScope} ${helpBtn('admin')}</h2>`
    +`<p class="muted">${esc(AUTH&&AUTH.authenticated?adminOnlyText():t.loginRequired)}</p></section>`;
  const mr=DATA.member_role_setting, ds=DATA.drive_setting;
  const links=(DATA.identity_links||{}).links||[];
  const section=(title,body)=>`<section class="card"><h2>${title}</h2>${body}</section>`;
  const btn=(onclick,label)=>`<p><button type="button" class="btn-small" onclick="${onclick}">${label}</button></p>`;
  return `<section class="card"><h2>${t.adminScope} ${helpBtn('admin')}</h2><p class="muted">${esc(adminOnlyText())}</p></section>`
    +(mr?section(t.memberRole,
        `<p class="sub">${esc(mr.role_name||mr.role_id||t.memberRoleUnset)}</p>`
        +noteHtml(t.memberRoleShort,t.memberRoleNote)
        +btn('openMemberRoleSetting()',t.discForumSet)):'')
    +(DATA.role_import?section(t.importRoles,
        noteHtml(t.importRolesShort,t.importRolesNote)
        +btn('openRoleImport()',t.importRoles)):'')
    +(DATA.identity_links?section(t.identityLinks,
        `<p class="sub">${links.length?links.length+t.items:t.identityNone}</p>`
        +btn('openIdentityLinks()',t.identityLinks)):'')
    +section(t.logoSetting,
        noteHtml(t.logoShort,t.logoNote)
        +(DATA.logo?`<p><img class="circle-logo" style="height:48px;max-width:240px;object-fit:contain" src="${esc(API_BASE+'/api/logo?circle='+encodeURIComponent(CIRCLE)+'&v='+encodeURIComponent(DATA.logo.updated_at))}" alt=""></p>`
                   :`<p class="sub">${t.adminUnset}</p>`)
        +btn('openLogoSetting()',t.logoSetting))
    +(DATA.invite_setting?section(t.inviteSetting,
        `<p class="sub">${DATA.invite_setting.auto_url
          ?t.inviteAuto+': '+esc(DATA.invite_setting.auto_url)
          :(DATA.invite_setting.manual_url
            ?t.inviteManual+': '+esc(DATA.invite_setting.manual_url)
            :t.adminUnset)}</p>`
        +btn('openInviteSetting()',t.inviteSetting)):'')
    +(ds?section(t.driveSetting,
        `<p class="sub">${t.driveRoot}: ${esc(ds.root_id||t.adminUnset)}</p>`
        +`<p class="sub">${t.kbUrl}: ${esc(ds.knowledge_base_url||t.adminUnset)}</p>`
        +btn('openDriveSetting()',t.driveSetting)):'')
    +section(t.discForum,
        `<p class="sub">${esc((DATA.discussion_forum||{}).name||t.adminUnset)}</p>`
        +btn('openForumSetting()',t.discForumSet))
    +(DATA.bnder_setting?section(t.bnderSetting,
        `<p class="sub">${t.bnderKey}: ${DATA.bnder_setting.configured?t.bnderConfigured:t.adminUnset}</p>`
        +btn('openBnderSetting()',t.bnderSetting)):'')
    +(DATA.dm_reminder_setting?section(t.dmReminderSetting,
        `<p class="sub">${DATA.dm_reminder_setting.enabled?t.dmOn:t.dmOff}</p>`
        +noteHtml(t.dmReminderShort,bnderOn()?t.dmReminderNote:t.dmReminderNoteNoBnder)
        +btn(`setDmReminders(${DATA.dm_reminder_setting.enabled?'false':'true'})`,
             DATA.dm_reminder_setting.enabled?t.dmTurnOff:t.dmTurnOn)):'')
    +section(t.debugTitle,
        `<p class="muted">${esc(t.debugNote)}</p>`
        +btn('loadDebugInfo()',t.debugLoad)
        +`<div id="debugOut"></div>`);
}
// Debug view (admin only, 2026-12-30): the Activity has no
// DevTools, so the current screen state and the errors the
// frontend captured (this session's buffer plus the batches
// stored server-side) are shown here as copyable text.
let DEBUG_TEXT='';
function debugStateText(){
  const lines=[
    'build: '+(window.PROJECT_TRACKER_BUILD||''),
    'inDiscord: '+IN_DISCORD,
    'circle: '+(CIRCLE||''),
    'scope/page: '+SCOPE+'/'+PAGE,
    'openTicket: '+(OPEN_TICKET||''),
    'auth: authenticated='+(AUTH&&AUTH.authenticated)
      +' member='+(AUTH&&AUTH.is_member_of_circle)
      +' admin='+(AUTH&&AUTH.is_admin),
    'sdkReady: '+DISCORD_SDK_IS_READY,
    'launchDest: '+(_launchDest
      ?_launchDest.guild+'/'+(_launchDest.dest||'board')
      :'none'),
    'customIdPresent: '+params.has('custom_id'),
    'guildIdPresent: '+params.has('guild_id'),
    'hash: '+location.hash,
    'userAgent: '+navigator.userAgent];
  return lines.join('\n');
}
async function loadDebugInfo(){
  const t=T[LANG], out=$('#debugOut');
  if(out) out.innerHTML=`<p class="muted">${esc(t.loading)}</p>`;
  await debugFlush();
  let reports=[];
  try{
    const res=await fetch(API_BASE+'/debug/reports?circle='
      +encodeURIComponent(CIRCLE)+'&limit=50',
      {credentials:'include'});
    const data=await res.json().catch(()=>({}));
    if(!res.ok) throw new Error(data.error||res.status);
    reports=data.reports||[];
  }catch(e){
    if(out) out.innerHTML=`<p class="muted">${esc(t.failed)}: ${esc(e.message)}</p>`;
    return;
  }
  const fmt=e=>new Date(e.ts||0).toISOString()+' ['+e.type+'] '
    +e.message+(e.context?' ('+e.context+')':'')
    +(e.stack?'\n'+e.stack:'');
  const serverLines=reports.flatMap(r=>
    (r.entries||[]).map(fmt));
  DEBUG_TEXT=debugStateText()
    +'\n\n--- this session ---\n'
    +(DEBUG_BUF.length?DEBUG_BUF.map(fmt).join('\n')
      :t.debugNone)
    +'\n\n--- stored reports (newest first) ---\n'
    +(serverLines.length?serverLines.join('\n'):t.debugNone);
  if(out) out.innerHTML=
    `<p><button type="button" class="btn-small" onclick="copyDebugInfo(this)">${esc(t.debugCopy)}</button></p>`
    +`<pre class="debug-pre">${esc(DEBUG_TEXT)}</pre>`;
}
function copyDebugInfo(btn){copyText(DEBUG_TEXT,btn);}
async function setDmReminders(enabled){
  const t=T[LANG];
  try{
    await apiPost('/api/settings/dm-reminders',{enabled});
    await reloadData();
  }catch(e){await showMessage(t.failed+': '+e.message);}
}
// Same-person accounts (admin only): a subaccount often sits in
// the same servers as the main account under a different name,
// so the two are linked by hand here -- never matched by name
// or username. A linked subaccount disappears as a separate
// person from the org chart, roster, assignee candidates and
// counts; its assignments count as the main account's. The
// link is global across the circles sharing this app.
function openIdentityLinks(message){
  const t=T[LANG], data=DATA.identity_links||{};
  const links=data.links||[], candidates=data.candidates||[];
  const aliasIds=new Set(links.map(l=>String(l.alias_id)));
  const primaryIds=new Set(links.map(l=>String(l.primary_id)));
  const label=e=>esc(e.name)
    +(e.username&&e.username!==e.name?` (@${esc(e.username)})`:'');
  const options=list=>`<option value="">${t.selectPerson}</option>`
    +list.map(e=>`<option value="${esc(e.discord_id)}">${label(e)}</option>`).join('');
  const subOpts=options(candidates.filter(e=>
    !aliasIds.has(String(e.discord_id))
    &&!primaryIds.has(String(e.discord_id))));
  const mainOpts=options(candidates.filter(e=>
    !aliasIds.has(String(e.discord_id))));
  const rows=links.map(l=>`<div class="row"><div>`
    +`<div class="t">${t.identityMain}: ${esc(l.primary_name)}${l.primary_username&&l.primary_username!==l.primary_name?` <span class="muted">(@${esc(l.primary_username)})</span>`:''}`
    +` <button type="button" class="btn-small" data-alias="${esc(l.alias_id)}" onclick="unlinkIdentity(this)">${t.identityUnlink}</button></div>`
    +`<div class="muted">${t.identitySub}: ${esc(l.alias_name)}${l.alias_username&&l.alias_username!==l.alias_name?` (@${esc(l.alias_username)})`:''}</div>`
    +`</div></div>`).join('');
  openModal(`<div class="detail-head"><h2>${t.identityTitle}</h2></div>
  <form id="identityForm" class="tform" novalidate>
    ${noteHtml(t.identityShort,t.identityNote)}
    ${rows||`<p class="muted">${t.identityNone}</p>`}
    <ol class="form-steps">
    <li><label><span>${t.identityMain}${reqMark()}</span><select name="primary_id" required>${mainOpts}</select></label></li>
    <li><label><span>${t.identitySub}${reqMark()}</span><select name="alias_id" required>${subOpts}</select></label></li>
    <li><div class="tform-actions"><button type="submit" class="primary">${t.identityLinkBtn}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div></li>
    </ol>
    <p id="identityResult" class="muted">${esc(message||'')}</p>
  </form>`);
  const form=$('#identityForm');
  if(!form) return;
  form.onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#identityResult');
    if(!validateRequired(form)){out.textContent=t.requiredMissing;return;}
    if(form.alias_id.value===form.primary_id.value){
      markInvalid(form.primary_id,true);shakeField(form.primary_id);
      out.textContent=t.identitySame;return;
    }
    try{
      await apiPost('/api/settings/identity-link',{
        action:'link',alias_id:form.alias_id.value,
        primary_id:form.primary_id.value});
      MEMBER='';MEMBER_ID='';
      await reloadData();openIdentityLinks(t.identityLinked);
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}
async function unlinkIdentity(btn){
  const t=T[LANG];
  if(!await showConfirm(t.identityConfirmUnlink,t.identityUnlink,true)) return;
  try{
    await apiPost('/api/settings/identity-link',{
      action:'unlink',alias_id:btn.dataset.alias});
    MEMBER='';MEMBER_ID='';
    await reloadData();openIdentityLinks(t.identityUnlinked);
  }catch(e){await showMessage(t.failed+': '+e.message);}
}
// Per-server shared drive + knowledge-base URL (admin only:
// the setting only arrives in the dashboard payload for admins,
// and the button sits in the admin settings tab). Each server can
// point at a different shared drive; empty = unset, and the
// Files / knowledge-base buttons stay visible but disabled.
function openDriveSetting(){
  const t=T[LANG], s=DATA.drive_setting||{};
  openModal(`<div class="detail-head"><h2>${t.driveSetting}</h2></div>
  <form id="driveForm" class="tform" novalidate>
    ${noteHtml(t.driveRootShort,t.driveRootNote)}
    <ol class="form-steps">
    <li>${s.service_account_email?`<p class="muted">${t.driveSaEmail}: ${esc(s.service_account_email)}</p>`
      :`<p class="muted">${t.driveSaMissing}</p>`}</li>
    <li><label><span>${t.driveRoot}</span><input name="root_id" value="${esc(s.root_id||'')}" placeholder="0AAh… / https://drive.google.com/drive/folders/…"></label>
    <label><span>${t.kbUrl}</span><input name="knowledge_base_url" value="${esc(s.knowledge_base_url||'')}" placeholder="https://…"></label></li>
    <li><div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div></li>
    </ol>
    <p id="driveResult" class="muted"></p>
  </form>`);
  $('#driveForm').onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#driveResult'), f=ev.target;
    try{
      await apiPost('/api/settings/drive',{
        root_id:f.root_id.value.trim(),
        knowledge_base_url:f.knowledge_base_url.value.trim()});
      FILE_PATH=[];FILES_DATA=null;FILES_ERROR='';
      if(SCOPE==='files') SCOPE='team';
      closeDetail(true); await reloadData();
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}

// Server invite link fallback (admin only): normally the bot
// creates a 7-day invite and refreshes it automatically; this
// manual link is only for servers where the bot lacks the
// Create Invite permission.
function openInviteSetting(){
  const t=T[LANG], s=DATA.invite_setting||{};
  openModal(`<div class="detail-head"><h2>${t.inviteSetting}</h2></div>
  <form id="inviteForm" class="tform" novalidate>
    ${noteHtml(t.inviteShort,t.inviteNote)}
    <p class="sub">${s.auto_url?t.inviteAuto+': '+esc(s.auto_url):t.adminUnset}</p>
    <ol class="form-steps">
    <li><label><span>${t.inviteUrlLabel}</span><input name="invite_url" value="${esc(s.manual_url||'')}" placeholder="https://discord.gg/…"></label></li>
    <li><div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div></li>
    </ol>
    <p id="inviteResult" class="muted"></p>
  </form>`);
  $('#inviteForm').onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#inviteResult'), f=ev.target;
    try{
      await apiPost('/api/settings/invite',{
        invite_url:f.invite_url.value.trim()});
      closeDetail(true); await reloadData(); backgroundRefresh(true);
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}
// Per-server Bnder API key (admin only): stored in this
// circle's DB on the server; the dashboard payload only says
// whether one is set, never the key itself.
function openBnderSetting(){
  const t=T[LANG], s=DATA.bnder_setting||{};
  openModal(`<div class="detail-head"><h2>${t.bnderSetting}</h2></div>
  <form id="bnderForm" class="tform" novalidate>
    ${noteHtml(t.bnderKeyShort,t.bnderKeyNote)}
    <p class="sub">${t.bnderKey}: ${s.configured?t.bnderConfigured:t.adminUnset}</p>
    <ol class="form-steps">
    <li><label><span>${t.bnderKey}</span><input name="api_key" type="password" autocomplete="off" placeholder="${esc(t.bnderKeyPlaceholder)}"></label></li>
    <li><div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div></li>
    </ol>
    <p id="bnderResult" class="muted"></p>
  </form>`);
  $('#bnderForm').onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#bnderResult'), f=ev.target;
    try{
      await apiPost('/api/settings/bnder',{api_key:f.api_key.value.trim()});
      closeDetail(true); await reloadData();
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}
// Header logo (admin only, admin settings tab): per-server image
// shown in the header next to the circle name.
function openLogoSetting(message){
  const t=T[LANG];
  openModal(`<div class="detail-head"><h2>${t.logoSetting}</h2></div>
  <form id="logoForm" class="tform" novalidate>
    ${noteHtml(t.logoShort,t.logoNote)}
    ${DATA.logo?`<p><img style="height:64px;max-width:320px;object-fit:contain" src="${esc(API_BASE+'/api/logo?circle='+encodeURIComponent(CIRCLE)+'&v='+encodeURIComponent(DATA.logo.updated_at))}" alt=""></p>`:''}
    <ol class="form-steps">
    <li><label><span>${t.logoChoose}</span><input name="logo" type="file" accept="image/png,image/jpeg,image/gif,image/webp,image/svg+xml"></label></li>
    <li><div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      ${DATA.logo?`<button type="button" id="logoRemove">${t.logoRemove}</button>`:''}
      <button type="button" onclick="closeDetail()">${t.close}</button></div></li>
    </ol>
    <p id="logoResult" class="muted">${esc(message||'')}</p>
  </form>`);
  const form=$('#logoForm');
  form.onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#logoResult'), file=form.logo.files[0];
    if(!file){markInvalid(form.logo,true);shakeField(form.logo);
      out.textContent=t.logoChoose;return;}
    try{
      await apiPost('/api/settings/logo',{
        content_type:file.type,
        data_base64:await new Promise((res,rej)=>{
          const r=new FileReader();
          r.onload=()=>res(String(r.result).split(',')[1]||'');
          r.onerror=rej; r.readAsDataURL(file);})});
      await reloadData();openLogoSetting(t.logoSaved);
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
  const remove=$('#logoRemove');
  if(remove) remove.onclick=async()=>{
    const out=$('#logoResult');
    try{
      await apiPost('/api/settings/logo',{remove:true});
      await reloadData();openLogoSetting(t.logoRemoved);
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}
function openMemberRoleSetting(){
  const t=T[LANG], s=DATA.member_role_setting||{};
  const cur=s.role_id||'';
  openModal(`<div class="detail-head"><h2>${t.memberRole}</h2></div>
  <form id="memberRoleForm" class="tform" novalidate>
    ${noteHtml(t.memberRoleShort,t.memberRoleNote)}
    <ol class="form-steps">
    <li><label><span>${t.memberRole}</span><select name="role_id">
      <option value=""${cur?'':' selected'}>${t.memberRoleUnset}</option>
      ${(s.roles||[]).map(r=>`<option value="${esc(r.id)}"${r.id===cur?' selected':''}>${esc(r.name)}</option>`).join('')}
    </select></label></li>
    <li><div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div></li>
    </ol>
    <p id="memberRoleResult" class="muted"></p>
  </form>`);
  $('#memberRoleForm').onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#memberRoleResult');
    try{
      await apiPost('/api/settings/member-role',{role_id:ev.target.role_id.value});
      closeDetail(true); await reloadData();
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}

// Import Discord roles as sections (admin only: the candidates
// only arrive in the dashboard payload for admins, and the
// button sits in the admin settings tab). Tick the
// roles needed; each becomes a section named after the role --
// roles are often named like sections already -- with its
// holders as members. Re-importing a linked role reuses its
// section (and follows a role rename) instead of duplicating.
function openRoleImport(){
  const t=T[LANG], roles=(DATA.role_import||{}).roles||[];
  const row=r=>`<label class="org-assign role-import-row" data-name="${esc(r.name.toLowerCase())}">
      <input type="checkbox" name="role_id" value="${esc(r.id)}">
      <span class="role-import-name">${esc(r.name)}</span>
      <span class="muted">${esc(r.member_count)}${t.roleMembers}${r.managed?'・'+t.roleManaged:''}${r.linked?'・'+t.roleImported:(r.section_id?'・'+esc(t.roleExistingSection.replace('%s',r.section_name||r.name)):'')}</span>
    </label>`;
  openModal(`<div class="detail-head"><h2>${t.importRolesTitle}</h2></div>
  <form id="roleImportForm" class="tform" novalidate>
    ${noteHtml(t.importRolesShort,t.importRolesNote)}
    ${roles.length?`<ol class="form-steps"><li><label><span>${t.importRolesSearch}</span><input name="q" type="search" oninput="filterRoleImport(this)"></label>
    <div class="tform-actions">
      <button type="button" class="btn-small" onclick="setRoleImportChecks(true)">${t.importRolesAll}</button>
      <button type="button" class="btn-small" onclick="setRoleImportChecks(false)">${t.importRolesNone}</button>
    </div>
    <div class="role-import-list" id="roleImportList">${roles.map(row).join('')}</div>
    <label class="org-assign"><input type="checkbox" name="include_members" checked onchange="this.form.sync_members.disabled=!this.checked"> ${t.importRolesMembers}</label>
    <label class="org-assign"><input type="checkbox" name="sync_members"> ${t.importRolesSync}</label></li>
    <li><div class="tform-actions"><button type="submit" class="primary">${t.importRolesBtn}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div></li></ol>`
    :`<p class="muted">${t.importRolesEmpty}</p>
    <div class="tform-actions"><button type="button" onclick="closeDetail()">${t.close}</button></div>`}
    <p id="roleImportResult" class="muted"></p>
  </form>`);
  const form=$('#roleImportForm');
  if(!form) return;
  form.addEventListener('change',ev=>{
    if(ev.target.name==='role_id'&&ev.target.checked){
      const list=$('#roleImportList');
      if(list) markInvalid(list,false);
    }
  });
  form.onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#roleImportResult');
    const ids=[...form.querySelectorAll('input[name=role_id]:checked')]
      .map(el=>el.value);
    if(!ids.length){
      const list=$('#roleImportList');
      if(list){markInvalid(list,true);shakeField(list);}
      out.textContent=t.importRolesPick;
      return;
    }
    try{
      const res=await apiPost('/api/sections/import-roles',{
        role_ids:ids,
        include_members:!!form.include_members.checked,
        sync_members:!!form.sync_members.checked});
      const done=(res.imported||[]).map(x=>x.name).join('、');
      closeDetail(true); await reloadData();
      if(done) showMessage(t.importRolesDone+': '+done);
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}
function filterRoleImport(input){
  const q=String(input.value||'').trim().toLowerCase();
  document.querySelectorAll('#roleImportList .role-import-row')
    .forEach(row=>{row.style.display=
      (!q||row.dataset.name.includes(q))?'':'none';});
}
function setRoleImportChecks(on){
  document.querySelectorAll('#roleImportList .role-import-row')
    .forEach(row=>{
      if(row.style.display==='none') return;
      const box=row.querySelector('input[name=role_id]');
      if(box) box.checked=!!on;
    });
  if(on){const list=$('#roleImportList'); if(list) markInvalid(list,false);}
}
function openForumSetting(){
  const t=T[LANG], cur=(DATA.discussion_forum||{}).id||'';
  const forums=DATA.discussion_forums||[];
  openModal(`<div class="detail-head"><h2>${t.discForum}</h2></div>
  <form id="forumForm" class="tform" novalidate>
    <label><span>${t.discForum}${reqMark()}</span><select name="forum_id" required>${forums.map(f=>
      `<option value="${esc(f.id)}"${f.id===cur?' selected':''}>${esc(f.name)}</option>`).join('')}</select></label>
    <div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
    <p id="forumResult" class="muted"></p>
  </form>`);
  $('#forumForm').onsubmit=async ev=>{
    ev.preventDefault();
    const out=$('#forumResult');
    if(!validateRequired(ev.target)){out.textContent=t.requiredMissing;return;}
    try{
      await apiPost('/api/discussions/forum',{forum_id:ev.target.forum_id.value});
      closeDetail(true); await reloadData();
    }catch(e){out.textContent=t.failed+': '+e.message;}
  };
}
async function discussionState(id,state){
  if(!canEdit()){showMessage(T[LANG].loginToEdit);return;}
  try{await apiPost('/api/discussions/'+id+'/state',{state});closeDetail(true);await reloadData();}
  catch(e){showMessage(T[LANG].failed+': '+e.message);}
}

// My Work extras: personal tasks kept on this device only (own work list). The board /
// timeline / work list themselves are the same pages as the team's,
// scoped to your tickets.
const personalKey=()=>'pt-personal-'+(CIRCLE||'')+'-'+(meId()||'anon');
// Personal tasks belong to the person: meId() is already the main
// account when a linked subaccount opens the Activity, and tasks
// saved under the subaccount's own key (before linking, or before
// this fold) are merged into the person's list once.
let PERSONAL_MERGED=false;
const personalTasks=()=>{
  let list=[];try{list=JSON.parse(localStorage.getItem(personalKey())||'[]')}catch(e){}
  const accountId=AUTH&&AUTH.discord_id?String(AUTH.discord_id):'';
  if(!PERSONAL_MERGED&&accountId&&meId()&&accountId!==meId()){
    PERSONAL_MERGED=true;
    try{
      const legacyKey='pt-personal-'+(CIRCLE||'')+'-'+accountId;
      const legacy=JSON.parse(localStorage.getItem(legacyKey)||'[]');
      if(Array.isArray(legacy)&&legacy.length){
        const ids=new Set(list.map(x=>x.id));
        list=list.concat(legacy.filter(x=>x&&!ids.has(x.id)));
        localStorage.setItem(personalKey(),JSON.stringify(list));
        localStorage.removeItem(legacyKey);
      }
    }catch(e){}
  }
  return list;
};
function savePersonal(list){try{localStorage.setItem(personalKey(),JSON.stringify(list));}catch(e){}render();}
function addPersonal(ev){ev.preventDefault();
  if(!validateRequired(ev.target))return;
  const v=ev.target.task.value.trim();
  savePersonal([...personalTasks(),{id:Date.now(),title:v,done:false}]);}
function togglePersonal(id){savePersonal(personalTasks().map(x=>x.id===id?{...x,done:!x.done}:x));}
async function deletePersonal(id){
  if(!await showConfirm(T[LANG].confirmDeletePersonal,T[LANG].del,true))return;
  savePersonal(personalTasks().filter(x=>x.id!==id));
}
function personalSection(){
  const t=T[LANG], mine=personalTasks();
  return `<section class="card" id="personal"><h2>${t.personalTasks} ${tip(t.personalNote)}</h2>
      <form class="personal-add" novalidate onsubmit="addPersonal(event)">
        <input name="task" required placeholder="${t.taskPlaceholder}" maxlength="200">
        <button type="submit">${t.addTask}</button></form>
      <ul class="priority" style="position:static;padding:0;border:none">${mine.map(x=>`<li class="${x.done?'done-task':''}">
        <label><input type="checkbox" ${x.done?'checked':''} onchange="togglePersonal(${x.id})"> ${esc(x.title)}</label>
        <button class="linklike muted" onclick="deletePersonal(${x.id})">×</button></li>`).join('')||`<li class="muted">${t.none}</li>`}</ul>
    </section>`;
}
// Shared-drive files: Google Drive-like list (folders first),
// operated through the backend service account so members need
// no Google login. Member-only (Activity auto-auth).
