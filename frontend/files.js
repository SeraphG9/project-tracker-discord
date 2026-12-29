// Shared-drive file tab: browse, preview, checkout, upload.
let FILE_PATH=[], FILES_DATA=null, FILES_LOADING=false, FILES_ERROR='';
const fileFolderId=()=>FILE_PATH.length?FILE_PATH[FILE_PATH.length-1].id:'';
async function loadFiles(){
  if(FILES_LOADING) return;
  FILES_LOADING=true; FILES_ERROR='';
  try{
    const q=fileFolderId()?'&folder_id='+encodeURIComponent(fileFolderId()):'';
    const res=await fetch(API_BASE+'/api/files?circle='
      +encodeURIComponent(CIRCLE)+q,{credentials:'include'});
    const data=await res.json().catch(()=>({}));
    if(!res.ok) throw new Error(data.detail||data.error||res.status);
    FILES_DATA=data;
  }catch(e){FILES_ERROR=e.message||String(e);FILES_DATA=null;}
  FILES_LOADING=false;
  if(SCOPE==='files') render();
}
function openFileFolder(id,name){
  FILE_PATH.push({id,name}); FILES_DATA=null; render(); loadFiles();
}
function fileCrumb(index){
  FILE_PATH=FILE_PATH.slice(0,index+1); FILES_DATA=null; render(); loadFiles();
}
const fmtSize=n=>{
  if(n===undefined||n===null||n==='') return '—';
  n=Number(n);
  if(n<1024) return n+' B';
  if(n<1024*1024) return (n/1024).toFixed(1)+' KB';
  if(n<1024*1024*1024) return (n/1024/1024).toFixed(1)+' MB';
  return (n/1024/1024/1024).toFixed(2)+' GB';
};
const fmtModified=iso=>iso?new Date(iso).toLocaleString(
  LANG==='ja'?'ja-JP':'en-US',{dateStyle:'medium',timeStyle:'short'}):'';
