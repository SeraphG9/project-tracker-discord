// project-tracker frontend core: state, routing, config.
// Loaded first; then i18n.js, board.js, ticket.js, people.js,
// files.js, main.js (see index.html loader). Plain scripts
// sharing one global scope, no build step.
// project-tracker frontend (static, GitHub Pages). API on the hosting provider.
// Circle is identified by numeric Discord guild ID in the URL:
//   ?circle=<guild_id> (the example circle)
//   ?circle=<guild_id> (the other circle)
//   ?circle=<guild_id> (Example Circle C)
// The ID is an identifier only, not authentication.
//
// Two scopes, one level above the pages (2026-12-28 user
// instruction): チームの状態 (the circle) and 自分の作業 (you) are
// separate tab groups, each with its own board / timeline / work
// list. The team scope also has people and decisions pages.
//   #team/board|timeline|work|people|decisions
//   #mine/board|timeline|work
//   #files  #admin (admin settings, admins only)
// One page, one responsibility. Board first; priority tasks sit in
// the side sidebar, own tasks only. Reminders are the bot's job,
// not this page's; assignment-pending lives on the board.
// Assignment Pending is its own page at the same level as the
// board (2026-12-28 user instruction): it is not a board status
// and not an appendage below the board. Amanatsu does not show it.
// Clicking a ticket anywhere opens a sidebar with only the fields a
// person needs: title, status, period, assignees, description.
// No mechanical system statuses (agreement state etc.) are shown.
const params = new URLSearchParams(location.search);
// Discord Activity (Embedded App SDK): Discord adds frame_id (and
// guild_id / channel_id) to the launch URL. Inside Discord the
// circle is the guild the Activity was launched in, the API is
// reached through the /pt URL mapping (Developer Portal:
// /pt -> example.com/api/project-tracker), and the user is
// authenticated automatically -- no login button anywhere.
// In a plain browser the page is view-only unless a session from
// before already exists; editing happens from the Activity.
// frame_id is the usual marker, but it can be lost on the way
// (a same-origin navigation that dropped the query, a relaunch
// carrying a previous hash): the Activity iframe always lives
// on <client_id>.discordsays.com, so that host is Discord too
// (2026-12-29: opened from the Activity yet told to open it
// from the Activity). The SDK itself still needs frame_id;
// people.js recovers the session from the cached token first
// and only then touches the SDK.
const IN_DISCORD = params.has('frame_id')
  || /\.discordsays\.com$/.test(location.hostname);
// The circle identifier is attached from the start: Discord puts
// guild_id (and channel_id) on the Activity launch URL, and the
// pinned launch button's custom_id also carries the guild ID
// ("launch-project-tracker:<guild_id>", verified by the
// Interactions endpoint against the interaction's guild_id).
// Inside Discord the launch guild wins over any circle/custom_id
// parameter, so a button pinned in one server can never open
// another server's board. The custom_id parameter of a launch
// link (discord.com/activities/<app>?custom_id=<guild_id>, or
// the button form above) is the fallback for DM launches, which
// have no guild_id.
// DM reminder buttons carry their destination in the custom_id
// ("launch-project-tracker:<guild_id>:ticket:<id>:<n>",
// "...:waiting:<n>", or "...:timeline:<n>" for a milestone DM
// where Bnder is not introduced): pressing one launches the
// Activity (never a browser URL, whose parameters would be
// visible and rewriteable) and it opens on that ticket /
// 担当依頼中 page / timeline.
const _digits=v=>(/^\d+$/.test(v||'')?v:'');
const _launchDest=(()=>{const c=params.get('custom_id')||'';
  // waiting / timeline / ticket:<id>[:<dm index>] are the DM
  // reminder forms; ticket:<id>:comment:<n> and
  // page:<scope>-<page> carry a shared link's destination
  // through the "open in Discord" redirect, which used to
  // drop everything but the circle (2026-12-30 user report:
  // the Activity opened, but not on the linked ticket).
  const m=c.match(/^launch-project-tracker:(\d+):(?:(waiting|timeline)|ticket:(\d+)(?::comment:(\d+)|:\d+)?|page:(team|mine|files|admin)-(board|waiting|timeline|work|people|decisions))$/);
  return m?{guild:m[1],
            scope:m[5]||'team',
            page:m[2]||m[6]||'board',
            ticket:m[3]?Number(m[3]):null,
            comment:m[4]?Number(m[4]):null}:null;})();
