# Project Tracker

Discordの中で完結する、チーム向けタスク管理ツールです。Discord Activityとして起動し、チケット（ボード／タイムライン／作業一覧）、チームで相談（議題）、メンバー・組織図、Google Drive共有ドライブのファイル管理（プレビュー、チェックアウト／チェックイン編集）までを1つの画面で扱います。

## 設計の中心にある考え方

チームの誰もが「今、自分はどこにいて、全体はどこへ向かっているか」を一目でつかみ、自分の動きを調整できるようにするためのツールです。

- 担当が決まっていない仕事は、決まっていないものとしてそのまま見える
- みんなで決めることは、誰か一人の宿題にならない
- 返事がないことは、同意したことにならない
- 期限が決まっていないものに、勝手な期限は付かない
- 誰かを見張るためではなく、自分の立ち位置を知るための道具

デプロイは各チームが自分のサーバーにセルフホスト（オンプレ）する形を前提にしています。1デプロイで複数Discordサーバーを扱うことも、1サーバーに固定することもできます。

画面中の説明文の書き方は [docs/help-writing-rules.md](docs/help-writing-rules.md) に従います。

## 構成

```
frontend/   静的SPA（config.js がデプロイ固有設定、app.js / i18n.js / board.js / ticket.js / people.js / files.js / main.js を順に読み込む）（GitHub Pages等の静的ホスティング、またはbackendが配信）
backend/    Python標準ライブラリのみのAPIサーバー（SQLite、依存パッケージなし）。責務別モジュール（core / members / discussions / reminders / dashboard / bnder / tickets / comments / drive / drive_edit / auth / setup）と、ルーティング表を持つ入口 app.py
deploy/     CGI入口、Cloudflare Worker（Interactions受け口）、運用スクリプト
tests/      セットアップ・設定移行のモック検証
```

バックエンドはPython 3.10以降の標準ライブラリだけで動きます。データはSQLite（サーバーごとに1DB）と、ドキュメントルート外に置く `.env` に入ります。

## セルフホスト手順

### 1. Discordアプリケーションを作る

