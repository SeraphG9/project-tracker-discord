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
const IN_DISCORD = params.has('frame_id');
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
  const m=c.match(/^launch-project-tracker:(\d+):(waiting|timeline|ticket:(\d+))(?::\d+)?$/);
  return m?{guild:m[1],page:m[2]==='waiting'?'waiting':m[2]==='timeline'?'timeline':'board',
            ticket:m[3]?Number(m[3]):null}:null;})();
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
const API_BASE = window.PROJECT_TRACKER_API_BASE ??
  (IN_DISCORD ? '/pt'
   : ['localhost','127.0.0.1'].includes(location.hostname) ? ''
   : 'https://example.com/api/project-tracker');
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
// Legacy hashes (#board, #mine, #waiting, ...) land on the
// corresponding scope/page.
// Shareable ticket URLs: #team/board/ticket/<id> opens that ticket's
// popup; .../ticket/<id>/comment/<n> also jumps to comment n.
function routeFromHash(){
  const p=(location.hash||'').slice(1);
  if(!p||p==='board') return ['team','board',null,null];
  if(p==='waiting') return ['team','waiting',null,null];
  if(p==='mine') return ['mine','board',null,null];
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
  return [scope,page,ticketId,commentNum];
}
let [SCOPE,PAGE,HASH_TICKET,HASH_COMMENT]=routeFromHash();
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
  SCOPE='team';PAGE=_launchDest.page;HASH_TICKET=_launchDest.ticket;
  HASH_COMMENT=null;
}
// the other circle shows no Assignment Pending (display only; data is kept).
let NO_WAITING=false; // per-server setting; see README
let OPEN_TICKET=null, OPEN_COMMENT=null;
const hashFor=()=>'#'+SCOPE+'/'+PAGE
  +(OPEN_TICKET?'/ticket/'+OPEN_TICKET+(OPEN_COMMENT?'/comment/'+OPEN_COMMENT:''):'');