const _customGuild=(()=>{const c=params.get('custom_id')||'';
  if(_launchDest) return _launchDest.guild;
  const m=c.match(/^launch-project-tracker:(\d+)$/);
  return m?m[1]:_digits(c);})();
// let, not const: a DM launch whose custom_id destination
// Discord did not hand over starts with no circle and resolves
// it from the pending destination recorded when the DM was sent.
let CIRCLE = IN_DISCORD
  ? (_digits(params.get('guild_id')) || _customGuild
     || _digits(params.get('circle')))
  : (_digits(params.get('circle')) || _digits(params.get('guild_id'))
     || _customGuild);
// Circle switching (2026-12-30 user instruction): a launch
// from inside a server (guild_id on the URL, or the SDK's
// launch guild resolved at startup) stays fixed to that
// server. A launch with no server context -- from a DM or
// from My Apps -- may switch between the registered circles
// the person belongs to; the header circle name then acts
// as a dropdown. server_launch marks a reload that came
// from a server launch but lost guild_id on the way (a
// button press destination in another circle), so it stays
// fixed too. Membership itself is enforced server-side on
// every request; this only decides whether the switcher
// is offered.
let CIRCLE_SWITCHABLE = IN_DISCORD
  && !_digits(params.get('guild_id'))
  && !params.get('server_launch');
// Deployment-specific values live in config.js (loaded before
// this file; see config.js for the fields). Code is shared
// between deployments; only config.js differs.
const PT_CONFIG = window.PROJECT_TRACKER_CONFIG || {};
const API_BASE = window.PROJECT_TRACKER_API_BASE ??
  (IN_DISCORD ? '/pt'
   : ['localhost','127.0.0.1'].includes(location.hostname) ? ''
   : PT_CONFIG.apiBase || 'https://example.com/api/project-tracker');