function pageFiles(){
  const t=T[LANG], cfg=DATA.files||{};
  if(!cfg.enabled) return `<section class="card"><h2>${t.filesTitle} ${helpBtn('files')}</h2><p class="muted">${t.filesNotConfigured}</p></section>`;
  if(!canEdit()) return `<section class="card"><h2>${t.filesTitle} ${helpBtn('files')}</h2><p class="muted">${t.filesLogin}</p></section>`;
  if(!cfg.configured) return `<section class="card"><h2>${t.filesTitle} ${helpBtn('files')}</h2><p class="muted">${t.filesNotConfigured}</p></section>`;
  if(!FILES_DATA&&!FILES_LOADING&&!FILES_ERROR) setTimeout(loadFiles,0);
  const crumbs=[`<button class="linklike" onclick="fileCrumb(-1)">${t.rootFolder}</button>`]
    .concat(FILE_PATH.map((f,i)=>
      `<button class="linklike" onclick="fileCrumb(${i})">${esc(f.name)}</button>`))
    .join(' / ');
  const lockBadge=lock=>{
    if(!lock) return '';
    const who=lock.owner_name||'';
    const label=lock.mine?t.checkedOutMine
      :lock.via==='child'?t.checkedOutChild.replace('%s',who)
      :t.checkedOutBy.replace('%s',who);
    const since=lock.started?' ・ '+fmtModified(
      new Date(lock.started*1000).toISOString()):'';
    const ro=lock.readonly?' ・ '+t.driveReadonly:'';
    return ` ・ 🔒 ${esc(label)}${esc(since)}${esc(ro)}`;
  };
  const lockButtons=(f,lock)=>{
    if(!lock) return '';
    let html='';
    if(lock.mine)
      html+=`<button type="button" class="btn-small" data-lock-id="${esc(lock.file_id)}" onclick="checkinDriveFile(this)">${t.checkin}</button>`;
    else if(isAdmin())
      html+=`<button type="button" class="btn-small" data-lock-id="${esc(lock.file_id)}" data-owner="${esc(lock.owner_name||'')}" onclick="forceReleaseDriveFile(this)">${t.forceRelease}</button>`;
    return html;
  };
  const rows=(FILES_DATA&&FILES_DATA.files||[]).map(f=>{
    const isFolder=f.mimeType==='application/vnd.google-apps.folder';
    const lock=f.lock||null;
    const lockedOther=!!lock&&!lock.mine;
    const resume=!!lock&&lock.mine&&lock.via==='self';
    const editDisabled=lockedOther||(!!lock&&!resume);
    const dis=cond=>cond?' disabled':'';
    const nameBtn=isFolder
      ?`<button class="linklike" data-id="${esc(f.id)}" data-name="${esc(f.name)}" onclick="openFileFolder(this.dataset.id,this.dataset.name)">📁 ${esc(f.name)}</button>`
      :`<a href="${esc(API_BASE+'/api/files/open?circle='+encodeURIComponent(CIRCLE)+'&file_id='+encodeURIComponent(f.id)+'&download=1')}" target="_blank" rel="noopener" data-id="${esc(f.id)}" data-name="${esc(f.name)}" data-mime="${esc(f.mimeType||'')}" data-size="${esc(f.size||'')}" data-modified="${esc(f.modifiedTime||'')}" data-version="${esc(f.version||'')}" data-link="${esc(f.webViewLink||'')}" onclick="return openDriveFile(event,this)">${esc(f.name)}</a>`;
    return `<div class="row"><div><div class="t">${nameBtn}</div>
      <div class="meta">${esc(fmtModified(f.modifiedTime))}${isFolder?'':' ・ '+fmtSize(f.size)}${lockBadge(lock)}</div></div>
      <div class="right">
        ${isFolder?`<button type="button" class="btn-small" data-id="${esc(f.id)}" data-name="${esc(f.name)}" onclick="editDriveFolderOnDevice(this)"${dis(editDisabled)}>${resume?t.resumeEdit:t.editFolderOnDevice}</button>`:''}
        ${isFolder?'':`${previewKind(f.name,f.mimeType||'')?`<button type="button" class="btn-small" data-id="${esc(f.id)}" data-name="${esc(f.name)}" data-mime="${esc(f.mimeType||'')}" data-size="${esc(f.size||'')}" data-modified="${esc(f.modifiedTime||'')}" data-version="${esc(f.version||'')}" data-link="${esc(f.webViewLink||'')}" onclick="previewDriveFile(this)">${t.previewFile}</button>`:''}<button type="button" class="btn-small" data-id="${esc(f.id)}" data-name="${esc(f.name)}" data-mime="${esc(f.mimeType||'')}" data-size="${esc(f.size||'')}" data-modified="${esc(f.modifiedTime||'')}" data-version="${esc(f.version||'')}" data-link="${esc(f.webViewLink||'')}" onclick="editDriveFileOnDevice(this)"${dis(editDisabled)}>${resume?t.resumeEdit:t.editOnDevice}</button>`}
        ${lockButtons(f,lock)}
        <button type="button" class="btn-small" data-id="${esc(f.id)}" data-name="${esc(f.name)}" onclick="renameDriveFile(this)"${dis(!!lock)}>${t.renameFile}</button>
        <button type="button" class="btn-small" data-id="${esc(f.id)}" data-name="${esc(f.name)}" onclick="moveDriveFile(this)"${dis(!!lock)}>${t.moveFile}</button>
        ${isFolder?'':`<button type="button" class="btn-small" data-id="${esc(f.id)}" onclick="replaceDriveFile(this)"${dis(lockedOther)}>${t.replaceFile}</button>`}
        <button type="button" class="btn-small" data-id="${esc(f.id)}" data-name="${esc(f.name)}" onclick="trashDriveFile(this)"${dis(!!lock)}>${t.trashFile}</button>
      </div></div>`;
  }).join('');
  const folderLock=(FILES_DATA&&FILES_DATA.folder_lock)||null;
  const folderLockedOther=!!folderLock&&!folderLock.mine;
  const folderResume=!!folderLock&&folderLock.mine
    &&folderLock.via==='self';
  return `<section class="card"><h2>${t.filesTitle} ${helpBtn('files')}</h2>
    ${localFilesPanel()}
    <p>${crumbs}</p>
    ${folderLock?`<p class="meta">🔒 ${esc(folderLock.mine?t.checkedOutMine:t.checkedOutBy.replace('%s',folderLock.owner_name||''))}${folderLock.readonly?' ・ '+esc(t.driveReadonly):''}</p>`:''}
    <p><button type="button" class="btn-small" onclick="createDriveFolder()"${folderLockedOther?' disabled':''}>${t.newFolder}</button>
    <label class="btn-small" style="cursor:${folderLockedOther?'default':'pointer'};${folderLockedOther?'opacity:.45':''}">${t.uploadFile}<input type="file" multiple hidden onchange="uploadDriveFiles(this)"${folderLockedOther?' disabled':''}></label>
    <label class="btn-small" style="cursor:${folderLockedOther?'default':'pointer'};${folderLockedOther?'opacity:.45':''}">${t.uploadFolder}<input type="file" multiple webkitdirectory hidden onchange="uploadDriveFolder(this)"${folderLockedOther?' disabled':''}></label>
    <button type="button" class="btn-small" onclick="FILES_DATA=null;loadFiles()">${t.reloadFiles}</button>
    ${FILE_PATH.length?`<button type="button" class="btn-small" data-id="${esc(FILE_PATH[FILE_PATH.length-1].id)}" data-name="${esc(FILE_PATH[FILE_PATH.length-1].name)}" onclick="editDriveFolderOnDevice(this)"${folderLockedOther||(folderLock&&!folderResume)?' disabled':''}>${folderResume?t.resumeEdit:t.editFolderOnDevice}</button>`:''}
    ${folderLock&&folderLock.mine?`<button type="button" class="btn-small" data-lock-id="${esc(folderLock.file_id)}" onclick="checkinDriveFile(this)">${t.checkin}</button>`:''}
    ${folderLockedOther&&isAdmin()?`<button type="button" class="btn-small" data-lock-id="${esc(folderLock.file_id)}" data-owner="${esc(folderLock.owner_name||'')}" onclick="forceReleaseDriveFile(this)">${t.forceRelease}</button>`:''}</p>
    ${FILES_ERROR?`<p class="muted">${esc(t.failed)}: ${esc(FILES_ERROR)}</p>`:''}
    ${FILES_LOADING?`<p class="muted">${t.loading}</p>`:rows||`<p class="muted">${t.none}</p>`}
  </section>`;
}
// Clicking a file: the user wants it opened by the app
// associated with its extension on their device (Windows etc.),
// not rendered in the browser, and a save there reflected back
// to Drive if possible (2026-12-28). Browsers cannot launch the
// associated app, so the closest real behaviour is:
//  - File System Access (Chromium desktop): choose a save
//    location, write the file there, then watch that file while
//    this page stays open; a save in the associated app is
//    reflected back to Drive automatically (direct resumable upload,
//    Drive-version conflict check). The user opens the written
//    file themselves.
//  - Otherwise (Discord Activity iframe may refuse the picker,
//    Firefox/Safari/mobile): download (attachment), so the
//    browser does not render it; the user opens the download
//    with the associated app and uses Replace to reflect a save.
// Executables only ever download (earlier instruction), and
// Google-native files download as an export (PDF/xlsx/PNG)
// whose save cannot reflect back.
const EXECUTABLE_EXTS=new Set(('exe msi bat cmd com scr pif ps1 psm1 vbs vbe js jse wsf wsh hta jar apk dmg pkg deb rpm sh bash zsh run bin dll sys ocx cpl inf reg lnk url scf gadget application appref-ms xbap xap air workflow command terminal action app ipa').split(' '));
const isExecutableFile=(name,mime)=>{
  const ext=(name.split('.').pop()||'').toLowerCase();
  return EXECUTABLE_EXTS.has(ext)
    ||/x-msdownload|x-msi|x-executable|x-sh|shellscript|x-bat|msdos|java-archive|android.package-archive|x-apple-diskimage/.test(mime||'');
};
let LOCAL_FILES=[];
const localSession=id=>LOCAL_FILES.find(x=>x.fileId===id);
function localFilesPanel(){
  const t=T[LANG];
  if(!LOCAL_FILES.length) return '';
  const status=x=>x.state==='conflict'?t.localConflict
    :x.state==='syncing'?t.localSyncing
    :x.state==='synced'?t.localSynced
    :x.state==='error'?t.localError+(x.error?': '+x.error:'')
    :t.localWatching;
  return `<div class="local-files"><h3>${t.localFiles}</h3>`
    +LOCAL_FILES.map(x=>`<div class="row"><div><div class="t">${esc(x.name)}</div>`
      +`<div class="meta">${esc(status(x))}</div></div><div class="right">`
      +(x.state==='conflict'
        ?`<button type="button" class="btn-small" onclick="syncLocalFile('${esc(x.fileId)}',true)">${t.localOverwrite}</button>`
        :`<button type="button" class="btn-small" onclick="syncLocalFile('${esc(x.fileId)}',false)">${t.localSyncNow}</button>`)
      +`<button type="button" class="btn-small" onclick="stopLocalFile('${esc(x.fileId)}')">${t.localStop}</button>`
      +'</div></div>').join('')
    +'</div>';
}
async function stopLocalFile(id){
  const t=T[LANG], x=localSession(id);
  if(!x) return;
  // Check-in: reflect the last save first; if that fails the
  // lock stays, so the only copy is never deleted unreflected.
  await syncLocalFile(id,false);
  if(x.state==='conflict'||x.state==='error'){
    await showMessage(t.failed+': '+(x.error||t.localConflict));
    return;
  }
  try{
    await fetch(API_BASE+'/api/files/edit-end?circle='
      +encodeURIComponent(CIRCLE),{method:'POST',
      headers:{'Content-Type':'application/json',
        'X-Edit-Token':x.editToken||''},body:'{}'});
  }catch(e){}
  LOCAL_FILES=LOCAL_FILES.filter(y=>y.fileId!==id);
  let deleted=false;
  try{
    if(x.handle&&typeof x.handle.remove==='function'){
      await x.handle.remove(); deleted=true;
    }
  }catch(e){}
  FILES_DATA=null;
  if(SCOPE==='files') await loadFiles();
  await showMessage(t.checkedIn
    +(deleted?'':' '+t.localDeleteManual));
}
async function syncLocalFile(id,force){
  const x=localSession(id);
  if(!x||x.state==='syncing') return;
  x.state='syncing'; x.error='';
  if(SCOPE==='files') render();
  try{
    const file=await x.handle.getFile();
    const data=await uploadWithFallback(file,
      {mode:'replace',file_id:x.fileId,
       mime_type:x.mime||file.type||'application/octet-stream',
       expected_version:x.driveVersion||'',
       expected_modified_time:x.driveModified||'',
       force:!!force});
    x.driveVersion=String(data.version||x.driveVersion||'');
    x.driveModified=data.modifiedTime||x.driveModified;
    const after=await x.handle.getFile();
    x.localModified=after.lastModified; x.localSize=after.size;
    x.pendingModified=null; x.pendingSize=null;
    x.state='synced';
    FILES_DATA=null;
    if(SCOPE==='files') await loadFiles();
  }catch(e){
    // apiPost throws the backend detail; a version conflict is
    // the one case the user must decide on (overwrite or not).
    x.state=(e.status===409||e.code==='drive file changed')
      ?'conflict':'error';
    x.error=e.message||String(e);
  }
  if(SCOPE==='files') render();
}
// Poll the written files: a save in the associated app changes
// size/mtime. Wait for one stable reading first (apps write in
// pieces), then reflect. Runs while the app page stays open.
setInterval(async()=>{
  for(const x of [...LOCAL_FILES]){
    if(x.state==='syncing'||x.state==='conflict') continue;
    let file;
    try{file=await x.handle.getFile();}catch(e){continue;}
    if(file.lastModified===x.localModified&&file.size===x.localSize){
      x.pendingModified=null; x.pendingSize=null; continue;
    }
    if(x.pendingModified===file.lastModified
        &&x.pendingSize===file.size){
      x.pendingModified=null; x.pendingSize=null;
      syncLocalFile(x.fileId,false);
    }else{
      x.pendingModified=file.lastModified; x.pendingSize=file.size;
      if(x.state==='synced'){x.state='watching';
        if(SCOPE==='files') render();}
    }
  }
},3000);

// In-app preview (2026-12-29): inside the Discord Activity,
// opening a file used to kick the device browser into a
// download (showSaveFilePicker is refused in the Activity
// iframe, and external links go through openExternalLink).
// Images/PDF/text/audio/video and Google-native files now
// preview inside the Activity: bytes come through our API
// (member auth, no Google URL, so Activity CSP cannot block
// them) and render from a blob URL. Editing still needs the
// device app, so that stays a separate explicit button.
const PREVIEW_EXTS={
  image:new Set('png jpg jpeg gif webp svg bmp avif ico'.split(' ')),
  pdf:new Set(['pdf']),
  text:new Set('txt md markdown csv tsv json jsonl log srt ass vtt ini cfg conf yaml yml toml xml html htm css js ts py rb sh bat ps1 c h cpp hpp java go rs'.split(' ')),
  audio:new Set('mp3 wav wave ogg oga m4a aac flac opus'.split(' ')),
  video:new Set('mp4 webm m4v mov ogv'.split(' '))};
