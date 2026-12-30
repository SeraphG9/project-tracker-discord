# 障害復旧と分散（単一障害点の解消）

## 現状の単一障害点

本番構成（2026-12-30時点）では、次がすべて共有ホスティング1台
（Mochahost）に載っています。

- UI（`project-tracker.sitenkessya.com` のドキュメントルート）
- API（同じホストのCGI。旧 `sitenkessya.com/api/project-tracker` も同居）
- SQLite DB（サーバーごとのDB、`registry.db`、`identity.db`）
- コメント添付ファイル（暗号化済み、`data/comment-attachments/`）
- `.env` とGoogleサービスアカウントキー
- DMリマインドのcron

ホストが落ちると、UIもAPIもデータも同時に使えなくなります。
逆に、すでに分散しているものもあります。

- コード: GitHub（OSSリポジトリとPages配信リポジトリ）
- Interactions受け口: Cloudflare Worker（起動ボタンとスラッシュ
  コマンドの署名検証はホスト停止中も応答します。ただし転送先の
  originが落ちていればチケット作成等は失敗します）
- ファイルタブの中身: Google共有ドライブ（ホストには無い）
- Bnder連携サーバーのチケット本体: Bnder側にも存在します
  （親子関係・副担当・担当依頼中・コメント添付はTracker側だけ）

データ量は小さい（DBと添付で数MB、プレビューキャッシュを除く）
ため、分散の主眼は「複製を別事業者に置くこと」と「別ホストで
すぐ立て直せること」です。常時二重化（active-active）は、
SQLiteとローカル添付をPostgreSQLとオブジェクトストレージへ
移す大きな改修になるため、現規模では割に合いません。

## 段階1: 暗号化バックアップをCloudflare R2へ（2026-12-30決定）

`deploy/backup.py` が、SQLiteの整合性のあるスナップショットと
コメント添付を1つの暗号化アーカイブにまとめ（プレビュー
キャッシュやセッション類は除外）、Cloudflare R2へ日次で
アップロードします。R2はStandard 10GB-月まで無料（以降
$0.0185/GB-月、公式料金ページ2026-12-30確認）で、現在の
データ量では無料枠内です。アップロード後はHEADでサイズを
検証し、R2側も直近14世代だけ残して古いものを削除します。

- パスフレーズ（`PT_BACKUP_PASSPHRASE`）はBitwarden等の
  パスワードマネージャに保管してください。ホスト上にしか無い
  パスフレーズのバックアップは、ホスト喪失時に復元できません。
  `.env` とサービスアカウントキーを含める場合
  （`--include-secrets`）は暗号化が必須です。
- 復旧目標の目安: 損失は最大でバックアップ間隔（日次なら1日分）、
  復旧作業は下記手順で1時間以内。
- 他のバックアップとバケットを共用できます。プレフィックスで
  分ける形（例: `project-tracker/` と `kft/`）にすれば、
  世代削除は自分のプレフィックス配下だけに働きます。容量は
  合計で無料枠10GBに収まるか確認してください（KFT共有ドライブ
  の週次アーカイブは約2.6GB×3世代で約7.8GB、Project Trackerは
  数MB×14世代のため合計でも枠内です）。

### 初期設定（手作業）

1. Cloudflareダッシュボードで R2 Object Storage を有効化し、
   バケットを1つ作る（名前は任意。例: `seraphim-backups`）。
2. R2の「Manage R2 API Tokens」で、そのバケットだけに
   Object Read & Write を許可したトークンを作る。表示される
   Access Key ID と Secret Access Key を控える（再表示不可）。
   アカウントIDはR2の概要ページで確認できる。
3. パスフレーズを決めてBitwardenに保存する。
4. ホストの `~/project-tracker/.backup.env`（権限600、ドキュメント
   ルート外）に次を書く。チャットやcron行には書かない。

   ```
   PT_BACKUP_PASSPHRASE=<Bitwardenに保存したもの>
   PT_R2_ACCOUNT_ID=<アカウントID>
   PT_R2_BUCKET=<バケット名>
   PT_R2_ACCESS_KEY_ID=<Access Key ID>
   PT_R2_SECRET_ACCESS_KEY=<Secret Access Key>
   # PT_R2_PREFIX=project-tracker/   (既定値のままでよい)
   ```

5. 手動で1回実行して、R2にオブジェクトが増えることを確認する。

   ```
   ~/project-tracker/deploy/backup-cron.sh
   ```

cronは `deploy/backup-cron.sh` を呼ぶ形にしておきます。
`.backup.env` が無い間はローカルの未暗号化アーカイブだけを作り
警告をログに残し、ファイルが置かれた日から自動で
「暗号化＋秘密情報込み＋R2アップロード（失敗時はエラー終了）」
に切り替わります。

```
17 4 * * * ~/project-tracker/deploy/backup-cron.sh >> ~/project-tracker/logs/backup.log 2>&1
```

## 段階2: 予備ホスト（ウォームスタンバイ）

小さなVPS（例: Hetznerの最安帯で月€5前後。日本リージョンは
無いため遅延は増えます。国内VPSは月1,000円前後から）に
同じコードを配置し、バックアップを定期的に流し込んでおく形です。
障害時はCloudflare DNSの向き先を予備ホストへ切り替えます
（ActivityのURLマッピングはドメイン名のままなので変更不要）。

- 費用: VPS月額＋ドメインは既存のまま。手間: OS更新と
  証明書・リバースプロキシの保守が増えます。
- 切替は手動（数分〜数十分）。自動フェイルオーバーは、
  書き込みの競合（スプリットブレイン）を避ける設計が要るため
  この段階では行いません。
- SQLiteの継続複製（Litestream等）で損失を数秒まで縮める
  こともできますが、添付ファイルの同期と合わせて設計が要ります。

## 段階3: UIだけ別配信に戻す

UIをGitHub PagesやCloudflare Pagesへ戻すと、ホスト停止中も
画面自体は開きますが、APIが落ちていればデータは表示できません。
同一オリジン化で得た表示速度（約5秒→2秒以内）を失うため、
単独では勧めません。予備ホスト（段階2）と組み合わせる場合に
意味があります。

## 復旧手順

1. 新しいホストにコードを配置する（READMEのセルフホスト手順。
   DockerでもCGIでも可）。
2. R2のバケットから最新の
   `project-tracker/project-tracker-YYYYMMDD-HHMMSS.tar.gz.enc`
   をダウンロードし（Cloudflareダッシュボードからでも可）、
   Bitwardenに保管したパスフレーズで復元する。

   ```
   PT_BACKUP_PASSPHRASE=... python3 deploy/backup.py \
       --restore project-tracker-YYYYMMDD-HHMMSS.tar.gz.enc \
       --target ~/project-tracker
   ```

   復元先が空でない場合は拒否します。チェックサムと
   SQLiteの整合性検査を通らないアーカイブは失敗します。
3. `--include-secrets` で取っていない場合は `.env` と
   サービスアカウントキーを再配置する。
4. DNS（Cloudflare）で `project-tracker` サブドメインと
   旧APIドメインの向き先を新ホストへ変える。
5. DMリマインドのcronを新ホストへ移す（旧ホストが復活しても
   二重送信しないよう、旧側は止める）。
6. Activityから開き、ボード表示・チケット編集・添付の
   ダウンロードを確認する。

## 判断が必要な点

- 予備VPSを持つか（月額費用と保守の手間）。持たない場合、
  障害時の停止時間は「新しいホストを用意して復元するまで」
  になります。