// Session header fallback: the Activity session cookie is
// not retained in every Discord client (2026-12-29:
// "session-cookie: not retained" after successful token
// exchange and session restore, with the documented cookie
// attributes). The auth endpoints therefore also return the
// signed session in JSON; keep it in sessionStorage (beside
// the Discord access token already held there) and send it
// as X-PT-Session on every API call. The cookie is still set
// and used where retained (logo <img>, plain links); the
// backend takes the newest valid session of the two.
// Debug capture (2026-12-30 user consultation): inside the
// Discord Activity there is no DevTools, so errors are kept
// in a small ring buffer and posted to the server, where an
// admin reads them in 管理者設定 -> デバッグ. Tokens are
// redacted before anything is stored or sent; the report
// call itself is never captured (no failure loop), and a
// failed flush just drops the batch.
const DEBUG_BUF=[];
let _debugFlushAt=0;
const debugRedact=s=>String(s==null?'':s)
  .replace(/(token|secret|password|access_token|refresh_token)(["'=:\s]+)[^"'\s,&}]+/gi,'$1$2[redacted]')
  .slice(0,2000);
function debugPush(type,message,stack,context){
  try{
    DEBUG_BUF.push({ts:Date.now(),type:type,
      message:debugRedact(message),
      stack:debugRedact(stack||''),
      context:debugRedact(context||''),
      build:String(window.PROJECT_TRACKER_BUILD||''),
      scope:(typeof SCOPE!=='undefined'?SCOPE:''),
      page:(typeof PAGE!=='undefined'?PAGE:'')});
    if(DEBUG_BUF.length>50) DEBUG_BUF.splice(0,DEBUG_BUF.length-50);
    if(DEBUG_BUF.length>=10) debugFlush();
  }catch(e){}
}
async function debugFlush(){
  const now=Date.now();
  if(!DEBUG_BUF.length||!CIRCLE||now-_debugFlushAt<15000)
    return;
  _debugFlushAt=now;
  const entries=DEBUG_BUF.splice(0,20);
  try{
    await fetch(API_BASE+'/debug/report?circle='
      +encodeURIComponent(CIRCLE),
      {method:'POST',credentials:'include',
       headers:{'Content-Type':'application/json'},
       body:JSON.stringify({entries:entries})});
  }catch(e){/* dropped on purpose: never loop */}
}
setInterval(debugFlush,30000);
window.addEventListener('error',ev=>{
  debugPush('error',ev.message||'error',
    ev.error&&ev.error.stack,
    (ev.filename||'')+':'+(ev.lineno||''));});
window.addEventListener('unhandledrejection',ev=>{
  const r=ev.reason;
  debugPush('rejection',(r&&r.message)||r,r&&r.stack,'');});
const _consoleError=console.error.bind(console);
console.error=function(){
  _consoleError.apply(null,arguments);
  debugPush('console',
    Array.from(arguments).map(a=>
      a&&a.message?a.message:String(a)).join(' '),
    (Array.from(arguments).find(a=>a&&a.stack)||{}).stack,'');
};
const PT_SESSION_KEY='pt_session_token';
function cachedSessionToken(){
  try{return sessionStorage.getItem(PT_SESSION_KEY)||'';}
  catch(e){return '';}
}
function cacheSessionToken(token){
  try{
    if(token) sessionStorage.setItem(PT_SESSION_KEY,token);
    else sessionStorage.removeItem(PT_SESSION_KEY);
  }catch(e){}
}
const _ptFetch=window.fetch.bind(window);
window.fetch=function(input,init){
  const url=typeof input==='string'?input
    :(input&&input.url)||'';
  const isApi=API_BASE?url.startsWith(API_BASE)
    :url.startsWith('/api/')||url.startsWith('/auth/');
  const token=isApi?cachedSessionToken():'';
  if(token){
    init=Object.assign({},init);
    const headers=new Headers(
      init.headers||(typeof input!=='string'&&input.headers)||{});
    if(!headers.has('X-PT-Session'))
      headers.set('X-PT-Session',token);
    init.headers=headers;
  }
  const result=_ptFetch(input,init);
  // Failed API calls go to the debug buffer (never the debug
  // report call itself). Only method/path/status: no bodies,
  // no query values beyond the path.
  if(isApi&&url.indexOf('/debug/')<0){
    const method=(init&&init.method)||'GET';
    const path=url.split('?')[0];
    result.then(res=>{
      if(!res.ok) debugPush('api',
        method+' '+path+' -> '+res.status,'','');
    },e=>debugPush('api',
      method+' '+path+' -> '+(e&&e.message||e),'',''));
  }
  return result;
};
const $=s=>document.querySelector(s);
// Discord Activity CSP (verified 2026-12-28 from the
// discordsays.com response headers): script-src 'self'
// 'unsafe-eval' 'nonce-...' with NO 'unsafe-inline'. The proxy
// nonces inline <script> elements, so the loader in index.html
// runs, but inline event handler attributes (onclick=... in the
// templates below and in index.html) are silently blocked --
// tabs and popups did nothing inside Discord while the same
// page worked in a browser. Convert every inline handler to a
// real listener as soon as its element enters the DOM.
// 'unsafe-eval' is in the policy, so the Function constructor
// is allowed; handler code keeps its `this` and `event`, and
// returning false still prevents the default action.
const INLINE_EVENTS=['click','keydown','change','input','submit','pointerdown',
  'dragstart','dragover','dragleave','drop','dragend','dragenter','scroll'];
function convertInlineHandlers(root){
  if(!root||root.nodeType!==1) return;
  for(const el of [root,...root.querySelectorAll('*')]){
    for(const ev of INLINE_EVENTS){
      const code=el.getAttribute('on'+ev);
      if(code==null) continue;
      el.removeAttribute('on'+ev);
      let fn;
      try{fn=new Function('event',code);}
      catch(e){console.error('inline handler',ev,code,e);continue;}
      el.addEventListener(ev,function(event){
        if(fn.call(this,event)===false){
          event.preventDefault();event.stopPropagation();
        }
      });
    }
  }
}
convertInlineHandlers(document.body);
new MutationObserver(muts=>{
  for(const m of muts)
    for(const n of m.addedNodes) convertInlineHandlers(n);
}).observe(document.body,{childList:true,subtree:true});
let DATA=null, LANG=params.get('lang')==='en'?'en':'ja', FILTER='all', SECTION_FILTER='', PROJECT_FILTER='', AUTH=null, MEMBER='', MEMBER_ID='', LAST_FOCUS=null;
// Timeline scale: unit (all/year/month/week/day) and the
// window's first day (null = the unit's default around today).
let TL_UNIT='week', TL_START=null, TL_VIEW=null, TL_SCROLL_LEFT=0;
const TEAM_PAGES=['board','waiting','timeline','work','people','decisions'];
const MINE_PAGES=['board','waiting','timeline','work'];
// File folder path in the hash (#files/<encoded path>), so
// returning from the edit page lands in the original folder.
// The path is [{id,name},...] from the shared-drive root.
function encodeFilePath(path){
  const clean=(Array.isArray(path)?path:[]).slice(0,32)
    .filter(f=>f&&f.id)
    .map(f=>({id:String(f.id).slice(0,200),
              name:String(f.name||'').slice(0,300)}));
  return clean.length
    ?encodeURIComponent(JSON.stringify(clean)):'';
}
function decodeFilePath(raw){
  try{
    const path=JSON.parse(decodeURIComponent(raw||''));
    if(!Array.isArray(path)) return [];
    return path.slice(0,32)
      .filter(f=>f&&typeof f.id==='string'&&f.id)
      .map(f=>({id:f.id.slice(0,200),
                name:String(f.name||'').slice(0,300)}));
  }catch(e){return [];}
}
// Legacy hashes (#board, #mine, #waiting, ...) land on the
// corresponding scope/page.
// Shareable ticket URLs: #team/board/ticket/<id> opens that ticket's
// popup; .../ticket/<id>/comment/<n> also jumps to comment n.
function routeFromHash(){
  const p=(location.hash||'').slice(1);
  if(!p||p==='board') return ['team','board',null,null,[]];
  if(p==='waiting') return ['team','waiting',null,null,[]];
  if(p==='mine') return ['mine','board',null,null,[]];
  const parts=p.split('/');
  const [a,b]=parts;
  let scope='team',page='board';
  if(a==='files'||a==='admin'){scope=a;page='board';}
  else if(a==='team'&&TEAM_PAGES.includes(b)){scope='team';page=b;}
  else if(a==='mine'&&MINE_PAGES.includes(b)){scope='mine';page=b;}
  else if(TEAM_PAGES.includes(a)){scope='team';page=a;}
  let ticketId=null,commentNum=null;
  const ti=parts.indexOf('ticket');
  if(ti>=0&&parts[ti+1]) ticketId=Number(parts[ti+1])||null;
  const ci=parts.indexOf('comment');
  if(ci>=0&&parts[ci+1]) commentNum=Number(parts[ci+1])||null;
  const filePath=a==='files'&&parts[1]
    ?decodeFilePath(parts.slice(1).join('/')):[];
  return [scope,page,ticketId,commentNum,filePath];
}
let [SCOPE,PAGE,HASH_TICKET,HASH_COMMENT,INITIAL_FILE_PATH]
  =routeFromHash();
// A DM reminder button's destination (in the launch custom_id)
// is the initial route. It wins over any hash already on the
// URL (2026-12-29: a relaunched Activity frame can still carry
// the previous session's hash, and honouring it made the
// reminder button open the board instead of its ticket). Only
// a launch guild that is a different server blocks it (a
// forwarded button must not open another server's ticket).
if(_launchDest
   &&(!_digits(params.get('guild_id'))
      ||_digits(params.get('guild_id'))===_launchDest.guild)){
  SCOPE=_launchDest.scope;PAGE=_launchDest.page;
  HASH_TICKET=_launchDest.ticket;
  HASH_COMMENT=_launchDest.comment;
}
// the other circle shows no Assignment Pending (display only; data is kept).
// Servers that show no Assignment Pending (display only; data is
// kept). From config.js, refreshed from the dashboard payload
// (server-side NO_WAITING_CIRCLES) once it loads.
const noWaitingFor=circle=>
  (PT_CONFIG.noWaitingCircles||[]).map(String).includes(String(circle||''));
let NO_WAITING=noWaitingFor(CIRCLE);
let OPEN_TICKET=null, OPEN_COMMENT=null;
const hashFor=()=>{
  if(SCOPE==='files'){
    const path=(typeof FILE_PATH!=='undefined')
      ?encodeFilePath(FILE_PATH):'';
    return '#files'+(path?'/'+path:'');
  }
  return '#'+SCOPE+'/'+PAGE
    +(OPEN_TICKET?'/ticket/'+OPEN_TICKET
      +(OPEN_COMMENT?'/comment/'+OPEN_COMMENT:''):'');
};
// Hash is a shareable-URL nicety, never a precondition for
// rendering: if history access throws inside the Activity
// frame, navigation must still happen.
const setHash=()=>{try{history.replaceState(null,'',hashFor());}catch(e){}};