function previewKind(name,mime){
  mime=(mime||'').toLowerCase();
  if(mime==='application/vnd.google-apps.document'
      ||mime==='application/vnd.google-apps.presentation'
      ||mime==='application/vnd.google-apps.spreadsheet')
    return 'pdf';
  if(mime==='application/vnd.google-apps.drawing') return 'image';
  if(mime.startsWith('application/vnd.google-apps.')) return '';
  if(isExecutableFile(name,mime)) return '';
  // Layered/source formats carry image/* mimes but browsers
  // cannot render them; they go to Edit on Device instead.
  if(/\.(psd|ai|sketch|xcf|blend|cpr|aup3?|flp|als)$/i.test(name)
      ||/photoshop|illustrator/.test(mime)) return '';
  if(mime.startsWith('image/')) return 'image';
  if(mime==='application/pdf') return 'pdf';
  if(mime.startsWith('audio/')) return 'audio';
  if(mime.startsWith('video/')) return 'video';
  if(mime.startsWith('text/')||mime==='application/json')
    return 'text';
  if(/wordprocessingml\.document|msword|opendocument\.text/.test(mime)) return 'docx';
  if(/spreadsheetml\.sheet|ms-excel|opendocument\.spreadsheet/.test(mime)) return 'xlsx';
  if(/presentationml\.presentation|ms-powerpoint|opendocument\.presentation/.test(mime)) return 'pptx';
  const ext=(name.split('.').pop()||'').toLowerCase();
  if(ext==='docx'||ext==='doc'||ext==='odt'||ext==='rtf') return 'docx';
  if(ext==='xlsx'||ext==='xls'||ext==='ods') return 'xlsx';
  if(ext==='pptx'||ext==='ppt'||ext==='odp') return 'pptx';
  for(const kind of Object.keys(PREVIEW_EXTS))
    if(PREVIEW_EXTS[kind].has(ext)) return kind;
  return '';
}
let PREVIEW_URL='';
let PREVIEW_TOKEN=0;
function closePreview(){
  PREVIEW_TOKEN++;
  const d=$('#previewDlg');
  if(PREVIEW_URL){URL.revokeObjectURL(PREVIEW_URL);PREVIEW_URL='';}
  if(d&&d.open)d.close();
  if(!$('#detail').open)
    document.documentElement.classList.remove('modal-open');
}
// Preview renderers by kind, split out of previewDriveFile.
// ctx: {t, el, id, name, mime, kind, body, alive, fetchPreview}
async function previewOffice(ctx){
  const {t,kind,body,name,alive,fetchPreview}=ctx;
  // Staged display (2026-12-29): Drive conversion takes a
  // while, so show the extraction view first with a
  // converting banner on top, and swap to the faithful PDF
  // (PDF.js canvas; the browser PDF viewer does not render
  // inside the Activity iframe) once conversion finishes.
  body.innerHTML=`<div class="preview-stage-note" role="status">`
    +`<span class="preview-spinner" aria-hidden="true"></span>`
    +`<span>${esc(t.previewConverting)}</span></div>`
    +`<div class="preview-stage-body">`
    +(kind==='pptx'?'':`<p class="muted">${t.previewLoading}</p>`)
    +`</div>`;
  const note=body.querySelector('.preview-stage-note');
  const stage=body.querySelector('.preview-stage-body');
  let switched=false, extracted=false, rawBlob=null;
  const rawPromise=kind==='pptx'?null:fetchPreview('raw')
    .then(async({blob})=>{
      rawBlob=blob;
      if(!alive()||switched)return;
      await renderOfficePreview(kind,blob,stage);
      extracted=true;})
    .catch(()=>{});
  try{
    const {blob,mode}=await fetchPreview('1');
    if(!alive())return;
    if(mode==='converted'
        ||(blob.type||'').includes('application/pdf')){
      switched=true;
      const stageHtml=body.innerHTML;
      body.innerHTML='';
      try{await renderPdfPreview(blob,body,name,alive);}
      catch(e){
        if(!alive())return;
        body.innerHTML=stageHtml;
        const n=body.querySelector('.preview-stage-note');
        if(n)n.outerHTML=
          `<p class="muted preview-fallback-note">${esc(t.previewPdfFailed)}</p>`;
        if(!extracted&&kind!=='pptx'){
          const st=body.querySelector('.preview-stage-body');
          if(st&&rawBlob)await renderOfficePreview(kind,rawBlob,st)
            .catch(()=>{});}}
      return;
    }
    // Conversion failed: keep / build the extraction view.
    await rawPromise;
    if(!alive())return;
    if(!extracted){
      if(kind==='pptx')throw new Error(t.previewFallbackNote);
      await renderOfficePreview(kind,blob,stage);
    }
    if(note)note.outerHTML=
      `<p class="muted preview-fallback-note">${esc(t.previewFallbackNote)}</p>`;
  }catch(e){
    await rawPromise;
    if(!alive())return;
    if(extracted){
      if(note)note.outerHTML=
        `<p class="muted preview-fallback-note">${esc(t.previewPdfFailed)}</p>`;
      return;
    }
    throw e;
  }
  return;

}
async function previewText(ctx,blob){
  const {t,el,id,name,mime,body}=ctx;
  const buf=await blob.arrayBuffer();
  let text;
  try{text=new TextDecoder('utf-8',{fatal:true}).decode(buf);}
  catch(e){text=new TextDecoder('shift_jis').decode(buf);}
  if(text.length>500000){
    body.innerHTML=`<pre class="preview-text">${esc(text.slice(0,500000))}</pre>`
      +`<p class="muted">${t.previewTruncated}</p>`;
    return;
  }
  body.innerHTML=`<textarea class="preview-editor" spellcheck="false">${esc(text)}</textarea>`
    +`<div class="preview-save-row"><button type="button" class="btn-small" id="previewSaveBtn">${t.saveToDrive}</button>`
    +`<span class="muted" id="previewSaveState"></span></div>`;
  const editor=body.querySelector('.preview-editor');
  const saveBtn=body.querySelector('#previewSaveBtn');
  const state=body.querySelector('#previewSaveState');
  let expectedVersion=el.dataset.version||'';
  let expectedModified=el.dataset.modified||'';
  saveBtn.onclick=async()=>{
    saveBtn.disabled=true; state.textContent='';
    const file=new File([editor.value],name,
      {type:mime||'text/plain'});
    const payload={mode:'replace',file_id:id,
      mime_type:mime||'text/plain',
      expected_version:expectedVersion,
      expected_modified_time:expectedModified};
    try{
      let data;
      try{data=await uploadWithFallback(file,payload);}
      catch(e){
        if(e.status!==409&&e.code!=='drive file changed')throw e;
        if(!await showConfirm(t.saveConflict,t.saveToDrive,true))
          {saveBtn.disabled=false;return;}
        data=await uploadWithFallback(file,{...payload,force:true});
      }
      expectedVersion=String(data.version||expectedVersion);
      expectedModified=data.modifiedTime||expectedModified;
      el.dataset.version=expectedVersion;
      el.dataset.modified=expectedModified;
      state.textContent=t.savedToDrive;
      FILES_DATA=null;
      if(SCOPE==='files')loadFiles();
    }catch(e){state.textContent=t.failed+': '+e.message;}
    saveBtn.disabled=false;
  };
  return;

}
async function previewMedia(ctx,blob){
  const {kind,body,name,alive}=ctx;
  if(kind==='pdf'){
    await renderPdfPreview(blob,body,name,alive);
    return;
  }
  if(PREVIEW_URL)URL.revokeObjectURL(PREVIEW_URL);
  PREVIEW_URL=URL.createObjectURL(blob);
  if(kind==='image')
    body.innerHTML=`<img class="preview-img" src="${PREVIEW_URL}" alt="${esc(name)}">`;
  else if(kind==='audio')
    body.innerHTML=`<audio class="preview-media" controls src="${PREVIEW_URL}"></audio>`;
  else if(kind==='video')
    body.innerHTML=`<video class="preview-media" controls playsinline src="${PREVIEW_URL}"></video>`;

}
async function previewDriveFile(el){
  const t=T[LANG], id=el.dataset.id, name=el.dataset.name||'file';
  const mime=el.dataset.mime||'', size=Number(el.dataset.size||0);
  const kind=previewKind(name,mime);
  if(!kind) return;
  const d=$('#previewDlg');
  const head=`<div class="preview-head"><div><div class="t">${esc(name)}</div>`
    +`<div class="meta">${esc(fmtModified(el.dataset.modified))}`
    +(size?' ・ '+fmtSize(size):'')+`</div></div>`
    +`<div class="right">`
    +`<button type="button" class="btn-small" id="previewEditBtn">${t.editOnDevice}</button>`
    +`<button type="button" class="btn-small" id="previewDlBtn">${t.downloadFile}</button>`
    +(el.dataset.link?`<button type="button" class="btn-small" id="previewDriveBtn">${t.openInDrive}</button>`:'')
    +`<button type="button" class="btn-small" id="previewCloseBtn">${t.close}</button>`
    +`</div></div>`
    +`<p class="muted preview-note">${kind==='text'?t.textEditNote
      :(kind==='docx'||kind==='xlsx'||kind==='pptx')?t.officePreviewNote
      :mime.startsWith('application/vnd.google-apps.')?t.googlePreviewNote
      :t.previewEditNote}</p>`;
  d.innerHTML=head+`<div class="preview-body"><p class="muted">${(kind==='docx'||kind==='xlsx'||kind==='pptx')?t.previewConverting:t.previewLoading}</p></div>`;
  document.documentElement.classList.add('modal-open');
  if(!d.open)d.showModal();
  d.querySelector('#previewCloseBtn').onclick=closePreview;
  d.querySelector('#previewEditBtn').onclick=()=>{
    closePreview(); editDriveFileOnDevice(el);};
  const driveBtn=d.querySelector('#previewDriveBtn');
  if(driveBtn)driveBtn.onclick=async()=>{
    try{await openExternal(el.dataset.link);}
    catch(e){await showMessage(t.failed+': '+e.message);}};
  d.querySelector('#previewDlBtn').onclick=async()=>{
    try{await downloadDriveFile(id);}
    catch(e){await showMessage(t.failed+': '+e.message);}};
  d.oncancel=ev=>{ev.preventDefault();closePreview();};
  d.onclick=ev=>{
    const r=d.getBoundingClientRect();
    if(ev.clientX<r.left||ev.clientX>r.right
       ||ev.clientY<r.top||ev.clientY>r.bottom) closePreview();};
  const body=d.querySelector('.preview-body');
  if(size>100*1024*1024){
    body.innerHTML=`<p class="muted">${t.previewTooLarge}</p>`;return;}
  const token=++PREVIEW_TOKEN;
  const alive=()=>d.open&&token===PREVIEW_TOKEN;
  const fetchPreview=async mode=>{
    const res=await fetch(API_BASE+'/api/files/open?circle='
      +encodeURIComponent(CIRCLE)+'&file_id='
      +encodeURIComponent(id)+'&preview='+mode,
      {credentials:'include'});
    if(!res.ok){
      const data=await res.json().catch(()=>({}));
      throw new Error(data.detail||data.error||res.status);}
    return {blob:await res.blob(),
      mode:res.headers.get('x-pt-preview')||''};};
  try{
    const ctx={t,el,id,name,mime,kind,body,alive,fetchPreview};
    if(kind==='docx'||kind==='xlsx'||kind==='pptx'){
      await previewOffice(ctx); return;
    }
    const {blob}=await fetchPreview('1');
    if(!alive())return;
    if(kind==='text'){ await previewText(ctx,blob); return; }
    await previewMedia(ctx,blob);
  }catch(e){
    if(alive())body.innerHTML=`<p class="muted">${esc(t.failed)}: ${esc(e.message)}</p>`;
  }
}
// PDF rendering with bundled PDF.js (Apache-2.0, vendor/):
// the browser's built-in PDF viewer (blob-URL iframe/embed)
// does not render inside the Discord Activity iframe, leaving
// a blank frame, so pages are drawn to canvas instead. Pages
// render lazily as they scroll into view; zoom re-renders.
async function renderPdfPreview(blob,body,name,alive){
  const t=T[LANG];
  await loadVendorLib('pdf.min.js','pdfjsLib');
  const lib=window.pdfjsLib;
  const build=encodeURIComponent(window.PROJECT_TRACKER_BUILD||'');
  lib.GlobalWorkerOptions.workerSrc=
    'vendor/pdf.worker.min.js?v='+build;
  const data=new Uint8Array(await blob.arrayBuffer());
  const pdf=await lib.getDocument({data,
    cMapUrl:'vendor/pdfjs-cmaps/',cMapPacked:true,
    standardFontDataUrl:'vendor/pdfjs-fonts/'}).promise;
  if(alive&&!alive()){pdf.destroy();return;}
  body.innerHTML=`<div class="preview-pdfbar">`
    +`<button type="button" class="btn-small" data-act="prev">${t.pdfPrevPage}</button>`
    +`<span class="preview-pdfpage"></span>`
    +`<button type="button" class="btn-small" data-act="next">${t.pdfNextPage}</button>`
    +`<span class="preview-pdfzoom">`
    +`<button type="button" class="btn-small" data-act="out" aria-label="${t.pdfZoomOut}">−</button>`
    +`<button type="button" class="btn-small" data-act="fit">${t.pdfFitWidth}</button>`
    +`<button type="button" class="btn-small" data-act="in" aria-label="${t.pdfZoomIn}">＋</button>`
    +`</span></div>`
    +`<div class="preview-pdfpages" role="document" aria-label="${esc(name)}"></div>`;
  const bar=body.querySelector('.preview-pdfbar');
  const pagesEl=body.querySelector('.preview-pdfpages');
  const pageLabel=bar.querySelector('.preview-pdfpage');
  const total=pdf.numPages;
  let zoom=1, current=1;
  const holders=[];
  const fitScale=page=>{
    const w=pagesEl.clientWidth-24;
    return Math.max(0.2,w/page.getViewport({scale:1}).width);};
  const setLabel=()=>{pageLabel.textContent=
    t.pdfPageOf.replace('%s',current).replace('%s',total);};
  setLabel();
  async function renderPage(i){
    const h=holders[i-1];
    if(!h||h.dataset.rendering===String(zoom))return;
    h.dataset.rendering=String(zoom);
    const page=await pdf.getPage(i);
    if(alive&&!alive())return;
    const scale=fitScale(page)*zoom;
    const dpr=Math.min(window.devicePixelRatio||1,2);
    const vp=page.getViewport({scale:scale*dpr});
    const cssVp=page.getViewport({scale});
    let canvas=h.querySelector('canvas');
    if(!canvas){canvas=document.createElement('canvas');
      h.appendChild(canvas);}
    canvas.width=Math.floor(vp.width);
    canvas.height=Math.floor(vp.height);
    canvas.style.width=Math.floor(cssVp.width)+'px';
    canvas.style.height=Math.floor(cssVp.height)+'px';
    h.style.minHeight='';
    await page.render({canvasContext:canvas.getContext('2d'),
      viewport:vp}).promise;
    h.dataset.rendered=String(zoom);
  }
  for(let i=1;i<=total;i++){
    const h=document.createElement('div');
    h.className='preview-pdfpage-holder';
    h.dataset.page=i;
    h.style.minHeight='60dvh';
    pagesEl.appendChild(h);
    holders.push(h);
  }
  const io=new IntersectionObserver(entries=>{
    for(const en of entries){
      if(en.isIntersecting)
        renderPage(Number(en.target.dataset.page))
          .catch(()=>{});
    }},{root:pagesEl,rootMargin:'600px 0px'});
  holders.forEach(h=>io.observe(h));
  pagesEl.addEventListener('scroll',()=>{
    const mid=pagesEl.scrollTop+pagesEl.clientHeight/2;
    let best=1;
    for(const h of holders)
      if(h.offsetTop<=mid)best=Number(h.dataset.page);
    if(best!==current){current=best;setLabel();}
  },{passive:true});
  const goTo=i=>{
    current=Math.min(total,Math.max(1,i));
    holders[current-1].scrollIntoView({block:'start'});
    setLabel();};
  bar.addEventListener('click',ev=>{
    const act=ev.target.dataset&&ev.target.dataset.act;
    if(!act)return;
    if(act==='prev')goTo(current-1);
    else if(act==='next')goTo(current+1);
    else{
      zoom=act==='fit'?1
        :Math.min(4,Math.max(0.4,zoom*(act==='in'?1.25:0.8)));
      holders.forEach(h=>{delete h.dataset.rendering;});
      renderPage(current).catch(()=>{});
      holders.forEach(h=>{
        const r=h.getBoundingClientRect();
        const pr=pagesEl.getBoundingClientRect();
        if(r.bottom>pr.top-600&&r.top<pr.bottom+600)
          renderPage(Number(h.dataset.page)).catch(()=>{});});
    }});
  await renderPage(1);
}
// Office view-only preview with bundled OSS libraries, loaded
// lazily from this origin only when needed (Activity CSP blocks
// external CDNs): mammoth.js (BSD-2-Clause) for .docx,
// SheetJS (Apache-2.0) for .xlsx/.xls, PDF.js (Apache-2.0)
// for converted/PDF pages. Licenses in vendor/.
const _libLoaded={};
function loadVendorLib(name,globalName){
  if(window[globalName])return Promise.resolve();
  if(!_libLoaded[name])_libLoaded[name]=new Promise((resolve,reject)=>{
    const sc=document.createElement('script');
    sc.src='vendor/'+name+'?v='
      +encodeURIComponent(window.PROJECT_TRACKER_BUILD||'');
    sc.onload=resolve; sc.onerror=()=>reject(new Error(name));
    document.body.appendChild(sc);});
  return _libLoaded[name];
}
async function renderOfficePreview(kind,blob,body){
  const buf=await blob.arrayBuffer();
  if(kind==='docx'){
    await loadVendorLib('mammoth.min.js','mammoth');
    const result=await window.mammoth.convertToHtml({arrayBuffer:buf});
    // Strip anything scriptable from the converted HTML.
    const doc=new DOMParser().parseFromString(result.value,'text/html');
    doc.querySelectorAll('script,iframe,object,embed,link,meta')
      .forEach(n=>n.remove());
    doc.querySelectorAll('*').forEach(n=>{
      [...n.attributes].forEach(a=>{
        if(/^on/i.test(a.name)
            ||((a.name==='href'||a.name==='src')
               &&/^\s*javascript:/i.test(a.value)))
          n.removeAttribute(a.name);});});
    body.innerHTML=`<div class="preview-doc">${doc.body.innerHTML}</div>`;
    return;
  }
  await loadVendorLib('xlsx.full.min.js','XLSX');
  const wb=window.XLSX.read(buf,{type:'array'});
  const sheetName=wb.SheetNames[0];
  const rows=window.XLSX.utils.sheet_to_json(
    wb.Sheets[sheetName],{header:1,defval:''});
  const shown=rows.slice(0,200);
  body.innerHTML=`<p class="muted">${esc(sheetName)}</p>`
    +'<div class="preview-sheet-wrap"><table class="preview-sheet">'
    +shown.map(r=>'<tr>'+r.slice(0,30)
      .map(c=>`<td>${esc(String(c))}</td>`).join('')+'</tr>').join('')
    +'</table></div>'
    +(rows.length>200?`<p class="muted">${T[LANG].previewTruncated}</p>`:'');
}
function editDriveFileOnDevice(el){
  openDriveFile({preventDefault(){}},el,true);
}
async function openEditSessionPage(data){
  const base=PT_CONFIG.editPageUrl
    ||(API_BASE.startsWith('http')
       ?new URL(API_BASE).origin+'/project-tracker-edit.html'
       :'https://example.com/project-tracker-edit.html');
  return openExternal(
    base+'#t='+encodeURIComponent(data.token)
    +'&circle='+encodeURIComponent(CIRCLE)
    +'&lang='+encodeURIComponent(LANG));
}
// Folder form of Edit on Device (2026-12-29): the whole tree
// is written out together so dependent files (a .blend and
// its textures) stay together; the edit page watches the
// folder and reflects changes, new files and new subfolders.
// The single-file option above stays as it was.
async function editDriveFolderOnDevice(el){
  const t=T[LANG];
  try{
    const data=await apiPost('/api/files/edit-link',
      {folder_id:el.dataset.id});
    const opened=await openEditSessionPage(data);
    if(opened) await showMessage(t.editSessionOpened
      +(data.readonly_failed?' '+t.readonlyFailedWarn
        .replace('%s',data.readonly_failed):''));
  }catch(e){
    await showMessage(t.failed+': '+e.message);
  }
}
async function downloadDriveFile(id){
  const data=await apiPost('/api/files/open-link',
    {file_id:id,download:true});
  if(IN_DISCORD) await openExternal(data.url);
  else window.open(data.url,'_blank','noopener');
}
function openDriveFile(event,link,forceEdit){
  event.preventDefault();
  if(!forceEdit&&previewKind(link.dataset.name||'',link.dataset.mime||'')){
    previewDriveFile(link); return false;}
  const t=T[LANG], id=link.dataset.id, name=link.dataset.name||'file';
  const mime=link.dataset.mime||'', size=Number(link.dataset.size||0);
  (async()=>{
    try{
      // Inside the Activity the save picker is refused, so
      // "Edit on Device" opens an edit-session page in the
      // device browser instead (2026-12-29): a one-file,
      // 12-hour token in the URL fragment; that page writes
      // the file to a chosen location, watches it, and
      // reflects every save back to Drive. No manual Replace.
      if(IN_DISCORD&&!isExecutableFile(name,mime)
          &&!mime.startsWith('application/vnd.google-apps.')
          &&size<=100*1024*1024){
        const data=await apiPost('/api/files/edit-link',{file_id:id});
        const opened=await openEditSessionPage(data);
        if(opened) await showMessage(t.editSessionOpened
          +(data.readonly_failed?' '+t.readonlyFailedWarn
            .replace('%s',data.readonly_failed):''));
        return;
      }
      const localEdit=!isExecutableFile(name,mime)
        &&!mime.startsWith('application/vnd.google-apps.')
        &&size<=100*1024*1024
        &&typeof window.showSaveFilePicker==='function';
      if(!localEdit){
        if(size>100*1024*1024&&!isExecutableFile(name,mime)
            &&!mime.startsWith('application/vnd.google-apps.'))
          await showMessage(t.localTooLarge);
        await downloadDriveFile(id);
        return;
      }
      // Checkout first (2026-12-29): the lock is what stops
      // other members editing the same file meanwhile. The
      // edit token is kept for check-in (edit-end).
      const checkout=await apiPost('/api/files/edit-link',
        {file_id:id});
      const releaseCheckout=async()=>{
        try{
          await fetch(API_BASE+'/api/files/edit-end?circle='
            +encodeURIComponent(CIRCLE),{method:'POST',
            headers:{'Content-Type':'application/json',
              'X-Edit-Token':checkout.token||''},body:'{}'});
        }catch(e){}
      };
      // Fetch first, then ask where to save: picking a location
      // first could truncate an existing file if the fetch then
      // failed. If the picker is refused (Activity iframe policy
      // or expired user activation), fall back to a download.
      const res=await fetch(API_BASE+'/api/files/open?circle='
        +encodeURIComponent(CIRCLE)+'&file_id='
        +encodeURIComponent(id)+'&download=1',
        {credentials:'include'});
      if(!res.ok){
        const data=await res.json().catch(()=>({}));
        await releaseCheckout();
        throw new Error(data.detail||data.error||res.status);
      }
      const blob=await res.blob();
      let handle;
      try{
        const ext=name.includes('.')
          ?'.'+name.split('.').pop().toLowerCase():'';
        handle=await window.showSaveFilePicker({
          suggestedName:name,
          ...(mime&&ext?{types:[{description:name,
            accept:{[mime]:[ext]}}]}:{})});
      }catch(e){
        // Cancelled or picker refused: no checkout editing
        // happens, so release the lock again.
        await releaseCheckout();
        if(e&&e.name==='AbortError') return;  // user cancelled
        await downloadDriveFile(id);
        return;
      }
      const writable=await handle.createWritable();
      await writable.write(blob);
      await writable.close();
      const written=await handle.getFile();
      const session={fileId:id,name,mime,handle,
        editToken:checkout.token||'',
        driveModified:link.dataset.modified||'',
        driveVersion:link.dataset.version||'',
        localModified:written.lastModified,localSize:written.size,
        pendingModified:null,pendingSize:null,state:'watching',
        error:''};
      LOCAL_FILES=LOCAL_FILES.filter(x=>x.fileId!==id);
      LOCAL_FILES.push(session);
      render();
      await showMessage(t.localSaved);
    }catch(e){await showMessage(t.failed+': '+e.message);}
  })();
  return false;
}
async function driveAction(path,payload){
  await apiPost(path,payload);
  FILES_DATA=null; await loadFiles();
}
async function createDriveFolder(){
  const t=T[LANG];
  const name=await showFieldDialog({message:t.newFolder,
    label:t.folderName,value:'',okLabel:t.createPlain});
  if(!name||!name.trim()) return;
  try{await driveAction('/api/files/create-folder',
    {parent_id:fileFolderId(),name:name.trim()});}
  catch(e){await showMessage(t.failed+': '+e.message);}
}
async function renameDriveFile(btn){
  const t=T[LANG];
  const name=await showFieldDialog({message:t.renameFile,
    label:t.fileName,value:btn.dataset.name,okLabel:t.renameFile});
  if(!name||!name.trim()||name.trim()===btn.dataset.name) return;
  try{await driveAction('/api/files/rename',
    {file_id:btn.dataset.id,name:name.trim()});}
  catch(e){await showMessage(t.failed+': '+e.message);}
}
async function trashDriveFile(btn){
  const t=T[LANG];
  if(!await showConfirm(t.confirmTrash.replace('%s',btn.dataset.name),
      t.trashFile,true)) return;
  try{await driveAction('/api/files/trash',{file_id:btn.dataset.id});}
  catch(e){await showMessage(t.failed+': '+e.message);}
}
async function checkinDriveFile(btn){
  const t=T[LANG];
  if(!await showConfirm(t.confirmCheckin,t.checkin,false)) return;
  try{
    await apiPost('/api/files/checkin',{file_id:btn.dataset.lockId});
    FILES_DATA=null; await loadFiles();
    await showMessage(t.checkedIn);
  }catch(e){await showMessage(t.failed+': '+e.message);}
}
async function forceReleaseDriveFile(btn){
  const t=T[LANG];
  if(!await showConfirm(
      t.confirmForceRelease.replace('%s',btn.dataset.owner||''),
      t.forceRelease,true)) return;
  try{
    await apiPost('/api/files/force-release',
      {file_id:btn.dataset.lockId});
    FILES_DATA=null; await loadFiles();
    await showMessage(t.forceReleased);
  }catch(e){await showMessage(t.failed+': '+e.message);}
}
async function moveDriveFile(btn){
  const t=T[LANG];
  // Destination picker: folders in the current folder plus root.
  const folders=(FILES_DATA&&FILES_DATA.files||[])
    .filter(f=>f.mimeType==='application/vnd.google-apps.folder'
      &&f.id!==btn.dataset.id);
  const opts=[{id:'',name:t.rootFolder}].concat(folders);
  const destId=await showFieldDialog({message:t.moveFile,
    label:t.moveTo,options:opts,okLabel:t.moveFile});
  if(destId===null) return;
  try{await driveAction('/api/files/move',
    {file_id:btn.dataset.id,parent_id:destId});}
  catch(e){await showMessage(t.failed+': '+e.message);}
}
const fileToBase64=file=>new Promise((resolve,reject)=>{
  const reader=new FileReader();
  reader.onload=()=>resolve(String(reader.result).split(',')[1]||'');
  reader.onerror=reject;
  reader.readAsDataURL(file);
});