// Hash is a shareable-URL nicety, never a precondition for
// rendering: if history access throws inside the Activity
// frame, navigation must still happen.
const setHash=()=>{try{history.replaceState(null,'',hashFor());}catch(e){}};
const T={
 ja:{tickets:'期間作業',overdue:'遅れあり',waiting:'担当依頼中',decisions:'チームで相談',next:'次の作業',complete:'完了',takeTask:'タスクを引き受ける',assigned:'担当',pendingPlus:'担当依頼中',doneFold:'完了済み',prev:'前へ',nextWin:'次へ',backToday:'今日へ',tlAll:'全体',tlYear:'年',tlMonth:'月',tlWeek:'週',tlDay:'日',otherMembers:'その他のメンバー',timeline:'タイムライン',work:'作業一覧',people:'メンバー',teamScope:'チームの状態',mineScope:'自分の作業',ticket:'チケット',loading:'読み込み中…',showMore:'さらに表示（残り %s 件）',showingOf:'%s 件中 %s 件を表示中',needCircle:'サークルを指定してください',needCircleHint:'URLに ?circle=<数字ID> を付けて開いてください。',reminderPick:'リマインドの項目が複数あります。開くものを選んでください。',retryLoad:'もう一度読み込む',circleUnknown:'サークルが分かりませんでした。開くものを選んでください。',pickDestination:'最近のリマインド・担当チケットから開く',pickCircle:'サークルを選んで開く',recentReminder:'リマインド',loadFailed:'読み込めませんでした',loadFailedHint:'サークルIDと通信を確認してください。',legendTeam:'赤線＝今日、◆＝マイルストーン（プロジェクトごとに1列、破線がその日付）',legendMine:'赤線＝今日',parent:'親チケット',parentNone:'（なし）',parentNote:'このアプリ上だけの設定です（Bnderには送られません）。ドラッグ＆ドロップでも設定できます。',parentNotePlain:'ドラッグ＆ドロップでも設定できます。',children:'子',childOf:'親',dropHint:'タスクを別のタスクに重ねると子タスクになります',cycle:'自分の子孫を親にはできません',personalTasks:'個人タスク',personalNote:'この端末だけに保存されます',addTask:'追加',taskPlaceholder:'自分のタスクを書く',unassigned:'担当未定',unknown:'期限不明',today:'今日',pick:'名前をクリックすると、その人の次の作業が出ます。',clear:'全員に戻す',noStart:'開始日なし',none:'なし',milestone:'マイルストーン',items:'件',
     topics:'次の作業',board:'ボード',load:'タスクの割り当て状況',loadLegend:'チケット＝担当　丸囲みの！＝遅れあり　丸囲みの？＝期限不明　書類＝担当依頼中',loadLegendNoWaiting:'チケット＝担当　丸囲みの！＝遅れあり　丸囲みの？＝期限不明',filteredBy:'で絞り込み中',
     colOverdue:'遅れあり',colNow:'TODO',colLater:'今後のタスク',colNoDate:'期限不明',colDone:'完了',reopen:'戻す',
     fAll:'すべて',fOverdue:'遅れあり',fNow:'期間中',fSoon:'7日以内',fNoDate:'期限不明',fUnassigned:'担当未定',
     dueSoon:'期限間近',login:'Discordでログイン',logout:'ログアウト',loginHint:'編集や「自分の作業」は、DiscordのActivityから開くと自動で認証されて使えます。ブラウザでは閲覧のみです。',activityAuthing:'Discordで自動認証しています…',activityAuthFailed:'Discordでの自動認証に失敗しました。閲覧のみになっています。',activityRetry:'再試行',loginPending:'（ログイン設定準備中）',members:'メンバー',you:'あなた',mine:'本人',allView:'全体',myDash:'あなたのダッシュボード',myTickets:'あなたの担当チケット',newTicket:'チケットを作成',save:'保存してBnderへ反映',del:'削除',confirmDelete:'このチケットをBnderとダッシュボードの両方から削除します。よろしいですか？',loginToEdit:'編集はDiscordのActivityから開いてください（このサーバーのメンバーとして自動で認証されます）',title:'タイトル',start:'開始日',end:'終了日',assignees:'担当者',mainAssignee:'主担当',subAssignees:'副担当',addSubAssignee:'副担当を追加',removeSubAssignee:'この副担当を外す',selectPerson:'（選んでください）',assigneeNote:'主担当・副担当はこのアプリ上だけの設定です（Bnderには送られません）。',assigneeNotePlain:'主担当は1人、副担当は複数人まで設定できます。',noMain:'（担当未定）',description:'説明',status:'状態',stTodo:'未着手',stDoing:'進行中',stDone:'完了',bnderLinked:'Bnder #',bnderUnlinked:'Bnder未連携（保存すると作成されます）',close:'閉じる',create:'作成してBnderへ送る',createPlain:'作成',confirmDeletePlain:'このチケットを削除します。よろしいですか？',failed:'失敗しました',subtasks:'子チケット',addSubtask:'子チケットを追加',help:'ヘルプ',helpTitle:'できること',comments:'コメント',commentPlaceholder:'コメントを書く',postComment:'コメントする',copyLink:'リンクをコピー',copied:'コピーしました',copyFailed:'コピーできませんでした。下のリンクを手でコピーしてください',editComment:'編集',deleteComment:'削除',saveComment:'保存',cancelEdit:'キャンセル',confirmDeleteComment:'このコメントを削除します。よろしいですか？',noComments:'コメントはまだありません',commentsUnlinked:'Bnder未連携のチケットです。コメントするとBnderに作成されます。',loadingComments:'コメントを読み込み中…',discOpen:'進行中の議題',discResolved:'解決',discRejected:'ボツになったもの',discResolve:'解決',discReject:'ボツとしてマーク',discRevive:'復活させる',discForum:'拾うフォーラム',discForumSet:'設定',memberRole:'メンバーとして数えるロール',memberRoleUnset:'（未設定＝サーバーの全員）',memberRoleNote:'選んだロールを持つ人だけをメンバーとして数えます。未設定ならサーバーの人間メンバー全員です。',importRoles:'ロールからインポート',importRolesTitle:'ロールからセクションをインポート',importRolesNote:'選んだロールを、そのロール名のままセクションとして取り込みます。ロール保持者はそのセクションのメンバーになります。既に同じ名前のセクションがある場合は、そのセクションに紐づけて重複を作りません。',importRolesSearch:'ロール名で絞り込む',importRolesAll:'表示中をすべて選択',importRolesNone:'選択を解除',importRolesMembers:'ロール保持者をセクションのメンバーにする',importRolesSync:'ロールから外れた人をセクションからも外す',importRolesBtn:'選んだロールをインポート',importRolesPick:'インポートするロールを選んでください',importRolesEmpty:'インポートできるロールがありません（Botがサーバーのロールを取得できていない可能性があります）',importRolesDone:'インポートしました',identityLinks:'同一人物のアカウント',identityTitle:'同一人物のアカウントを紐づける',identityNote:'サブアカウントは名前が違うこともあるため、名前では判定せず、このサーバーのメンバーから手動で選んで紐づけます。紐づけたサブアカウントは組織図・メンバー一覧・担当候補に出なくなり、担当や割り当て状況も本アカウントのものとして数えます。サブアカウントで開いても、権限（マネージャー・管理者・サーバー管理者）・表示名・アバター・個人タスクまで、本アカウントと同じ人物として動きます。このアプリを共有するサーバーすべてに効きます。解除すると再び別々に表示されます（紐づけ時に本アカウントへ寄せた所属はそのままです）。',identitySub:'サブアカウント',identityMain:'本アカウント',identityLinkBtn:'紐づける',identityUnlink:'解除',identityNone:'紐づけはまだありません',identityConfirmUnlink:'この紐づけを解除します。サブアカウントが再び別々に表示されます。よろしいですか？',identitySame:'サブアカウントと本アカウントに同じアカウントは選べません',identityLinked:'紐づけました',identityUnlinked:'解除しました',filesScope:'ファイル',adminScope:'管理者設定',adminUnset:'（未設定）',knowledgeBase:'ナレッジベース',kbUnset:'ナレッジベースのURLが未設定です',filesUnset:'このサーバーの共有ドライブが未設定です',driveSetting:'共有ドライブ設定',bnderSetting:'Bnder設定',bnderKey:'Bnder APIキー',bnderKeyNote:'このサーバーのBnder APIキーです。BnderのUser Settings → Advanced → Developmentでワークスペースオーナーが発行します。空にして保存すると未設定に戻り、Bnder未導入として扱われます（催促はProject Trackerが肩代わりします）。キーはサーバー側にだけ保存され、画面には表示されません。',bnderConfigured:'設定済み',bnderKeyPlaceholder:'新しいキーを入れて保存（空で未設定）',remindDm:'DMでリマインド',remindedDm:'DMを送りました',lastReminded:'DM済み',remindDmNoId:'対象のDiscordアカウントが分からないため、DMを送れません',dmReminderSetting:'DMリマインド',dmReminderNote:'Task Managerの催促でまかなえない分だけを、Project Trackerから、そのチケット等へ直接起動するボタン付きでDMします（ブラウザのURLは送りません）。対象は担当依頼中、副担当の期限、Bnder未連携チケットの主担当の期限です。Bnder連携チケットの主担当の期限やマイルストーンはTask Managerに任せ、重ねて送りません。担当依頼中は2週間決まらない場合に初めて送り、以後2週間ごと（自動は最大4回まで）、期限は前日・当日・超過後は3日ごと（超過14日まで）に、1人1通にまとめて送ります。進捗確認botは、チケットにも担当依頼中にもなっていない会話上の待ちと、期限の無い合意済み作業の様子確認だけを担い、同じ件で重ねて催促しません。',dmReminderNoteNoBnder:'このサーバーではBnderが未導入のため、担当割当・コメント・期限・マイルストーン・担当依頼中を、Project Trackerから、そのチケット等へ直接起動するボタン付きでDMします（ブラウザのURLは送りません）。担当割当とコメントはその場で、担当依頼中は2週間決まらない場合に初めて送り以後2週間ごと（自動は最大4回まで）、期限は前日・当日・超過後は3日ごと（超過14日まで）、マイルストーンは前日と当日に、1人1通にまとめて送ります。',dmOn:'有効',dmOff:'無効',dmTurnOn:'有効にする',dmTurnOff:'無効にする',logoSetting:'ロゴ',logoNote:'ヘッダーのサークル名の横に出るロゴです。このサーバー専用で、PNG・JPEG・GIF・WebP・SVG（2MBまで）を選べます。',logoChoose:'画像を選ぶ',logoRemove:'ロゴを外す',logoSaved:'ロゴを設定しました',logoRemoved:'ロゴを外しました',driveRoot:'共有ドライブのID（またはフォルダURL）',driveRootNote:'このサーバー専用の共有ドライブを設定します。サーバーごとに別のドライブにできます。空にすると未設定になり、ファイルボタンは無効になります。サービスアカウントを、その共有ドライブのメンバー（コンテンツ管理者）に追加してください。',driveSaEmail:'サービスアカウント',driveSaMissing:'サービスアカウントのキーが未配置です。設定しても、キー配置まではファイル操作はできません。',kbUrl:'ナレッジベースのURL（任意）',filesTitle:'共有ドライブ',filesNote:'',localFiles:'端末で編集しているファイル',localSaved:'端末へ書き出しました。拡張子に紐づけられたアプリで開いて保存してください。保存するとDriveへ自動で反映されます（この画面を開いている間）。',localWatching:'変更を待っています（保存するとDriveへ反映されます）',localSyncing:'Driveへ反映しています…',localSynced:'Driveへ反映しました',localConflict:'Drive側も変更されています。上書きするか確認してください',localError:'Driveへ反映できませんでした',localSyncNow:'今すぐDriveへ反映',localOverwrite:'上書きして反映',localStop:'完了（チェックイン）',localTooLarge:'100MBを超えるファイルはこの画面から開けません。Google Driveから開いてください。',uploading:'アップロード中',uploadDone:'完了',uploadFailedDirect:'Driveへ直接送れませんでした',uploadFolder:'フォルダごとアップロード',previewFile:'プレビュー',editOnDevice:'チェックアウトして編集',editFolderOnDevice:'フォルダごとチェックアウト',checkedOutBy:'%sが編集中（チェックアウト中）',checkedOutMine:'あなたが編集中（チェックアウト中）',checkedOutChild:'配下を%sが編集中（チェックアウト中）',driveReadonly:'Drive読み取り専用中',readonlyFailedWarn:'Drive側を読み取り専用にできなかったファイルが%s件あります。そのファイルはDriveから直接編集できてしまいます。',resumeEdit:'編集を再開',checkin:'チェックイン',forceRelease:'強制解除',confirmCheckin:'チェックインしてロックを解除しますか？編集中のセッションは終了します。',confirmForceRelease:'%sのチェックアウトを強制解除しますか？相手の端末のファイルは残りますが、自動反映（監視）は終了します。ファイルから差し替えれば変更を適用出来ます。先に別の編集を適用している人がいる場合、その人の編集は消えてしまうため変更した人がいないか事前に確認して下さい。',checkedIn:'チェックインしました',forceReleased:'強制解除しました',localDeleteManual:'端末の一時コピーはブラウザから削除できませんでした。手動で削除してください。',editSessionOpened:'チェックアウトしました。ブラウザで編集セッションページを開きました。保存先を選んで書き出し、アプリで編集して保存すると、自動でDriveへ反映されます。終わったらそのページで「完了（チェックイン）」を押してください。',externalOpenFailed:'ブラウザを自動で開けませんでした。下のリンクをコピーして、ブラウザで開いてください。',downloadFile:'ダウンロード',previewLoading:'プレビューを読み込み中…',previewTruncated:'（長いため先頭部分だけ表示しています）',previewTooLarge:'100MBを超えるファイルはプレビューできません。Google Driveから開いてください。',previewEditNote:'端末のアプリで編集する場合は「端末で編集」で書き出してください（ブラウザの仕様でアプリ自体は自動起動できません）。',textEditNote:'この画面で編集して「Driveへ保存」できます（UTF-8で保存されます）。',saveToDrive:'Driveへ保存',savedToDrive:'Driveへ保存しました',saveConflict:'Drive側が先に変更されています。上書きして保存しますか？',officePreviewNote:'表示専用プレビューです（DriveでPDFに変換して表示。フォント置換等で端末表示と完全一致しない場合があります）。編集は「端末で編集」から行ってください。',previewConverting:'より近しい見た目でPDFにしています……',previewPdfFailed:'PDF表示に失敗しました。簡易表示のままです。',pdfPrevPage:'前のページ',pdfNextPage:'次のページ',pdfZoomIn:'拡大',pdfZoomOut:'縮小',pdfFitWidth:'幅に合わせる',pdfPageOf:'%s / %s ページ',previewFallbackNote:'変換できなかったため、簡易表示になっています（レイアウトは再現されません）。',googlePreviewNote:'Googleドキュメント等は表示専用です。編集は「Driveで開く」から行ってください（Googleログインと共有権限が必要です）。',dropHere:'ここにドロップすると、いま開いているフォルダへアップロードします',uploadOverall:'全体',uploadFilesUnit:'件',uploadWaiting:'待機中',filesNotConfigured:'共有ドライブ連携の準備がまだできていません（サービスアカウント未設定）。',filesLogin:'ファイルはDiscordのActivityから開いたときに使えます（自動で認証されます）。Googleログインは不要です。',newFolder:'新規フォルダ',uploadFile:'アップロード',renameFile:'名前を変更',moveFile:'移動',replaceFile:'置き換え',trashFile:'ゴミ箱へ移動',openInDrive:'Driveで開く',folderName:'フォルダ名',fileName:'名前',modified:'更新日時',fileSize:'サイズ',confirmTrash:'「%s」をゴミ箱へ移動します。よろしいですか？',moveTo:'移動先フォルダ',rootFolder:'共有ドライブ',reloadFiles:'再読み込み',fileTooLarge:'この画面から追加できませんでした',roleMembers:'人',roleImported:'インポート済み',roleExistingSection:'既存セクション「%s」に紐づきます',roleManaged:'連携ロール',adminOnly:'この設定は管理者ロールを持つ人とサーバー管理者だけが変更できます',adminOnlyServerAdmin:'管理者ロールが無いため、この設定はサーバー管理者だけが変更できます',createTopic:'議題を作成',topicTitle:'スレッドタイトル',topicImage:'画像（任意）',topicTag:'タグ',selectTag:'（選んでください）',createTopicBtn:'スレッドを作成',editTopic:'議題を編集',saveTopic:'保存してDiscordへ反映',topicImageReplace:'画像を差し替える（任意）',removeTopicImage:'画像を外す',topicEditNote:'タイトル・説明・画像を変更できます。説明と画像は、このアプリから作成した議題だけ変更できます（Discordで本人が投稿した議題は、Discordの仕様でタイトルだけ変更できます）。',openInDiscord:'Discordで開く',loginRequired:'この機能はDiscordのActivityから開いたときに使えます（自動で認証されます）',orgChart:'組織図',role:'役割',roleUnset:'役割未設定',editRole:'役割を設定',rolePlaceholder:'例: 脚本、背景、音楽',savePlain:'保存',clearRole:'役割を消す',section:'セクション',leader:'リーダー',leaderUnset:'リーダー未設定',addSection:'セクションを追加',editSection:'セクションを編集',sectionName:'セクション名',sectionPlaceholder:'例: 脚本セクション',noSection:'（セクション未所属）',unassignedSection:'セクション未所属',deleteSection:'セクションを削除',confirmDeleteSection:'このセクションを削除します。メンバーはセクション未所属になります。よろしいですか？',editMemberOrg:'所属・役割を設定',roleInSection:'セクション内での役割',managerOnly:'セクションの作成・編集はマネージャーロールを持つ人だけが行えます',managerOnlyServerAdmin:'マネージャーロールが無いため、セクションの作成・編集はサーバー管理者だけが行えます',ownOnly:'自分の割り当てだけを設定できます',mySection:'自分のセクション',allSections:'全セクション',allProjects:'全プロジェクト',member:'メンバー',allMembers:'全メンバー',clearFilters:'フィルタをクリア',noProject:'（プロジェクト未設定）',project:'プロジェクト',projectNote:'このチケットが属するプロジェクトです。Bnderと連携したプロジェクトを選ぶと、Bnder側のタスクもそのプロジェクトへ移ります。連携していないプロジェクトは、このアプリ上の分類だけです。',projectNotePlain:'このチケットが属するプロジェクトです。',addProject:'プロジェクトを追加',editProject:'プロジェクトを編集',projectName:'プロジェクト名',projectDeadline:'プロジェクトの期限（任意）',saveProject:'プロジェクトを保存',projectSaved:'プロジェクトを保存しました',projectManagerOnly:'プロジェクトの作成・編集はマネージャーロールを持つ人だけが行えます',projectManagerOnlyServerAdmin:'マネージャーロールが無いため、プロジェクトの作成・編集はサーバー管理者だけが行えます',startWork:'進行中にする',backTodo:'未着手に戻す',requiredMark:'*必須',requiredMissing:'必須項目が未入力です',confirmClose:'保存していない変更があります。閉じますか？',discardClose:'閉じる',cancel:'戻る',confirmDeletePersonal:'この個人タスクを削除します。よろしいですか？',dateOrder:'終了日は開始日以降にしてください',sectionUnset:'（未設定）',sectionNote:'このチケットの作業のセクションです（このアプリ上だけの設定で、Bnderには送られません）。セクションで絞り込むと、そのセクションの作業だけが出ます。',sectionNotePlain:'このチケットの作業のセクションです。セクションで絞り込むと、そのセクションの作業だけが出ます。',inTaskFilter:'ボードの絞り込みに出す（作業のセクション）',adoptSections:'このセクションの下に移す（中間セクションにする）',addMilestone:'マイルストーンを追加',editMilestone:'マイルストーンを編集',milestoneName:'名前',date:'日付',askedOf:'対象',actions:'アクション',rolesOf:'役割の一覧',seeBoard:'ボードで見る',stepDown:'リーダーを降りる',representative:'代表者',representativeUnset:'代表者未設定',subsection:'サブセクション',addSubsection:'サブセクションを追加',parentSection:'親セクション',noParent:'（親なし＝セクション）',dropBetween:'ここに入れる（%sの下）',dropMiddle:'%sとその下のセクションの間に入れる（中間セクションにする）',dropTop:'ここに入れる（最上位）',dropUnderRep:'代表者の直下に入れる（他の最上位セクションはこの下へ移ります）',currentHere:'現在ここ'},
 en:{tickets:'Period Work',overdue:'Overdue',waiting:'Assignment Pending',decisions:'Team Discussion',next:"What's Next",complete:'Done',takeTask:'Take This Task',assigned:'Assigned',pendingPlus:'Assignment Pending',doneFold:'Done',prev:'Earlier',nextWin:'Later',backToday:'Today',tlAll:'All',tlYear:'Year',tlMonth:'Month',tlWeek:'Week',tlDay:'Day',otherMembers:'Other People',timeline:'Timeline',work:'All Tasks',people:'People',teamScope:'Team Status',mineScope:'My Work',ticket:'Ticket',loading:'Loading…',showMore:'Show More (%s Left)',showingOf:'Showing %s of %s',needCircle:'Choose a Circle',needCircleHint:'Open this page with ?circle=<numeric ID> in the URL.',reminderPick:'The reminder listed several items. Choose which to open.',retryLoad:'Load Again',circleUnknown:'The circle could not be determined. Choose what to open.',pickDestination:'Open from Recent Reminders / Your Tickets',pickCircle:'Open a Circle',recentReminder:'Reminder',loadFailed:'Could Not Load',loadFailedHint:'Check the circle ID and your connection.',legendTeam:'red line = today, ◆ = milestone (dashed line = its date)',legendMine:'red line = today',parent:'Parent Ticket',parentNone:'(None)',parentNote:'Only in this app (not sent to Bnder). Drag and drop also works.',parentNotePlain:'Drag and drop also works.',children:'children',childOf:'Parent',dropHint:'Drop a task onto another task to make it a child',cycle:'A descendant cannot become the parent',personalTasks:'Personal Tasks',personalNote:'Saved on this device only',addTask:'Add',taskPlaceholder:'Write your own task',unassigned:'Unassigned',unknown:'No Due Date',today:'Today',pick:"Click a name to see what's next for them.",clear:'Show Everyone',noStart:'No Start Date',none:'None',milestone:'Milestones',items:' items',
     topics:"What's Next",board:'Board',load:'Task Assignments',loadLegend:'Ticket = assigned, circled ! = overdue, circled ? = no due date, document = assignment pending',loadLegendNoWaiting:'Ticket = assigned, circled ! = overdue, circled ? = no due date',filteredBy:'Showing only ',
     colOverdue:'Overdue',colNow:'TODO',colLater:'Upcoming Tasks',colNoDate:'No Due Date',colDone:'Done',reopen:'Reopen',
     fAll:'All',fOverdue:'Overdue',fNow:'In Period',fSoon:'Within 7 Days',fNoDate:'No Due Date',fUnassigned:'Unassigned',
     dueSoon:'Due Soon',login:'Log In with Discord',logout:'Log Out',loginHint:'Open this from the Discord Activity to be authenticated automatically for editing and My Work. In a browser this page is view-only.',activityAuthing:'Authenticating with Discord…',activityAuthFailed:'Discord authentication failed. This page is view-only.',activityRetry:'Retry',loginPending:'(login setup pending)',members:'People',you:'You',mine:'Mine',allView:'Everyone',myDash:'Your Dashboard',myTickets:'Your Tickets',newTicket:'New Ticket',save:'Save to Bnder',del:'Delete',confirmDelete:'Delete this ticket from both Bnder and the dashboard?',loginToEdit:'Open this from the Discord Activity to edit (you are authenticated automatically as a member of this server)',title:'Title',start:'Start Date',end:'End Date',assignees:'Assignees',mainAssignee:'Main Assignee',subAssignees:'Sub Assignees',addSubAssignee:'Add Sub Assignee',removeSubAssignee:'Remove This Sub Assignee',selectPerson:'(Select a Person)',assigneeNote:'Main/sub assignees live only in this app (not sent to Bnder).',assigneeNotePlain:'One main assignee and several sub assignees can be set.',noMain:'(Unassigned)',description:'Description',status:'Status',stTodo:'To Do',stDoing:'In Progress',stDone:'Done',bnderLinked:'Bnder #',bnderUnlinked:'Not in Bnder yet (saving creates it)',close:'Close',create:'Create in Bnder',createPlain:'Create',confirmDeletePlain:'Delete this ticket?',failed:'Failed',subtasks:'Subtasks',addSubtask:'Add Subtask',help:'Help',helpTitle:'What You Can Do',comments:'Comments',commentPlaceholder:'Write a comment',postComment:'Comment',copyLink:'Copy Link',copied:'Copied',copyFailed:'Could not copy. Copy the link below by hand',editComment:'Edit',deleteComment:'Delete',saveComment:'Save',cancelEdit:'Cancel',confirmDeleteComment:'Delete this comment?',noComments:'No comments yet',commentsUnlinked:'Not in Bnder yet. Commenting creates it in Bnder.',loadingComments:'Loading comments…',discOpen:'Open Topics',discResolved:'Resolved',discRejected:'Dropped',discResolve:'Resolved',discReject:'Mark as Dropped',discRevive:'Revive',discForum:'Forum to Pull From',discForumSet:'Settings',memberRole:'Role Counted as Members',memberRoleUnset:'(Not set = everyone in the server)',memberRoleNote:'Only holders of the chosen role count as members. Not set means every human member of the server.',importRoles:'Import from Roles',importRolesTitle:'Import Sections from Roles',importRolesNote:'Each chosen role becomes a section named after the role, and its holders become members of that section. An existing section of the same name is linked instead of duplicated.',importRolesSearch:'Filter by Role Name',importRolesAll:'Select Shown',importRolesNone:'Clear Selection',importRolesMembers:'Make role holders members of the section',importRolesSync:'Also remove people who no longer hold the role',importRolesBtn:'Import Chosen Roles',importRolesPick:'Choose at least one role to import',importRolesEmpty:'No roles to import (the bot may not be able to read this server\'s roles)',importRolesDone:'Imported',identityLinks:'Same-Person Accounts',identityTitle:'Link Same-Person Accounts',identityNote:'A subaccount often uses a different name, so nothing is matched by name: choose both accounts here by hand from this server\'s members. A linked subaccount no longer appears separately in the organization chart, member list or assignee candidates, and its assignments count as the main account\'s. Opening the app with the subaccount behaves exactly as opening it with the main account, including permissions (manager, admin, server administrator), display name, avatar and personal tasks. The link applies to every server sharing this app. Unlinking shows the accounts separately again (section memberships folded into the main account stay there).',identitySub:'Subaccount',identityMain:'Main Account',identityLinkBtn:'Link',identityUnlink:'Unlink',identityNone:'No links yet',identityConfirmUnlink:'Remove this link? The subaccount will be shown separately again.',identitySame:'The subaccount and the main account cannot be the same account',identityLinked:'Linked',identityUnlinked:'Unlinked',filesScope:'Files',adminScope:'Admin Settings',adminUnset:'(Not Set)',knowledgeBase:'Knowledge Base',kbUnset:'Knowledge base URL is not set',filesUnset:'No shared drive is set for this server',driveSetting:'Shared Drive Settings',bnderSetting:'Bnder Settings',bnderKey:'Bnder API Key',bnderKeyNote:'The Bnder API key for this server, issued by the workspace owner under Bnder User Settings, Advanced, Development. Saving an empty value unsets it: the server is then treated as not having Bnder, and Project Tracker covers its reminders itself. The key is stored on the server only and never shown here.',bnderConfigured:'Set',bnderKeyPlaceholder:'Enter a new key and save (empty = unset)',remindDm:'Remind by DM',remindedDm:'DM sent',lastReminded:'DM sent',remindDmNoId:'No Discord account is known for this person, so no DM can be sent',dmReminderSetting:'DM Reminders',dmReminderNote:'Project Tracker sends a DM with a button that launches the Activity straight to the item, only for what Task Manager cannot cover: assignment-pending items and assignments, sub assignees’ deadlines, and the main assignee of a ticket not yet in Bnder. A linked ticket’s main-assignee deadline and milestones stay with Task Manager and are not duplicated. Assignment-pending first after 2 weeks undecided, then every 2 weeks (at most 4 automatic DMs); deadlines the day before, on the day, and every 3 days once overdue (up to 14 days overdue); one DM per person. The progress-check bot only covers conversation waits that are neither tickets nor assignment-pending, and agreed work with no deadline, so the same item is never nagged about twice.',dmReminderNoteNoBnder:'Bnder is not introduced on this server, so Project Tracker sends DMs with a button that launches the Activity straight to the item for assignments, comments, deadlines, milestones and assignment-pending items (never a browser URL). Assignments and comments are sent at once; assignment-pending first after 2 weeks undecided, then every 2 weeks (at most 4 automatic DMs); deadlines the day before, on the day, and every 3 days once overdue (up to 14 days overdue); milestones the day before and on the day; one DM per person.',dmOn:'On',dmOff:'Off',dmTurnOn:'Turn On',dmTurnOff:'Turn Off',logoSetting:'Logo',logoNote:'The logo shown in the header next to the circle name. Per server; PNG, JPEG, GIF, WebP or SVG, up to 2MB.',logoChoose:'Choose an Image',logoRemove:'Remove Logo',logoSaved:'Logo set',logoRemoved:'Logo removed',driveRoot:'Shared Drive ID (or Folder URL)',driveRootNote:'Sets the shared drive for this server only; each server can point at a different drive. Leave empty for unset: the Files button is then disabled. Add the service account as a member (content manager) of that shared drive.',driveSaEmail:'Service Account',driveSaMissing:'The service-account key is not installed yet, so files cannot be operated until it is.',kbUrl:'Knowledge Base URL (Optional)',filesTitle:'Shared Drive',filesNote:'',localFiles:'Files Being Edited on This Device',localSaved:'Saved to your device. Open it with the app associated with its extension and save; the save is reflected back to Drive automatically while this page stays open.',localWatching:'Waiting for changes (saving reflects back to Drive)',localSyncing:'Reflecting to Drive…',localSynced:'Reflected to Drive',localConflict:'The Drive file changed too. Confirm before overwriting',localError:'Could not reflect to Drive',localSyncNow:'Reflect to Drive Now',localOverwrite:'Overwrite and Reflect',localStop:'Finish (Check In)',localTooLarge:'Files over 100MB cannot be opened here. Open them from Google Drive.',uploading:'Uploading',uploadDone:'Done',uploadFailedDirect:'Could not send directly to Drive',uploadFolder:'Upload Folder',previewFile:'Preview',editOnDevice:'Check Out and Edit',editFolderOnDevice:'Check Out Folder',checkedOutBy:'%s is editing (checked out)',checkedOutMine:'You are editing (checked out)',checkedOutChild:'%s is editing inside (checked out)',driveReadonly:'read-only in Drive',readonlyFailedWarn:'%s file(s) could not be made read-only in Drive; those can still be edited directly in Drive.',resumeEdit:'Resume Editing',checkin:'Check In',forceRelease:'Force Release',confirmCheckin:'Check in and release the lock? The edit session will end.',confirmForceRelease:'Force-release the checkout by %s? The file on their device stays, but automatic reflection (watching) ends. You can apply your changes by replacing it from that file. If someone else has already applied a different edit, their edit will be lost, so please check beforehand whether anyone has made changes.',checkedIn:'Checked in',forceReleased:'Force-released',localDeleteManual:'The temporary copy on this device could not be deleted from the browser. Delete it manually.',editSessionOpened:'Checked out. The edit-session page opened in your browser: choose where to save the file, edit it in your app and save, and it reflects back to Drive automatically. Press Finish (Check In) on that page when done.',externalOpenFailed:'Could not open your browser automatically. Copy the link below and open it in your browser.',downloadFile:'Download',previewLoading:'Loading preview…',previewTruncated:'(Showing the beginning only; the file is long)',previewTooLarge:'Files over 100MB cannot be previewed here. Open them from Google Drive.',previewEditNote:'To edit in an app on your device, use Edit on Device to write the file out (browsers cannot launch the associated app for you).',textEditNote:'You can edit here and Save to Drive (saved as UTF-8).',saveToDrive:'Save to Drive',savedToDrive:'Saved to Drive',saveConflict:'The Drive file changed first. Overwrite it?',officePreviewNote:'View-only preview (converted to PDF by Drive; font substitution may differ from your device). Use Edit on Device to edit.',previewConverting:'Converting to PDF for a closer layout…',previewPdfFailed:'Could not show the PDF; keeping the simplified view.',pdfPrevPage:'Previous Page',pdfNextPage:'Next Page',pdfZoomIn:'Zoom In',pdfZoomOut:'Zoom Out',pdfFitWidth:'Fit Width',pdfPageOf:'Page %s of %s',previewFallbackNote:'Conversion failed, so this is a simplified view (layout is not reproduced).',googlePreviewNote:'Google documents are view-only here. Use Open in Drive to edit (Google login and sharing permission required).',dropHere:'Drop here to upload into the folder you have open',uploadOverall:'Overall',uploadFilesUnit:' files',uploadWaiting:'Waiting',filesNotConfigured:'Shared-drive access is not set up yet (service account missing).',filesLogin:'Files are available from the Discord Activity (auto-authenticated). No Google login needed.',newFolder:'New Folder',uploadFile:'Upload',renameFile:'Rename',moveFile:'Move',replaceFile:'Replace',trashFile:'Move to Trash',openInDrive:'Open in Drive',folderName:'Folder Name',fileName:'Name',modified:'Modified',fileSize:'Size',confirmTrash:'Move "%s" to trash?',moveTo:'Destination Folder',rootFolder:'Shared Drive',reloadFiles:'Reload',fileTooLarge:'Could not add this file here',roleMembers:' people',roleImported:'Imported',roleExistingSection:'Links to existing section “%s”',roleManaged:'Managed Role',adminOnly:'Only holders of the admin role and server administrators can change this setting',adminOnlyServerAdmin:'There is no admin role, so only server administrators can change this setting',createTopic:'Create Topic',topicTitle:'Thread Title',topicImage:'Image (Optional)',topicTag:'Tag',selectTag:'(Select a Tag)',createTopicBtn:'Create Thread',editTopic:'Edit Topic',saveTopic:'Save to Discord',topicImageReplace:'Replace Image (Optional)',removeTopicImage:'Remove Image',topicEditNote:'Title, description and image can be changed. Description and image only for topics created from this app (for topics a person posted in Discord, Discord only allows changing the title from here).',openInDiscord:'Open in Discord',loginRequired:'Open this from the Discord Activity to use this feature (you are authenticated automatically)',orgChart:'Organization Chart',role:'Role',roleUnset:'No role yet',editRole:'Set Role',rolePlaceholder:'e.g. Script, Backgrounds, Music',savePlain:'Save',clearRole:'Clear Role',section:'Section',leader:'Leader',leaderUnset:'No leader yet',addSection:'Add Section',editSection:'Edit Section',sectionName:'Section Name',sectionPlaceholder:'e.g. Script section',noSection:'(No Section)',unassignedSection:'No Section',deleteSection:'Delete Section',confirmDeleteSection:'Delete this section? Its members become unassigned.',editMemberOrg:'Set Section & Role',roleInSection:'Role in Section',managerOnly:'Only people with the Manager role can create or edit sections',managerOnlyServerAdmin:'There is no Manager role, so only server administrators can create or edit sections',ownOnly:'You can only set your own assignments',mySection:'My Section',allSections:'All Sections',allProjects:'All Projects',member:'Member',allMembers:'All Members',clearFilters:'Clear Filters',noProject:'(No Project)',project:'Project',projectNote:'The project this ticket belongs to. Choosing a project linked to Bnder also moves the Bnder task there; an unlinked project is classification in this app only.',projectNotePlain:'The project this ticket belongs to.',addProject:'Add Project',editProject:'Edit Project',projectName:'Project Name',projectDeadline:'Project Deadline (Optional)',saveProject:'Save Project',projectSaved:'Project saved',projectManagerOnly:'Only people with the Manager role can create or edit projects',projectManagerOnlyServerAdmin:'There is no Manager role, so only server administrators can create or edit projects',startWork:'Start',backTodo:'Back to To Do',requiredMark:'*Required',requiredMissing:'Required fields are missing',confirmClose:'You have unsaved changes. Close anyway?',discardClose:'Close',cancel:'Back',confirmDeletePersonal:'Delete this personal task?',dateOrder:'The end date must be on or after the start date',sectionUnset:'(Not Set)',sectionNote:'The section this work belongs to (only in this app, not sent to Bnder). Filtering by a section shows only that section\'s work.',sectionNotePlain:'The section this work belongs to. Filtering by a section shows only that section\'s work.',inTaskFilter:'Show in Board Filter (Work Section)',adoptSections:'Move under this section (make it an intermediate section)',addMilestone:'Add Milestone',editMilestone:'Edit Milestone',milestoneName:'Name',date:'Date',askedOf:'Who',actions:'Actions',rolesOf:'Roles',seeBoard:'See on Board',stepDown:'Step Down as Leader',representative:'Representative',representativeUnset:'No representative yet',subsection:'Subsection',addSubsection:'Add Subsection',parentSection:'Parent Section',noParent:'(No Parent = Section)',dropBetween:'Drop here (under %s)',dropMiddle:'Drop between %s and the sections under it (make it an intermediate section)',dropTop:'Drop here (top level)',dropUnderRep:'Drop directly under the representative (the other top-level sections move under this one)',currentHere:'already here'}};