[Discord Developer Portal](https://discord.com/developers/applications) でアプリケーションを作成し、以下を設定します。

- **Bot**: Botユーザーを作成し、Server Members intentを有効化。トークンを控える
- **OAuth2 → Redirects**: `https://<あなたのAPIドメイン>/api/project-tracker/auth/callback` と、プレースホルダとして `https://127.0.0.1` を追加
- **Activities → URL Mappings**:
  - PREFIX `/pt` → TARGET `<あなたのAPIドメイン>/api/project-tracker`
  - PREFIX `/gdrive` → TARGET `www.googleapis.com`（ファイルの直接アップロード用）
  - PREFIX `/` → TARGET `<フロントエンドのホスト>`（例: `<user>.github.io/project-tracker`）
- **General Information**: Public Keyを控える。Interactions Endpoint URLは手順4で設定

### 2. バックエンドを配置する

選択肢は3つあります。

**A. 共有ホスティング（CGI）**
`backend/` と `data/` をドキュメントルート外（例: `~/project-tracker/`）に置き、`deploy/project-tracker.cgi` を `<docroot>/api/project-tracker/` に置いて実行権限を付けます。`.env` はドキュメントルート外に置き、権限600にします。

**B. 常駐プロセス**
```bash
cp .env.example .env   # 編集する
python3 backend/app.py # 127.0.0.1:8765 で待ち受け。前にTLSリバースプロキシを置く
```

**C. Docker**
```bash
docker build -t project-tracker .
docker run -d -p 8765:8765 -v pt-data:/data --env-file .env project-tracker
```

### 3. フロントエンドを配置する

`frontend/` を静的ホスティング（GitHub Pages等）に置きます。APIの場所などデプロイ固有の値は `frontend/config.js` にまとめています。自分のAPI・フロントエンドURL・DiscordアプリケーションIDに書き換えてください（コード本体はデプロイ間で共通です）。Activity内では `/pt` マッピング経由でAPIに届きます。

`frontend/privacy.html` と `frontend/terms.html` の運営者名・問い合わせ先は、自分のデプロイ用に書き換えてください。

### 4. Interactionsエンドポイント

起動ボタンと `/project-tracker-setup` コマンドは、DiscordからのInteractionsを受けます。2つの経路があります。

- APIサーバーが直接受ける: Developer PortalのInteractions Endpoint URLに `https://<あなたのAPIドメイン>/api/project-tracker/interactions` を設定
- ホスティング側のbotチェック等でDiscordのPINGが届かない場合: `deploy/interactions-worker.js` をCloudflare Workerとしてデプロイし、そのURLをInteractions Endpointに設定（Workerが署名検証してPINGに応答し、セットアップコマンドをoriginへ転送します）

スラッシュコマンドの登録は `deploy/register-commands.py` を一度実行します。

Activityを起動せずに作るためのコマンドもあります。`/assign` はタイトルと担当者（任意）だけでチケットを作成します（プロジェクトと期間は未設定のまま、後からTrackerで設定します）。`/discuss` はタイトルと本文で議題のスレッドを作成し、`invite` に `@` で指定した人やロールを最初からスレッドメンバーに入れます（ロールは保持者を展開します。Trackerの議題作成画面でも同じく人やロールを選べます）。どちらも実行したサーバーのProject Trackerに作成され、結果とリンクがその場に返ります。未登録サーバーでは案内が返ります。

### 5. サーバーへ導入する

1. Botを対象サーバーへ招待する（`bot` + `applications.commands` スコープ。権限: チャンネルを見る、メッセージを送信、メッセージ履歴を読む、埋め込みアクティビティを使う、公開スレッドの作成、スレッドでメッセージを送信、ファイルを添付、埋め込みリンク、招待を作成）
2. サーバー管理者が、設置したいチャンネルで `/project-tracker-setup` を実行する
3. そのサーバーのIDで自動登録され、説明メッセージと起動ボタンが投稿・ピン留めされます。再実行時は既存設定を壊さず説明メッセージを更新します

### 6. 任意機能の設定（管理者設定タブから）

以下は起動後の「管理者設定」タブでサーバーごとに設定できます。未設定でもチケット管理は使えます。

- **Google Driveファイルタブ**: Google Cloudでサービスアカウントを作り、キーJSONをドキュメントルート外に置いて `GOOGLE_SERVICE_ACCOUNT_FILE` を設定。対象の共有ドライブにサービスアカウントをコンテンツ管理者として追加し、管理者設定で共有ドライブIDを設定
- **Bnder連携**（任意）: BnderのAPIキーを設定するとチケットが双方向同期されます。未設定の場合は催促DMをProject Trackerが肩代わりします。BnderのコメントAPIには投稿者を指定する項目が無いため、連携用アカウント名義で投稿されるコメントには、本文の先頭に実際の投稿者名を付けます（Project Tracker側では重ねて表示しません）
- 議題フォーラム、メンバーとして数えるロール、マネージャー／管理者ロール、ナレッジベースURL、DMリマインドの有効／無効

DMリマインドの定期実行には `deploy/dm-reminders.py` をcron等で回してください。期限のリマインドには「3日延ばす」「1週間延ばす」ボタンが付き、担当者本人が押すと期限が延びます（Bnder連携チケットはBnderにも反映されます）。

## 環境変数

アプリ単位の設定です。サーバー単位の設定（Bnder APIキー、ロール、共有ドライブ等）は各サーバーのDBに入り、管理者設定タブから変更します。雛形は `.env.example` を参照。

| 変数 | 用途 |
|---|---|
| `PORT` / `HOST` | 常駐プロセス時の待ち受け（既定 8765 / 127.0.0.1） |
| `DATA_DIR` | DB等の保存先 |
| `CIRCLE` | このデプロイを1サーバー（guild ID）に固定する |
| `FRONTEND_URL` / `FRONTEND_ORIGINS` | フロントエンドのURLとCORS許可オリジン |
| `DISCORD_CLIENT_ID` / `DISCORD_CLIENT_SECRET` | Discordログイン／Activity認証 |
| `DISCORD_PUBLIC_KEY` | Interactions署名検証 |
| `DISCORD_BOT_TOKEN` | メンバー一覧、議題作成、DM送信 |
| `DISCORD_REDIRECT_URI` | OAuthコールバックURL |
| `SESSION_SECRET` | セッション署名（ランダムな長い文字列） |
| `ATTACHMENT_ENCRYPTION_KEY` | コメント添付ファイルの暗号化キー（任意。未設定時は `SESSION_SECRET` から導出。設定後は変更しないこと。変更すると既存の添付が読めなくなります） |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | Drive連携用サービスアカウントキー（任意） |

旧形式のguild別JSONマップ（`BNDER_API_KEYS`、`TEAM_ROLE_IDS` 等）も移行用フォールバックとして一度だけ読みます。

## CI/CD（GitHub Actions）

`.github/workflows/` に2つのワークフローがあります。資格情報はリポジトリに書かず、GitHubのSecrets／Variablesに置きます（Settings → Secrets and variables → Actions）。

- **CI**（`ci.yml`）: push／pull requestで、Python・JSの構文チェックとスタブ単体テスト（`tests/`）を実行します。Secretsは不要です
- **Deploy**（`deploy.yml`）: `main`／`master` へのpush、または手動実行（workflow_dispatch）で、フロントエンド（`frontend/` の内容）を、`PT_FRONTEND_DIR` を設定した場合はそのドキュメントルート（例: サブドメイン `project-tracker.example.com` のフォルダ。APIのCGI入口も `api/project-tracker/` へ配置するのでUIとAPIが同一オリジンになります）へSSH/rsyncし、並行してGitHub Pages配信リポジトリへもpushします。バックエンドはSSH/rsyncで共有ホスティング（Mochahost等）へ配置します。同期するのはコードだけです。サーバー側の `data/`、`.env`、DBには触れません。バックエンド用必須Secretsが未設定の場合は、不足しているSecret名を表示して失敗します。フロントエンド用Secretが未設定の場合は、フロントエンドだけスキップしてバックエンドは配置します

### 必須Secrets（Deploy用）

| Secret | 内容 |
|---|---|
| `MOCHAHOST_HOST` | SSH接続先ホスト名 |
| `MOCHAHOST_USER` | SSHユーザー名 |
| `MOCHAHOST_SSH_KEY` | デプロイ用SSH秘密鍵（対応する公開鍵をサーバー側に登録しておく） |
| `MOCHAHOST_APP_DIR` | アプリ配置先（ドキュメントルート外。絶対パス推奨。例: `/home/<user>/project-tracker`。`backend/` と `deploy/` がここへ同期されます） |
| `MOCHAHOST_CGI_DIR` | CGI入口の配置先（例: `/home/<user>/public_html/api/project-tracker`） |

### 任意Secrets

| Secret | 内容 |
|---|---|
| `MOCHAHOST_PORT` | SSHポート（既定22） |
| `MOCHAHOST_EDIT_HTML` | 編集セッションページの配置先パス（例: `/home/<user>/public_html/project-tracker-edit.html`）。設定した場合のみ `frontend/edit.html` を配置します |
| `FRONTEND_REPO_TOKEN` | GitHub Pages配信リポジトリへの書き込み権限を持つPAT（fine-grained PATで対象リポジトリの Contents: Read and write）。未設定の場合はフロントエンド配置をスキップします |
| `MOCHAHOST_KNOWN_HOSTS` | サーバーのホスト鍵（`ssh-keyscan` の出力）。未設定の場合は初回接続時に自動取得します（TOFU）。設定を推奨します |

### Variables（フロントエンド設定用）

Deploy時に `frontend/config.js` を以下のVariablesから生成します。未設定の項目はプレースホルダのままになります。

| Variable | 内容 |
|---|---|
| `PT_API_BASE` | APIのベースURL（例: `https://example.com/api/project-tracker`） |
| `PT_FRONTEND_URL` | フロントエンドの公開URL |
| `PT_EDIT_PAGE_URL` | 編集セッションページのURL |
| `PT_DISCORD_CLIENT_ID` | DiscordアプリケーションID |
| `PT_NO_WAITING_CIRCLES` | 「担当依頼中」を出さないサーバーのguild ID（カンマ区切り） |
| `PT_FRONTEND_DIR` | フロントエンド配置先ドキュメントルート（例: `project-tracker.example.com`。相対パスはホーム直下として扱います）。設定した場合のみ、そのフォルダへ `frontend/` と `api/project-tracker/` のCGI入口を配置します |
| `PT_FRONTEND_REPO` | GitHub Pages配信リポジトリ（`owner/repo` 形式。未設定の場合は `<このリポジトリのowner>/project-tracker`）。`frontend/` の内容がそのリポジトリのルートへ同期されます |
| `PT_PAGES_REDIRECT_URL` | 設定した場合、GitHub Pages配信リポジトリへはフロントエンド本体ではなく、このURLへのリダイレクト（サブページ名・クエリ・ハッシュを保持）だけを配置します。UIをサブドメイン等へ移転した後の旧アドレス用です |

フロントエンドは、このリポジトリではなくPages配信リポジトリ側でGitHub Pagesを有効化してください（配信リポジトリの Settings → Pages）。

## セキュリティ上の注意

- `.env`、サービスアカウントキー、DBはドキュメントルート外に置き、権限を絞ること。リポジトリにコミットしないこと（`.gitignore` 済み）
- サーバーID（guild ID）は識別子であって認証ではありません。閲覧・編集ともDiscord Activityで認証された対象サーバーのメンバーに限られます（ブラウザ単体では閲覧できません）。
- チェックアウト中のDrive読み取り専用は、編集権限を持つ人がDrive側で外せます。外された場合は強制解除として検知し、理由を本人へ通知します
- チェックアウト中の保存反映は、ファイルの大きさにかかわらず、変わったブロックだけを端末から送り（ブロックの大きさはファイルの大きさに合わせて調整します。差分が大きい場合は全体を送信します）、サーバーがDriveの現在内容と組み立てて検証してから反映します（Drive APIに部分更新が無いため、サーバーからDriveへは全体を送ります）。Drive側が先に変わっていた場合は差分を適用せず、上書き確認を出します。差分の一時ファイルはドキュメントルート外のデータディレクトリに置きます。反映済み内容の控えは次の保存の基準としてチェックイン・解除・2時間経過まで保持し、それ以外は完了・失敗・1日経過で削除します

## ライセンス

MIT License（`LICENSE` 参照）。同梱の第三者コンポーネント（PDF.js、mammoth.js、SheetJS、Discord Embedded App SDK）は各自のライセンスに従います（`NOTICE` 参照）。