// Uploads (2026-12-29): the API issues a resumable-upload
// session; bytes go device -> Google directly in 8MB chunks.
// Inside the Discord Activity, www.googleapis.com is CSP-blocked
// unless the Developer Portal has a URL mapping
//   PREFIX /gdrive -> TARGET www.googleapis.com
// (then the direct PUTs go through Discord's proxy, which is
// the fast path for 1GB+ files). If the direct route fails for
// any reason, fall back automatically to chunk relay through
// the API (4MB per request, no size cap either way).
const UPLOAD_ROWS=new Map(); let UPLOAD_SEQ=0;
// One batch = one user action (multi-select, folder, drop).
// The panel header shows the overall count/size across every
// live batch; rows below it are the individual files. Failed
// rows stay with their reason while the rest continues.
// Files send in parallel, at most UPLOAD_CONCURRENCY at once
// across all batches: enough to hide per-file latency (session
// issue, chunk round trips) without large files starving each
// other for bandwidth or hammering the relay.
const UPLOAD_CONCURRENCY=4;
const UPLOAD_BATCHES=[];
let UPLOAD_ACTIVE=0; const UPLOAD_WAITERS=[];
function uploadAcquire(){
  if(UPLOAD_ACTIVE<UPLOAD_CONCURRENCY){UPLOAD_ACTIVE++;return Promise.resolve();}
  return new Promise(r=>UPLOAD_WAITERS.push(r));
}
function uploadRelease(){
  const next=UPLOAD_WAITERS.shift();
  if(next) next(); else UPLOAD_ACTIVE--;
}
// Folder resolution is serialized globally: two workers asking
// for sibling paths ("a/b", "a/c") must not both create "a".
let ENSURE_CHAIN=Promise.resolve();
function ensureSerialized(fn){
  const run=ENSURE_CHAIN.then(fn,fn);
  ENSURE_CHAIN=run.then(()=>{},()=>{});
  return run;
}
function fmtBytes(n){
  if(n>=1024**3) return (n/1024**3).toFixed(2)+' GB';
  if(n>=1024**2) return (n/1024**2).toFixed(1)+' MB';
  if(n>=1024) return (n/1024).toFixed(0)+' KB';
  return n+' B';
}
function fmtEta(sec){
  if(!isFinite(sec)||sec<0) return '';
  if(sec<60) return Math.ceil(sec)+(LANG==='ja'?'秒':'s');
  if(sec<3600) return Math.ceil(sec/60)+(LANG==='ja'?'分':'m');
  return (sec/3600).toFixed(1)+(LANG==='ja'?'時間':'h');
}
function uploadPanel(){
  let el=document.getElementById('uploadPanel');
  if(el) return el;
  el=document.createElement('div'); el.id='uploadPanel';
  el.style.cssText='position:fixed;top:12px;left:50%;transform:translateX(-50%);'
    +'z-index:2147483000;width:min(560px,94vw);background:#1e1f22;color:#f2f3f5;'
    +'border:1px solid #5865f2;border-radius:10px;padding:12px 14px;'
    +'box-shadow:0 8px 28px rgba(0,0,0,.5);font-size:14px;line-height:1.5';
  document.body.appendChild(el);
  return el;
}
function renderUploadPanel(){
  const el=uploadPanel(), t=T[LANG];
  if(!UPLOAD_ROWS.size&&!UPLOAD_BATCHES.length){el.remove();return;}
  let head='';
  if(UPLOAD_BATCHES.length){
    const b={finished:0,totalFiles:0,failed:0,sentBytes:0,totalBytes:0,speed:0};
    for(const x of UPLOAD_BATCHES){
      b.finished+=x.finished; b.totalFiles+=x.totalFiles;
      b.failed+=x.failed; b.sentBytes+=x.sentBytes;
      b.totalBytes+=x.totalBytes;
      if(x.finished<x.totalFiles) b.speed+=x.speed||0;
    }
    const pct=b.totalBytes?Math.min(100,Math.floor(b.sentBytes*100/b.totalBytes))
      :(b.totalFiles?Math.floor(b.finished*100/b.totalFiles):100);
    const speed=b.speed?fmtBytes(b.speed)+'/s':'';
    const eta=(b.speed&&b.totalBytes>b.sentBytes)
      ?(LANG==='ja'?'残り約':'about ')
        +fmtEta((b.totalBytes-b.sentBytes)/b.speed)
        +(LANG==='ja'?'':' left'):'';
    head='<div style="margin:2px 0 8px;padding-bottom:8px;border-bottom:1px solid #3a3c41">'
      +'<div style="display:flex;justify-content:space-between;gap:8px;font-weight:600">'
      +'<span>'+esc(t.uploadOverall)+' '+b.finished+' / '+b.totalFiles
      +esc(t.uploadFilesUnit)+(b.failed?'（✗ '+b.failed+'）':'')+'</span>'
      +'<span>'+pct+'%</span></div>'
      +'<div style="height:12px;background:#3a3c41;border-radius:6px;overflow:hidden;margin:4px 0">'
      +'<div style="height:100%;width:'+pct+'%;background:#57f287;transition:width .2s"></div></div>'
      +'<div style="display:flex;justify-content:space-between;gap:8px;color:#b5bac1;font-size:12px">'
      +'<span>'+fmtBytes(b.sentBytes)+' / '+fmtBytes(b.totalBytes)+'</span>'
      +'<span>'+esc(speed)+(eta?' · '+eta:'')+'</span></div></div>';
  }
  el.innerHTML=head+[...UPLOAD_ROWS.values()].map(r=>{
    const pct=r.total?Math.min(100,Math.floor(r.sent*100/r.total)):100;
    const speed=r.speed?fmtBytes(r.speed)+'/s':'';
    const eta=(r.state==='active'&&r.speed&&r.total>r.sent)
      ?(LANG==='ja'?'残り約':'about ')+fmtEta((r.total-r.sent)/r.speed)
        +(LANG==='ja'?'':' left'):'';
    const state=r.state==='done'?'✓ '+t.uploadDone
      :r.state==='failed'?'✗ '+t.failed+': '+esc(r.error||'')
      :r.state==='waiting'?t.uploadWaiting
      :t.uploading+(r.via?' ('+r.via+')':'');
    const barColor=r.state==='failed'?'#ed4245'
      :r.state==='done'?'#57f287':'#5865f2';
    return '<div style="margin:6px 0">'
      +'<div style="display:flex;justify-content:space-between;gap:8px">'
      +'<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">'
      +esc(r.name)+'</span><span>'+pct+'%</span></div>'
      +'<div style="height:10px;background:#3a3c41;border-radius:5px;overflow:hidden;margin:4px 0">'
      +'<div style="height:100%;width:'+pct+'%;background:'+barColor
      +';transition:width .2s"></div></div>'
      +'<div style="display:flex;justify-content:space-between;gap:8px;color:#b5bac1;font-size:12px">'
      +'<span>'+fmtBytes(r.sent)+' / '+fmtBytes(r.total)+'</span>'
      +'<span>'+esc(state)+(speed?' · '+speed:'')
      +(eta?' · '+eta:'')+'</span></div></div>';
  }).join('')
  +'<div style="text-align:right"><button type="button" id="uploadPanelClose" '
  +'style="background:none;border:none;color:#b5bac1;cursor:pointer;font-size:12px">'
  +esc(t.close)+'</button></div>';
  const btn=document.getElementById('uploadPanelClose');
  if(btn) btn.onclick=()=>{
    for(const [k,r] of UPLOAD_ROWS)
      if(r.state!=='active'&&r.state!=='waiting') UPLOAD_ROWS.delete(k);
    for(let i=UPLOAD_BATCHES.length-1;i>=0;i--)
      if(UPLOAD_BATCHES[i].finished>=UPLOAD_BATCHES[i].totalFiles)
        UPLOAD_BATCHES.splice(i,1);
    renderUploadPanel();
  };
}
function uploadRow(file,displayName,batch,waiting){
  const id=++UPLOAD_SEQ;
  const row={name:displayName||file.name,total:file.size,sent:0,
    state:waiting?'waiting':'active',
    via:'',error:'',speed:0,_lastT:Date.now(),_lastSent:0,_counted:0};
  UPLOAD_ROWS.set(id,row); renderUploadPanel();
  const countSent=n=>{
    if(!batch) return;
    const c=Math.max(0,Math.min(n,row.total));
    if(c>row._counted){batch.sentBytes+=c-row._counted;row._counted=c;}
    const now=Date.now();
    if(now-batch._lastT>=500){
      const inst=(batch.sentBytes-batch._lastSent)*1000/(now-batch._lastT);
      batch.speed=batch.speed?batch.speed*0.6+inst*0.4:inst;
      batch._lastT=now; batch._lastSent=batch.sentBytes;
    }
  };
  return {
    state:()=>row.state,
    activate(){if(row.state==='waiting'){row.state='active';
      row._lastT=Date.now();renderUploadPanel();}},
    set(sent,via){
      const now=Date.now();
      if(now-row._lastT>=500){
        const inst=(sent-row._lastSent)*1000/(now-row._lastT);
        row.speed=row.speed?row.speed*0.6+inst*0.4:inst;
        row._lastT=now; row._lastSent=sent;
      }
      row.sent=Math.max(0,Math.min(sent,row.total||sent));
      countSent(row.sent);
      if(via) row.via=via;
      renderUploadPanel();
    },
    done(){row.sent=row.total;countSent(row.total);
      row.state='done';row.speed=0;
      if(batch) batch.finished++;
      renderUploadPanel();
      setTimeout(()=>{UPLOAD_ROWS.delete(id);
        if(batch&&batch.finished>=batch.totalFiles&&!batch.failed){
          const i=UPLOAD_BATCHES.indexOf(batch);
          if(i>=0) UPLOAD_BATCHES.splice(i,1);
        }
        renderUploadPanel();},8000);},
    failed(e){row.state='failed';row.error=e.message||String(e);
      row.speed=0;
      if(batch){batch.finished++;batch.failed++;}
      renderUploadPanel();}
  };
}
function putChunk(url,blob,range,onProgress,method){
  return new Promise((resolve,reject)=>{
    const xhr=new XMLHttpRequest();
    xhr.open(method||'PUT',url);
    if(range) xhr.setRequestHeader('Content-Range',range);
    // Credentials only for our own API (relay); Google's upload
    // endpoint does not answer credentialed CORS requests.
    if(method==='POST') xhr.withCredentials=true;
    xhr.upload.onprogress=e=>{if(e.lengthComputable)onProgress(e.loaded);};
    xhr.onload=()=>resolve({status:xhr.status,
      range:xhr.getResponseHeader('Range')||'',
      text:xhr.responseText||''});
    xhr.onerror=()=>reject(new Error('network'));
    xhr.ontimeout=()=>reject(new Error('network'));
    xhr.send(blob);
  });
}
async function directUpload(file,sess,row){
  // Inside Discord the upload URL must go through the /gdrive
  // URL mapping; outside, straight to Google.
  let url=sess.upload_url;
  if(IN_DISCORD){
    const u=new URL(url);
    url='/gdrive'+u.pathname+u.search;
  }
  const chunk=sess.chunk_size||8*1024*1024;
  const via=IN_DISCORD?(LANG==='ja'?'直接送信':'direct')
    :(LANG==='ja'?'直接送信':'direct');
  let offset=0, failures=0;
  row.set(0,via);
  while(true){
    const end=Math.min(offset+chunk,file.size);
    const range=file.size===0?'bytes */0'
      :`bytes ${offset}-${end-1}/${file.size}`;
    let res;
    try{
      res=await putChunk(url,file.slice(offset,end),range,
        loaded=>row.set(offset+loaded,via));
    }catch(e){
      // Blocked route (CSP / no mapping): let the caller relay.
      // Only retry in place once some bytes already got through.
      if(offset===0) throw e;
      if(++failures>5) throw e;
      const q=await putChunk(url,new Blob([]),
        `bytes */${file.size}`,()=>{});
      if(q.status===200||q.status===201)
        return JSON.parse(q.text||'{}');
      const m=/bytes=0-(\d+)/.exec(q.range||'');
      offset=m?Number(m[1])+1:offset;
      row.set(offset,via);
      continue;
    }
    failures=0;
    if(res.status===200||res.status===201)
      return JSON.parse(res.text||'{}');
    if(res.status===308){
      const m=/bytes=0-(\d+)/.exec(res.range||'');
      offset=m?Number(m[1])+1:end;
      row.set(offset,via);
      if(offset>=file.size&&file.size>0){
        const q=await putChunk(url,new Blob([]),
          `bytes */${file.size}`,()=>{});
        if(q.status===200||q.status===201)
          return JSON.parse(q.text||'{}');
        throw new Error('upload incomplete');
      }
      continue;
    }
    // 404/405 at offset 0 inside Discord = /gdrive mapping not
    // configured yet; the caller relays instead.
    const err=new Error(T[LANG].uploadFailedDirect
      +' ('+res.status+')');
    err.status=res.status;
    throw err;
  }
}
async function relayUpload(file,sess,row){
  // Chunk relay through the API: 4MB per request, so a 1GB+
  // file is many small requests and never hits CGI limits.
  const chunk=sess.relay_chunk_size||4*1024*1024;
  const via=LANG==='ja'?'中継送信':'relayed';
  const base=API_BASE+'/api/files/upload-chunk?circle='
    +encodeURIComponent(CIRCLE)+'&upload_id='
    +encodeURIComponent(sess.upload_id);
  let offset=0, failures=0;
  row.set(0,via);
  while(true){
    const end=Math.min(offset+chunk,file.size);
    let res;
    try{
      res=await putChunk(base+'&offset='+offset,
        file.slice(offset,end),null,
        loaded=>row.set(offset+loaded,via),'POST');
    }catch(e){
      if(++failures>5) throw e;
      const q=await putChunk(base+'&query=1',new Blob([]),null,()=>{},'POST');
      const qd=JSON.parse(q.text||'{}');
      if(qd.done) return qd.file||{};
      offset=qd.received||offset;
      row.set(offset,via);
      continue;
    }
    let data={};
    try{data=JSON.parse(res.text||'{}');}catch(e){}
    if(res.status!==200){
      const err=new Error(data.detail||data.error
        ||('HTTP '+res.status));
      err.status=res.status;
      throw err;
    }
    if(data.done) return data.file||{};
    // Google's received count is authoritative (also covers
    // relaying a session the direct route already partly sent).
    const next=(typeof data.received==='number')?data.received:end;
    if(next<=offset&&++failures>5)
      throw new Error('upload stalled');
    if(next>offset) failures=0;
    offset=next;
    row.set(offset,via);
    if(file.size===0) return data.file||{};
  }
}
async function uploadWithFallback(file,sessionPayload,presetRow){
  const row=presetRow||uploadRow(file);
  if(row.activate) row.activate();
  try{
    const sess=await apiPost('/api/files/upload-session',
      {...sessionPayload,mime_type:file.type
        ||sessionPayload.mime_type||'application/octet-stream',
       size:file.size});
    let result;
    try{
      result=await directUpload(file,sess,row);
    }catch(e){
      if(e.status===409) throw e;
      // Direct route blocked/unavailable: relay the same
      // session through the API, any size.
      result=await relayUpload(file,sess,row);
    }
    if(sessionPayload.mode==='replace'&&sessionPayload.file_id){
      // Own checkout: the restriction was lifted for this
      // upload; put it back (no-op without an own lock). The
      // returned version is post-restriction, for baselines.
      try{
        const ro=await apiPost('/api/files/readonly-reapply',
          {file_id:sessionPayload.file_id});
        if(ro&&ro.version) result={...result,version:ro.version};
      }catch(e){}
    }
    row.done();
    return result;
  }catch(e){
    row.failed(e);
    throw e;
  }
}
// Batch upload (2026-12-29): multi-select, whole folder
// (webkitdirectory) and drag & drop all funnel into
// uploadBatch. items = [{file, rel}] where rel is the path
// relative to the currently open folder ("a/b.txt", or just
// "b.txt"); emptyDirs = relative folder paths with no files.
// Folder structure is reproduced via /api/files/ensure-folder
// (same-name folder merges, empty folders are created).
// Up to UPLOAD_CONCURRENCY files send in parallel; folder
// resolution is serialized (promise cache per path plus a
// global chain) so parallel workers never create the same
// folder twice, and a file only starts once its parent folder
// exists. A failure stays in the panel with its reason and
// the rest continue.
async function uploadBatch(items,emptyDirs){
  if(!items.length&&!(emptyDirs||[]).length) return;
  const parentId=fileFolderId();
  const batch={totalFiles:items.length,finished:0,failed:0,
    totalBytes:items.reduce((a,x)=>a+x.file.size,0),sentBytes:0,
    speed:0,_lastT:Date.now(),_lastSent:0};
  UPLOAD_BATCHES.push(batch);
  const rows=items.map(x=>uploadRow(x.file,x.rel,batch,true));
  renderUploadPanel();
  const dirCache=new Map();
  const ensureDir=relDir=>{
    if(!relDir) return Promise.resolve(parentId);
    if(!dirCache.has(relDir)){
      const p=ensureSerialized(async()=>{
        const data=await apiPost('/api/files/ensure-folder',
          {parent_id:parentId,path:relDir.split('/')});
        return data.folder_id;
      });
      // A failed resolution must not poison the cache: later
      // files under the same path get a fresh attempt.
      p.catch(()=>{if(dirCache.get(relDir)===p) dirCache.delete(relDir);});
      dirCache.set(relDir,p);
    }
    return dirCache.get(relDir);
  };
  let next=0;
  const worker=async()=>{
    while(next<items.length){
      const i=next++, {file,rel}=items[i];
      try{
        const slash=rel.lastIndexOf('/');
        const destId=await ensureDir(slash>=0?rel.slice(0,slash):'');
        await uploadAcquire();
        try{
          await uploadWithFallback(file,
            {mode:'upload',parent_id:destId,name:file.name},rows[i]);
        }finally{uploadRelease();}
      }catch(e){
        // uploadWithFallback already marked its row; folder
        // creation failures happen before it, so mark here only
        // if the row is still waiting/active without an error.
        if(rows[i].state()==='waiting'||rows[i].state()==='active')
          rows[i].failed(e);
      }
    }
  };
  const workers=Array.from(
    {length:Math.min(UPLOAD_CONCURRENCY,items.length)},worker);
  // Empty folders alongside (they have no file row; a failure
  // here is reported on a synthetic row so it is not silent).
  const empties=(emptyDirs||[]).map(async dir=>{
    try{await ensureDir(dir);}
    catch(e){
      const r=uploadRow({name:dir,size:0},dir+'/',null,false);
      r.failed(e);
    }
  });
  await Promise.all([...workers,...empties]);
  if(!items.length){
    const i=UPLOAD_BATCHES.indexOf(batch);
    if(i>=0) UPLOAD_BATCHES.splice(i,1);
    renderUploadPanel();
  }
  FILES_DATA=null; await loadFiles();
}
async function uploadDriveFiles(input){
  const items=[...input.files].map(file=>({file,rel:file.name}));
  input.value='';
  await uploadBatch(items,[]);
}
async function uploadDriveFolder(input){
  // webkitRelativePath = "Folder/sub/file.txt". Empty folders
  // are not reported by the picker, so only folders holding
  // files are reproduced here (drag & drop keeps empty ones).
  const items=[...input.files].map(file=>(
    {file,rel:file.webkitRelativePath||file.name}));
  input.value='';
  await uploadBatch(items,[]);
}
// Drag & drop onto the files page: files and folders
// (webkitGetAsEntry recursion), into the currently open folder.
let DRAG_DEPTH=0;
function dropOverlay(show){
  let el=document.getElementById('dropOverlay');
  if(!show){if(el) el.remove();return;}
  if(el) return;
  el=document.createElement('div'); el.id='dropOverlay';
  el.style.cssText='position:fixed;inset:0;z-index:2147482999;'
    +'background:rgba(88,101,242,.25);border:4px dashed #5865f2;'
    +'display:flex;align-items:center;justify-content:center;'
    +'pointer-events:none;color:#fff;font-size:22px;font-weight:700;'
    +'text-shadow:0 1px 6px rgba(0,0,0,.8);text-align:center;padding:24px';
  el.textContent=T[LANG].dropHere;
  document.body.appendChild(el);
}
const canDropFiles=()=>SCOPE==='files'&&canEdit()
  &&DATA.files&&DATA.files.configured&&DATA.files.enabled;