// Bnder task number in front of the title, Lychee Redmine style:
// "#29 第1話の脚本製作". Unlinked tickets have no number yet.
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
  if(!canEdit()){alert(T[LANG].loginToEdit);return;}
  if(isDescendant(targetId,id)){alert(T[LANG].cycle);return;}
  try{await apiPost('/api/tickets/'+id+'/update',{parent_id:targetId});
    await reloadData();}
  catch(e){alert(T[LANG].failed+': '+e.message);}
}
// Board columns are statuses (未着手 / 進行中 / 完了), nothing
// else: overdue and no-due-date are a different axis (dates), so
// they show as card tags and filter chips, never as columns --
// an overdue todo is still a todo. Dropping a card on a column
// sets that status (reflected to Bnder like a popup save).
// Dropping on a card still makes it that card's child (dropOn
// stops propagation, so the column never sees that drop).
async function setTicketStatus(id,status){
  if(!canEdit()){alert(T[LANG].loginToEdit);return;}
  try{await apiPost('/api/tickets/'+id+'/update',{status});
    await reloadData();}
  catch(e){alert(T[LANG].failed+': '+e.message);}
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
  if(SCOPE==='mine') return !!meId()&&ticketFor(t,meId(),meName())&&passesMember(t)&&passesFilter(t)&&passesSection(t)&&passesProject(t);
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
function updateNavBtns(){
  const b=document.querySelector('#backBtn');
  if(b){b.disabled=!NAV_STACK.length;
    b.textContent=LANG==='ja'?'← 戻る':'← Back';}
  const r=document.querySelector('#reloadBtn');
  if(r) r.textContent=LANG==='ja'?'↻ 再読み込み':'↻ Reload';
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
    <div class="meta">${proj?`<button class="linklike" onclick="goProject('${esc(proj.id)}')">${esc(proj.name)}</button> ・ `:''}${esc(t.area||'')}${t.deliverable?' / '+esc(t.deliverable):''} ・ ${people(t)}${parentLabel(t)?' ・ '+parentLabel(t):''}</div></div>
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
        return `<div class="kcard" role="button" tabindex="0" onclick="openDetail(${t.id})" onkeydown="if(event.key==='Enter')openDetail(${t.id})" style="margin-left:${depth*14}px"${dragAttrs(t.id)}><span class="t">${depth?'↳ ':''}${esc(titleOf(t))}</span>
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
  if(!canEdit()){alert(T[LANG].loginToEdit);return;}
  try{await apiPost('/api/waiting/'+id+'/complete',{});await reloadData();}
  catch(e){alert(T[LANG].failed+': '+e.message);}
}
// Manual DM reminder for one assignment-pending item: Bnder has
// no ticket for it, so Task Manager cannot remind about it. The
// server enforces the per-server switch and a 1-day guard.
async function remindWaiting(id){
  const t=T[LANG];
  if(!canEdit()){alert(t.loginToEdit);return;}
  try{
    await apiPost('/api/waiting/'+id+'/remind',{});
    alert(t.remindedDm);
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
    catch(err){alert(T[LANG].failed+': '+err.message);}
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
    catch(err){alert(T[LANG].failed+': '+err.message);}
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
  return new Promise(resolve=>{
    const d=$('#confirmDlg'), t=T[LANG];
    d.innerHTML=`<p class="confirm-msg">${esc(message)}</p>
      <div class="tform-actions">
        <button type="button" class="confirm-cancel">${t.cancel}</button>
        <button type="button" class="confirm-ok ${danger?'danger':'primary'}">${esc(okLabel||t.close)}</button>
      </div>`;
    let done=false;
    const finish=v=>{if(done)return;done=true;if(d.open)d.close();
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
// window.prompt()/alert() are silently disabled inside the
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
  if(!canEdit()){alert(T[LANG].loginToEdit);return;}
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
  if(!canEdit()){alert(t.loginToEdit);return;}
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
  // A dashboard fetched just before Activity auth landed must
  // not flip the page back to unauthenticated.
  if(DATA.auth&&(DATA.auth.authenticated||!(AUTH&&AUTH.authenticated)))
    AUTH=DATA.auth;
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
  return `<form id="ticketForm" class="tform" novalidate data-waiting="${waitingId||''}">
    <label><span>${x.title}${reqMark()}</span><input name="title" required maxlength="1250" value="${esc(t.title)}"${dis}></label>
    <label>${x.status}<select name="status"${dis}>
      ${[['todo',x.stTodo],['in_progress',x.stDoing],['done',x.stDone]]
        .map(([v,l])=>`<option value="${v}"${(t.status===v||(v==='todo'&&t.status==='open'))?' selected':''}>${l}</option>`).join('')}
    </select></label>
    <div class="tform-grid">
      <label><span>${x.start}${mark}</span><input type="date" name="start_date" value="${esc(t.start_date||'')}"${dis}${req}></label>
      <label><span>${x.end}${mark}</span><input type="date" name="end_date" value="${esc(t.end_date||'')}"${dis}${req}></label>
    </div>
    <label>${x.mainAssignee}<select name="main_assignee"${dis}><option value="">${x.noMain}</option>${mainExtra}${assigneeOptions(mainSel?[mainSel]:[],subSel)}</select></label>
    <div class="sub-field"><span class="field-label">${x.subAssignees} ${tip(bnderOn()?x.assigneeNote:x.assigneeNotePlain)}</span>
      <div id="subAssignees">${subSel.map((id,i)=>subAssigneeRow(id,[mainSel,...subSel.filter((_,j)=>j!==i)].filter(Boolean))).join('')}</div>
      ${editBtn(`<button type="button" class="add-sub" data-action="add-sub">+ ${x.addSubAssignee}</button>`)}
    </div>
    ${projectField(t,dis,isNew)}
    <label><span>${x.section} ${tip(bnderOn()?x.sectionNote:x.sectionNotePlain)}</span><select name="section_id"${dis}>${sectionOptions(t)}</select></label>
    <label><span>${x.parent} ${tip(bnderOn()?x.parentNote:x.parentNotePlain)}</span><select name="parent_id"${dis}>${parentOptions(t)}</select></label>
    ${childrenHtml||''}
    ${t.description?`<div><span class="field-label">${x.description}</span><div class="md ticket-desc">${discordMarkdown(t.description)}</div></div>`:''}
    ${canEdit()?`<label>${t.description?'':x.description}<textarea name="description" rows="4" maxlength="2000" aria-label="${esc(x.description)}"${dis}>${esc(t.description||'')}</textarea></label>`:`<textarea name="description" hidden>${esc(t.description||'')}</textarea>`}
    <div class="tform-actions">${editBtn(`<button type="submit" class="primary">${isNew?(bnderOn()?x.create:x.createPlain):(bnderOn()?x.save:x.savePlain)}</button>`)}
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
    <button type="button" class="btn-small" onclick="copyTicketLink(this)">${T[LANG].copyLink}</button>
    ${parentLabel(t)?'<br>'+parentLabel(t):''}</p></div>`
     +ticketForm(t,null,false,subtasksHtml(t))
    +`<section class="comments" id="comments"><h3>${T[LANG].comments}</h3>
       <div id="commentList"><p class="muted">${T[LANG].loadingComments}</p></div>
       <form id="commentForm" class="comment-form" novalidate>
              <label class="comment-label"><span>${T[LANG].comments}${reqMark()}</span>
              <textarea name="text" rows="3" maxlength="4000" required placeholder="${T[LANG].commentPlaceholder}"${canEdit()?'':' disabled'}></textarea></label>
              <div class="tform-actions">${editBtn(`<button type="submit" class="primary">${T[LANG].postComment}</button>`)}</div>
              <p id="commentResult" class="muted"></p></form>
     </section>`);
  const f=$('#ticketForm');
  f.onsubmit=async ev=>{ev.preventDefault();await saveTicket(id,f);};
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
 board:{ja:{body:"未着手／進行中／完了のステータス列で、いまの立ち位置が見えます。遅れ・期限間近・期限不明はカードの表示と絞り込みで分かります。「自分の作業」では自分の担当だけが出ます。チケットの作成・編集はポップアップで行います（Bnder連携時はBnderへ反映され、未導入時はこのアプリに保存されます）。"},
  en:{body:"To Do / In Progress / Done status columns show where things stand. Overdue, Due Soon and No Due Date show as card tags and filters. My Work shows only your tickets. Tickets are created and edited in a popup (written through to Bnder where it is introduced; kept in this app where it is not)."},items:[
   ["board-filter","絞り込み：プロジェクト・セクション・メンバーのドロップダウンと、期間の絞り込み（すべて・遅れあり・期間中・7日以内・期限不明・担当未定）で絞れます。セクションは担当者の所属ではなく、チケットに付けたセクションで判定します。「フィルタをクリア」でまとめて解除できます。","Filtering: the Project, Section and Member dropdowns plus the period filter (All / Overdue / In Period / Within 7 Days / No Due Date / Unassigned) narrow the board. Section is judged by the section set on each ticket, not by assignees' memberships. Clear Filters removes them all at once."],
   ["board-tickets","チケットの操作：カードをクリックするとポップアップで見て編集できます。「+ チケットを作成」で新しいチケットを作れます（タイトル・開始日・終了日・プロジェクトが必須、担当は未定でも可）。カードの「完了」ボタンでその場で完了にできます。","Ticket Operations: click a card to view and edit it in a popup. New Ticket creates a ticket (title, start date, end date and project required; the assignee may stay unassigned). A card's Done button completes it on the spot."],
   ["board-drag","ドラッグ：カードを別の列へドラッグするとステータスが変わります。タスクを別のタスクに重ねると子チケットになります（親子はこのアプリ上だけの設定です）。","Dragging: drag a card to another column to change its status. Drop a task onto another task to make it a child (parent/child lives only in this app)."],
   ["ticket-edit","チケットの編集：ポップアップでタイトル・ステータス・開始日・終了日・説明を編集し、「保存してBnderへ反映」（Bnder未導入時は「保存」）で保存されます。主担当は1人、副担当は「+ 副担当を追加」で複数人（このアプリ上だけの設定）。プロジェクト・セクション・親チケットもここで設定し、プロジェクトの追加・編集もポップアップからできます（追加・編集はマネージャーのみ）。子チケットは「+ 子チケットを追加」から作れます。必須項目が空のまま保存するとその欄が赤くなってシェイクし、保存していない変更があるまま閉じようとすると確認が出ます。","Editing a Ticket: title, status, start/end dates and description are edited in the popup and saved (to Bnder where it is introduced). One main assignee, several sub assignees via Add Sub Assignee (only in this app). Project, section and parent ticket are set here too, and projects can be added/edited in the popup (managers only). Subtasks are added with Add Subtask. Saving with a required field empty turns it red and shakes it; closing with unsaved changes asks first."],
   ["ticket-comment","コメント・リンク・削除：「リンクをコピー」でそのチケットを直接開くリンクをコピーできます。ポップアップの下でコメントを投稿でき、コメント番号をクリックするとそのコメントへのリンクがコピーされます。「削除」は確認のうえ消えます（Bnder連携時はBnderからも消えます）。コメントはBnder未導入時もこのアプリに保存され、担当者と既存のコメント投稿者へDMが届きます。自分のコメントは編集でき、削除は本人と管理者ができます。","Comments, Links, Deletion: Copy Link copies a link that opens the ticket directly. Comments are posted at the bottom of the popup; clicking a comment number copies a link to that comment. Delete removes the ticket after confirmation (from Bnder too, where it is introduced). Comments are kept in this app where Bnder is not introduced, and assignees and previous commenters get a DM. You can edit your own comments; deletion is for the author and admins."],
  ]},
 waiting:{ja:{body:"誰かに担当をお願いしていて、返事を待っていることが並びます。ボードの状態ではなく、独立した項目です。合意が取れるまでは、その人の担当や遅れにはなりません。「自分の作業」では自分宛ての分だけが出ます。"},
  en:{body:"Things someone has been asked to take on, still awaiting their answer. This is its own item, not a board status. Until they agree, it is not their assignment or their delay. My Work shows only items addressed to you."},items:[
   ["waiting-actions","担当依頼中の操作：「タスクを引き受ける」で、自分が主担当になった状態でチケット作成画面が開きます。チケットが作られるとこの項目は自動で完了になります。チケットを作るまでもないものは「完了」で消せます。「DMでリマインド」で対象へ、担当依頼中へ直接起動するボタン付きのDMを送れます（Task Managerにはこの項目が無いため）。返事が無いまま2週間たつと、自動でもDMが届きます。","Assignment Pending: Take This Task opens the ticket creation form with you already set as the main assignee; once the ticket is created, the item completes itself. Done clears an item that does not need a ticket. Remind by DM sends the person a DM with a button that launches the Activity straight to Assignment Pending (Task Manager has no such item). With no answer for 2 weeks, a DM also arrives automatically."],
  ]},
 timeline:{ja:{body:"ガントチャートで各作業の期間が見えます。マイルストーンはプロジェクトごとに1列で横並びです（◆、日付と名前のラベル付き、破線がその日付）。マイルストーンがまだ無いプロジェクトでも線が出て、線をクリックして追加できます。期限不明の作業は下に並びます。"},
  en:{body:"A Gantt chart of each period. Milestones sit one row per project, side by side (◆ with a date-and-name label, dashed line at its date). The line shows even for a project with no milestones yet; click it to add one. Tasks with no due date are listed below."},items:[
   ["timeline-bars","バーの操作：バーをクリックするとポップアップでチケットを見て編集できます。バーをドラッグすると期間全体が動き、左端・右端をドラッグすると開始日・終了日だけが変わります。どちらも保存されます（Bnder連携時はBnderへ反映されます）。開始日が無いバーは終了日だけが動きます。","Bars: click a bar to view and edit the ticket in a popup. Dragging a bar moves the whole period; dragging its left or right edge changes only the start or end date. Both are saved (written through to Bnder where it is introduced). A bar with no start date moves only its end date."],
   ["timeline-view","表示の切り替え：「全体」「年」「月」「週」「日」のボタンで日付を見る単位を切り替えられます（細かい調整は「日」）。「前へ」「次へ」で表示する期間をずらし、「今日へ」で戻ります。チャートは横方向にスクロールでき、何もないところをドラッグしても横に動かせます。名前と日付の列は固定表示です。","View Controls: the All / Year / Month / Week / Day buttons switch the scale dates are viewed at (Day for fine adjustments). Earlier / Later shift the visible window and Today brings it back. The chart scrolls sideways, and dragging an empty part pans it; the name and date columns stay fixed."],
   ["timeline-milestones","マイルストーン：◆やそのラベルをクリックすると、チップで名前と日付を編集できます。◆やラベルをドラッグすると日付だけが動きます。マイルストーンの線をクリックすると、その日付で追加するチップが出ます。どちらも保存されます（Bnder連携時はBnderへ反映されます）。Bnder未導入時は、前日と当日にマイルストーンのDMが代表者（未設定なら未完了チケットの主担当）へ届きます。","Milestones: click a ◆ or its label to edit name and date in the chip; drag it to move just the date. Clicking a milestone line opens the chip to add one at that date. Both are saved (written through to Bnder where it is introduced). Where Bnder is not introduced, a milestone DM goes to the representative (or the undone tickets' main assignees) the day before and on the day."],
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
   ["decisions-topics","議題を見る・作る・編集する：タイトルをクリックすると説明と画像がポップアップで出て、「Discordで開く」でそのスレッドをDiscordで開けます。「+ 議題を作成」でDiscordにスレッドを作れます（タイトル・説明が必須。タグ必須のフォーラムではタグも必須。画像は任意）。ポップアップの「議題を編集」でタイトル・説明・画像を変更できます（説明と画像は、このアプリから作成した議題だけ変更できます）。","Topics: click a title to see its description and image in a popup, and Open in Discord to open that thread in Discord. Create Topic makes a real Discord thread (title and description required, tag too where the forum requires one; image optional). Edit Topic in the popup changes the title, description and image (description and image only for topics created from this app)."],
   ["decisions-state","議題の振り分け：「解決」「ボツとしてマーク」で進行中の議題を振り分けられます。「復活させる」で解決・ボツになった議題を進行中に戻せます。","Sorting Topics: Resolved / Mark as Dropped sorts an open topic. Revive brings a resolved or dropped topic back to open."],
  ]},
 files:{ja:{body:"そのサーバーに設定した共有ドライブのファイルが見えます。Googleログインは不要で、DiscordのActivityから開くと自動で認証されます。操作できるのはサーバーのメンバーだけです。未設定のサーバーでは「ファイル」ボタンがDisabledになります。"},
  en:{body:"Files in the shared drive set for this server. No Google login is needed; opening from the Discord Activity authenticates you automatically. Only server members can operate on files. Where no drive is set, the Files button is disabled."},items:[
   ["files-browse","ファイルを見る・端末で編集する：フォルダ名をクリックすると中へ入り、上のパンくずで戻れます。画像・PDF・テキスト・音声・動画、Word・Excel・PowerPoint、Googleドキュメント等は、ファイル名をクリックするとこの画面の中でプレビューできます（100MBまで。Office系はまず簡易表示で開き、DriveでPDFに変換でき次第、実際のレイアウト表示に切り替わり、テキスト系はその場で編集してDriveへ保存できます）。「端末で編集」を押すとブラウザで編集セッションページが開きます。フォルダの「フォルダごと端末で編集」では、フォルダの中身を構造ごと書き出して監視し、変更・新規ファイル・新規サブフォルダをDriveへ自動で反映します（削除は反映されません。1000件・合計2GBまで、100MB超のファイルとGoogleドキュメント等は書き出し対象外です）。そこで保存先を選んで書き出し、拡張子に紐づけられたアプリで開いて保存すると、ページを開いている間はDriveへ自動で反映されます（置き換え不要）。保存先を選べないブラウザでは、ダウンロードして編集し、保存したファイルをページへドロップして反映します。Google Drive for Desktopで共有ドライブを直接編集する場合は、保存すればそのままDriveへ反映されます。チェックアウト中は他の人は編集・置き換えできず（プレビューとダウンロードはできます）、名前変更・移動・ゴミ箱への移動は本人も含めできません。あわせてDrive側でも対象ファイル（フォルダの場合は配下の全ファイル）が読み取り専用になるため、Google DriveやDrive for Desktopから直接編集することもできません（チェックイン・強制解除・7日の自動解除で読み取り専用も解けます。ただし編集権限を持つ人はDrive側で読み取り専用を外すことができ、ゴミ箱への移動は読み取り専用でも止められません。Drive側で読み取り専用が外されていた場合や、対象（フォルダの場合は配下のファイル）がDrive側でゴミ箱へ移動された場合は、管理者の強制解除と同じ扱いになります（フォルダの場合は配下の1件でも該当したら全体を解除。ロックが解け、監視は終了しますが端末のファイルは残ります）。本人の反映保存で一時的に解除している間は、この判定の対象になりません）。編集が終わったら編集セッションページの「完了（チェックイン）」でロックを解除します（一時コピーは削除されます）。ページを閉じてしまった場合は、ファイル一覧の「編集を再開」から続きを開くか、「チェックイン」で解除できます。ロックは7日で自動解除され、管理者はいつでも強制解除できます。本人がチェックインせずに解除された場合（管理者の強制解除、Drive側で読み取り専用が外された、Drive側でゴミ箱へ移動された、7日の自動解除）は、理由と対象・時刻を本人へDMで知らせ、編集セッションページにも理由が表示されます（この通知はDMリマインドの設定に関わらず送ります）。端末のファイルはそのまま残ります。ファイルから差し替えれば変更を適用出来ます。先に別の編集を適用している人がいる場合、その人の編集は消えてしまうため変更した人がいないか事前に確認して下さい。実行系のファイルは開かずダウンロードだけです。","Browsing and Editing Files: click a folder name to go inside; the breadcrumb above takes you back. Images, PDFs, text, audio, video, Word, Excel, PowerPoint and Google documents preview inside this page when you click the file name (up to 100MB; Office files open in a simplified view first and switch to the real layout once Drive has converted them to PDF, and text files can be edited there and saved back to Drive). Edit on Device opens an edit-session page in your browser. Edit Folder on Device writes a whole folder tree out together and watches it, reflecting changes, new files and new subfolders back to Drive automatically (deletions are not reflected; up to 1000 files / 2GB total, files over 100MB and Google documents are not written out): choose where to save the file there, open it with the app associated with its extension and save, and the change reflects back to Drive automatically while that page stays open (no Replace needed). In a browser without a save-location picker, download the file, edit it, and drop the saved file onto that page. With Google Drive for Desktop, editing the shared drive there and saving reflects to Drive as usual. While checked out, other people cannot edit or replace it (preview and download still work), and rename/move/trash are blocked for everyone. The file (for a folder, every file under it) is also made read-only in Drive itself, so it cannot be edited directly in Google Drive or Drive for Desktop either (check-in, force-release and the 7-day auto-release lift the read-only restriction too; note that anyone with editor rights can remove the read-only restriction in Drive, and trashing is not blocked by it. If the restriction is found removed in Drive, or the target (for a folder, a file under it) is found moved to Drive's trash, it is treated exactly like an admin force-release -- for a folder, even one file under it affected releases the whole lock; watching stops and the file on that device stays. The temporary lift during the owner's own reflected saves does not trigger this). Finish with Finish (Check In) on the edit-session page to release the lock (the temporary copy is deleted). If you closed that page, resume from the file list or check in there. Locks auto-release after 7 days, and an admin can force-release at any time. Whenever a checkout ends without the owner checking in (admin force-release, the read-only restriction removed in Drive, the target moved to Drive's trash, or the 7-day auto-release), the owner is told the reason, target and time by DM and on the edit-session page (this notice is sent regardless of the DM reminder setting); the file on that device stays as-is. You can apply your changes by replacing it from that file. If someone else has already applied a different edit, their edit will be lost, so please check beforehand whether anyone has made changes. Executable files only download."],
   ["files-organize","ファイルの整理：「新規フォルダ」でフォルダを作り、「アップロード」で複数ファイルを、「フォルダごとアップロード」でフォルダ構造ごと追加できます（同名フォルダがあればその中へ合流し、空フォルダも作ります。端末からDriveへ直接送るので大きいファイルも可）。ファイル／フォルダをこの画面へドラッグ＆ドロップしても、いま開いているフォルダへ追加できます。複数ファイルは同時に4件まで並列で送ります。進捗パネルには全体（何件中何件・合計容量・速度・残り時間）と各ファイルの進捗が出て、失敗したファイルは理由付きで残り、他は続行します。各ファイルの「名前を変更」「移動」「置き換え」「ゴミ箱へ移動」で整理できます。削除はGoogle Driveと同じくゴミ箱への移動で、完全削除はしません。「再読み込み」で一覧を最新にできます。","Organizing Files: New Folder creates a folder and Upload adds several files at once and Upload Folder adds a whole folder tree (merging into a same-name folder where one exists, empty folders included; sent straight from your device to Drive, so large files work too). Dragging files or folders onto this page also adds them to the folder you have open. Several files send in parallel, up to four at a time. The progress panel shows the overall count, total size, speed and time left plus each file; a failed file stays listed with its reason while the rest continue. Each file's Rename / Move / Replace / Move to Trash organizes it; delete moves to trash as in Google Drive, never permanently. Reload refreshes the list."],
  ]},
 admin:{ja:{body:"管理者向けの設定はすべてこのタブに集まっています。タブ自体が管理者（管理者ロール保持者とサーバー管理者。管理者ロールが無いサーバーではサーバー管理者だけ）にだけ出ます。"},
  en:{body:"Every admin setting lives in this tab. The tab itself shows only to admins (admin-role holders and server administrators; only server administrators where there is no admin role)."},items:[
   ["admin-members","メンバーまわりの設定：「メンバーとして数えるロール」で、メンバーとして数えるロールを選べます（未設定ではサーバーの全員）。「ロールからインポート」では必要なロールだけ選んでセクションとして取り込めます（ロール名がそのままセクション名になり、保持者がメンバーになります）。「同一人物のアカウント」では本アカウント（上）とサブアカウント（下）を手動で紐づけられます。名前では判定せず、サブアカウントで開いても本アカウントと同じ人物として動きます。","Member Settings: Role Counted as Members chooses which role's holders count as members (not set means everyone in the server). Import from Roles turns chosen roles into sections named after the role, with their holders as members. Same-Person Accounts links a main account (top) and a subaccount (bottom) by hand, never by name; opening with the subaccount then behaves exactly as the main account."],
   ["admin-server","サーバーまわりの設定：「共有ドライブ設定」で、そのサーバー専用の共有ドライブとナレッジベースURLを設定できます（空にすると未設定に戻り、ボタンがDisabledになります）。「拾うフォーラム」で、チームで相談に拾うフォーラムを変更できます。「ロゴ」で、ヘッダーのサークル名の横に出るロゴ画像を設定・変更できます。「DMリマインド」で、Activityを直接起動するボタン付きDMの有効・無効を切り替えられます。Bnder連携時はTask Managerでまかなえない分（担当依頼中・副担当の期限・Bnder未連携チケットの主担当の期限）だけ、Bnder未導入時は担当割当・コメント・期限・マイルストーンも含めてProject Trackerが送ります。進捗確認botとは棲み分けてあり、同じ件で重ねて催促しません。","Server Settings: Shared Drive Settings sets this server's shared drive and knowledge-base URL (empty means unset, and the buttons stay disabled). Forum to Pull From changes which forum Team Discussion topics come from. Logo sets the image shown in the header next to the circle name. DM Reminders turns on or off the DMs with a button that launches the Activity straight to the item: only what Task Manager cannot cover where Bnder is introduced (assignment-pending, sub assignees' deadlines, the main assignee of a ticket not yet in Bnder), and assignments, comments, deadlines and milestones as well where it is not. It is divided from the progress-check bot so the same item is never nagged about twice."],
  ]},
};
// Help text is stored as "見出し：文。文。" per function. It is
// rendered with a real heading (large serif) and one bullet per
// sentence, never as one dense paragraph at body size: the jump
// ratio between heading and body is what makes it scannable
// (2026-12-28 user report). The GIF URL carries the build, so a
// regenerated GIF is never shadowed by a cached older one under
// the same file name (the dummy-shape GIFs reused these names).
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
  const items=h.items.map(([gif,ja,en])=>{
    const text=LANG==='ja'?ja:en;
    const cut=text.indexOf(LANG==='ja'?'：':':');
    const title=cut>0?text.slice(0,cut):text;
    const rest=cut>0?text.slice(cut+1):'';
    const bullets=helpSentences(rest)
      .map(s=>`<li>${esc(s)}</li>`).join('');
    return `<section class="help-item"><h3>${esc(title)}</h3>`
      +`<ul class="help-points">${bullets}</ul>`
      +`<img class="help-gif" loading="lazy" src="help/${LANG}/${gif}.gif?v=${build}" alt="${esc(title)}"></section>`;
  }).join('');
  const intro=helpSentences(h[LANG].body)
    .map(s=>`<li>${esc(s)}</li>`).join('');
  openModal(`<div class="detail-head"><h2>${esc(label)} — ${t.help}</h2></div>
    <ul class="help-points help-intro">${intro}</ul>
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
async function copyText(text,btn){
  let ok=false;
  try{await navigator.clipboard.writeText(text);ok=true;}
  catch(e){
    const host=document.querySelector('dialog#detail[open]')||document.body;
    const ta=document.createElement('textarea');ta.value=text;
    ta.setAttribute('readonly','');
    ta.style.cssText='position:fixed;top:0;left:0;opacity:0';
    host.appendChild(ta);ta.focus();ta.select();
    ta.setSelectionRange(0,text.length);
    try{ok=document.execCommand('copy');}catch(_){ok=false;}
    ta.remove();
    if(btn&&btn.focus)btn.focus({preventScroll:true});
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
  const host=document.querySelector('dialog#detail[open]')||document.body;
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
  ?'https://example.github.io/project-tracker/?circle='
    +encodeURIComponent(CIRCLE||'')+hashFor()
  :location.href.split('#')[0]+hashFor();
function copyTicketLink(btn){copyText(pageUrl(),btn);}
// Clicking a comment number points the address bar at that comment
// and copies the link.
function commentLink(n,btn){
  OPEN_COMMENT=n; setHash();
  copyText(pageUrl(),btn);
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
        <p class="comment-head"><button type="button" class="comment-num" onclick="commentLink(${c.number},this)" data-tip="${T[LANG].copyLink}">#${c.number}</button>
        <span class="comment-author">${esc(c.author_name||'')}</span>
        <span class="muted">${esc(commentDate(c.created_at))}</span>
        ${mine(c)?`<button type="button" class="btn-small" onclick="editComment(${c.number})">${T[LANG].editComment}</button>`:''}
        ${(mine(c)||(canEdit()&&isAdmin()))?`<button type="button" class="btn-small danger" onclick="deleteComment(${c.number})">${T[LANG].deleteComment}</button>`:''}</p>
        <div class="comment-body md">${discordMarkdown(c.text)}</div></article>`).join('')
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
async function postComment(id,f){
  const out=$('#commentResult');
  if(!validateRequired(f)){if(out)out.textContent=T[LANG].requiredMissing;return;}
  const text=f.text.value.trim();
  try{
    const data=await apiPost('/api/tickets/'+id+'/comments',{text});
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
  }catch(e){alert(T[LANG].failed+': '+e.message);}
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
  }catch(e){alert(T[LANG].failed+': '+e.message);}
}
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDetail();});

// Discord login: API identifies the visitor from the session cookie.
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
  try{await fetch(API_BASE+'/auth/logout',{method:'POST',credentials:'include'});}catch(e){}
  location.reload();
}
// Discord Activity auto-authentication: SDK authorize -> code ->
// our API exchanges it server-side (client secret stays on
// the hosting provider) and sets the session cookie -> SDK authenticate.
// No explicit login step for the person.
async function activityAuth(){
  if(!IN_DISCORD||!AUTH||!AUTH.client_id) return false;
  ACTIVITY_AUTH_STATE='pending'; ACTIVITY_AUTH_DETAIL='';
  let stage='sdk-ready';
  try{
    const sdk=await ensureDiscordSdk(15000);
    stage='authorize';
    const {code}=await sdk.commands.authorize({
      client_id:AUTH.client_id,
      response_type:'code',
      state:'',
      prompt:'none',
      scope:['identify','guilds','guilds.members.read'],
    });
    stage='token-exchange';
    const res=await fetch(API_BASE+'/auth/activity-token?circle='
      +encodeURIComponent(CIRCLE),
      {method:'POST',credentials:'include',
       headers:{'Content-Type':'application/json'},
       body:JSON.stringify({code})});
    const text=await res.text();
    let data={};
    try{data=JSON.parse(text);}catch(e){
      // An HTML page here means the request never reached the API
      // (Cloudflare bot challenge in front of example.com).
      throw new Error('HTTP '+res.status+' non-JSON response'
        +' (Cloudflare challenge?)');
    }
    if(!res.ok||!data.access_token)
      throw new Error('HTTP '+res.status+' '
        +[data.stage,data.error_code,data.detail||data.error]
          .filter(Boolean).join(' '));
    stage='authenticate';
    const auth=await sdk.commands.authenticate(
      {access_token:data.access_token});
    if(!auth) throw new Error('authenticate returned null');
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
let DISCORD_SDK_PROMISE=null; // the one SDK instance, ever
let DISCORD_SDK_IS_READY=false;
let DISCORD_SDK_STARTED_AT=0;
function ensureDiscordSdk(timeoutMs){
  if(!IN_DISCORD) return Promise.resolve(null);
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
        (AUTH&&AUTH.client_id)||'<application_id>');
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
function showExternalLinkFallback(url,detail){
  const d=$('#confirmDlg'), t=T[LANG];
  d.innerHTML=`<p class="confirm-msg">${esc(t.externalOpenFailed)}</p>
    ${detail?`<p class="muted">${esc(detail)}</p>`:''}
    <label>${esc(t.copyLink)}<input class="confirm-field" readonly></label>
    <div class="tform-actions">
      <button type="button" class="confirm-copy">${esc(t.copyLink)}</button>
      <button type="button" class="confirm-ok primary">${esc(t.close)}</button>
    </div>`;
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
// Returns true when the link was handed to the device browser.
// Inside Discord, any SDK failure falls back to showing the
// link for manual copying instead of a raw English error, so
// the person is never stuck (2026-12-29 user report).
async function openExternal(url){
  if(!IN_DISCORD){
    window.open(url,'_blank','noopener');
    return true;
  }
  try{
    // The handshake starts at load, so by click time a
    // not-ready SDK is not going to answer: fail fast to the
    // manual-link fallback instead of another long wait.
    const sdk=await ensureDiscordSdk(
      DISCORD_SDK_IS_READY
        ||Date.now()-DISCORD_SDK_STARTED_AT>10000?1000:6000);
    if(!sdk||!sdk.commands||!sdk.commands.openExternalLink)
      throw new Error('openExternalLink unavailable');
    const result=await Promise.race([
      sdk.commands.openExternalLink({url}),
      new Promise((_,rej)=>setTimeout(
        ()=>rej(new Error('openExternalLink timeout')),120000))]);
    if(result&&result.opened===false)
      throw new Error('openExternalLink declined');
    return true;
  }catch(e){
    console.error('openExternal failed',e);
    // Last resort before the manual link: a plain popup works
    // in some Discord clients even when the SDK path does not.
    try{
      const w=window.open(url,'_blank','noopener');
      if(w) return true;
    }catch(_){}
    showExternalLinkFallback(url,
      String((e&&(e.message||e.code))||e||'').slice(0,200));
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
  return `<section class="loginbar"><span>${msg}${detail}</span>${retry}</section>`;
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
  if(!isManager()){alert(managerOnlyText());return;}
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
    alert(managerOnlyText());return;}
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
  const members=memberFilterOptions(), memberValue=memberFilterValue();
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
    +`<label>${t.member}<select aria-label="${esc(t.member)}" onchange="setMemberFilter(this.value)">`
    +opt('',t.allMembers,memberValue)
    +members.map(m=>opt(m.value,m.name,memberValue)).join('')
    +'</select></label>'
    +`<button type="button" class="btn-small" onclick="clearFilters()"${anyFilter?'':' disabled'}>${t.clearFilters}</button></div>`;
  return dropdowns+`<div class="chips">${filters.map(([f,label])=>`<button class="chip ${FILTER===f?'on':''}" onclick="setFilter('${f}')">${label}</button>`).join('')}</div>`;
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
    <p class="muted">${t.topicEditNote}</p>
    <label><span>${t.topicTitle}${reqMark()}</span><input name="title" required maxlength="100" value="${esc(d.title)}"></label>
    <label><span>${t.description}${reqMark()}</span><textarea name="description" rows="5" maxlength="2000" required>${esc(d.description||'')}</textarea></label>
    ${d.image_url?`<img class="disc-image" src="${esc(d.image_url)}" alt="">`:''}
    <label>${t.topicImageReplace}<input type="file" name="image" accept="image/*"></label>
    ${d.image_url?`<label><input type="checkbox" name="remove_image"> ${t.removeTopicImage}</label>`:''}
    <div class="tform-actions"><button type="submit" class="primary">${t.saveTopic}</button>
      <button type="button" onclick="backToDiscussion('${d.id}')">${t.cancel}</button></div>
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
  openModal(`<div class="detail-head"><h2>${t.createTopic}</h2></div>
  <form id="topicForm" class="tform" novalidate>
    <label><span>${t.topicTitle}${reqMark()}</span><input name="title" required maxlength="100"></label>
    <label><span>${t.description}${reqMark()}</span><textarea name="description" rows="5" maxlength="2000" required></textarea></label>
    ${tagField}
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
        +`<p class="muted">${t.memberRoleNote}</p>`
        +btn('openMemberRoleSetting()',t.discForumSet)):'')
    +(DATA.role_import?section(t.importRoles,
        `<p class="muted">${t.importRolesNote}</p>`
        +btn('openRoleImport()',t.importRoles)):'')
    +(DATA.identity_links?section(t.identityLinks,
        `<p class="sub">${links.length?links.length+t.items:t.identityNone}</p>`
        +btn('openIdentityLinks()',t.identityLinks)):'')
    +section(t.logoSetting,
        `<p class="muted">${t.logoNote}</p>`
        +(DATA.logo?`<p><img class="circle-logo" style="height:48px;max-width:240px;object-fit:contain" src="${esc(API_BASE+'/api/logo?circle='+encodeURIComponent(CIRCLE)+'&v='+encodeURIComponent(DATA.logo.updated_at))}" alt=""></p>`
                   :`<p class="sub">${t.adminUnset}</p>`)
        +btn('openLogoSetting()',t.logoSetting))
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
        +`<p class="muted">${bnderOn()?t.dmReminderNote:t.dmReminderNoteNoBnder}</p>`
        +btn(`setDmReminders(${DATA.dm_reminder_setting.enabled?'false':'true'})`,
             DATA.dm_reminder_setting.enabled?t.dmTurnOff:t.dmTurnOn)):'');
}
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
    <p class="muted">${t.identityNote}</p>
    ${rows||`<p class="muted">${t.identityNone}</p>`}
    <label><span>${t.identityMain}${reqMark()}</span><select name="primary_id" required>${mainOpts}</select></label>
    <label><span>${t.identitySub}${reqMark()}</span><select name="alias_id" required>${subOpts}</select></label>
    <div class="tform-actions"><button type="submit" class="primary">${t.identityLinkBtn}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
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
    <p class="muted">${t.driveRootNote}</p>
    ${s.service_account_email?`<p class="muted">${t.driveSaEmail}: ${esc(s.service_account_email)}</p>`
      :`<p class="muted">${t.driveSaMissing}</p>`}
    <label><span>${t.driveRoot}</span><input name="root_id" value="${esc(s.root_id||'')}" placeholder="0AAh… / https://drive.google.com/drive/folders/…"></label>
    <label><span>${t.kbUrl}</span><input name="knowledge_base_url" value="${esc(s.knowledge_base_url||'')}" placeholder="https://…"></label>
    <div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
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
// Per-server Bnder API key (admin only): stored in this
// circle's DB on the server; the dashboard payload only says
// whether one is set, never the key itself.
function openBnderSetting(){
  const t=T[LANG], s=DATA.bnder_setting||{};
  openModal(`<div class="detail-head"><h2>${t.bnderSetting}</h2></div>
  <form id="bnderForm" class="tform" novalidate>
    <p class="muted">${t.bnderKeyNote}</p>
    <p class="sub">${t.bnderKey}: ${s.configured?t.bnderConfigured:t.adminUnset}</p>
    <label><span>${t.bnderKey}</span><input name="api_key" type="password" autocomplete="off" placeholder="${esc(t.bnderKeyPlaceholder)}"></label>
    <div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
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
    <p class="muted">${t.logoNote}</p>
    ${DATA.logo?`<p><img style="height:64px;max-width:320px;object-fit:contain" src="${esc(API_BASE+'/api/logo?circle='+encodeURIComponent(CIRCLE)+'&v='+encodeURIComponent(DATA.logo.updated_at))}" alt=""></p>`:''}
    <label><span>${t.logoChoose}</span><input name="logo" type="file" accept="image/png,image/jpeg,image/gif,image/webp,image/svg+xml"></label>
    <div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      ${DATA.logo?`<button type="button" id="logoRemove">${t.logoRemove}</button>`:''}
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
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
    <p class="muted">${t.memberRoleNote}</p>
    <label><span>${t.memberRole}</span><select name="role_id">
      <option value=""${cur?'':' selected'}>${t.memberRoleUnset}</option>
      ${(s.roles||[]).map(r=>`<option value="${esc(r.id)}"${r.id===cur?' selected':''}>${esc(r.name)}</option>`).join('')}
    </select></label>
    <div class="tform-actions"><button type="submit" class="primary">${t.savePlain}</button>
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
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
    <p class="muted">${t.importRolesNote}</p>
    ${roles.length?`<label><span>${t.importRolesSearch}</span><input name="q" type="search" oninput="filterRoleImport(this)"></label>
    <div class="tform-actions">
      <button type="button" class="btn-small" onclick="setRoleImportChecks(true)">${t.importRolesAll}</button>
      <button type="button" class="btn-small" onclick="setRoleImportChecks(false)">${t.importRolesNone}</button>
    </div>
    <div class="role-import-list" id="roleImportList">${roles.map(row).join('')}</div>
    <label class="org-assign"><input type="checkbox" name="include_members" checked onchange="this.form.sync_members.disabled=!this.checked"> ${t.importRolesMembers}</label>
    <label class="org-assign"><input type="checkbox" name="sync_members"> ${t.importRolesSync}</label>`
    :`<p class="muted">${t.importRolesEmpty}</p>`}
    <div class="tform-actions">${roles.length?`<button type="submit" class="primary">${t.importRolesBtn}</button>`:''}
      <button type="button" onclick="closeDetail()">${t.close}</button></div>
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
      if(done) alert(t.importRolesDone+': '+done);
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
  if(!canEdit()){alert(T[LANG].loginToEdit);return;}
  try{await apiPost('/api/discussions/'+id+'/state',{state});closeDetail(true);await reloadData();}
  catch(e){alert(T[LANG].failed+': '+e.message);}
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
    if(kind==='docx'||kind==='xlsx'||kind==='pptx'){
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
    const {blob}=await fetchPreview('1');
    if(!alive())return;
    if(kind==='text'){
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
  const base='https://example.com/project-tracker-edit.html';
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
function render(){
  const t=T[LANG], list=visibleTickets();
  $('#langLabel').textContent=LANG==='ja'?'English':'日本語';
  updateNavBtns();
  $('#circleName').textContent=LANG==='en'?(DATA.circle_name.name_en||DATA.circle_name.name):DATA.circle_name.name;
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
window.addEventListener('hashchange',()=>{
  const [scope,page,ticketId,commentNum]=routeFromHash();
  if(scope!==SCOPE||page!==PAGE){SCOPE=scope;PAGE=page;if(DATA)render();}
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
async function consumeLaunchDestination(apply){
  try{
    const res=await fetch(API_BASE+'/launch-destination/consume',
      {method:'POST',credentials:'include',
       headers:{'Content-Type':'application/json'},
       body:JSON.stringify({apply:!!apply})});
    if(!res.ok) return null;
    return (await res.json()).destination||null;
  }catch(e){return null;}
}
// Old DM button, pending destination already consumed/expired
// and Discord did not hand over the custom_id: rebuild pickable
// choices from this person's reminder history on the server,
// and always offer the circle list -- never a dead end
// (2026-12-29 user report).
async function resolveLaunchChoices(){
  try{
    const res=await fetch(API_BASE+'/launch-destination/resolve',
      {method:'POST',credentials:'include',
       headers:{'Content-Type':'application/json'},body:'{}'});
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
  const m=/^ticket:(\d+)$/.exec(dest||'');
  u.hash=m?'team/board/ticket/'+m[1]
    :'team/'+(dest==='waiting'?'waiting'
      :dest==='timeline'?'timeline':'board');
  location.href=u.toString();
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
  if(IN_DISCORD&&!_launchDest&&!_digits(params.get('guild_id'))){
    try{
      const res=await fetch(API_BASE+'/auth/me',
        {credentials:'include'});
      if(res.ok) AUTH=await res.json();
    }catch(e){}
    if(AUTH&&AUTH.client_id&&!AUTH.authenticated)
      await activityAuth();
    if(AUTH&&AUTH.authenticated){
      const dest=await consumeLaunchDestination(true);
      if(dest&&_digits(dest.guild_id)
         &&(!circle||circle===dest.guild_id)){
        circle=dest.guild_id;CIRCLE=circle;
        NO_WAITING=false;
        const dests=(dest.dests&&dest.dests.length)
          ?dest.dests:[dest.dest];
        if(dests.length>1){
          SCOPE='team';PAGE='board';HASH_TICKET=null;
          _pendingDestChoices=dests;
        }else{
          const m=/^(waiting|timeline|board|ticket:(\d+))$/
            .exec(dests[0]||'');
          if(m){
            SCOPE='team';
            PAGE=m[1]==='waiting'?'waiting'
              :m[1]==='timeline'?'timeline':'board';
            HASH_TICKET=m[2]?Number(m[2]):null;
            HASH_COMMENT=null;
          }
        }
      }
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
        NO_WAITING=false;
      }
    }catch(e){}
  }
  if(!circle){
    const resolved=await resolveLaunchChoices();
    const choices=resolved.choices||[];
    if(choices.length===1){
      // Only one thing this button can mean: open it.
      circle=choices[0].guild_id;CIRCLE=circle;
      NO_WAITING=false;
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
  try{
    // Fast dashboard first (DB + caches only on the server):
    // the board paints without waiting for the Bnder pull,
    // Discord roster/thread fetches, or Activity auth. Those
    // run behind the first paint below and swap in when done.
    const res=await fetch(API_BASE+'/api/dashboard?fast=1&circle='+encodeURIComponent(circle),{credentials:'include'});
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
  // Session issued before roles / server-admin guilds were
  // fetched at login: a manager (or, where no manager role is
  // configured, a server administrator) would look like neither.
  // Refresh it once via login. (Never inside Discord: auto-auth
  // above already refreshed it, and a redirect would break the
  // Activity frame.)
  if(!IN_DISCORD&&AUTH&&AUTH.authenticated
     &&(AUTH.roles_missing||AUTH.admin_info_missing)
     &&!sessionStorage.getItem('sessionRefreshRelogin')){
    sessionStorage.setItem('sessionRefreshRelogin','1');
    location.href=API_BASE+'/auth/login?circle='+encodeURIComponent(circle)
      +'&return_to='+encodeURIComponent(location.href);
    return;
  }
  // Team board is what you see first; My Work is its own tab group.
  $('#langBtn').onclick=()=>{LANG=LANG==='ja'?'en':'ja';
    const u=new URL(location.href);u.searchParams.set('lang',LANG);try{history.replaceState(null,'',u);}catch(e){}render();};
  render();
  tryOpenHashTicket();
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
    if(IN_DISCORD&&_launchDest&&AUTH&&AUTH.authenticated)
      await consumeLaunchDestination(false);
  })();
})();