document.addEventListener('dragenter',e=>{
  if(!canDropFiles()) return;
  if(![...(e.dataTransfer?.types||[])].includes('Files')) return;
  e.preventDefault(); DRAG_DEPTH++; dropOverlay(true);
});
document.addEventListener('dragover',e=>{
  if(!canDropFiles()) return;
  if(![...(e.dataTransfer?.types||[])].includes('Files')) return;
  e.preventDefault();
  if(e.dataTransfer) e.dataTransfer.dropEffect='copy';
});
document.addEventListener('dragleave',e=>{
  if(DRAG_DEPTH>0&&--DRAG_DEPTH===0) dropOverlay(false);
});
document.addEventListener('drop',async e=>{
  DRAG_DEPTH=0; dropOverlay(false);
  if(!canDropFiles()) return;
  const dt=e.dataTransfer;
  if(!dt||![...(dt.types||[])].includes('Files')) return;
  e.preventDefault();
  const items=[],emptyDirs=[];
  const walkEntry=(entry,rel)=>new Promise(resolve=>{
    if(entry.isFile){
      entry.file(f=>{items.push({file:f,rel:rel+entry.name});resolve();},
        ()=>resolve());
    }else if(entry.isDirectory){
      const reader=entry.createReader();
      const readAll=()=>{
        reader.readEntries(async entries=>{
          if(!entries.length){
            // No entries at all = empty folder; keep it.
            if(!items.some(x=>x.rel.startsWith(rel+entry.name+'/'))
                &&!emptyDirs.some(d=>d.startsWith(rel+entry.name+'/')))
              emptyDirs.push(rel+entry.name);
            resolve(); return;
          }
          for(const child of entries)
            await walkEntry(child,rel+entry.name+'/');
          readAll();
        },()=>resolve());
      };
      readAll();
    }else resolve();
  });
  const entries=[...(dt.items||[])]
    .map(it=>it.webkitGetAsEntry&&it.webkitGetAsEntry())
    .filter(Boolean);
  if(entries.length){
    for(const entry of entries) await walkEntry(entry,'');
  }else{
    for(const file of dt.files) items.push({file,rel:file.name});
  }
  await uploadBatch(items,emptyDirs);
});
function replaceDriveFile(btn){
  const t=T[LANG];
  const input=document.createElement('input');
  input.type='file';
  input.onchange=async()=>{
    const file=input.files[0];
    if(!file) return;
    try{await uploadWithFallback(file,
        {mode:'replace',file_id:btn.dataset.id});
      FILES_DATA=null; await loadFiles();}
    catch(e){await showMessage(t.failed+': '+e.message);}
  };
  input.click();
}
